#!/usr/bin/env python3
"""T1 text layer: read a PDF's own text first, check it against independent OCR, build chunks.

Per page:
  1. Text runs with positions from the PDF text layer (pypdfium2), in the PDF's own reading order.
  2. Independent check: Tesseract OCR of the rendered page image. Every table value is marked
     "two_readers: text layer + OCR" when OCR saw the same number, otherwise "single_reader".
     Words OCR sees that the text layer lacks (text inside images) are kept in their own
     chunk, marked single_reader, never dropped.
  3. Page class: text_layer | needs_ocr (scanned or unreliable layer) | no_text (blank or graphic).
If any page needs OCR the document is routed to the OCR readers instead (receipt says which pages).

Generic by design: headings from relative text size, tables from aligned numeric columns,
units and periods from the printed header text. No document, company, section or currency list.

Writes raw/text_layer/pNNN.json, stageC/{chunks.jsonl,cells_labeled.jsonl,chunk_summary.json},
receipts/t1_text_layer.json. Conservation: every text line and OCR-only line is in exactly one chunk.
"""
import argparse
import os
import csv
import hashlib
import json
import re
import shutil
import statistics
import subprocess
import sys
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pypdfium2 as pdfium

RENDER_SCALE = 300 / 72  # a3_render renders at 300 DPI; text-layer points x this = image pixels
LAYOUT_UNCERTAIN = 'layout_uncertain: single_reader;'  # loose or chart-like table: digits may be right, row/column meaning is not established
NOTE_REFERENCE = 'note_reference:'  # a number in a notes column: points to a note, never an amount
POSSIBLE_REFERENCE = 'possible_reference:'  # unheaded short number left of the figures: not decided, never an amount
from financial_numbers import AMOUNT_CORE, CURRENCY_TOKEN, currencies, scale_of, unit_of, table_contexts
NUM = re.compile(rf'^\(?[+–−-]?(?:{CURRENCY_TOKEN})?\s?{AMOUNT_CORE}\)?%?$',re.I)
NIL = re.compile(r'^[-–—−]$')
SENTENCE_END = re.compile(r'[.!?:;)"”’]\s*$')
WORD_SPLIT = re.compile(r'\s+')


# ---------------------------------------------------------------- text layer
def page_words(page):
    """Words with boxes (top-left origin, PDF points) in the PDF's own character order.
    Boxes are measured from the crop box, which is what the page image shows. Character boxes come in the
    page's own coordinate space, whose origin is the media box; when a PDF crops its pages (a printed A4 page
    inside a larger sheet), measuring from the media box puts every box off by the crop margin. A page with its
    own rotation (/Rotate 90, 180, 270) is shown rotated, so boxes are turned the same way."""
    width, height = page.get_size()  # as displayed: an intrinsically rotated page reports its rotated size
    try:
        rotation = page.get_rotation() % 360
    except Exception:
        rotation = 0
    try:
        cx0, cy0, cx1, cy1 = page.get_cropbox()
    except Exception:
        cx0, cy0, cx1, cy1 = 0.0, 0.0, (height if rotation in (90, 270) else width), (width if rotation in (90, 270) else height)
    wu, hu = cx1 - cx0, cy1 - cy0  # the crop box before the page's own rotation

    def displayed(l, b, r, t):
        # page space (origin at the media box, y up) -> the rendered page: crop origin, then the page's /Rotate
        # (clockwise), top-left origin, so a box lands on the printed word in the page image
        pts = [(x - cx0, cy1 - y) for x, y in ((l, b), (r, t))]
        if rotation == 90: pts = [(hu - y, x) for x, y in pts]
        elif rotation == 180: pts = [(wu - x, hu - y) for x, y in pts]
        elif rotation == 270: pts = [(y, wu - x) for x, y in pts]
        xs, ys = [x for x, _ in pts], [y for _, y in pts]
        return (min(xs), min(ys), max(xs), max(ys))
    tp = page.get_textpage()
    try:
        n = tp.count_chars()
        text = tp.get_text_range(0, n) if n else ''
        words, cur = [], None
        for i in range(min(n, len(text))):
            ch = text[i]
            if ch.isspace() or ch in '\x00￾':
                if cur: words.append(cur); cur = None
                continue
            try:
                l, b, r, t = tp.get_charbox(i, loose=True)
            except Exception:
                continue
            box = displayed(l, b, r, t)  # grouped as displayed: on a page whose /Rotate makes it upright, text runs left to right there
            if cur and (box[0] - cur['x1'] > 0.6 * max(1.0, box[3] - box[1]) or abs(box[1] - cur['y0']) > 0.6 * max(1.0, cur['y1'] - cur['y0'])):
                words.append(cur); cur = None
            if cur is None:
                cur = {'text': ch, 'x0': box[0], 'y0': box[1], 'x1': box[2], 'y1': box[3]}
            else:
                cur['text'] += ch; cur['x0'] = min(cur['x0'], box[0]); cur['x1'] = max(cur['x1'], box[2]); cur['y0'] = min(cur['y0'], box[1]); cur['y1'] = max(cur['y1'], box[3])
        if cur: words.append(cur)
        return words, text, (width, height)
    finally:
        tp.close()


def lines_from(words):
    """Group words into lines in reading order: a new line when the baseline moves or text goes backwards."""
    lines = []
    for w in words:
        h = w['y1'] - w['y0']
        if lines:
            last = lines[-1]; lh = last['y1'] - last['y0']
            same_row = abs((w['y0'] + w['y1']) / 2 - (last['y0'] + last['y1']) / 2) < 0.5 * max(h, lh, 1)
            if same_row and w['x0'] >= last['x1'] - 1 and w['x0'] - last['x1'] < 6 * max(h, 1):
                last['words'].append(w); last['x1'] = max(last['x1'], w['x1'])
                last['y0'] = min(last['y0'], w['y0']); last['y1'] = max(last['y1'], w['y1']); continue
        lines.append({'words': [w], 'x0': w['x0'], 'y0': w['y0'], 'x1': w['x1'], 'y1': w['y1']})
    for k, ln in enumerate(lines):
        ln['text'] = ' '.join(w['text'] for w in ln['words'])
        ln['h'] = round(statistics.median(w['y1'] - w['y0'] for w in ln['words']), 2)
    return lines


# ---------------------------------------------------------------- OCR check
def ocr_page(image, tesseract, mode=3):
    languages=os.getenv('PIPELINE_OCR_LANGUAGES','eng')
    if not re.fullmatch(r'[a-zA-Z0-9_]+(?:\+[a-zA-Z0-9_]+)*',languages):
        raise ValueError('invalid Tesseract language selection')
    out = subprocess.run([tesseract, str(image), 'stdout', '-l', languages, '--psm', str(mode), 'tsv'], capture_output=True, text=True, timeout=300)
    if out.returncode:
        raise RuntimeError('Tesseract failed on ' + Path(image).name)
    words = []
    rows = list(csv.reader(out.stdout.splitlines(), delimiter='\t', quoting=csv.QUOTE_NONE))
    for r in rows[1:]:
        if len(r) >= 12 and r[0] == '5' and r[11].strip():
            words.append({'text': r[11].strip(), 'conf': float(r[10]), 'line': (r[2], r[3], r[4]),
                          'x0': int(r[6]), 'y0': int(r[7]), 'x1': int(r[6]) + int(r[8]), 'y1': int(r[7]) + int(r[9])})
    return words


def norm_word(s):
    return re.sub(r'[^\w]', '', s.lower())


def norm_num(s):
    s = s.replace('−', '-').replace('–', '-')
    neg = s.startswith('(') and s.endswith(')') or s.startswith('-')
    digits = re.sub(r'[^\d.]', '', s).strip('.')
    return ('-' if neg and digits else '') + digits


# ---------------------------------------------------------------- tables
UNIT_MARK = re.compile(r"(?i)^\(?[£$€¥]?\s?['’]?0{2,3}['’]?s?\)?$|^\(?[£$€¥]\s?(m|bn|k)\)?$")


def numeric(word):
    t = word['text']
    if UNIT_MARK.match(t): return False  # '£000', "$'000", '£m' are unit labels, not values
    return bool(NUM.match(t)) or bool(NIL.match(t))


def bands(lines):
    """Rows across the page: lines whose vertical centres align (different text objects of one table row)."""
    out = []
    for ln in sorted(lines, key=lambda l: (l['y0'] + l['y1']) / 2):
        c = (ln['y0'] + ln['y1']) / 2
        if out and abs(c - out[-1]['c']) < 0.45 * max(ln['h'], out[-1]['h'], 1):
            b = out[-1]; b['lines'].append(ln); b['y0'] = min(b['y0'], ln['y0']); b['y1'] = max(b['y1'], ln['y1'])
        else:
            out.append({'c': c, 'h': ln['h'], 'lines': [ln], 'y0': ln['y0'], 'y1': ln['y1']})
    for b in out:
        b['words'] = sorted((w for ln in b['lines'] for w in ln['words']), key=lambda w: w['x0'])
    return out


def financial_words(band):
    """Rejoin a spaced thousands group only at a typographic word gap.

    The original PDF words and source lines stay intact for the independent
    inventory. Wide separation between adjacent columns never creates a number.
    """
    result=[]
    for word in band['words']:
        if result:
            prev=result[-1]
            gap=word['x0']-prev['x1']
            text=prev['text']+' '+word['text']
            if (0 <= gap <= .4*max(1,band['h']) and NUM.fullmatch(text)
                    and not UNIT_MARK.fullmatch(text)):
                result[-1]=dict(prev,text=text,x1=word['x1'],y0=min(prev['y0'],word['y0']),
                                y1=max(prev['y1'],word['y1']))
                continue
        result.append(word)
    return result


def row_parts(band, numeric=numeric):
    """Label words, then only numeric words. A wide gap inside the label separates unrelated text."""
    ws = financial_words(band)
    first = next((i for i, w in enumerate(ws) if numeric(w)), None)
    if first is None or not all(numeric(w) or w['text'] in ('%', '*', '†') for w in ws[first:]):
        return None
    label = ws[:first]
    if label:
        gaps = [label[i + 1]['x0'] - label[i]['x1'] for i in range(len(label) - 1)]
        cut = max((i for i, g in enumerate(gaps) if g > 5 * max(band['h'], 1)), default=None)
        if cut is not None: label = label[cut + 1:]
    values = [w for w in ws[first:] if numeric(w)]
    if not label and all(re.fullmatch(r'(?:19|20)\d\d', w['text']) for w in values):
        return None  # a line of bare years with no label is a column header, not data
    # a sentence ending in a year is not a table row: need two values, or a short label
    if len(values) < 2 and (not label or len(' '.join(w['text'] for w in label)) > 80):
        return None
    return label, values


def columns(rows):
    """Value columns: clusters of right edges, each with its horizontal span."""
    vals = sorted((v for _, _, vs in rows for v in vs), key=lambda v: v['x1'])
    cols = []
    for v in vals:
        if cols and v['x1'] - cols[-1]['edges'][-1] < 12: cols[-1]['edges'].append(v['x1']); cols[-1]['x0'] = min(cols[-1]['x0'], v['x0'])
        else: cols.append({'edges': [v['x1']], 'x0': v['x0']})
    out = []
    for c in cols:
        right = statistics.median(c['edges'])
        out.append({'right': right, 'x0': c['x0'], 'centre': (c['x0'] + right) / 2, 'n': len(c['edges'])})
    return out


def phrases(band):
    """Words of a band joined into phrases; a gap wider than about one character height splits them."""
    out = []
    for w in band['words']:
        if out and w['x0'] - out[-1]['x1'] < 1.2 * max(band['h'], 1):
            out[-1]['text'] += ' ' + w['text']; out[-1]['x1'] = w['x1']
        else:
            out.append({'text': w['text'], 'x0': w['x0'], 'x1': w['x1']})
    return out


def assign_header(band, cols, label_right, strays=None):
    """Share a header band out to columns: each phrase owns the stretch up to the midpoint of its
    neighbours, so a group header ("2023/24") covers every column beneath it. Columns given a word that does not
    sit over them are added to strays."""
    result = {}
    strays = set() if strays is None else strays
    words = band['words']
    if cols and len(words) >= 0.6 * len(cols) and len(phrases(band)) >= 0.6 * len(cols):
        # one label per column: each word goes to the column slot holding its right edge
        for w in words:
            ci = min(range(len(cols)), key=lambda i: abs(cols[i]['right'] - w['x1']))
            result[ci] = (result.get(ci, '') + ' ' + w['text']).strip()
            if w['x0'] > label_right and (w['x1'] < cols[ci]['x0'] - 1 or w['x0'] > cols[ci]['right'] + 1):
                strays.add(ci)  # the word sits beside this column, not over it: it may belong to a neighbour
        return result
    ps = [ph for ph in phrases(band) if ph['x1'] > label_right]
    if not ps: return result
    bounds = [(ps[i]['x1'] + ps[i + 1]['x0']) / 2 for i in range(len(ps) - 1)]
    for ci, c in enumerate(cols):
        k = sum(1 for bd in bounds if c['centre'] > bd)
        if ps[k]['text'][:1].islower():
            # 'or loss' finishes a wrapped heading: it belongs to the one column it ends over, not to every column
            if ci != min(range(len(cols)), key=lambda i: abs(cols[i]['right'] - ps[k]['x1'])): continue
        result[ci] = ps[k]['text']
    return result


