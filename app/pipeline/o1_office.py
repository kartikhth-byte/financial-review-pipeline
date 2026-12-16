#!/usr/bin/env python3
"""Stage O1: read an Office or text attachment from its own structure, without OCR.

Excel (.xlsx, .xlsm), Word (.docx), PowerPoint (.pptx), and text (.txt, .csv, .tsv, .html, .md) are read
from the file itself: a spreadsheet value comes with its exact sheet and cell, a Word or PowerPoint table
with its exact row and column, a PowerPoint chart with its own series data. That is the file's own record
of the value, so these are not second-guessed by OCR (verification `native: …`).

Output is the same as the PDF text-layer stage, so storage, verification and answering do not change:
stageC/chunks.jsonl, stageC/cells_labeled.jsonl, stageC/chunk_summary.json, manifest/pages.csv
("pages" are sheets or slides; a Word document is one page), receipts/o1_office.json.

Nothing is dropped silently. Every non-empty cell, paragraph, shape text, note, header and footer is a
source unit that must land in a chunk (units_missing must be 0). What is not read (embedded pictures,
Excel charts, formulas whose result the file does not store) is counted and named in the receipt.
"""
import argparse
import csv
import datetime as dt
import hashlib
import html
import io
import json
import re
import sys
import zipfile
from pathlib import Path

from t1_text_layer import PERIOD, cell_unit, _note_word, _reference, period_text

MAX_UNPACKED = 300 * 1024 * 1024   # refuse archives that unpack beyond this (zip bombs)
MAX_RATIO = 200                    # or that compress implausibly well
CHUNK_WORDS = 350
NUMERIC = re.compile(r'^\(?[-–−]?[£$€¥]?\s?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?\)?%?$')


def ooxml_kind(data):
    """'docx', 'xlsx', 'pptx' or None, from the archive's own parts, not the file name."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            names = set(z.namelist())
    except (zipfile.BadZipFile, ValueError, OSError):
        return None
    if '[Content_Types].xml' not in names: return None
    if 'word/document.xml' in names: return 'docx'
    if 'xl/workbook.xml' in names: return 'xlsx'
    if 'ppt/presentation.xml' in names: return 'pptx'
    return None


def archive_guard(data):
    """Refuse an archive that would unpack to something unreasonable. Returns a reason or None."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            total = sum(i.file_size for i in z.infolist())
            packed = sum(i.compress_size for i in z.infolist()) or 1
    except (zipfile.BadZipFile, ValueError, OSError) as error:
        return f'not a readable Office archive ({type(error).__name__})'
    if total > MAX_UNPACKED: return f'unpacks to {total // 1_000_000} MB, over the {MAX_UNPACKED // 1_000_000} MB limit'
    if total / packed > MAX_RATIO: return f'compression ratio {total / packed:.0f}:1 is implausible for an Office file'
    return None


YEAR = re.compile(r'^(?:fy\s?)?(?:19|20)\d\d(?:\s*[/–-]\s*\d{2,4})?$', re.I)


def is_number(text):
    return bool(NUMERIC.match((text or '').strip()))


def is_heading_text(text):
    """Header-row content: words, or a year/period such as 2025 or 2024/25 (a year on its own is a column heading)."""
    t = (text or '').strip()
    return bool(t) and (not is_number(t) or bool(YEAR.match(t)))