def find_tables(page_bands, numeric=numeric):
    tables, cur = [], []
    for k, b in enumerate(page_bands):
        parts = row_parts(b, numeric)
        if parts:
            if cur and b['y0'] - cur[-1][0]['y1'] > 3.5 * max(b['h'], 1):
                tables.append(cur); cur = []
            cur.append((b, parts[0], parts[1]))
        elif cur and b['y0'] - cur[-1][0]['y1'] > 3.5 * max(b['h'], 1):
            tables.append(cur); cur = []
    if cur: tables.append(cur)
    return [t for t in tables if len(t) >= 2]


COUNT_HEAD = re.compile(r"(?i)\b(?:no\.?|nos\.?|number|headcount|fte|count|employees)(?![\w])")


RATIO = re.compile(r"(?i)\be?per\s*(?:[€£$¥]|'?000|employees?|head|fte|capita|unit|tonnes?|m2|m²|kwh|mwh|sq)|/\s*[€£$¥]")
PER_SHARE = re.compile(r'(?i)\bper\s+(?:ordinary\s+)?share')
ROUNDING = re.compile(r'(?i)[£$€¥]\s?\d[\d,]*(?!\d)')  # 'to nearest £100', 'bands of £5,000': a rounding step, not a scale


def cell_unit(value, head, table_text, scale_text, label=''):
    """Unit for one value, most specific first: the value itself, its column header, the table text.
    A table that names several currencies gives no currency to a value whose own column does not say."""
    if re.search(r'%\s*\)?$', value): return 'percent', 'value'
    if RATIO.search(head or '') or RATIO.search(label or ''):
        return None, 'a ratio (per employee, per €000 ...): not an amount of money or a percentage'
    if head and COUNT_HEAD.search(head) and not currencies(head) and not currencies(value):
        return None, 'column header names a count, not money'  # 'No.' under a '€000' table heading is a number of people
    own = currencies(value)
    col = currencies(head)
    tab = currencies(table_text)
    if own:
        cur, basis = own[0], 'value symbol'
    elif len(col) == 1:
        cur, basis = col[0], 'column header'
    elif len(col) > 1:
        cur, basis = None, 'column header names several currencies'
    elif len(tab) == 1:
        cur, basis = tab[0], 'table title or header'
    elif len(tab) > 1:
        cur, basis = None, 'table names several currencies; this value has no symbol'
    else:
        cur, basis = None, 'no currency stated'
    if head and re.search(r'%|\bper ?cent\b', head, re.I) and not own:
        return 'percent', 'column header'
    if PER_SHARE.search(head or '') or PER_SHARE.search(label or ''):
        return cur, basis + '; an amount per share, so no table scale'  # earnings per share are not in thousands
    if basis == 'column header' and not scale_of(head) and ROUNDING.search(head):
        return cur, basis + ' (states a rounding step, not a scale; the table scale does not apply)'
    scale = scale_of(value) or scale_of(head) or scale_of(table_text) or scale_of(scale_text)
    unit = ' '.join(x for x in (cur, scale) if x) or None
    return unit, basis


# a split year written with a dot ('2022.23') is a period only when the second year follows the first, so an
# amount such as 2019.45 is never read as one
DOTTED_YEAR = '|'.join(f'{y}\\.{(y + 1) % 100:02d}' for y in range(1990, 2100))
YEAR_END = r"(?![\d%]|[.,]\d)"  # not '2023 - 23.52%' or '2019.45'
NOT_MONEY = r"(?<![£$€¥\d.,])"  # not '£2019.45'
PERIOD = re.compile(r"(?i)" + NOT_MONEY + r"\b(?:fy\s?)?(?:" + DOTTED_YEAR + r")" + YEAR_END + "|" + NOT_MONEY
                    + r"\b(?:fy\s?)?(?:19|20)\d\d(?:\s*[/–-]\s*\d{2,4}" + YEAR_END + r")?" + YEAR_END
                    + r"|\bq[1-4]\b(?:\s+(?:fy\s*)?(?:19|20)\d{2}\b)?|\b\d{1,2}\s+[a-z]{3,9}\s+(?:19|20)\d\d\b")


def pick_period(label, head):
    """(period, basis, conflict). The row label's period describes its row and the column header's its column;
    when both name a period and the years differ ('Tax at 25% (2023: 23.5%)' under 2024), the column's period is
    kept and the value is flagged, because which one the value belongs to is not established."""
    rp, hp = PERIOD.search(label or ''), PERIOD.search(head or '')
    if rp and hp and _years(rp.group(0)) != _years(hp.group(0)) and not (_years(rp.group(0)) <= _years(head or '')):
        return period_text(hp), 'column header (the row label names another period)', True
    if rp: return period_text(rp), 'row label', False
    if hp: return period_text(hp), 'column header', False
    return None, None, False


def period_text(m):
    """The period as stored: '2022.23' is kept as '2022/23' so it matches the same period written the usual way."""
    if not m: return None
    t = m.group(0)
    return re.sub(r'^((?:fy\s?)?(?:19|20)\d\d)\.(\d\d)$', r'\1/\2', t, flags=re.I)


BAND = re.compile(r"[<>≤≥]?[£$€]?\d[\d,.]*[%]?\s*(?:[-–—]|to)\s*[£$€]?\d[\d,.]*%?")


def label_amount(text, band_rows):
    """True when a word in a row label looks like an amount, so the row/value pairing may be wrong.

    Not amounts: periods (2023/24), unit markers (£000), ordinals (25th), identifiers (O2, IR35, Scope 1),
    footnote markers (landfill2, 1,2,3), list numbers (15.), dotted dates (2.1.25) and small bare integers.
    A band label (£0–£10,000) counts as a label when at least two rows have one; a lone range stays suspect."""
    t = text.strip('()[]:;,')
    if not re.search(r'\d', t) or PERIOD.fullmatch(t) or UNIT_MARK.match(text.strip()): return False
    if BAND.fullmatch(t): return band_rows < 2
    if re.fullmatch(r'[£$€]\d[\d,.]*(?:m|bn|k)', t, re.I): return True
    if re.fullmatch(r'\d+(st|nd|rd|th)', t, re.I) or re.search(r'[A-Za-z]', t): return False
    if re.fullmatch(r'\d+\.|\d{1,2}\.\d{1,2}\.\d{2,4}|\d(,\d)+', t): return False
    return bool(re.search(r'[£$€%]', t) or re.search(r'\d,\d{3}', t) or re.fullmatch(r'\d+\.\d+', t))


def _aligned_data_band(band, cols):
    """An identifier in a stub can hide an otherwise aligned row from row_parts."""
    words = band['words']
    return (re.match(r'^[^\W\d_]+\s+\d{1,2}\s+[^\W\d_]+', ' '.join(w['text'] for w in words))
            and not any(PERIOD.search(w['text']) for w in words)
            and sum(bool(re.fullmatch(r"\(?[-−]?\d{1,3}(?:[,.]\d{3})+(?:[,.]\d+)?\)?", w['text']))
                    and any(abs(w['x1']-c['right']) < 3 for c in cols) for w in words) >= 2)


def _opening_row(band):
    return bool(re.match(r'(?i)^at\s+0?1\s+(?:jan|apr|jul|oct)\w*\b',
                         ' '.join(w['text'] for w in band['words'])))


def build_table(page, k, rows, page_bands, used_lines):
    cols = columns(rows)
    h = max(statistics.median(b['h'] for b, _, _ in rows), 1)
    first_top = rows[0][0]['y0']
    label_right = min((c['x0'] for c in cols), default=0) - 2
    # header: up to three bands just above the first row
    above = sorted((b for b in page_bands if b['y1'] <= first_top + 0.5 and first_top - b['y1'] < 12 * h), key=lambda b: -b['y1'])[:6]
    header_bands, last_y = [], first_top
    for b in above:
        if _aligned_data_band(b, cols):
            # A dated opening row can sit between a movement and its heading.
            # Keep scanning for the heading without absorbing the balance.
            if not header_bands and _opening_row(b):
                last_y = b['y0']
                continue
            break
        if row_parts(b) or last_y - b['y1'] > 3 * h: break
        if max(len(ph['text'].split()) for ph in phrases(b)) > 6: break  # running prose, not a column header
        if not any(w['x1'] > label_right for w in b['words']):
            last_y = b['y0']; continue  # a sub-heading inside the table (left of the value columns)
        header_bands.append(b); last_y = b['y0']
    header_bands.sort(key=lambda b: b['y0'])
    col_head, stray_cols = {}, set()
    for b in header_bands:
        for ci, text in assign_header(b, cols, label_right, stray_cols).items():
            col_head[ci] = (col_head.get(ci, '') + ' ' + text).strip()
    top_y = min([first_top] + [b['y0'] for b in header_bands])
    candidates = [b for b in page_bands if b['y1'] <= top_y + 0.5 and top_y - b['y1'] < 5 * h and b not in header_bands]
    title_band = max(candidates, key=lambda b: b['y1']) if candidates else None
    title = ' '.join(w['text'] for w in title_band['words'])[:200] if title_band else None
    # a short line above the table such as "in thousands" or "(£000)" states the scale
    above_scale = [b for b in page_bands if b['y1'] <= top_y + 0.5 and top_y - b['y1'] < 8 * h and b not in header_bands]
    scale_text = ' '.join(' '.join(w['text'] for w in b['words']) for b in above_scale if len(b['words']) <= 8)
    table_text = ' '.join([title or ''] + [col_head[k] for k in sorted(col_head)])
    table_unit = unit_of(table_text) or (scale_of(scale_text) if not currencies(table_text) else None)
    # chart-like or loose layouts: digits can be right while their row/column meaning is not
    single_value_rows = sum(1 for _, _, vals in rows if len(vals) == 1)
    # an amount inside a row label (e.g. a chart caption read as a label) makes the pairing unsafe; identifiers,
    # ordinals, footnote markers, unit markers and a series of band labels (£0–£10,000, 55–60) do not
    band_rows = sum(1 for _, label, _ in rows if any(BAND.fullmatch(w['text'].strip('()')) for w in label))
    amounts_in_labels = any(label_amount(w['text'], band_rows) for _, label, _ in rows for w in label)
    loose = len(rows) <= 3 and single_value_rows == len(rows) or amounts_in_labels
    tid = f'p{page:03d}_t{k}'
    cells, row_records = [], []
    row_bands = {id(b) for b, _, _ in rows}
    for ri, (band, label, values) in enumerate(rows):
        # a label wrapped onto the line(s) just above, with no values of its own, belongs to this row
        prefix_lines = []
        above_band = max((b for b in page_bands if b['y1'] <= band['y0'] + 0.5 and band['y0'] - b['y1'] < 0.9 * h and id(b) not in row_bands
                          and b not in header_bands and b is not title_band), key=lambda b: b['y1'], default=None)
        if above_band and all(w['x1'] <= label_right for w in above_band['words']) and not any(numeric(w) for w in above_band['words']) \
                and not any(id(ln) in used_lines for ln in above_band['lines']):
            prefix_lines = above_band['lines']
        row_label = ' '.join([' '.join(ln['text'] for ln in prefix_lines)] + [w['text'] for w in label]).strip() or None

        aligned = [min(range(len(cols)), key=lambda i: abs(cols[i]['right'] - v['x1'])) if cols else None for v in values]
        by_position = len(set(aligned)) != len(aligned)
        row_cells = []
        for vi, v in enumerate(values):
            ci = None if by_position else aligned[vi]
            head = col_head.get(ci) if ci is not None else None
            unit, unit_basis = cell_unit(v['text'], head, table_text, scale_text, row_label)
            # a period printed in the row label describes this row; otherwise the column header's; never the title's
            period, period_basis, _conflict = pick_period(row_label, head)
            cells.append({'cell_id': f'{tid}_r{ri}_v{vi}', 'page': page, 'table': tid, 'table_title': title,
                          'row_label': row_label, 'row_index': ri, 'col_header': head, 'col_index': ci, 'value': v['text'],
                          'r1': v['text'], 'r2': None, 'r3': None, 'status': 'text_layer', 'verification': None,
                          'scope': None, 'period': period, 'restated': bool(re.search(r'(?i)restated', head or '')),
                          'unit': unit, 'unit_basis': unit_basis, 'period_basis': period_basis, 'period_conflict': _conflict, 'entity': None, 'section': None, 'value_position': vi,
                          'association': 'uncertain: chart-like or loose layout; check the page' if loose or by_position
                          else 'uncertain: a heading word sits beside this column, not over it; the heading may mix in a neighbour\'s words'
                          if ci in stray_cols else 'table layout',
                          'column_alignment': 'by_position (columns did not separate cleanly)' if by_position else 'by_x_position',
                          'bbox_pt': [round(v['x0'], 1), round(v['y0'], 1), round(v['x1'], 1), round(v['y1'], 1)]})
            row_cells.append(cells[-1])
        consumed = []
        for ln in band['lines']:
            if all(w in label or w in values for w in ln['words']) and id(ln) not in used_lines:
                used_lines.add(id(ln)); consumed.append(ln)
        for ln in prefix_lines:
            used_lines.add(id(ln)); consumed.append(ln)
        row_records.append({'band': band, 'label': row_label, 'cells': row_cells, 'lines': consumed})
    return {'table': tid, 'page': page, 'title': title, 'columns': [col_head.get(i) for i in range(len(cols))],
            'unit': table_unit, 'rows': row_records, 'cells': cells, 'loose': loose}


# ---------------------------------------------------------------- second structure reader (Docling, stage t0_layout)
CHART_ACCEPT = {'bar_chart'}  # a bar chart's printed data label on the same line as its category is readable as text


def _inside(cell, box, pad=1.0):
    cx, cy = (cell['bbox_pt'][0] + cell['bbox_pt'][2]) / 2, (cell['bbox_pt'][1] + cell['bbox_pt'][3]) / 2
    return box[0] - pad <= cx <= box[2] + pad and box[1] - pad <= cy <= box[3] + pad


def _norm(text):
    return re.sub(r'[^0-9a-z.%£$€()-]', '', (text or '').lower().replace('–', '-').replace('—', '-'))


def _dash(text):
    return bool(re.fullmatch(r'[\s\-–—−]*', text or ''))


def _years(text):
    """The years a header refers to: '2023/24' -> {2023, 2024}; 'At 1 April 2023' -> {2023}."""
    years = set()
    text = re.sub(DOTTED_YEAR, lambda m: m.group(0).replace('.', '/'), text or '')
    for m in re.finditer(r'\b((?:19|20)\d{2})(?:\s*[/–-]\s*(\d{2,4}))?\b', text):
        years.add(int(m.group(1)))
        if m.group(2): years.add(int(m.group(1)[:2] + m.group(2)[-2:]))
    return years


def _clean_header(text):
    """A header that can be evidence about a period: one period, short, no amounts (not several headers merged or prose)."""
    t = text or ''
    return len(re.findall(r'\b(?:19|20)\d{2}(?:\s*[/–-]\s*\d{2,4})?\b', t)) == 1 and len(t.split()) <= 8 \
        and not re.search(r'\d,\d{3}|[.;]\s+[A-Z]', t)


def _meaning_words(text):
    t = (text or '').lower().replace('’', "'")
    return set(re.findall(r"[a-z][a-z']{2,}", t)) | set(PERIOD.findall(t))


def _heading_words(text):
    """The words of a column heading, without periods, units or numbers ('Total or loss £000' -> {total, or, loss})."""
    t = PERIOD.sub(' ', text or '').lower()
    return set(re.findall(r'[a-z]{2,}', t)) - {'rmb', 'gbp', 'eur', 'usd', 'cny', 'hkd', 'teur', 'meur', 'tusd', 'musd', 'chf', 'jpy', 'inr'}


def _same_meaning(a, b):
    """Two labels mean the same: both empty, or their words (and periods) mostly coincide (Jaccard >= 0.6)."""
    wa, wb = _meaning_words(a), _meaning_words(b)
    if not wa and not wb: return _norm(a) == _norm(b)
    if not wa or not wb: return False
    return len(wa & wb) / len(wa | wb) >= 0.6


def _amount(text):
    """A printed table number as a value: '(1,234)' -> -1234, '–' -> 0; None if not a plain amount."""
    from financial_numbers import numeric_value
    raw = str(text if text is not None else '').strip()
    if not raw:return None
    if _dash(raw):return 0.0, 0
    value = numeric_value(raw)
    if value is None:return None
    return value, max(0, -value.as_tuple().exponent)


TOTAL_WORDS = re.compile(r"(?i)^\W*(?:grand\s+|sub-?)?totals?\b|^\W*sum\b|\b(?:sub-?)?totals?\W*$|^\W*(?:المجموع|الإجمالي|الاجمالي|إجمالي|المجموع الكلي|gesamt|summe|insgesamt|totale|totaal|итого|всего)\b"
                         r"|^\W*(?:合计|合計|總計|总计|小计|小計|합계)")
NOT_A_SUM = re.compile(r"(?i)\b(?:لكل|متوسط|نسبة|per|average|mean|ratio|rate|margin|percentage)\b|%")


def is_total_label(text):
    """A row label or column header printed as a total: it starts or ends with Total or Subtotal (or the same word
    in Arabic, German, Dutch, Italian, Russian, Chinese, Japanese, Korean). Words that only contain 'net' or 'at' do not
    count, nor does a total that is a ratio ('Total cost per employee'). A missed total only loses the extra check."""
    t = (text or '').strip()
    return bool(TOTAL_WORDS.search(t)) and not NOT_A_SUM.search(t)


def model_units(table, labels):
    headers = ' '.join(x['text'] for x in table['cells'] if x['column_header'])
    units = {}
    for cell in table['cells']:
        pos = cell['row'], cell['col']
        if pos in labels:
            label, head = labels[pos]
            units[pos] = cell_unit(cell['text'], head, ((label or '')+' '+headers).strip(), '', label)[0]
    return units


def sums_that_hold(grid, total_row=None, total_col=None, units=None):
    """Cells that take part in a printed total that adds up: a value equal to the sum of at least two values
    directly above it in its column, or directly to its left in its row (rounding allowed).
    grid: {(row, col): (value, decimals)}. Returns {(row, col): {'column', 'row'}} for totals and their addends.
    total_row(r) / total_col(c), when given, must say that row r / column c is printed as a total: a sum that holds
    by coincidence (10 + 20 = 30 in unrelated rows) is not evidence of grouping."""
    from decimal import Decimal
    grid={key:(Decimal(str(v)),d) for key,(v,d) in grid.items()}
    ok = {}
    def check(total_key, keys, axis):
        if axis == 'column' and total_row is not None and not total_row(total_key[0]): return False
        if axis == 'row' and total_col is not None and not total_col(total_key[1]): return False
        if units is not None and len({units.get(k) for k in [total_key]+keys}) != 1:
            return False
        vals = [grid[k] for k in keys]
        total, dec = grid[total_key]
        if all(v == 0 for v, _ in vals) or (abs(total) < 10 and len(vals) < 3): return False
        # printed totals may differ from the sum of rounded figures by one unit of the last digit; small totals must be exact
        tol = 0 if abs(total) < 100 else Decimal(10) ** -max(d for _, d in vals + [(total, dec)])
        if abs(sum(v for v, _ in vals) - total) <= tol:
            for k in [total_key] + keys: ok.setdefault(k, set()).add(axis)
            return True
        return False
    for (r, c) in grid:
        above = []
        rr = r - 1
        while (rr, c) in grid and not (total_row and total_row(rr)):
            above.append((rr, c)); rr -= 1
        # An unknown gap can hide an addend. Do not validate a matching suffix.
        if any(x==c and y<rr and not (total_row and total_row(y)) for y,x in grid) and not (total_row and total_row(rr)):
            above=[]
        if len(above) >= 2:check((r, c), above, 'column')
        left = []
        cc = c - 1
        while (r, cc) in grid and not (total_col and total_col(cc)):
            left.append((r, cc)); cc -= 1
        if any(y==r and x<cc and not (total_col and total_col(x)) for y,x in grid) and not (total_col and total_col(cc)):
            left=[]
        if len(left) >= 2:check((r, c), left, 'row')
    return ok


def _several_periods(text):
    """A column header naming two or more different periods (merged header rows) cannot date its values."""
    return len(set(re.findall(r'\b(?:19|20)\d{2}(?:\s*[/–-]\s*\d{2,4})?\b', text or ''))) > 1


def _polluted_header(text):
    """A column header that contains amounts (not years) has swallowed values from the table; so has a header that
    is nothing but numbers ('23', '0', '130-135'): a data row taken for the header row."""
    rest = PERIOD.sub('', re.sub(r'\b(?:19|20)\d\d\.\d{2}\b', ' ', text or ''))  # a dotted year (2022.23) is a period
    if re.search(r'\b\d{1,3}(?:,\d{3})+\b|\b\d+\.\d+\b', rest): return True
    if len(re.findall(r"[£$€¥]\s?['’]?000s?\b|\b(?:RMB|EUR|USD|GBP)\s?['’]?000\b", text or '')) >= 2 and not _several_periods(text):
        return True  # two unit marks ('Buildings £000s Adjustment £000s'): the headings of two columns were joined
    tokens = [t for t in re.split(r'[\s()]+', rest) if t and not UNIT_MARK.match(t)]
    if tokens and all(re.fullmatch(r'[-–£$€%.,\d]+', t) and re.search(r'\d', t) for t in tokens): return True
    # words with a stray figure taken from the first data row ('Annual report and accounts 2023/24 23'): a bare
    # number that is not a day of a date, an amount of money, a percentage, a note number or a level
    words = re.sub(r'(?i)\b\d{1,2}(?:st|nd|rd|th)?\s+(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*', ' ', rest)
    words = re.sub(r'(?i)\b(?:note|notes|scope|level|tier|stage|phase|grade|band|term|year|week|month|q|h|no\.?)\s*\d+[a-z]?\b', ' ', words)
    words = re.sub(r"[£$€¥]?\s?['’]?0{2,3}['’]?s?(?!\d)|[£$€¥]\s?\d[\d,.]*|\d[\d,.]*\s?%|\d+\s*(?:-|–|to)\s*\d+", ' ', words)
    return bool(re.search(r'[A-Za-z]', words)) and bool(re.search(r'(?<![\w/.,-])\d+(?![\w/.,%-])', words))


def _model_splits_a_sum(c, axes, matched, by_id):
    """True when the values that add up under our reading (this value's column- or row-mates) are spread over
    different columns or rows in the table model, i.e. the model really contradicts a consistent reading."""
    for axis in axes:
        if axis == 'column':
            mates = [k for k in matched if by_id[k]['table'] == c['table'] and by_id[k]['col_index'] == c['col_index']]
            places = {(matched[k][0]['id'], matched[k][1]['col']) for k in mates}
        else:
            mates = [k for k in matched if by_id[k]['table'] == c['table'] and by_id[k]['row_index'] == c['row_index']]
            places = {(matched[k][0]['id'], matched[k][1]['row']) for k in mates}
        if len(mates) >= 2 and len(places) > 1: return True
    return False


def is_label_cell(dt, dc):
    return dc['row_header'] or dc['column_header'] or dc['row_section'] or dc['col'] == 0 and bool(re.search(r'[A-Za-z]', dc['text']))


def _row_label(dt, row):
    return any(x['row'] <= row < x['row_end'] and x['col'] == 0 and x['text'].strip() and not _dash(x['text']) for x in dt['cells'])


def strong_heading(dt, x):
    """A cell that by itself names a period or a unit ('2023', '2022/23 restated', '£000', 'No.'). A bare year in a
    row that has its own row label is not one: it may be an amount ('Revenue | 2024')."""
    t = x['text'].strip()
    if not t or _dash(t) or re.search(r'\d,\d{3}|\d\.\d', PERIOD.sub('', t)): return False
    if UNIT_MARK.match(t) or re.search(r"[£$€¥]|['’]000|\b(?:no\.?|number|%|m|bn|k)\b", t, re.I) and len(t) <= 20:
        return True
    if PERIOD.search(t):
        return not (PERIOD.fullmatch(t) and _row_label(dt, x['row']))
    return False


def header_like(dt, x):
    """An interior cell that may head the values below it (a stacked table: a second year or unit block): a strong
    heading, or words (three letters or more). Words alone never make a heading block: model_labels needs a strong
    heading in the block too, so data in words (a rating 'AAA', a status 'Open') is not taken for a heading."""
    t = x['text'].strip()
    if strong_heading(dt, x): return True
    if not t or _dash(t) or re.search(r'\d', t): return False
    return bool(re.search(r'[^\W\d_]{3,}', t))


def ambiguous_year(dt, x):
    """A bare year in a labelled data row ('Revenue | 2024'): an amount or a heading; not decided."""
    t = x['text'].strip()
    return bool(PERIOD.fullmatch(t)) and _row_label(dt, x['row'])


def _continued_label(dt, dc, row):
    """A label that starts in lower case ('for the year') finishes a label begun on the row above
    ('Other comprehensive (loss)/income'), when that row holds only the label and no figures."""
    if not row or not row[0].islower() or dc['row'] == 0: return row
    above = [x for x in dt['cells'] if x['row'] <= dc['row'] - 1 < x['row_end'] and x['text'].strip()]
    left = [x for x in above if x['col'] < dc['col']]
    if left and len(left) == len(above) and not any(re.search(r'\d', x['text']) for x in above):
        return ' '.join(x['text'] for x in sorted(left, key=lambda x: x['col'])).strip() + ' ' + row
    return row


def model_labels(dt, dc):
    """Row label and column header for a model cell: column headers, or the nearest heading block of a stacked
    table above the value. Shared by matched values and by tables only the model read."""
    row = ' '.join(x['text'] for x in sorted(dt['cells'], key=lambda x: x['col'])
                   if x['row'] <= dc['row'] < x['row_end'] and x['col'] < dc['col'] and not _dash(x['text'])
                   and (is_label_cell(dt, x) or x['col'] == 0 or not re.search(r'\d', x['text']))).strip()
    row = _continued_label(dt, dc, row)
    margin = dt.get('_furniture_boxes') or []
    def on_margin_line(x):
        # the model cell sits on this page's running header/footer line itself (same place, not just similar text)
        if not x.get('bbox'): return False
        a = x['bbox']
        return any(min(a[2], b[2]) - max(a[0], b[0]) > 1 and min(a[3], b[3]) - max(a[1], b[1]) > 1 for b in margin)
    heads = [x for x in dt['cells'] if x['column_header'] and x['col'] <= dc['col'] < x['col_end'] and x['text'].strip()
             and not on_margin_line(x)]  # a running page title is not a column heading
    # a stacked table: a heading row inside the model's table, above this value, is this value's header
    top = max((x['row_end'] for x in heads), default=0)
    inner = [x for x in dt['cells'] if not x['column_header'] and x['col'] <= dc['col'] < x['col_end'] and x['col'] > 0
             and top <= x['row'] < dc['row'] and header_like(dt, x)]
    if inner:
        nearest = max(x['row'] for x in inner)
        # A new numbered note is a hard boundary even when the table model
        # grouped both sections. Never prefix a header with the preceding stub.
        note = max((x['row'] for x in dt['cells'] if x['col'] == 0 and nearest-3 <= x['row'] <= nearest
                    and re.match(r'(?i)^\s*note\s+\d+\b', x['text'])), default=nearest-3)
        block = sorted((x for x in inner if x['row'] >= note), key=lambda x: x['row'])
        if not any(strong_heading(dt, x) for x in block):
            inner = []  # words without a period or unit are data, not a new heading block
    if inner:
        rows_between = {x['row'] for x in dt['cells'] if x['col'] <= dc['col'] < x['col_end'] and nearest < x['row'] < dc['row'] and not header_like(dt, x) and x['text'].strip()}
        # data rows between the column headers and this block: a new stacked section, its own headers replace them;
        # none: the block continues the column headers (a unit row under the fund names), so both are kept
        data_above = any(x['col'] <= dc['col'] < x['col_end'] and top <= x['row'] < block[0]['row'] and x['text'].strip()
                         and not header_like(dt, x) and _amount(' '.join(x['text'].split()).rstrip('%').strip()) is not None for x in dt['cells'])
        if rows_between or nearest < dc['row']:
            if data_above:
                # a new block: its own headings replace the column headings, but if it names no period of its own
                # it stays under the column's period ('2024' over a lower 'No.' block)
                inherited = [{'text': PERIOD.search(x['text']).group(0), 'row': x['row']} for x in heads if PERIOD.search(x['text'])]
                heads = (inherited[:1] if not any(PERIOD.search(x['text']) for x in block) else []) + block  # the year only, not its unit
            else:
                heads = heads + block
    col = ' '.join(x['text'] for x in sorted(heads, key=lambda x: x['row'])).strip()
    return row or None, ' '.join(col.split()) or None