class Builder:
    """Collects chunks, cells and source units with the same shapes the PDF path produces."""

    def __init__(self, document_name, kind):
        self.name, self.kind = document_name, kind
        self.chunks, self.cells, self.units = [], [], []
        self.not_read = []
        self.pages = []
        self.raw = {}  # (sheet, row, column) -> stored value and number format, for spreadsheet cells

    def add(self, kind, text, meta, unit_ids):
        cid = f"{kind}:{meta.get('page')}:{hashlib.sha256((text + '|' + (unit_ids[0] if unit_ids else '')).encode()).hexdigest()[:16]}"
        self.chunks.append({'chunk_id': cid, 'kind': kind, 'text': text, **meta, 'source_units': list(unit_ids)})

    def unit(self, uid):
        self.units.append(uid); return uid

    def text_chunks(self, page, where, paragraphs, section=None):
        """paragraphs: [(uid, text, is_heading)] in reading order; grouped at headings and ~350 words."""
        group, words = [], 0
        def flush():
            nonlocal group, words
            if not group: return
            body = '\n'.join(t for _, t, _ in group)
            head = f"[{self.name} | {where} | section: {section or 'not identified'} | read from the file]"
            self.add('text_section', head + '\n' + body,
                     {'page': page, 'pages': [page] if page is not None else [], 'section': section, 'entity': None,
                      'verification': f'native: text read from the {self.kind} file itself', 'source_ref': f'{self.name}, {where}',
                      'location': where}, [u for u, _, _ in group])
            group, words = [], 0
        for uid, text, heading in paragraphs:
            if heading:
                flush(); section = text
            if len(text) > 2400 or len(text.split()) > CHUNK_WORDS:
                from langchain_text_splitters import RecursiveCharacterTextSplitter
                flush()
                # Partition the raw string without overlap. Every fragment points
                # back to a half-open interval of the original paragraph.
                splitter = RecursiveCharacterTextSplitter(
                    chunk_size=2400, chunk_overlap=0, strip_whitespace=False,
                    keep_separator='end', separators=['\n\n','\n','. ','。',' ',''])
                parts = splitter.split_text(text)
                if ''.join(parts) != text:
                    raise ValueError('Native text splitter did not conserve the source')
                offset = 0
                source_digest = hashlib.sha256(text.encode()).hexdigest()
                for i, part in enumerate(parts):
                    key = uid if not i else self.unit(f'{uid}:char:{offset}')
                    end = offset + len(part)
                    self.add('text_section', f'[{self.name} | {where}]\n'+part,
                        dict(page=page, pages=[page] if page is not None else [], section=section,
                             entity=None, verification=f'native: text read from the {self.kind} file itself',
                             source_ref=f'{self.name}, {where}', location=where,
                             parent_unit=uid, source_span=[offset,end], parts=len(parts), paragraph_sha256=source_digest, body_length=len(part)), [key])
                    offset = end
                continue
            n = len(text.split())
            if group and words + n > CHUNK_WORDS: flush()
            group.append((uid, text, heading)); words += n
        flush()
        return section

    def table(self, page, where, table_id, title, grid, origin, cell_name, header_rows=None, spans=None):
        """grid: list of rows, each a list of (text or None). origin: how the table was read (for the
        verification note). cell_name(r, c) -> the file's own name for that cell ('Sheet1!B7', 'table 2 row 3
        column 4'). Values are numbers; labels and headers are the nearest text to the left and above."""
        spans = spans or {}
        at = lambda r, c: grid[r][c] if c < len(grid[r]) and grid[r][c] else (grid[spans[(r, c)][0]][spans[(r, c)][1]] if (r, c) in spans else None)
        if header_rows is None:
            # header rows: the rows above the first row with a figure; words and years only
            header_rows = 0
            for row in grid:
                filled = [t for t in row if t]
                if not filled or all(is_heading_text(t) for t in filled): header_rows += 1
                else: break
            if header_rows == len(grid): header_rows = 0  # no figures at all: nothing is a header
        headers = {}
        for c in range(max((len(r) for r in grid), default=0)):
            parts = [at(r, c) for r in range(header_rows) if at(r, c)]
            # a title in the first column of the top row belongs to the table, not to column 1
            headers[c] = ' '.join(dict.fromkeys(parts)) or None
        table_text = ' '.join(t for r in range(header_rows) for t in grid[r] if t) + ' ' + (title or '')
        for r, row in enumerate(grid):
            if r < header_rows:
                ids = [self.unit(f'{table_id}_h{r}_{c}') for c, t in enumerate(row) if t]
                if ids:
                    self.add('table_row', f"[{self.name} | {where} | table: {title or 'untitled'} | header row, read from the file]\n"
                             + ' | '.join(t for t in row if t),
                             {'page': page, 'section': None, 'entity': None, 'table': table_id, 'row_label': None, 'unit': None,
                              'source_ref': f'{self.name}, {where}, table {table_id}', 'location': where,
                              'verification': f'native: {origin}', 'cells': []}, ids)
                continue
            if not any(row): continue
            label_col = next((c for c, t in enumerate(row) if t and not is_number(t)), None)
            label = row[label_col] if label_col is not None else None
            row_cells, texts, ids = [], [], []
            for c, t in enumerate(row):
                if not t: continue
                # a reference (note number, row number) when the header says so, or when an unheaded column of short
                # references sits left of the row labels; a column with its own header (Quantity, 2025) holds data
                head_c = headers.get(c)
                reference = _reference(t) and (_note_word(head_c) or (not head_c and label_col is not None and c < label_col))
                if is_number(t) and c != label_col and not reference:
                    head = headers.get(c)
                    if head is None:  # header further up the same column, as spreadsheets often have
                        head = next((grid[k][c] for k in range(r - 1, -1, -1) if c < len(grid[k]) and grid[k][c] and not is_number(grid[k][c])), None)
                    left = next((row[k] for k in range(c - 1, -1, -1) if row[k] and not is_number(row[k])), None)
                    cell_id = f'{table_id}_r{r}_c{c}'
                    cell = {'cell_id': cell_id, 'page': page, 'table': table_id, 'table_title': title, 'row_label': left or label,
                            'row_index': r, 'col_header': head, 'col_index': c, 'value': t, 'r1': t, 'r2': None, 'r3': None,
                            'status': 'native', 'verification': f'native: {origin}; {cell_name(r, c)}', 'scope': None,
                            'period': None, 'restated': bool(re.search(r'(?i)restated', head or '')), 'unit': None, 'entity': None,
                            'section': None, 'association': f'read from the file: {cell_name(r, c)}', 'structure_source': 'native',
                            'location': cell_name(r, c)}
                    cell.update(self.raw.get((page, r, c), {}) if self.kind == 'spreadsheet' else {})
                    m = PERIOD.search(head or '')
                    cell['period'] = period_text(m)
                    cell['unit'], cell['unit_basis'] = cell_unit(t, head or '', table_text, '', cell['row_label'] or '')
                    self.cells.append(cell); row_cells.append(cell); ids.append(self.unit(cell_id))
                    texts.append(f"{head or 'column ' + str(c + 1)}: {t}")
                else:
                    ids.append(self.unit(f'{table_id}_t{r}_{c}'))
                    if reference and _note_word(headers.get(c)): texts.append(f"{headers.get(c)}: {t} (a note reference, not an amount)")
                    elif reference: texts.append(f"{t} (unheaded column left of the labels: a note or row reference, or a count; not stored as an amount)")
                    elif c != label_col: texts.append(t)
            if not ids: continue
            text = (f"[{self.name} | {where} | table: {title or 'untitled'} | read from the file]\n"
                    f"{label or '(no row label)'}" + (' | ' + '; '.join(texts) if texts else ''))
            self.add('table_row', text, {'page': page, 'section': None, 'entity': None, 'table': table_id, 'row_label': label,
                                         'unit': None, 'source_ref': f'{self.name}, {where}, table {table_id}', 'location': where,
                                         'verification': f'native: {origin}', 'cells': [c['cell_id'] for c in row_cells]}, ids)