def _label_with_number(model_label, our_label):
    """True when the model's row label is ours plus only small numbers ('Year 1' against 'Year')."""
    if not model_label or not our_label: return False
    ours, theirs = our_label.split(), model_label.split()
    if len(theirs) <= len(ours) or [w for w in theirs if not re.fullmatch(r'\d{1,2}', w)] != ours: return False
    return True


def merge_layout(tables, layout_page):
    """Compare our layout reading of each value with the table model's (Docling TableFormer) and decide the value's
    row and column. Agreement confirms; disagreement takes the model's row/column with a single-reader note; values
    inside a chart are held unless they are a bar chart's data label on the same line as its category."""
    if layout_page is None: return
    dtables = layout_page.get('tables', []); pictures = layout_page.get('pictures', [])
    ours = [c for t in tables for c in t['cells']]
    # Snapshot the independent reading before model headings replace layout fields.
    layout_units = {c['cell_id']: c.get('unit') for c in ours}
    where = {}
    for c in ours:
        # every model cell whose box holds this value; prefer the one whose text is this value, then the smallest box
        hits = [(dt, dc) for dt in dtables for dc in dt['cells'] if dc['bbox'] and _inside(c, dc['bbox'])]
        if hits:
            v = _norm(c['value'])
            where[c['cell_id']] = min(hits, key=lambda h: (v not in _norm(h[1]['text']),
                                                          (h[1]['bbox'][2] - h[1]['bbox'][0]) * (h[1]['bbox'][3] - h[1]['bbox'][1])))
    matched = {k: v for k, v in where.items() if not is_label_cell(*v) and _norm(next(c for c in ours if c['cell_id'] == k)['value']) in _norm(v[1]['text'])}
    by_id = {c['cell_id']: c for c in ours}
    for cid, (dt, dc) in matched.items():
        c = by_id[cid]
        same_row_ours = {k for k in matched if (by_id[k]['table'], by_id[k]['row_index']) == (c['table'], c['row_index'])}
        same_row_model = {k for k, (t2, d2) in matched.items() if t2['id'] == dt['id'] and d2['row'] == dc['row']}
        same_col_ours = {k for k in matched if by_id[k]['col_index'] is not None and (by_id[k]['table'], by_id[k]['col_index']) == (c['table'], c['col_index'])}
        same_col_model = {k for k, (t2, d2) in matched.items() if t2['id'] == dt['id'] and d2['col'] == dc['col']}
        row_label, col_head = model_labels(dt, dc)
        label_agrees = _same_meaning(row_label, c['row_label'])
        header_agrees = _same_meaning(col_head, c['col_header'])
        c['structure_model'] = {'table': dt['id'], 'row': dc['row'], 'col': dc['col'], 'row_label': row_label, 'col_header': col_head}
        ours_years, model_years = _years(c['col_header']), _years(col_head)
        # a contradiction in the years outweighs any overlap in the other words: checked before agreement
        years_differ = bool(ours_years and model_years and ours_years != model_years)
        if years_differ: header_agrees = False
        # confirmed only when both readers give the value the same row label and the same column header
        if label_agrees and header_agrees and _several_periods(c['col_header']) and not PERIOD.search(c['row_label'] or ''):
            # both readers agree on a header that names two periods: agreement does not say which one this value is
            c['association'] = f"uncertain: the column header names more than one period ({c['col_header']}), so the value's period is unclear"
            c['structure_source'] = 'ambiguous_period'
        elif label_agrees and header_agrees:
            c['association'] = 'confirmed: the layout reading and the table model agree on row and column'
            c['structure_source'] = 'both'
            if _label_with_number(row_label, c['row_label']):
                # 'Year 1': our reading split the number off the label as if it were a value; the model kept it
                c['row_label'] = row_label
            ours_w, model_w = _heading_words(c['col_header']), _heading_words(col_head)
            if ours_w - model_w and model_w - ours_w:
                # each reader has heading words the other lacks ('Revaluation' against 'Fair value'): the heading
                # is not established, so the value is held rather than shown under a blend of neighbouring columns
                c['header_as_read'] = c['col_header']
                c['association'] = f"uncertain: the readers give the column different heading words (layout reading: {c['col_header']}; table model: {col_head})"
                c['structure_source'] = 'header_mismatch'
                continue
            if ours_w != model_w:
                # one reader has extra words: ours picks up words from narrow neighbouring columns ('Total or loss'),
                # so the model's heading cell is used, keeping a period only our reading found above it
                c['header_as_read'] = c['col_header']
                ours_period = PERIOD.search(c['col_header'] or '')
                c['col_header'] = (period_text(ours_period) + ' ' + col_head) if ours_period and not PERIOD.search(col_head or '') else col_head
                c['restated'] = bool(re.search(r'(?i)restated', c['col_header'] or ''))
            if _polluted_header(c['col_header']):
                # both readers took a data row into the header ("Total €'000 31,224"): keep the header words only;
                # if nothing but numbers was there ("23"), the column has no heading and the value is held
                c['header_as_read'] = c['col_header']
                c['col_header'] = ' '.join(re.sub(r'\(?-?\b\d{1,3}(?:[,.]\d{3})+\b\)?|\b\d+\.\d+\b', ' ', c['col_header']).split()) or None
                if not c['col_header'] or _polluted_header(c['col_header']):
                    c['col_header'] = None
                    c['association'] = 'uncertain: both readers took a data row for the column heading, so the column is unclear'
                    c['structure_source'] = 'polluted_header'
        elif years_differ and _clean_header(c['col_header']) and _clean_header(col_head):
            # a wrong period gives a wrong answer: the readers disagree on the year, so neither reading is used as fact
            c['association'] = f"uncertain: the readers disagree on the period (layout reading: {c['col_header']}; table model: {col_head})"
            c['structure_source'] = 'period_conflict'
        else:
            c['layout_reading'] = {'row_label': c['row_label'], 'col_header': c['col_header']}
            # the model's labels replace ours; where the model has none, ours are kept rather than blanked
            row_label, col_head = row_label or c['row_label'], col_head or c['col_header']
            c['row_label'], c['col_header'] = row_label, col_head
            c['period'], c['period_basis'], c['period_conflict'] = pick_period(row_label, col_head)
            unit, basis = cell_unit(c['value'], col_head, row_label or '', '', row_label)
            if unit and (not c['unit'] or basis == 'value symbol' or basis.startswith('column header')
                         or set(c['unit'].split()) < set(unit.split())):  # 'thousand' -> 'GBP thousand': more said, nothing contradicted
                c['unit'], c['unit_basis'] = unit, basis
            elif basis.startswith(('column header names a count', 'a ratio')): c['unit'], c['unit_basis'] = None, basis
            c['restated'] = bool(re.search(r'(?i)restated', col_head or ''))
            c['association'] = 'table model: row and column from the table model (Docling TableFormer); the layout reading disagreed'
            c['structure_source'] = 'table_model'
    # arithmetic as an independent check of grouping: do the printed totals add up under each reading?
    model_ok = {}
    for dt in dtables:
        grid = {}
        for dc in dt['cells']:
            if dc['column_header'] or dc['row_header'] or dc['col'] == 0: continue
            a = _amount(dc['text'])
            if a is not None and not _dash(dc['text']): grid[(dc['row'], dc['col'])] = a
        labels = {(dc['row'], dc['col']): model_labels(dt, dc) for dc in dt['cells'] if (dc['row'], dc['col']) in grid}
        rows_total = {r for (r, c), (lab, head) in labels.items() if is_total_label(lab)}
        cols_total = {c for (r, c), (lab, head) in labels.items() if is_total_label(head)}
        for k, axes in sums_that_hold(grid, lambda r: r in rows_total, lambda c: c in cols_total, model_units(dt,labels)).items(): model_ok[(dt['id'],) + k] = axes
    ours_ok = {}
    for t in tables:
        grid, keys = {}, {}
        for c in t['cells']:
            a = _amount(c['value'])
            if a is not None and not _dash(c['value']) and c['col_index'] is not None: grid[(c['row_index'], c['col_index'])] = a; keys[(c['row_index'], c['col_index'])] = c['cell_id']
        rows_total = {c['row_index'] for c in t['cells'] if is_total_label(c.get('row_label'))}
        cols_total = {c['col_index'] for c in t['cells'] if is_total_label(c.get('col_header'))}
        for k, axes in sums_that_hold(grid, lambda r: r in rows_total, lambda c: c in cols_total,
                                      {k:layout_units[cid] for k,cid in keys.items()}).items(): ours_ok[keys[k]] = axes
    for cid, (dt, dc) in matched.items():
        c = by_id[cid]
        m_axes = model_ok.get((dt['id'], dc['row'], dc['col']), set()); o_axes = ours_ok.get(cid, set())
        c['arithmetic'] = {'table_model': sorted(m_axes), 'layout_reading': sorted(o_axes)}
        if c.get('structure_source') != 'table_model': continue
        if m_axes:
            c['structure_source'] = 'table_model_arithmetic'
            c['association'] = ('table model, checked by arithmetic: under its reading this value is part of a printed total (a row or column labelled as a total) that adds up ('
                                + ' and '.join(sorted(m_axes)) + '); the layout reading disagreed')
        elif o_axes and _model_splits_a_sum(c, o_axes, matched, by_id):
            c['association'] = ('uncertain: the readers disagree, and the printed totals add up under the layout reading but the '
                                'table model puts those values in different columns or rows')
            c['structure_source'] = 'arithmetic_conflict'
    for c in ours:
        if c.get('structure_source') in ('table_model', 'table_model_arithmetic') and _polluted_header(c['col_header']):
            c['association'] = 'uncertain: the table model\'s column header contains values from the table, so the column meaning is unclear'
            c['structure_source'] = 'polluted_header'
        elif c.get('structure_source') in ('table_model', 'table_model_arithmetic') and _several_periods(c['col_header']):
            c['association'] = 'uncertain: the table model\'s column header names more than one period, so the value\'s period is unclear'
            c['structure_source'] = 'ambiguous_period'
        elif (c.get('structure_source') in ('table_model', 'table_model_arithmetic', 'both') and not c['col_header']
              and len({x['col_index'] for x in ours if x['table'] == c['table']}) > 1):
            c['association'] = 'uncertain: no column heading over this value (for example a table continued from the previous page), so its column is unclear'
            c['structure_source'] = 'no_header'
    for c in ours:
        if c['cell_id'] in matched: continue
        hit = where.get(c['cell_id'])
        if hit and is_label_cell(*hit):
            c['association'] = 'uncertain: the table model reads this number as part of a row or column label, not a value'
            c['structure_source'] = 'table_model_label'; continue
        if hit:
            c['association'] = 'uncertain: inside a table the model read, but not matched to one of its cells'
            c['structure_source'] = 'unmatched'; continue
        pic = next((f for f in pictures if _inside(c, f['bbox'], pad=2.0) and (f['class'] or '').endswith('chart')), None)
        if pic is None: continue
        c['chart'] = {'picture': pic['id'], 'class': pic['class'], 'confidence': pic['confidence']}
        axis_ticks = re.search(r'(?<![\w/.])\d+(?![\w/%.])', PERIOD.sub(' ', c['col_header'] or ''))  # '100 B P 400 50 200'
        if pic['class'] in CHART_ACCEPT and c['row_label'] and c['column_alignment'].startswith('by_x') and not axis_ticks:
            c['association'] = f"chart data label: printed on the same line as its category in a {pic['class'].replace('_', ' ')}"
            c['structure_source'] = 'chart_label'
        else:
            c['association'] = f"uncertain: value inside a {(pic['class'] or 'chart').replace('_', ' ')}; which item it belongs to is not established"
            c['structure_source'] = 'chart'


NOTE_WORDS = {'note', 'notes', 'nota', 'notas', 'anhang', 'anm', 'anmerkung', 'annexe', 'annexes', 'ref', 'refs',
              'reference', 'noot', 'not', 'nr', 'toelichting', 'erläuterung', 'erl', 'uwagi', 'nota', 'notes',
              'примечание', 'примечания', 'прим', 'пояснение', 'пояснения', '附註', '附注', '注释', '注釋', '注記', '주석'}
REF_TOKEN = re.compile(r'^(?:\d{1,2}(?:\.\d{1,2})?(?:\((?:[a-z]{1,4}|\d{1,2}[a-z]?)\))*|\d{1,2}[a-z]|\((?:[a-z]{1,4}|\d{1,2}[a-z])\)|[ivx]{1,5})$', re.I)
AMOUNT_LIKE = re.compile(r'\d{1,3}(?:[,.\s]\d{3})+|\d{4,}|\d\.\d{3,}|[()]|[£$€¥%]|\d')


def _note_word(text):
    return any(w in NOTE_WORDS for w in re.findall(r'[^\W\d_]+', (text or '').lower()))


def _blank_or_references(text):
    words = (text or '').split()
    return all(_reference(w) for w in words)


def _reference(value):
    return bool(REF_TOKEN.match((value or '').strip()))


def _amount_like(value):
    v = (value or '').strip()
    return bool(v) and not _reference(v) and bool(AMOUNT_LIKE.search(v)) and bool(re.search(r'\d', v))


def mark_note_references(cells, layout_page=None):
    """Note-reference columns ('Revenue  5  408,137', where 5 points to note 5) hold references, not amounts.
    Decided from the column itself: every entry is a short reference (5, 12, 3.2, 8(c), 14a, (ii)); the column has
    amounts to its right on the same lines, so it sits between the row labels and the figures; and its header is
    either a word for 'note' (several languages) or has no words of its own (blank, or only references such as
    '8(c) 8(c) 8(a)'). A header with words of its own ('2023', 'Number of departures', 'Price (HKD)') names a data
    column, so small counts and prices under it stay amounts. Without a note word, at least two entries are needed. Columns are taken from both readers (our layout columns and
    the table model's columns). References stay stored as printed, under the header 'Note', and are kept out of
    the totals check and anything that reads amounts."""
    def same_line(a, b):
        ay = (a['bbox_pt'][1] + a['bbox_pt'][3]) / 2; by = (b['bbox_pt'][1] + b['bbox_pt'][3]) / 2
        return abs(ay - by) < 0.6 * max(a['bbox_pt'][3] - a['bbox_pt'][1], b['bbox_pt'][3] - b['bbox_pt'][1], 1)
    def amount_to_right(c, strict):
        # unheaded columns need a full figure to their right (three digits or more: 843, (12,476)), so a column of
        # small shares next to small comparatives ('Pulp & Paper  25  (32)') is not taken for references
        return c.get('bbox_pt') and any(o is not c and o.get('bbox_pt') and o['bbox_pt'][0] > c['bbox_pt'][2] and _amount_like(o['value'])
                                        and (not strict or len(re.sub(r'\D', '', o['value'])) >= 3) and same_line(c, o) for o in cells)
    groups = {}
    for c in cells:
        if c.get('table') is not None and c.get('col_index') is not None:
            groups.setdefault(('layout', c['table'], c['col_index']), []).append(c)
        sm = c.get('structure_model') or {}
        if sm.get('table') is not None:
            groups.setdefault(('model', sm['table'], sm.get('col')), []).append(c)
    marked, unsure = set(), set()  # unsure: no header says Note; position alone does not tell a note from a count
    for key, members in groups.items():
        values = [c for c in members if (c['value'] or '').strip() and not _dash(c['value'])]
        if not values or not all(_reference(c['value']) for c in values): continue
        heads = [h for c in values for h in (c.get('col_header'), (c.get('structure_model') or {}).get('col_header'),
                                             (c.get('layout_reading') or {}).get('col_header')) if h]
        # positive evidence of a note column: a heading word for note, or lettered references (8(c), 14a, (ii)),
        # which counts and amounts never look like
        lettered = any(re.search(r'[a-z]', (c['value'] or ''), re.I) for c in values) or any(
            re.search(r'\d\(?[a-z]{1,3}\)|\([ivx]+\)', h, re.I) for h in heads)
        named = any(_note_word(h) for h in heads) or lettered
        # a header with words of its own ('2023', "RMB'000", 'Number of departures', 'Price (HKD)') names a data column
        if not named and not all(_blank_or_references(h) for h in heads): continue
        if not named and len(values) < 2: continue
        if sum(1 for c in values if amount_to_right(c, strict=not named)) < max(1, 0.6 * len(values)): continue
        marked.update(id(c) for c in values)
        if not named: unsure.update(id(c) for c in values)
    for c in cells:
        # the table model reads it as part of a row label ('Total scope | 1'): a label, not a reference; it stays held
        if id(c) not in marked or c.get('structure_source') == 'table_model_label': continue
        if id(c) in unsure:
            c['association'] = ('uncertain: a short number in an unheaded column left of the figures; it may point to a note '
                                'or be a count, so it is not used as either')
            c['structure_source'] = 'possible_reference'
            continue
        c['header_as_read'] = c.get('header_as_read') or c.get('col_header')
        c['col_header'] = 'Note'; c['unit'] = None; c['period'] = None
        c['value_kind'] = 'note_reference'
        c['association'] = 'note reference: a short reference in the notes column, pointing to a note; not an amount'
        c['structure_source'] = 'note_reference'
    return sum(1 for c in cells if c.get('structure_source') in ('note_reference', 'possible_reference'))


def blank_positions(table):
    """Only explicit empty intersections in data rows and amount columns."""
    columns={x['col'] for x in table['cells'] if x['col'] and not any(
        x[k] for k in ('column_header','row_header','row_section'))
        and not _dash(x['text']) and _amount(x['text']) is not None}
    rows={x['row'] for x in table['cells'] if x['text'].strip() and not x['column_header']
          and not x['row_section'] and (x['col']==0 or x['row_header'] or x['col'] in columns)}
    return [x for x in table['cells'] if x['col'] in columns and x['row'] in rows
            and (not x['text'].strip() or _dash(x['text'])) and not any(x[k] for k in ('column_header','row_header','row_section'))]


def arithmetic_warnings(cells):
    """Check a whole contiguous group. A mismatch warrants review, never a corrected figure."""
    positions={}
    for c in cells:
        if c.get('structure_source') in ('note_reference','possible_reference') or c.get('sign_for'):continue
        m=c.get('structure_model') or {}
        key=(m.get('table',c['table']),m.get('row',c.get('row_index')),m.get('col',c.get('col_index')))
        if None not in key:positions[key]=c
    for (table,r,col),cell in positions.items():
        amount=_amount(cell['value'])
        if amount is None or _dash(cell['value']):continue
        for field,dr,dc in [('row_label',1,0),('col_header',0,1)]:
            if not is_total_label(cell.get(field)):continue
            parts=[]
            y,x=r-dr,col-dc
            while (table,y,x) in positions:
                part=positions[table,y,x]
                if is_total_label(part.get(field)):break
                value=_amount(part['value'])
                if not value or _dash(part['value']) or part.get('unit')!=cell.get('unit'):
                    parts=[]
                    break
                parts.append(value)
                y,x=y-dr,x-dc
            if len(parts)<2:continue
            if (table,y,x) not in positions and any(t==table and ((dr and xx==x and yy<y) or (dc and yy==y and xx<x))
                                                    for t,yy,xx in positions):continue
            from decimal import Decimal
            tolerance=0 if abs(amount[0])<100 else Decimal(10)**-max(v[1] for v in parts+[amount])
            if abs(sum(v[0] for v in parts)-amount[0])>tolerance:
                cell['arithmetic_status']='discrepancy'
                cell['association']='uncertain: arithmetic discrepancy in printed total'


def recover_model_tables(p, layout_page, existing, *, include_unheaded_blanks=False):
    """Values in tables the table model read but the layout reading did not. Digits are the PDF's own text (the model
    matches its structure to the PDF text cells); row and column come from the model alone, so these carry a note.
    The printed lines stay in their text chunks; these tables add table values only."""
    if not layout_page: return []
    out = []
    for dt in layout_page.get('tables', []):
        grid, keep = {}, []
        for dc in dt['cells']:
            if dc['column_header'] or dc['row_header'] or dc['row_section'] or dc['col'] == 0 or not dc['bbox']: continue
            text = ' '.join(dc['text'].split())
            a = _amount(text)
            if a is not None and not _dash(text): grid[(dc['row'], dc['col'])] = a
            if a is None or _dash(text): continue
            if strong_heading(dt, dc) and PERIOD.fullmatch(text.strip()): continue  # a year heading a lower block, not an amount
            if UNIT_MARK.match(text.strip()): continue  # a unit heading (£000), not an amount
            covered = any(dc['bbox'][0] - 1 <= (c['bbox_pt'][0] + c['bbox_pt'][2]) / 2 <= dc['bbox'][2] + 1
                          and dc['bbox'][1] - 1 <= (c['bbox_pt'][1] + c['bbox_pt'][3]) / 2 <= dc['bbox'][3] + 1 for c in existing)
            if not covered: keep.append((dc, text))
        keep.extend((dc,dc['text'].strip()) for dc in blank_positions(dt)
                    if (include_unheaded_blanks or model_labels(dt, dc)[1] or len({k[1] for k in grid}) == 1)
                    and (not dc.get('bbox') or not any(_inside(c,dc['bbox']) for c in existing)))
        if not keep: continue
        labels = {(dc['row'], dc['col']): model_labels(dt, dc) for dc in dt['cells'] if (dc['row'], dc['col']) in grid}
        # the table's width: every column of the model's table that holds a figure, read by either reader
        value_cols = {k[1] for k in grid}
        added = sums_that_hold(grid, lambda r: any(is_total_label(lab) for (rr, _), (lab, _h) in labels.items() if rr == r),
                               lambda c: any(is_total_label(h) for (_, cc), (_l, h) in labels.items() if cc == c), model_units(dt,labels))
        tid = f'p{p:03d}_m{dt["id"]}'
        heads = [x for x in dt['cells'] if x['column_header']]
        table_text = ' '.join(x['text'] for x in heads)
        rows = {}
        for dc, text in sorted(keep, key=lambda k: (k[0]['row'], k[0]['col'])):
            label, head = model_labels(dt, dc)  # the same heading rules as matched values, stacked blocks included
            unit, basis = cell_unit(text, head, ((label or '') + ' ' + table_text).strip(), '', label)
            period, period_basis, period_conflict = pick_period(label, head)
            axes = sorted(added.get((dc['row'], dc['col']), set()))
            row = rows.setdefault(dc['row'], {'band': None, 'label': label, 'cells': [], 'lines': []})
            polluted = _polluted_header(head)
            several = not polluted and _several_periods(head)
            # no heading over a value in a table with several value columns: which column it is cannot be said
            headless = not polluted and not several and not head and len(value_cols) > 1
            year_role = ambiguous_year(dt, dc)
            cell = {'cell_id': f'{tid}_r{dc["row"]}_c{dc["col"]}', 'page': p, 'table': tid, 'table_title': None, 'row_label': label,
                    'row_index': dc['row'], 'col_header': head, 'col_index': dc['col'], 'value': text, 'r1': text, 'r2': None, 'r3': None,
                    'status': 'text_layer', 'verification': None, 'scope': None, 'period': period,
                    'restated': bool(re.search(r'(?i)restated', head or '')), 'unit': unit, 'unit_basis': basis,
                    'period_basis': period_basis, 'period_conflict': period_conflict, 'entity': None,
                    'section': None, 'value_position': len(row['cells']), 'column_alignment': 'by the table model',
                    'association': ('uncertain: the table model\'s column header contains values from the table, so the column meaning is unclear'
                                    if polluted else 'uncertain: the table model\'s column header names more than one period, so the value\'s period is unclear'
                                    if several else 'uncertain: no column heading over this value (for example a table continued from the previous page), so its column is unclear'
                                    if headless else 'uncertain: a year in a labelled row; it may be an amount or a heading'
                                    if year_role else 'table model only: the layout reading did not detect this table'),
                    'structure_source': 'polluted_header' if polluted else 'ambiguous_period' if several else 'no_header' if headless
                                        else 'ambiguous_role' if year_role
                                        else ('model_table_arithmetic' if axes else 'model_table'),
                    'arithmetic': {'table_model': axes},
                    'structure_model': {'table': dt['id'], 'row': dc['row'], 'col': dc['col'], 'row_label': label, 'col_header': head},
                    'bbox_pt': [round(v, 1) for v in dc['bbox']] if dc['bbox'] else None}
            if not text or _dash(text):
                cell.update(status='blank',structure_source='blank',association='uncertain: blank intersection',
                            unit=None,r1=text or None,arithmetic={})
            row['cells'].append(cell)
        out.append({'table': tid, 'page': p, 'title': None, 'columns': [], 'unit': None, 'rows': [rows[k] for k in sorted(rows)],
                    'cells': [c for k in sorted(rows) for c in rows[k]['cells']], 'loose': False})
    return out


# ---------------------------------------------------------------- page processing
def furniture_key(text):
    return re.sub(r'\s+', ' ', re.sub(r'\d+', '#', text.lower())).strip()


def margin_data(lines):
    """An aligned row of a table takes precedence over a repeated running head."""
    protected = set()
    for rows in find_tables(bands(lines)):
        for band, label, values in rows:
            title = " ".join(w['text'] for w in label).strip().casefold()
            if len(values) == 1 and title in ('page', 'p.', 'p'):
                continue
            if any(other is not band and (len(values)>1 or len(peers)==1) and any(
                    abs(word[edge] - peer[edge]) <= 1.5 * max(1,band['h'],other['h'])
                    for word in values for peer in peers for edge in ('x0','x1'))
                    for other, _, peers in rows):
                protected.update(id(line) for line in band['lines'])
    return protected