def format_sections(number_format):
    """Split an Excel number format into its sections at semicolons that are not quoted or escaped."""
    out, cur, quoted, escaped = [], '', False, False
    for ch in number_format or '':
        if escaped: cur += ch; escaped = False; continue
        if ch == '\\': cur += ch; escaped = True; continue
        if ch == '"': quoted = not quoted
        if ch == ';' and not quoted: out.append(cur); cur = ''; continue
        cur += ch
    out.append(cur)
    return out


def active_section(value, number_format):
    """The section Excel uses for this number: by [condition] when given, else positive; negative; zero.
    Returns (section, uses_negative_section)."""
    sections = format_sections(number_format)
    cond = lambda sec: re.match(r'\s*(?:\[[^\]<>=]*\])*\s*\[(<=|>=|<>|<|>|=)\s*(-?[\d.]+)\]', sec)
    if any(cond(x) for x in sections[:2]):
        ops = {'<': lambda a, b: a < b, '>': lambda a, b: a > b, '=': lambda a, b: a == b, '<=': lambda a, b: a <= b,
               '>=': lambda a, b: a >= b, '<>': lambda a, b: a != b}
        for sec in sections[:2]:
            m = cond(sec)
            if not m or ops[m.group(1)](value, float(m.group(2))): return sec, False
        return (sections[2] if len(sections) > 2 else sections[-1]), False
    if value < 0 and len(sections) >= 2 and sections[1].strip(): return sections[1], True
    if value == 0 and len(sections) >= 3 and sections[2].strip(): return sections[2], False
    return sections[0], False


def format_code(section):
    """The active part of one format section, without quoted literals ("%"), escaped characters (\\%), colours or
    conditions ([Red], [>=100]), and padding (_x, *x)."""
    first = re.sub(r'"[^"]*"', '', section or '')
    first = re.sub(r'\\.', '', first)
    first = re.sub(r'\[[^\]]*\]', '', first)
    return re.sub(r'[_*].', '', first)


def show(value, number_format=''):
    """A spreadsheet value as text close to how Excel shows it, never rounded: every stored digit is kept.
    A real percent format shows the value times 100 (exactly, in decimal); a quoted or escaped % is a literal
    character, so 12.5 with 0.0"%" stays 12.5 and the literal % is added as Excel shows it. Excel's own
    precision (15 significant digits) is kept; the display format's decimal places are not applied."""
    from decimal import Decimal
    if value is None: return None
    if isinstance(value, bool): return 'TRUE' if value else 'FALSE'
    if isinstance(value, (dt.datetime, dt.date, dt.time)): return value.isoformat()
    if isinstance(value, (int, float)):
        exact = Decimal(repr(value)) if isinstance(value, float) else Decimal(value)
        if isinstance(value, float) and exact:
            # Excel keeps and shows 15 significant digits; beyond that a double holds binary noise (0.1+0.2)
            exact = exact.quantize(Decimal(1).scaleb(exact.adjusted() - 14)).normalize()
        section, negative_section = active_section(value, number_format)
        code = format_code(section)
        literal_percent = '%' not in code and re.search(r'"[^"]*%[^"]*"|\\%', section)
        if '%' in code:
            exact = exact * 100
        text = format(exact.normalize(), 'f') if exact != exact.to_integral_value() else str(int(exact))
        if '#,##0' in code:
            whole, _, frac = text.partition('.')
            sign = '-' if whole.startswith('-') else ''
            text = sign + f'{int(whole.lstrip("-")):,}' + ('.' + frac if frac else '')
        return text + ('%' if '%' in code or literal_percent else '')
    text = str(value).strip()
    return text or None