def find_furniture(pages):
    """Running headers/footers: margin lines whose text (digits ignored) repeats on 3+ pages, or bare page numbers."""
    counts = Counter()
    for x in pages.values():
        h = x['size'][1]
        for k in {furniture_key(ln['text']) for ln in x['lines'] if ln['y0'] < 0.07 * h or ln['y1'] > 0.93 * h}: counts[k] += 1
    out = {}
    for p, x in pages.items():
        h = x['size'][1]
        protected = margin_data(x['lines'])
        out[p] = [ln for ln in x['lines'] if id(ln) not in protected and (ln['y0'] < 0.07 * h or ln['y1'] > 0.93 * h)
                  and (counts[furniture_key(ln['text'])] >= 3 or re.fullmatch(r'(?i)(page\s+)?(\d{1,4}|[ivxlcdm]{1,7})', ln['text'].strip()))]
    return out


FISCAL_YEAR_PAIR = re.compile(r'(?:19|20)\d{2}\s*/\s*(?:\d{2}|(?:19|20)\d{2})')


def label_from_furniture(lines):
    """Prefer an explicit locator, then a standalone folio, before mixed running text.

    Extraction order within a footer is not spatial order. A report year at
    the end of a company line must not win over a separate page number.
    """
    explicit, standalone, embedded = set(), set(), set()
    for ln in lines:
        text = ln['text'].strip()
        if FISCAL_YEAR_PAIR.fullmatch(text):
            continue
        locator = (re.search(r'(?i)\bpage\s+(\d{1,4})\s*(?:of|/)\s*\d{1,4}\b', text)
                   or re.fullmatch(r'(\d{1,4})\s*(?:of|/)\s*\d{1,4}', text)
                   or re.fullmatch(r'(?i)page\s+(\d{1,4}|[ivxlcdm]{1,7})', text))
        if locator:
            explicit.add(locator[1])
        elif re.match(r'(?i)^\d{1,2}\s+' + MONTH + r'\s+\d{4}\b', text):
            continue
        elif re.fullmatch(r'(?i)\d{1,4}|[ivxlcdm]{1,7}', text):
            standalone.add(text)
        else:
            for match in (re.match(r'^(\d{1,4})\s+\S', text), re.search(r'\s(\d{1,4})$', text)):
                if match and not DATE_YEAR.fullmatch(match[1]):
                    embedded.add(match[1])
    # A year in a table's top row can itself occupy an entire line.
    # An explicit 'Page 2024' is still valid, unlike an unqualified year.
    candidates = explicit or {n for n in standalone if not DATE_YEAR.fullmatch(n)} or embedded
    return next(iter(candidates)) if len(candidates) == 1 else None


def running_labels(pages, furniture):
    """Select observed folios corroborated by a repeating margin template.

    A consistent offset is only a check on a number actually read on the page.
    It never fills gaps, and OCR-only lines cannot establish a new template.
    """
    support = defaultdict(set)
    def candidates(p, lines):
        for line in lines:
            text = line['text'].strip()
            if len(re.findall(r'[^\W\d_]', text)) < 4:
                continue
            label = label_from_furniture([line])
            if label and label.isdecimal():
                yield (furniture_key(text), int(label) - p), label
    for p, lines in furniture.items():
        for key, _ in candidates(p, lines):
            support[key].add(p)
    result = {}
    for p, lines in furniture.items():
        height = pages[p]['size'][1] * RENDER_SCALE
        observed = list(lines)
        for line in pages[p].get('ocr_only', []):
            box = line.get('bbox_px')
            if box and line.get('min_conf', 0) >= 80 and (box[3] <= .08 * height or box[1] >= .92 * height):
                observed.append(line)
        matches = {value for key, value in candidates(p, observed) if len(support[key]) >= 3}
        if len(matches) == 1:
            result[p] = matches.pop()
    return result


def conservation_ok(summary):
    """Every line and OCR-only line is in exactly one chunk, carries its words there, and chunk ids are unique."""
    return (summary['units_missing'] == 0 and summary['units_duplicated'] == 0 and summary['duplicate_chunk_ids'] == 0
            and summary['units_text_not_in_chunk'] == 0)


DATE_YEAR = re.compile(r'(?:19|20)\d\d')
CONTENTS = re.compile(r'(?i)^(?:table of )?contents\b|^inhalt(?:sverzeichnis)?\b|^sommaire\b|^[íi]ndice\b|^目录|^目錄')
BLANK_INK = 0.0005  # share of non-white pixels below which a rendered page shows nothing
MONTH = r'(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?'
DATE_TAIL = re.compile(r'(?i)(?:\b' + MONTH + r'\s*\d{1,2}(?:st|nd|rd|th)?,?|\b\d{1,2}(?:st|nd|rd|th)?\s+' + MONTH + r',?|\b(?:ended|ending|as at|as of))$')


def printed_at(cell, ocr_boxes):
    """True when OCR found any printed word overlapping the value's box (boxes in rendered pixels)."""
    x0, y0, x1, y1 = (v * RENDER_SCALE for v in cell['bbox_pt'])
    pad = max(y1 - y0, 10) / 4
    return any(b[0] < x1 + pad and b[2] > x0 - pad and b[1] < y1 + pad and b[3] > y0 - pad for b in ocr_boxes)


def assign_ocr(cells, ocr_nums):
    """Pair each value with the OCR reading of the same number at its own position.

    A reading counts only if its centre lies inside the value's row band (the value's box, padded by a
    quarter of its height) and near it horizontally. Pairs are made for the whole page at once, nearest
    first, and each OCR reading confirms at most one value, so a reading that belongs to the next row
    can never confirm this one. Returns {cell index: OCR word}."""
    pairs = []
    for i, cell in enumerate(cells):
        n = norm_num(cell['value'])
        if not n: continue
        x0, y0, x1, y1 = (v * RENDER_SCALE for v in cell['bbox_pt'])
        h = max(y1 - y0, 10)
        for j, w in enumerate(ocr_nums):
            if w['used'] or w['n'] != n: continue
            cx, cy = (w['box'][0] + w['box'][2]) / 2, (w['box'][1] + w['box'][3]) / 2
            if x0 - h <= cx <= x1 + h and y0 - h / 4 <= cy <= y1 + h / 4:
                pairs.append((abs(cx - (x0 + x1) / 2) + abs(cy - (y0 + y1) / 2), i, j))
    taken_cells, taken_ocr, out = set(), set(), {}
    for _, i, j in sorted(pairs):
        if i in taken_cells or j in taken_ocr: continue
        taken_cells.add(i); taken_ocr.add(j); out[i] = ocr_nums[j]; ocr_nums[j]['used'] = True
    return out


def heading_size(all_lines):
    hs = [ln['h'] for ln in all_lines if len(ln['text']) > 30]
    return statistics.median(hs) if hs else None


def printed_label(lines, size):
    """A page-number-like line at the top or bottom margin; raw text kept, never inferred."""
    h = size[1]
    return label_from_furniture([ln for ln in lines
                                   if (ln['y1'] > 0.9 * h or ln['y0'] < 0.08 * h)
                                   and (re.fullmatch(r'(?i)(page\s+)?([0-9]{1,4}|[ivxlcdm]{1,7})', ln['text'].strip())
                                        or re.search(r'(?i)\bpage\s+\d{1,4}\s*(?:of|/)\s*\d{1,4}\s*$', ln['text']))])


def main():
    ap = argparse.ArgumentParser(); ap.add_argument('--run', required=True); ap.add_argument('--document-name', required=True)
    ap.add_argument('--workers', type=int, default=2)
    ap.add_argument('--managed-results', type=Path)
    a = ap.parse_args(); run = Path(a.run)
    admission = json.loads((run / 'receipts/a2_admission.json').read_text())
    render = json.loads((run / 'receipts/a3_render.json').read_text())
    if admission.get('status') != 'ok' or render.get('status') != 'ok':
        sys.exit('STOP: admission and complete rendering are required')
    source = run / 'admitted' / admission['admitted'][0]['file']
    if hashlib.sha256(source.read_bytes()).hexdigest() != admission['admitted'][0]['sha256']:
        sys.exit('STOP: admitted source changed')
    tesseract = shutil.which('tesseract')
    if not tesseract: sys.exit('STOP: Tesseract is required for the independent OCR check')
    with (run / 'manifest/pages.csv').open() as fh: rows = [r for r in csv.DictReader(fh)]
    if any(r['status'] != 'ok' for r in rows): sys.exit('STOP: every page must render before reading')
    out_raw = run / 'raw/text_layer'; out_raw.mkdir(parents=True, exist_ok=True)
    out = run / 'stageC'; out.mkdir(parents=True, exist_ok=True)
    doc = pdfium.PdfDocument(str(source))
    if len(doc) != len(rows): sys.exit('STOP: page count differs from the render manifest')
    # pdfium is not thread-safe: read text serially, run OCR in parallel
    texts = {}
    for r in rows:
        p = int(r['page']); page = doc[p - 1]
        try: texts[p] = page_words(page)
        finally: page.close()

    def ocr_job(r):
        return int(r['page']), ocr_page(run / f"pages/p{int(r['page']):03d}.png", tesseract)
    with ThreadPoolExecutor(max_workers=max(1, a.workers)) as ex: ocr_all = dict(ex.map(ocr_job, rows))

    pages = {}
    for r in rows:
        p = int(r['page']); words, raw_text, size = texts[p]
        pages[p] = classify(p, r, words, raw_text, size, ocr_all[p])
        if pages[p]['info']['class']=='needs_ocr' and os.environ.get('PIPELINE_LOCAL_OCR')=='1':
            local_scan(pages[p],ocr_all[p])
            if pages[p]['info']['class']=='needs_ocr' and float(r.get('ink_fraction') or 0)>=BLANK_INK:
                first=pages[p]['info']['local_ocr']
                sparse=ocr_page(run/f'pages/p{p:03d}.png',tesseract,mode=11)
                local_scan(pages[p],sparse)
                pages[p]['info']['first_local_attempt']=first
                pages[p]['info']['local_ocr']['mode']='sparse text'
    doc.close()
    needs = [p for p, x in pages.items() if x['info']['class'] == 'needs_ocr']
    paid_issues=[]
    if needs and os.getenv('PIPELINE_LOCAL_OCR')=='1':
        if a.managed_results:
            from managed_ocr import apply_readings
            paid_issues=apply_readings(run, pages, a.managed_results)
            needs=[p for p in needs if pages[p]['info']['class']=='needs_ocr']
        else:paid_issues=[dict(pages=needs,reason='OCR budget disabled, paid readers not run')]
    page_infos = [pages[p]['info'] for p in sorted(pages)]
    for p, x in pages.items():
        (out_raw / f'p{p:03d}.json').write_text(json.dumps({'info': x['info'], 'lines': [{k: v for k, v in ln.items() if k != 'words'} for ln in x['lines']],
                                                             'ocr_only': x['ocr_only'], 'ocr_boxes':x.get('ocr_boxes',[])}, ensure_ascii=False))
    receipt = {'stage': 't1_text_layer', 'value_inventory_version': 5, 'pages': len(rows), 'text_layer_pages': sum(1 for i in page_infos if i['class'] == 'text_layer'),
               'needs_ocr_pages': needs, 'no_text_pages': [i['page'] for i in page_infos if i['class'] == 'no_text'], 'page_details': page_infos,
               'api_calls': 0, 'reader': 'PDF text layer (pypdfium2) checked against Tesseract OCR of the rendered page'}
    receipt['ocr_languages']=os.getenv('PIPELINE_OCR_LANGUAGES','eng')
    receipt['local_ocr_pages'] = [p for p,x in pages.items() if x['info']['class']=='local_ocr']
    receipt['paid_ocr_pages'] = [p for p,x in pages.items() if x['info']['class']=='paid_ocr']
    receipt['ocr_issues']=paid_issues
    if needs and receipt['text_layer_pages'] == 0 and not (receipt['local_ocr_pages'] or receipt['paid_ocr_pages']):
        receipt.update(status='needs_ocr', reason=f'{len(needs)} page(s) have no usable text layer and no page has one; this document is routed to the OCR readers',
                       summary=f'{len(needs)} of {len(rows)} pages need OCR readers; no chunks were built from the text layer')
        (run / 'receipts/t1_text_layer.json').write_text(json.dumps(receipt, indent=1))
        print(json.dumps({k: receipt[k] for k in ('status', 'summary')})); sys.exit(3)
    # page by page: text pages are read now; only the pages that need OCR wait for the OCR readers
    raw_pages=pages
    pages = {p: x for p, x in pages.items() if p not in needs}
    layout, structure = None, {'reader': 'none', 'reason': 'stage t0_layout did not run'}
    t0 = run / 'receipts/t0_layout.json'
    if t0.exists():
        r0 = json.loads(t0.read_text())
        if r0.get('status') == 'ok' and (run / 'raw/layout/layout.json').exists():
            layout = json.loads((run / 'raw/layout/layout.json').read_text())
            structure = {'reader': 'docling', 'versions': r0.get('versions'), 'tables': r0.get('tables'), 'charts': r0.get('charts')}
        else:
            structure = {'reader': 'none', 'reason': f"t0_layout {r0.get('status')}: {r0.get('reason') or r0.get('docling_status')}"}
    chunks, cells, units, summary = build_chunks(pages, a.document_name, layout)
    summary['structure_reader'] = structure
    summary['structure'] = dict(Counter(c.get('structure_source') or ('layout_only' if not c['association'].startswith('uncertain') else 'layout_uncertain') for c in cells))
    from admin.inventory import page_counts
    receipt['page_counts'] = {str(p):page_counts(raw, layout, [c for c in cells if c['page']==p])
                               for p,raw in raw_pages.items()}
    receipt['numeric_contexts'] = summary['numeric_contexts']
    receipt['structure_reader'] = structure; receipt['structure'] = summary['structure']
    receipt['t0_receipt_sha256'] = hashlib.sha256(t0.read_bytes()).hexdigest() if t0.exists() else None
    receipt['values_held_layout_uncertain'] = sum(1 for c in cells if c['verification'].startswith('layout_uncertain'))
    with (out / 'chunks.jsonl').open('w') as fh:
        from answer_graph.references import index_chunk
        for c in chunks: fh.write(json.dumps(index_chunk(c), ensure_ascii=False) + '\n')
    with (out / 'cells_labeled.jsonl').open('w') as fh:
        for c in cells: fh.write(json.dumps(c, ensure_ascii=False) + '\n')
    (out / 'chunk_summary.json').write_text(json.dumps(summary, indent=1))
    ok = conservation_ok(summary)
    if needs:
        receipt['pages_awaiting_ocr'] = needs
        receipt['reason'] = (f"{len(needs)} page(s) have no usable text layer ({', '.join(map(str, needs[:20]))}{'…' if len(needs) > 20 else ''}): "
                             'they wait for the OCR readers; the other pages are read from the text layer')
    receipt.update(status=('partial' if needs else 'ok') if ok else 'failed', chunks=summary['chunks'], cells=len(cells), units=summary['units_total'],
                   values_confirmed_by_ocr=summary['values_confirmed_by_ocr'], values_text_layer_only=summary['values_text_layer_only'],
                   ocr_only_lines=summary['ocr_only_lines'],
                   summary=f"{receipt['text_layer_pages']} text pages, {len(receipt['no_text_pages'])} blank/graphic pages; {summary['chunks']} chunks, "
                           f"{len(cells)} table values ({summary['values_confirmed_by_ocr']} confirmed by OCR); {summary['units_total']} lines, "
                           f"{summary['units_missing']} missing")
    (run / 'receipts/t1_text_layer.json').write_text(json.dumps(receipt, indent=1))
    print(json.dumps({k: receipt[k] for k in ('status', 'summary')}))
    sys.exit(0 if ok else 1)


def local_scan(x, words):
    """Keep lines and boxes, including doubtful tokens. Never count OCR as two readers."""
    groups = defaultdict(list)
    for w in words:
        if w['text'].strip():
            groups[w['line']].append(w)
    usable = [w for ws in groups.values() for w in ws if any(c.isalnum() for c in w['text'])]
    good = sum(w['conf'] >= 60 for w in usable)
    ok = bool(good and good >= .60 * len(usable) and max(w['conf'] for w in usable) >= 80)
    info = x['info']
    info['local_ocr'] = dict(outcome='read' if ok else 'awaiting_ocr_readers', words=len(usable),
        confident=good, reason='single reader, lower confidence' if ok else 'no reliable OCR reading')
    if not ok:
        return
    lines = [dict(text=' '.join(w['text'] for w in ws), min_conf=min(w['conf'] for w in ws),
                  bbox_px=[min(w['x0'] for w in ws), min(w['y0'] for w in ws),
                           max(w['x1'] for w in ws), max(w['y1'] for w in ws)]) for ws in groups.values()]
    info.update(original_reason=info['reason'], reason='single_reader: local OCR, lower confidence',
                **{'class':'local_ocr','ocr_only_lines':len(lines)})
    x.update(lines=[], printed=None, ocr_only=lines, ocr_nums=[])


def classify(p, row, words, raw_text, size, ocr):
    native_chars = len(re.sub(r'\s', '', raw_text))
    lines = lines_from(words)
    native_words = Counter(norm_word(w['text']) for w in words if norm_word(w['text']))
    ocr_good = [w for w in ocr if w['conf'] >= 60 and norm_word(w['text'])]
    ocr_counter = Counter(norm_word(w['text']) for w in ocr_good)
    ocr_nums = [{'n': norm_num(w['text'].strip('.,;:')), 'text': w['text'], 'box': (w['x0'], w['y0'], w['x1'], w['y1']), 'used': False}
                for w in ocr_good if NUM.match(w['text'].strip('.,;:'))]
    ocr_alpha = [norm_word(w['text']) for w in ocr_good if re.search(r'[a-z]{3,}', norm_word(w['text']))]
    text_alpha = [norm_word(w['text']) for w in words if re.search(r'[a-z]{3,}', norm_word(w['text']))]
    in_text = round(sum(1 for w in ocr_alpha if native_words[w]) / len(ocr_alpha), 3) if ocr_alpha else None
    in_ocr = round(sum(1 for w in text_alpha if ocr_counter[w]) / len(text_alpha), 3) if text_alpha else None
    rotation = int(row.get('rotation_applied') or 0)
    reason = None
    if native_chars >= 20 and not ocr and float(row.get('ink_fraction') or 0) < BLANK_INK:
        # text in the text layer, nothing on the page image: hidden text is not published as if printed
        page_class = 'needs_ocr'
        reason = 'the text layer has text but the page image shows nothing printed (hidden text)'
    elif native_chars >= 20 and rotation == 0 and not (in_ocr is not None and in_ocr < 0.5 and len(ocr_alpha) >= 30):
        page_class = 'text_layer'
    elif native_chars >= 20:
        page_class = 'needs_ocr'
        reason = 'page image is rotated relative to its text layer' if rotation else 'text layer disagrees with OCR of the page image'
    elif any(len(re.sub(r'[^0-9a-z]', '', w['text'].lower())) >= 2 for w in ocr_good) or \
            any(w['conf'] >= 30 and len(re.sub(r'[^a-z]', '', w['text'].lower())) >= 4 for w in ocr):
        # even one printed word (a stamp, a signature line, a single figure) is content the text layer lacks
        page_class, reason = 'needs_ocr', f"no text layer but OCR finds printed text ({len(ocr_good)} word(s)); a scanned page"
    elif os.getenv('PIPELINE_LOCAL_OCR')=='1' and float(row.get('ink_fraction') or 0)>=BLANK_INK:
        page_class, reason = 'needs_ocr', 'visible ink without a reliable text reading, pending OCR or graphic review'
    elif ocr:
        page_class, reason = 'no_text', f'no text layer; OCR saw only {len(ocr)} low-confidence mark(s), no readable word (blank or graphic-only page)'
    else:
        page_class, reason = 'no_text', 'no text layer and no printed text found by OCR (blank or graphic-only page)'
    ocr_lines = defaultdict(list)
    for w in ocr_good: ocr_lines[w['line']].append(w)
    ocr_only = []
    for ws in ocr_lines.values():
        alpha = [norm_word(w['text']) for w in ws if len(norm_word(w['text'])) >= 3]
        missing = [x for x in alpha if not native_words[x]]
        single_ok = len(alpha) == 1 and min(w['conf'] for w in ws) >= 80  # a lone word (e.g. a stamp) only when OCR is sure
        if alpha and len(missing) >= 0.6 * len(alpha) and (len(missing) >= 2 or single_ok):
            ocr_only.append({'text': ' '.join(w['text'] for w in ws), 'min_conf': round(min(w['conf'] for w in ws), 1),
                             'bbox_px': [min(w['x0'] for w in ws), min(w['y0'] for w in ws), max(w['x1'] for w in ws), max(w['y1'] for w in ws)]})
    info = {'page': p, 'class': page_class, 'reason': reason, 'native_chars': native_chars, 'native_words': len(words),
            'ocr_words': len(ocr_good), 'ocr_words_found_in_text_layer': in_text, 'text_layer_words_found_by_ocr': in_ocr,
            'ink_fraction': float(row.get('ink_fraction') or 0), 'page_size_pt': [round(size[0], 1), round(size[1], 1)],
            'rotation_applied': rotation, 'ocr_only_lines': len(ocr_only)}
    ocr_boxes = [(w['x0'], w['y0'], w['x1'], w['y1']) for w in ocr if w['conf'] >= 30 and w['text'].strip()]
    return {'info': info, 'lines': lines, 'ocr_only': ocr_only, 'ocr_nums': ocr_nums, 'ocr_boxes': ocr_boxes, 'size': size,
            'printed': printed_label(lines, size)}