def read_xlsx(path, b):
    import openpyxl
    values = openpyxl.load_workbook(path, data_only=True, read_only=False)
    formulas = openpyxl.load_workbook(path, data_only=False, read_only=False)
    no_result = []
    for s, ws in enumerate(values.worksheets, 1):
        fs = formulas[ws.title]
        page = s
        state = ws.sheet_state
        b.pages.append({'page': page, 'name': ws.title, 'state': state})
        where = f"sheet '{ws.title}'" + (' (hidden sheet)' if state != 'visible' else '')
        merged = {}
        for rng in ws.merged_cells.ranges:
            for row in range(rng.min_row, rng.max_row + 1):
                for col in range(rng.min_col, rng.max_col + 1):
                    if (row, col) != (rng.min_row, rng.min_col): merged[(row, col)] = (rng.min_row, rng.min_col)
        # bounds from cells that hold something (formatting alone can claim a million empty rows)
        held = [k for k, cell in ws._cells.items() if cell.value is not None] + [k for k, cell in fs._cells.items() if cell.value is not None]
        max_row = max((r for r, _ in held), default=0); max_col = max((c for _, c in held), default=0)
        if max_row and max_col:
            grid = []
            for r in range(1, max_row + 1):
                row = []
                for c in range(1, max_col + 1):
                    if (r, c) in merged: row.append(None); continue
                    cell = ws.cell(r, c)
                    text = show(cell.value, cell.number_format)
                    if isinstance(cell.value, (int, float)) and not isinstance(cell.value, bool):
                        b.raw[(s, r - 1, c - 1)] = {'raw_value': repr(cell.value), 'number_format': cell.number_format}
                    if text is None and isinstance(fs.cell(r, c).value, str) and fs.cell(r, c).value.startswith('='):
                        no_result.append(f'{ws.title}!{cell.coordinate}')
                        text = f'[formula {fs.cell(r, c).value} has no stored result]'
                    row.append(text)
                grid.append(row)
            # trim empty edges only; inner empty rows are kept so cell names stay exact
            while grid and not any(grid[-1]): grid.pop()
            from openpyxl.utils import get_column_letter
            name = lambda r, c, t=ws.title: f"cell {t}!{get_column_letter(c + 1)}{r + 1}"
            hidden_rows = sorted(k for k, d in ws.row_dimensions.items() if d.hidden)
            hidden_cols = sorted(k for k, d in ws.column_dimensions.items() if d.hidden)
            if hidden_rows or hidden_cols:
                where += ' (has hidden rows or columns, read as well)'
            spans = {(r - 1, c - 1): (r0 - 1, c0 - 1) for (r, c), (r0, c0) in merged.items() if r - 1 < len(grid)}
            b.table(page, where, f's{s:02d}', ws.title, grid, 'value read from the spreadsheet cell', name, spans=spans)
        notes = []
        for row in ws.iter_rows():
            for cell in row:
                if cell.comment is not None and (cell.comment.text or '').strip():
                    notes.append((b.unit(f's{s:02d}_comment_{cell.coordinate}'), f"[comment on {ws.title}!{cell.coordinate}] {cell.comment.text.strip()}", False))
        for label, hf in (('page header', ws.oddHeader), ('page footer', ws.oddFooter), ('first-page header', ws.firstHeader),
                          ('first-page footer', ws.firstFooter), ('even-page header', ws.evenHeader), ('even-page footer', ws.evenFooter)):
            for side in ('left', 'center', 'right'):
                text = (getattr(getattr(hf, side, None), 'text', None) or '').strip()
                if text: notes.append((b.unit(f's{s:02d}_{label}_{side}'.replace(' ', '_')), f'[{label}] {text}', False))
        if notes: b.text_chunks(page, where + ', comments and printed headers/footers', notes, None)
        charts, images = len(getattr(ws, '_charts', [])), len(getattr(ws, '_images', []))
        if charts: b.not_read.append({'what': f'{charts} chart(s) on sheet {ws.title!r}', 'why': 'charts are drawn from the cells, which are read'})
        if images: b.not_read.append({'what': f'{images} picture(s) on sheet {ws.title!r}', 'why': 'pictures inside Office files are not read in this version'})
    if no_result:
        b.not_read.append({'what': f'{len(no_result)} formula result(s): ' + ', '.join(no_result[:20]) + ('…' if len(no_result) > 20 else ''),
                           'why': 'the file stores the formula but not its result (saved by a program that does not calculate); '
                                  'the formula text is kept instead and no value is invented'})


def _docx_text(element, skip_boxes=False):
    """All visible text under an element: runs inside tracked insertions, inline content controls, hyperlinks,
    fields and nested tables included (deleted text is w:delText and is not visible). With skip_boxes, text inside
    text boxes is left out (it is read separately)."""
    from docx.oxml.ns import qn
    box = qn('w:txbxContent')
    out = []
    for t in element.iter(qn('w:t')):
        if skip_boxes and any(a.tag == box for a in t.iterancestors()): continue
        out.append(t.text or '')
    return ''.join(out).strip()


def read_docx(path, b):
    import docx
    from docx.oxml.ns import qn
    d = docx.Document(path)
    b.pages.append({'page': 1, 'name': 'document', 'state': 'visible'})
    from docx.text.paragraph import Paragraph
    from docx.table import Table
    paragraphs, section, t_index, p_index, first = [], None, 0, 0, 1
    where = lambda: f'paragraphs {first} to {p_index}' if p_index > first else f'paragraph {first}'
    body = d.element.body
    for child in body.iterchildren():
        if child.tag == qn('w:p'):
            p_index += 1
            if not paragraphs: first = p_index
            para = Paragraph(child, d)
            text = _docx_text(child, skip_boxes=True)
            boxes = [_docx_text(tb) for tb in child.iter(qn('w:txbxContent'))]
            style = (para.style.name if para.style is not None else '') or ''
            if text: paragraphs.append((b.unit(f'd_p{p_index}'), text, style.lower().startswith(('heading', 'title'))))
            for k, box in enumerate(boxes):
                if box: paragraphs.append((b.unit(f'd_p{p_index}_box{k}'), f'[text box] {box}', False))
        elif child.tag == qn('w:tbl'):
            title = next((t for _, t, _ in reversed(paragraphs)), None) or section
            if paragraphs: section = b.text_chunks(None, where(), paragraphs, section); paragraphs = []
            t_index += 1
            table = Table(child, d)
            grid, seen = [], set()
            for row in table.rows:
                cells = []
                for cell in row.cells:
                    key = cell._tc
                    cells.append(None if key in seen else (' '.join(x for x in (_docx_text(q) for q in cell._tc.iter(qn('w:p'))) if x) or None)); seen.add(key)
                grid.append(cells)
            b.table(None, f'table {t_index}', f'd_t{t_index:02d}', title, grid, f'table {t_index} of the Word document',
                    lambda r, c, n=t_index: f'table {n}, row {r + 1}, column {c + 1}')
        elif child.tag != qn('w:sectPr'):
            # content controls and other block wrappers: their text is read, never skipped
            text = _docx_text(child)
            if text:
                p_index += 1
                if not paragraphs: first = p_index
                paragraphs.append((b.unit(f'd_p{p_index}'), text, False))
    if paragraphs: b.text_chunks(None, where(), paragraphs, section)
    # headers, footers, footnotes, endnotes and comments live in their own parts
    for part in d.part.package.iter_parts():
        name = str(part.partname)
        m = re.fullmatch(r'/word/(header|footer|footnotes|endnotes|comments)(\d*)\.xml', name)
        if not m: continue
        from lxml import etree
        root = etree.fromstring(part.blob)
        texts = [_docx_text(p) for p in root.iter(qn('w:p'))]
        texts = [t for t in texts if t]
        if texts:
            label = {'header': 'page header', 'footer': 'page footer'}.get(m.group(1), m.group(1))
            items = [(b.unit(f'd_{m.group(1)}{m.group(2)}_{k}'), t, False) for k, t in enumerate(texts)]
            b.text_chunks(None, f'{label} {m.group(2)}'.strip(), items, label)
    pictures = len(d.inline_shapes)
    if pictures: b.not_read.append({'what': f'{pictures} picture(s) in the Word document', 'why': 'pictures inside Office files are not read in this version'})