def build_chunks(pages, document_name, layout=None):
    chunks, cells, units = [], [], []
    unit_text = {}  # unit id -> the source words it must carry into its chunk

    def add(kind, text, meta, unit_ids):
        cid = f"{kind}:{meta.get('page')}:{hashlib.sha256((text + '|' + (unit_ids[0] if unit_ids else '')).encode()).hexdigest()[:16]}"
        chunks.append({'chunk_id': cid, 'kind': kind, 'text': text, **meta, 'source_units': unit_ids})

    all_lines = [ln for x in pages.values() for ln in x['lines']]
    body = heading_size(all_lines)
    section = None
    confirmed = only = 0
    pending = None  # paragraph that may continue on the next page
    furniture = find_furniture(pages)
    running = running_labels(pages, furniture)
    last_page = None
    for p in sorted(pages):
        x = pages[p]; info = x['info']
        if last_page is not None and p != last_page + 1:
            pending = None  # a page between them is withheld (awaiting OCR): it may finish or change that paragraph
        last_page = p
        furn = furniture[p]; furn_ids = {id(ln) for ln in furn}
        printed = label_from_furniture(furn)
        if p in running and not any(not FISCAL_YEAR_PAIR.fullmatch(ln['text'].strip()) and re.search(r'(?i)\bpage\s+\d+|^\s*\d+\s*(?:of|/)\s*\d+\s*$', ln['text']) for ln in furn):
            printed = running[p]
        if not printed and x['printed']:
            protected = margin_data(x['lines'])
            printed = printed_label([ln for ln in x['lines'] if id(ln) not in protected], x['size'])
        furn_text = ' / '.join(ln['text'] for ln in furn)
        first_chunk_of_page = len(chunks)
        for k, ln in enumerate(x['lines']): ln['uid'] = f'p{p:03d}_l{k}'; units.append(ln['uid']); unit_text[ln['uid']] = ln['text']
        for k, o in enumerate(x['ocr_only']): o['uid'] = f'p{p:03d}_ocr{k}'; units.append(o['uid']); unit_text[o['uid']] = o['text']
        if info['class'] == 'no_text':
            uid = f'p{p:03d}_page'; units.append(uid)
            add('page_note', f'[{document_name} | PDF page {p} | no text on this page]\n{info["reason"]}',
                {'page': p, 'section': section, 'entity': None, 'verification': 'page_note', 'printed_page': printed,
                 'source_ref': f'{document_name}, PDF page {p}', 'page_class': 'no_text'}, [uid])
        used = set()
        page_bands = bands([ln for ln in x['lines'] if id(ln) not in furn_ids])
        tables = [build_table(p, t_index, rows, page_bands, used) for t_index, rows in enumerate(find_tables(page_bands), 1)]
        layout_page = None if layout is None else layout.get('pages', {}).get(str(p), {'tables': [], 'pictures': []})
        if layout_page:
            boxes = [(ln['x0'], ln['y0'], ln['x1'], ln['y1']) for ln in furniture[p]]
            for dt in layout_page.get('tables', []): dt['_furniture_boxes'] = boxes
        merge_layout(tables, layout_page)
        tables += recover_model_tables(p, layout_page, [c for t in tables for c in t['cells']], include_unheaded_blanks=True)
        mark_note_references([c for t in tables for c in t['cells']], layout_page)
        page_cells = [c for t in tables for c in t['cells']]
        # Enrichment must never clear an existing arithmetic hold.
        arithmetic_warnings(page_cells)
        from financial_grid import reconstruct
        reconstruct(tables, layout_page, page_bands, x['size'])
        arithmetic_warnings(page_cells)
        hits = assign_ocr(page_cells, x['ocr_nums'])
        contents_page = any(CONTENTS.match(ln['text'].strip()) for ln in x['lines'])
        # only when OCR ran (the page carries its OCR boxes) and the render measured its ink
        blank_image = 'ocr_boxes' in x and not x['ocr_boxes'] and 'ink_fraction' in info and float(info['ink_fraction'] or 0) < BLANK_INK
        for k, c in enumerate(page_cells):
            hit = hits.get(k)
            c['r2'] = hit['text'] if hit else None
            if c.get('financial_holds') and c.get('structure_source') not in ('note_reference', 'possible_reference'):
                c['verification'] = LAYOUT_UNCERTAIN+' '+' | '.join(c['financial_holds'])
            elif c.get('status')=='blank':
                c['verification']=LAYOUT_UNCERTAIN+' blank intersection or printed dash, no amount inferred'
            elif c.get('arithmetic_status')=='discrepancy':
                c['verification']=LAYOUT_UNCERTAIN+' arithmetic discrepancy in printed total, check source'
            elif c.get('structure_source') == 'note_reference':
                # stored as printed, but never usable as an amount: the verifier rejects it as a reported value
                c['verification'] = NOTE_REFERENCE + ' a number in the notes column pointing to a note; not an amount'
            elif c.get('structure_source') == 'possible_reference':
                c['verification'] = POSSIBLE_REFERENCE + ' an unheaded short number left of the figures; a note reference or a count, not decided'
            elif not c['association'].startswith('uncertain') and '/' in (c['row_label'] or '').split():
                c['verification'] = LAYOUT_UNCERTAIN + " the row label holds a '/' from a value column"
            elif not c['association'].startswith('uncertain') and set((c['col_header'] or '').split()) & {'-', '–', '—', '/'}:
                # a lone dash or slash is a data cell's nil or a neighbouring value, never heading text
                c['verification'] = LAYOUT_UNCERTAIN + " the column heading holds a lone dash or slash taken from a data row"
            elif c.get('period_conflict') and not c['association'].startswith('uncertain'):
                c['verification'] = LAYOUT_UNCERTAIN + f" the row label and the column header name different periods; stored with the column's ({c['period']})"
            elif contents_page and re.fullmatch(r'\d{1,3}', c['value']):
                # a contents page lists page numbers, not amounts
                c['verification'] = LAYOUT_UNCERTAIN + ' a page number on a contents page; not an amount'
            elif blank_image and not hit:
                # the text layer has text but OCR finds nothing printed on the whole page image
                c['verification'] = LAYOUT_UNCERTAIN + ' the text layer holds this value but the page image shows no printed text'
            elif DATE_YEAR.fullmatch(c['value']) and DATE_TAIL.search((c['row_label'] or '').strip()):
                # 'for the year ended December 31, 2024': the year finishes the date written before it
                c['verification'] = LAYOUT_UNCERTAIN + ' a year that completes the date written before it; not an amount'
            elif c['association'].startswith('uncertain'):
                # a loose or chart-like layout: the digits may be right, but which row/column they belong to is not
                c['verification'] = LAYOUT_UNCERTAIN + (' digits confirmed by OCR at this position' if hit else ' OCR did not read this value at this position')
            elif c.get('structure_source') in ('table_model', 'table_model_arithmetic', 'model_table', 'model_table_arithmetic', 'chart_label'):
                why = {'table_model': 'row and column from the table model only',
                       'table_model_arithmetic': 'row and column from the table model, grouping checked by printed totals that add up',
                       'model_table': 'table read by the table model only (not detected by the layout reading)',
                       'model_table_arithmetic': 'table read by the table model only, grouping checked by printed totals that add up',
                       'chart_label': 'chart data label on the line of its category'}[c['structure_source']]
                c['verification'] = f'single_reader: {why}; ' + ('digits confirmed by OCR at this position' if hit else 'OCR did not read this value at this position')
            elif hit:
                c['verification'] = 'two_readers: text layer + OCR read the same value at the same position'
            elif not c.get('structure_source') and x.get('ocr_boxes') and not printed_at(c, x['ocr_boxes']):
                # only the text layer has it, the table model does not, and OCR sees nothing printed there:
                # hidden or covered text (white text, a figure under an image) is not shown to the reader
                c['verification'] = LAYOUT_UNCERTAIN + ' the text layer holds this value but nothing is printed at this position'
            else:
                c['verification'] = 'single_reader: text layer (OCR did not read the same value at this position)'
            c['section'] = section
            confirmed += bool(hit); only += not hit
        for t in tables:
            cells.extend(t['cells'])
            for r in t['rows']:
                line_ids = [ln['uid'] for ln in r['lines']]
                vals = '; '.join((f"sign for {c['sign_for']}: {c['value']}" if c.get('sign_for') else
                                 f"{c['col_header'] or 'value ' + str(c['value_position'] + 1)}: {c['value'] or '[blank]'}" + (f" [{c['unit']}]" if c['unit'] else '')
                                 + (f" (row per the table model: {c['row_label']})" if c.get('structure_source', '').startswith('table_model') and c.get('structure_source') != 'table_model_label' and c['row_label'] != r['label'] else '')
                                 + (f" (printed as {c['value'][0]} {c['r1']})" if c.get('sign_cell_id') else '')
                                 + ''.join(f" [{v['heading']} = {v['text']}]" for v in c.get('row_descriptors', []))
                                 + (f" [measure: {c['measure_unit']}]" if c.get('measure_unit') else '')
                                 + (f" [as of {c['as_of']}]" if c.get('as_of') else '')
                                 + (f" [group: {c['row_group']}]" if c.get('row_group') else '')
                                 + (f" [period: {c['period']}]" if c.get('period') and c['period'] not in (c.get('col_header') or '') else '')
                                 + ('' if c['r2'] else ' (OCR did not confirm)')) for c in r['cells'])
                uncertain_row = any(c['verification'].startswith('layout_uncertain') and not c.get('sign_for') for c in r['cells'])
                single_structure = any(c.get('structure_source') in ('table_model', 'table_model_arithmetic', 'model_table', 'model_table_arithmetic', 'chart_label') for c in r['cells'])
                text = (f"[{document_name} | PDF page {p}{f' (printed {printed})' if printed else ''} | table: {t['title'] or 'untitled'}"
                        f"{f' | unit: ' + t['unit'] if t['unit'] else ''}]\n{r['label'] or '(no row label)'} | {vals}")
                if uncertain_row:
                    text = text.replace(']\n', ' | layout: chart-like or loose, row/column meaning uncertain]\n', 1)
                add('table_row', text, {'page': p, 'section': section, 'entity': None, 'table': t['table'], 'row_label': r['label'],
                                        'unit': t['unit'], 'printed_page': printed, 'source_ref': f"{document_name}, PDF page {p}, table {t['table']}",
                                        'verification': (LAYOUT_UNCERTAIN + ' row/column meaning comes from a loose layout') if uncertain_row
                                        else 'single_reader: row/column from one structure reader' if single_structure
                                        else 'two_readers: text layer + OCR' if all(c['r2'] for c in r['cells']) else 'single_reader: text layer',
                                        'financial_context': {c['cell_id']: {k: c[k] for k in (
                                            'row_group','period_basis','unit_basis','as_of','as_of_basis','measure_unit',
                                            'measure_basis','header_basis','row_basis','row_label_as_read','row_descriptors','balance_check','sign_for',
                                            'sign_cell_id','sign_bbox_pt','sign_basis','financial_holds') if c.get(k)}
                                            for c in r['cells']},
                                        'cells': [c['cell_id'] for c in r['cells']]},
                    line_ids + [c['cell_id'] for c in r['cells']])
                units.extend(c['cell_id'] for c in r['cells'])
        # text sections: remaining lines in reading order, split at headings and ~350 words
        paras, cur = [], None
        for ln in x['lines']:
            if id(ln) in used or id(ln) in furn_ids: continue
            is_heading = bool(body) and ln['h'] >= 1.25 * body and len(ln['text'].split()) <= 14
            gap_break = cur is not None and (ln['y0'] - cur['last']['y1'] > 0.9 * max(ln['h'], 1) or ln['y0'] < cur['last']['y0'] - 2)
            if cur is None or is_heading or gap_break or cur.get('heading'):
                cur = {'lines': [], 'heading': is_heading}; paras.append(cur)
            cur['lines'].append(ln); cur['last'] = ln
        groups, g = [], None
        for para in paras:
            txt = ' '.join(l['text'] for l in para['lines'])
            if para['heading']:
                section = txt[:160]; g = None
            words = len(txt.split())
            if g is None or g['words'] + words > 350 or para['heading']:
                g = {'paras': [], 'words': 0, 'section': section}; groups.append(g)
            g['paras'].append(para); g['words'] += words
        for gi, g in enumerate(groups):
            line_list = [l for para in g['paras'] for l in para['lines']]
            body_text = '\n'.join(' '.join(l['text'] for l in para['lines']) for para in g['paras'])
            meta = {'page': p, 'pages': [p], 'section': g['section'], 'entity': None, 'printed_page': printed,
                    'printed_pages': {str(p): printed}, 'verification': 'text layer; OCR word agreement ' + str(info['text_layer_words_found_by_ocr']),
                    'source_ref': f'{document_name}, PDF page {p}', 'bboxes_pt': {str(p): [[round(l['x0'], 1), round(l['y0'], 1), round(l['x1'], 1), round(l['y1'], 1)] for l in line_list]}}
            ids = [l['uid'] for l in line_list]
            # paragraph continuing from the previous page: join conservatively and keep both locations
            if gi == 0 and pending and (body_text[:1].islower() or re.match(r'^[,;:)\]–-]', body_text)):
                prev = pending
                prev['text'] += '\n[continues on PDF page ' + str(p) + ']\n' + body_text
                prev['pages'].append(p); prev['printed_pages'][str(p)] = printed; prev['bboxes_pt'][str(p)] = meta['bboxes_pt'][str(p)]
                prev['source_units'] += ids; prev['source_ref'] = re.sub(r' to \d+$', '', prev['source_ref']) + f' to {p}'
                first_chunk_of_page = chunks.index(prev)
                # still unfinished at the end of this page: it may continue on the next one too
                pending = prev if gi == len(groups) - 1 and not SENTENCE_END.search(body_text) else None
                continue
            head = f"[{document_name} | PDF page {p}{f' (printed {printed})' if printed else ''} | section: {g['section'] or 'not identified'} | text layer]"
            add('text_section', head + '\n' + body_text, meta, ids)
            pending = chunks[-1] if gi == len(groups) - 1 and not SENTENCE_END.search(body_text) else None
        if not groups: pending = None
        if furn:
            # running header/footer lines: kept (printed text), labelled, outside the paragraph flow
            ids = [ln['uid'] for ln in furn]
            if first_chunk_of_page < len(chunks):
                target = chunks[first_chunk_of_page]
                target['source_units'] += ids
                target['text'] = target['text'].replace(']\n', f' | running header/footer on page {p}: {furn_text}]\n', 1)
                target['running_header_footer'] = {**target.get('running_header_footer', {}), str(p): furn_text}
            else:
                add('page_note', f'[{document_name} | PDF page {p} | running header/footer only]\n{furn_text}',
                    {'page': p, 'section': section, 'entity': None, 'verification': 'page_note', 'printed_page': printed,
                     'source_ref': f'{document_name}, PDF page {p}'}, ids)
        if x['ocr_only']:
            if info['class'] in ('local_ocr','paid_ocr'):
                pending=None
                for start in range(0,len(x['ocr_only']),12):
                    group=x['ocr_only'][start:start+12]
                    add('ocr_only_text', '\n'.join(o['text'] for o in group),
                        dict(page=p, section=section, entity=None, printed_page=None, verification=info['reason'],
                             source_ref=f'{document_name}, PDF page {p}, OCR',
                             bboxes_px={str(p):[o['bbox_px'] for o in group]}), [o['uid'] for o in group])
                continue
            text = (f"[{document_name} | PDF page {p} | text seen only by OCR (for example inside an image); one reader only]\n"
                    + '\n'.join(o['text'] for o in x['ocr_only']))
            add('ocr_only_text', text, {'page': p, 'section': section, 'entity': None, 'printed_page': printed,
                                        'verification': 'single_reader: OCR only', 'source_ref': f'{document_name}, PDF page {p}, OCR-only text',
                                        'bboxes_px': {str(p): [o['bbox_px'] for o in x['ocr_only']]}}, [o['uid'] for o in x['ocr_only']])
    # Preserve physical line boundaries and reading order across paragraph
    # joins and table extraction. Only point into the chunk's own visible text.
    # No duplicate page transcript, generated header or hidden table value.
    furniture_ids = {ln['uid'] for lines in furniture.values() for ln in lines}
    geometry = {
        ln['uid']: (p, round(ln['y0'], 1), round(ln['h'], 2))
        for p, page in pages.items() for ln in page['lines']
        if ln['uid'] not in furniture_ids
    }
    for chunk in chunks:
        if chunk['kind'] not in ('text_section', 'table_row'):
            continue
        text = chunk['text']
        cursor = text.find(']\n') + 2 if text.startswith('[') else 0
        layout = []
        for uid in chunk['source_units']:
            if uid not in geometry:
                continue
            raw = unit_text[uid].strip()
            start = text.find(raw, cursor)
            if start < 0 or not raw:
                continue
            cursor = start + len(raw)
            layout.append([*geometry[uid], start, cursor])
        if layout:
            chunk['navigation_layout'] = layout
    # chunk ids must stay unique after cross-page joins changed text
    for c in chunks:
        if c['kind'] == 'text_section':
            c['chunk_id'] = f"text_section:{c['page']}:{hashlib.sha256((c['text'] + '|' + c['source_units'][0]).encode()).hexdigest()[:16]}"
    seen = Counter(u for c in chunks for u in c['source_units'])
    ids = [c['chunk_id'] for c in chunks]
    # text fidelity: every word of a line must be present in the chunk that claims the line
    text_missing = []
    tok = lambda t: Counter(w.strip('[]|;:,()') for w in re.findall(r'\S+', t) if w.strip('[]|;:,()'))
    for c in chunks:
        have = tok(c['text'])
        for u in c['source_units']:
            need = tok(unit_text.get(u, ''))
            if any(have[w] < n for w, n in need.items()): text_missing.append(u)
    summary = {'chunks': len(chunks), 'by_kind': dict(Counter(c['kind'] for c in chunks)), 'units_total': len(units),
               'units_in_exactly_one_chunk': sum(1 for u in units if seen[u] == 1), 'units_missing': sum(1 for u in units if seen[u] == 0),
               'units_duplicated': sum(1 for u in units if seen[u] > 1), 'duplicate_chunk_ids': len(ids) - len(set(ids)),
               'units_text_not_in_chunk': len(text_missing), 'text_missing_examples': text_missing[:10],
               'missing_examples': [u for u in units if seen[u] == 0][:10], 'values_confirmed_by_ocr': confirmed,
               'values_text_layer_only': only, 'ocr_only_lines': sum(len(x['ocr_only']) for x in pages.values()),
               'cross_page_paragraphs': sum(1 for c in chunks if len(c.get('pages', [])) > 1),
               'unit_basis': 'counted from the PDF text layer lines and OCR lines, not from the chunk list'}
    summary['numeric_contexts'] = table_contexts(cells)
    return chunks, cells, units, summary


if __name__ == '__main__':
    main()