def read_pptx(path, b):
    from pptx import Presentation
    from pptx.enum.shapes import MSO_SHAPE_TYPE
    prs = Presentation(path)
    pictures = 0
    for n, slide in enumerate(prs.slides, 1):
        b.pages.append({'page': n, 'name': f'slide {n}', 'state': 'visible'})
        where = f'slide {n}'
        paragraphs, t_index = [], 0
        slide_title = slide.shapes.title.text_frame.text.strip() if slide.shapes.title is not None and slide.shapes.title.has_text_frame else None

        def walk(shapes, prefix):
            nonlocal t_index, pictures
            for k, shape in enumerate(shapes):
                sid = f'{prefix}{k}'
                if shape.shape_type == MSO_SHAPE_TYPE.GROUP:
                    walk(shape.shapes, sid + '_'); continue
                if shape.has_text_frame:
                    text = '\n'.join(p.text for p in shape.text_frame.paragraphs if p.text.strip()).strip()
                    if text:
                        is_title = bool(shape.is_placeholder and 'title' in str(shape.placeholder_format.type).lower())
                        paragraphs.append((b.unit(f's{n:02d}_sh{sid}'), text, is_title))
                if getattr(shape, 'has_table', False) and shape.has_table:
                    t_index += 1
                    grid = [[(c.text.strip() or None) for c in row.cells] for row in shape.table.rows]
                    b.table(n, where, f's{n:02d}_t{t_index}', shape.name, grid, f'table on slide {n}',
                            lambda r, c, n=n, t=t_index: f'slide {n}, table {t}, row {r + 1}, column {c + 1}')
                if getattr(shape, 'has_chart', False) and shape.has_chart:
                    chart = shape.chart
                    title = (chart.chart_title.text_frame.text if chart.has_title else '') or slide_title or shape.name
                    for k, (name, rows, size) in enumerate(chart_series(chart._chartSpace), 1):
                        grid = [[None, name] + (['size'] if size else [])] + rows
                        b.table(n, where, f's{n:02d}_c{sid}_{k}', f'chart: {title}', grid, f'chart data stored in the presentation (slide {n})',
                                lambda r, c, n=n, t=title, nm=name: f'slide {n}, chart {t!r}, series {nm!r}, point {r}', header_rows=1)
                if shape.shape_type == MSO_SHAPE_TYPE.PICTURE: pictures += 1
        walk(slide.shapes, '')
        if slide.has_notes_slide:
            notes = slide.notes_slide.notes_text_frame.text.strip() if slide.notes_slide.notes_text_frame else ''
            if notes: paragraphs.append((b.unit(f's{n:02d}_notes'), f'[speaker notes] {notes}', False))
        if paragraphs: b.text_chunks(n, where, paragraphs)
    if pictures: b.not_read.append({'what': f'{pictures} picture(s) in the presentation', 'why': 'pictures inside Office files are not read in this version'})


C_NS = '{http://schemas.openxmlformats.org/drawingml/2006/chart}'


def chart_series(space):
    """Every series of a chart from its own XML cache: (name, rows, has_size). A row is [category, value] for
    category charts, or ['x = 1234', y] for scatter and bubble charts, so the X value is never dropped."""
    def points(el):
        if el is None: return {}
        return {int(pt.get('idx')): (pt.findtext(C_NS + 'v') or '').strip() for pt in el.iter(C_NS + 'pt')}
    out = []
    for ser in space.iter(C_NS + 'ser'):
        name = ' '.join(v.text.strip() for v in ser.find(C_NS + 'tx').iter(C_NS + 'v') if v.text) if ser.find(C_NS + 'tx') is not None else ''
        name = name or f'series {len(out) + 1}'
        xs = points(ser.find(C_NS + 'xVal')); cats = points(ser.find(C_NS + 'cat'))
        ys = points(ser.find(C_NS + 'yVal')) or points(ser.find(C_NS + 'val'))
        sizes = points(ser.find(C_NS + 'bubbleSize'))
        rows = []
        for i in sorted(set(xs) | set(cats) | set(ys) | set(sizes)):
            label = f'x = {xs[i]}' if i in xs else cats.get(i) or f'point {i + 1}'
            rows.append([label, ys.get(i) or None] + ([sizes.get(i) or None] if sizes else []))
        out.append((name, rows, bool(sizes)))
    return out


SKIP_PARTS = re.compile(r'(styles|settings|fontTable|theme\d*|numbering|webSettings|people|app|core|custom|calcChain|'
                        r'slideLayout\d+|slideMaster\d+|notesMaster\d+|handoutMaster\d+|presProps|viewProps|tableStyles|'
                        r'pivotCacheRecords\d+|pivotCacheDefinition\d+|connections|externalLink\d+)\.xml$', re.I)
def logical_chunks(chunks):
    """Reconstruct paragraphs for XML and coordinate checks. Never reorder fragments."""
    index = 0
    seen = set()
    while index < len(chunks):
        first = chunks[index]
        parent = first.get('parent_unit')
        if not parent:
            yield first
            index += 1
            continue
        count = first.get('parts')
        if parent in seen or not isinstance(count, int) or not 0 < count <= len(chunks)-index:
            raise ValueError('Missing or duplicate source fragments')
        seen.add(parent)
        parts = []
        offset = 0
        for piece in chunks[index:index+count]:
            length = piece.get('body_length', 0)
            unit = parent if not offset else f'{parent}:char:{offset}'
            if (piece.get('parent_unit') != parent or piece.get('parts') != count
                    or piece.get('source_units') != [unit] or piece.get('page') != first.get('page')
                    or not 0 < length <= len(piece['text']) or piece.get('source_span') != [offset, offset+length]
                    or piece.get('paragraph_sha256') != first.get('paragraph_sha256')):
                raise ValueError('Invalid source fragment sequence')
            parts.append(piece['text'][-length:])
            offset += length
        body = ''.join(parts)
        if hashlib.sha256(body.encode()).hexdigest() != first.get('paragraph_sha256'):
            raise ValueError('Changed source fragments')
        yield dict(first, text=body)
        index += count


def sweep(path, kind, chunks):
    """Independent inventory: every text node (and every chart value in a presentation or document) in the file's
    own XML parts, checked against what the reader stored. Anything not found is returned with its part, so it
    can be stored as 'other text in the file' and named in the receipt. The reader's own structure is not trusted
    to have found everything."""
    from lxml import etree
    norm = lambda t: re.sub(r'\s+', ' ', t).strip()
    emitted = norm(' '.join(c['text'] for c in logical_chunks(chunks)))
    numbers = set(re.sub(r'[,%\s]', '', x) for x in re.findall(r'-?[\d.,]+%?', emitted))
    missing = []
    with zipfile.ZipFile(path) as z:
        for name in sorted(z.namelist()):
            if not name.endswith('.xml') or SKIP_PARTS.search(name.rsplit('/', 1)[-1]) or name.startswith(('docProps/', '[Content_Types]')):
                continue
            if '/_rels/' in name or name.endswith('.rels'): continue
            try:
                root = etree.fromstring(z.read(name), parser=etree.XMLParser(resolve_entities=False, huge_tree=False))
            except etree.XMLSyntaxError:
                missing.append((name, '[part could not be parsed]')); continue
            # every text element, whatever its namespace: <t> in Word, drawings, shared strings; <text> in modern
            # threaded comments; and any element text in a part the reader does not know
            texts = [norm(el.text) for el in root.iter() if isinstance(el.tag, str) and etree.QName(el).localname in ('t', 'text')
                     and el.text and el.text.strip()]
            if kind == 'xlsx':
                hf = {'oddHeader', 'oddFooter', 'evenHeader', 'evenFooter', 'firstHeader', 'firstFooter'}
                for el in root.iter():
                    if isinstance(el.tag, str) and etree.QName(el).localname in hf and el.text:
                        texts.append(norm(re.sub(r'&"[^"]*"|&\d+|&[A-Za-z]', ' ', el.text)))
            for t in texts:
                if t and t not in emitted: missing.append((name, t))
            if '/charts/' in name:
                # chart caches: series names and categories always; values too, except in Excel (drawn from cells)
                for v in root.iter(C_NS + 'v'):
                    t = (v.text or '').strip()
                    if not t: continue
                    if re.fullmatch(r'-?[\d.]+(?:E[-+]?\d+)?', t, re.I):
                        if kind != 'xlsx' and re.sub(r'[,%\s]', '', show(float(t))) not in numbers: missing.append((name, t))
                    elif norm(t) not in emitted:
                        missing.append((name, norm(t)))
    return missing


def decode(data):
    for enc in ('utf-8-sig', 'utf-16', 'cp1252'):
        try:
            text = data.decode(enc)
            if enc == 'utf-16' and not data[:2] in (b'\xff\xfe', b'\xfe\xff'): continue
            return text, enc
        except UnicodeDecodeError:
            continue
    return data.decode('latin-1'), 'latin-1'


def html_text(text):
    text = re.sub(r'(?is)<(script|style)\b.*?</\1>', ' ', text)
    text = re.sub(r'(?i)<br\s*/?>|</(p|div|li|tr|h\d)>', '\n', text)
    text = re.sub(r'(?i)</t[dh]>', ' | ', text)
    return html.unescape(re.sub(r'<[^>]+>', ' ', text))


def read_text(path, b, filename):
    data = path.read_bytes()
    text, enc = decode(data)
    b.pages.append({'page': 1, 'name': 'text', 'state': 'visible'})
    low = (filename or '').lower()
    if low.endswith(('.csv', '.tsv')) or (not low.endswith(('.txt', '.md', '.html', '.htm')) and _looks_tabular(text)):
        try:
            dialect = csv.excel_tab if low.endswith('.tsv') else csv.Sniffer().sniff(text[:4096], delimiters=',;\t|')
        except csv.Error:
            dialect = csv.excel
        grid = [[(c.strip() or None) for c in row] for row in csv.reader(io.StringIO(text), dialect)]
        b.table(1, 'rows', 't01', filename, grid, f'value read from the delimited text file ({enc})',
                lambda r, c: f'row {r + 1}, column {c + 1}')
        return
    if low.endswith(('.html', '.htm')) or re.search(r'(?i)<html|<body|<table', text[:2000]):
        text = html_text(text)
    lines = [ln.strip() for ln in text.splitlines()]
    paras, cur = [], []
    for ln in lines + ['']:
        if ln: cur.append(ln)
        elif cur: paras.append(' '.join(cur)); cur = []
    items = [(b.unit(f'x_p{k + 1}'), p, False) for k, p in enumerate(paras)]
    b.text_chunks(1, 'text', items)


def _looks_tabular(text):
    rows = [r for r in text.splitlines()[:50] if r.strip()]
    if len(rows) < 2: return False
    for sep in (',', ';', '\t', '|'):
        counts = {r.count(sep) for r in rows}
        if len(counts) == 1 and min(counts) >= 1: return True
    return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--run', required=True); ap.add_argument('--document-name', required=True)
    ap.add_argument('--kind', required=True, choices=('xlsx', 'docx', 'pptx', 'text')); ap.add_argument('--filename', default='')
    a = ap.parse_args()
    run = Path(a.run); out = run / 'stageC'; out.mkdir(parents=True, exist_ok=True)
    src = next((run / 'admitted').glob('source.*'))
    receipt = {'stage': 'o1_office', 'kind': a.kind, 'source': src.name, 'source_sha256': hashlib.sha256(src.read_bytes()).hexdigest()}
    b = Builder(a.document_name, {'xlsx': 'spreadsheet', 'docx': 'Word', 'pptx': 'PowerPoint', 'text': 'text'}[a.kind])
    try:
        if a.kind in ('xlsx', 'docx', 'pptx'):
            problem = archive_guard(src.read_bytes())
            if problem: raise ValueError(problem)
        from source_loaders import NativeLoader
        native=NativeLoader(src,a.kind,a.filename,b).load()
        b.chunks=[dict(d.metadata,text=d.page_content) for d in native]
    except ImportError as error:
        receipt.update(status='unavailable', reason=f'the reader library is not installed ({error.name}); install the stage B/C requirements')
        (run / 'receipts/o1_office.json').write_text(json.dumps(receipt, indent=1)); sys.exit(4)
    except Exception as error:
        receipt.update(status='failed', reason=f'the file could not be read as {a.kind}: {type(error).__name__}: {error}'[:500])
        (run / 'receipts/o1_office.json').write_text(json.dumps(receipt, indent=1)); sys.exit(3)
    unplaced = sweep(src, a.kind, b.chunks) if a.kind in ('xlsx', 'docx', 'pptx') else []
    by_part = {}
    for part, text in unplaced: by_part.setdefault(part, []).append(text)
    for part, texts in by_part.items():
        items = [(b.unit(f'other_{part}_{k}'), t, False) for k, t in enumerate(dict.fromkeys(texts))]
        b.text_chunks(None if a.kind == 'docx' else (b.pages[0]['page'] if b.pages else None),
                      f'other text in the file ({part}), not placed in a table or section', items, 'other text in the file')
    if by_part:
        b.not_read.append({'what': f"{len(unplaced)} item(s) in {', '.join(by_part)} were not placed by the reader's structure",
                           'why': 'found by the independent sweep of the file; stored as other text in the file, without row, column or chart position'})
    (run/'manifest/native_units.json').write_text(json.dumps(b.units))
    covered = {u for c in b.chunks for u in c['source_units']}
    missing = [u for u in b.units if u not in covered]
    with (out / 'chunks.jsonl').open('w') as fh:
        from answer_graph.references import index_chunk
        for c in b.chunks: fh.write(json.dumps(index_chunk(c), ensure_ascii=False) + '\n')
    with (out / 'cells_labeled.jsonl').open('w') as fh:
        for c in b.cells: fh.write(json.dumps(c, ensure_ascii=False) + '\n')
    summary = {'chunks': len(b.chunks), 'cells': len(b.cells), 'units_total': len(b.units), 'units_missing': len(missing)}
    (out / 'chunk_summary.json').write_text(json.dumps(summary, indent=1))
    with (run / 'manifest/pages.csv').open('w', newline='') as fh:
        w = csv.writer(fh); w.writerow(['page', 'status', 'rotation_applied', 'orientation_flag', 'name', 'state'])
        for p in b.pages:
            if p['page'] is not None: w.writerow([p['page'], 'native', 0, '', p['name'], p['state']])
    receipt.update(status='ok' if not missing else 'failed', chunks=len(b.chunks), cells=len(b.cells), units=len(b.units),
                   swept_unplaced=[{'part': p, 'items': len(t)} for p, t in by_part.items()],
                   units_missing=missing, pages=b.pages, not_read=b.not_read,
                   reason=None if not missing else f'{len(missing)} source units did not reach a chunk')
    (run / 'receipts/o1_office.json').write_text(json.dumps(receipt, indent=1))
    print(json.dumps({k: receipt[k] for k in ('status', 'chunks', 'cells', 'units')}))
    sys.exit(0 if not missing else 1)


if __name__ == '__main__':
    main()
