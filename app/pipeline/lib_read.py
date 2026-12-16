"""Reader adapters and layout-independent text comparison."""
import difflib, html, json, os, re
from collections import Counter, defaultdict
from html.parser import HTMLParser
from pathlib import Path

NIL = {"–", "-", "—", "", "nil"}
TEXT_KINDS = {"field", "heading", "paragraph", "text", "legend", "chart_label", "caption", "page_furniture"}
LABEL_KINDS = {"table_header", "row_label", "table_text"}


# ---------------------------------------------------------------- normalisers
def norm_text(s):
    s = html.unescape(str(s or ""))
    s = s.replace("‘", "'").replace("’", "'").replace("“", '"').replace("”", '"')
    s = s.replace("–", "-").replace("—", "-").replace(" ", " ")
    s = re.sub(r"<sup>.*?</sup>|\[superscript \d+\]", "", s)
    s = re.sub(r"\\(?:underline|text|textbf|mathrm)\{([^{}]*)\}", r"\1", s)
    s = re.sub(r"\\(?:underline|text|textbf|mathrm)\{([^{}]*)\}", r"\1", s)
    s = re.sub(r"\$\s*\^\{+\d+\}+\s*\$", "", s)          # $ ^{{73}} $ superscript markers
    s = s.replace("$", " ").replace("/ ", "/")
    s = re.sub(r"<[^>]+>", " ", s)
    s = re.sub(r"[*_#`]", "", s)
    return re.sub(r"\s+", " ", s).strip()


def source_text(s):
    """Whitespace normalization only. Never delete source symbols or inequalities."""
    return re.sub(r"\s+", " ", str(s) if s is not None else "").strip()


def comparison_text(s):
    """Ignore layout-only list/footnote markers when comparing readers, not in stored text."""
    s = re.sub(r"(?m)^\s*[•●▪]\s*", "", str(s or ''))
    s = re.sub(r"\$\s*\^\{+\*\}+\s*\$", "", s)
    return s.strip()


def header_tokens(s):
    # Plain superscript note numbers after a closing parenthesis are reader
    # formatting, not a different year/entity. Raw headers remain untouched.
    return toks(re.sub(r"(?<=\))\d{1,3}\b", "", str(s or '')))


def norm_cell(s):
    s = source_text(s).replace(" ", "").replace("−", "-").replace("–", "-").replace("—", "-")
    return "-" if s in {"-", "", "nil"} else s


def words(s):
    return [w.lower().strip(".,;:()") for w in norm_text(s).split() if w.strip(".,;:()-")]


def wer(ref, hyp):
    r, h = words(ref), words(hyp)
    if not r:
        return 0.0 if not h else 1.0
    sm = difflib.SequenceMatcher(None, r, h, autojunk=False)
    errs = 0
    for op, a1, a2, b1, b2 in sm.get_opcodes():
        if op != "equal":
            errs += max(a2 - a1, b2 - b1)
    return errs / len(r)


def toks(s):
    return set(w for w in words(s) if w not in {"&", "and", "of", "the", ">"})


def sim(a, b):
    return difflib.SequenceMatcher(None, norm_text(a).lower(), norm_text(b).lower()).ratio()


# ---------------------------------------------------------------- HTML tables
class _TP(HTMLParser):
    def __init__(self):
        super().__init__(); self.tables = []; self._t = None; self._r = None; self._c = None
    def handle_starttag(self, tag, a):
        a = dict(a)
        if tag == "table": self._t = []
        elif tag == "tr" and self._t is not None: self._r = []
        elif tag in ("td", "th") and self._r is not None:
            self._c = {"text": "", "header": tag == "th", "rs": int(a.get("rowspan", 1) or 1), "cs": int(a.get("colspan", 1) or 1)}
        elif tag == "br" and self._c is not None: self._c["text"] += " "
    def handle_endtag(self, tag):
        if tag in ("td", "th") and self._c is not None: self._r.append(self._c); self._c = None
        elif tag == "tr" and self._r is not None: self._t.append(self._r); self._r = None
        elif tag == "table" and self._t is not None: self.tables.append(self._t); self._t = None
    def handle_data(self, d):
        if self._c is not None: self._c["text"] += d


def html_tables(s):
    p = _TP(); p.feed(s); out = []
    for rows in p.tables:
        grid = {}
        for ri, row in enumerate(rows):
            ci = 0
            for cell in row:
                while (ri, ci) in grid: ci += 1
                for dr in range(cell["rs"]):
                    for dc in range(cell["cs"]):
                        grid[(ri + dr, ci + dc)] = cell["text"].strip() if (dr, dc) == (0, 0) or dr == 0 else ""
                        if dr == 0 and dc > 0: grid[(ri, ci + dc)] = cell["text"].strip()  # colspan header repeats
                ci += cell["cs"]
        if not grid: continue
        nr = max(r for r, _ in grid) + 1; nc = max(c for _, c in grid) + 1
        G = [[grid.get((r, c), "") for c in range(nc)] for r in range(nr)]
        out.append(grid_to_table(G, [all(c["header"] for c in row) for row in rows]))
    return out


def md_tables(s):
    out, cur = [], []
    for line in s.splitlines() + [""]:
        if line.strip().startswith("|"):
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            if not all(re.fullmatch(r":?-{2,}:?", c) for c in cells if c): cur.append(cells)
        elif cur:
            w = max(len(r) for r in cur); out.append(grid_to_table([r + [""] * (w - len(r)) for r in cur])); cur = []
    return out


def is_num(s):
    from financial_numbers import numeric_value
    return numeric_value(source_text(s)) is not None


def _is_section_row(r):
    """Text only in col 0, or one text repeated across every filled cell (a full-width colspan heading)."""
    vals = [source_text(c) for c in r]
    filled = [v for v in vals if v]
    if not filled or not vals[0]: return False
    return not any(vals[1:]) or (len(set(filled)) == 1 and not is_num(filled[0]))

def grid_to_table(G, header_rows=None):
    """Leading rows with no numeric cell (outside col 0) are header rows, but a row with text only in
    col 0 (a section heading such as 'Voted expenditure') ends the header."""
    h = 0
    # Explicit <th> is authoritative. For legacy all-td tables, only short,
    # recognisable column labels qualify; prose rows must remain body content.
    def header(row):
        vals = [source_text(c) for c in row if source_text(c)]
        return (bool(vals) and all(len(v.split()) <= 12 for v in vals)
                and not any(re.search(r"[.!?]$", v) for v in vals)
                and any(re.search(r"(?i)year|20\d\d|total|note|group|core|amount|£|unit|description", v) for v in vals))
    while h < len(G) - 1:
        explicit = header_rows is not None and h < len(header_rows) and header_rows[h]
        if not explicit and (any(is_num(c) and not re.fullmatch(r"20\d\d", source_text(c)) for c in G[h][1:] if c)
                             or _is_section_row(G[h]) or not header(G[h])): break
        h += 1
    ncol = len(G[0])
    paths = []
    for c in range(ncol):
        parts = []
        for r in range(h):
            t = source_text(G[r][c])
            if t and (not parts or parts[-1] != t): parts.append(t)
        paths.append(" > ".join(parts))
    mode=os.getenv('PIPELINE_ROW_LABELS','auto')
    if mode not in ('auto','first','second'):
        raise ValueError('Expected PIPELINE_ROW_LABELS=auto, first or second')
    if mode=='second' and ncol<2:raise ValueError('Table has no second label column')
    def label_of(r):
        c0 = source_text(r[0]); c1 = source_text(r[1]) if len(r) > 1 else ""
        if mode=='first':return c0,None
        if mode=='second':
            if not c1 or is_num(c1):raise ValueError('Second column is not a row label')
            return c1,c0 or None
        # a short code (e.g. 'O', 'A1') or empty first cell followed by a text cell: the text cell is the row name
        if (not c0 or re.fullmatch(r"[A-Z]\d?", c0)) and sum(ch.isalpha() for ch in c1) >= 3 and not is_num(c1):
            return c1, c0
        return c0, None
    rows = []
    body = G[h:]
    # Two leading text columns (group | item), e.g. 'Tonnes CO2e' spanning rows: use the item column as the row name.
    two_text = (mode=='auto' and len(body) >= 3 and sum(1 for r in body if len(r) > 1 and source_text(r[1]) and not is_num(r[1])) >= 0.6 * len(body)
                and sum(1 for r in body if not source_text(r[0])) >= 0.4 * len(body))   # col 0 is a sparse group label
    for r in body:
        lab, code = label_of(r)
        if two_text and source_text(r[1]) and not is_num(r[1]) and code is None:
            lab, code = source_text(r[1]), source_text(r[0]) or None
        rows.append({"label": lab, "code": code, "cells": [source_text(x) for x in r]})
    return {"columns": paths, "rows": rows,
            "layout": dict(label_mode=mode, confidence='heuristic' if mode=='auto' else 'configured',
                           sparse_group=two_text,header_rows=h)}


# ---------------------------------------------------------------- adapters
def uncertain_cell(data, table, cell):
    if table.get('uncertain') or cell.get('uncertain') or cell.get('raw') is None:
        return True
    ids = {str(x) for x in (table.get('block_id'), cell.get('id'), cell.get('cell_id')) if x is not None}
    block, row, col = table.get('block_id'), cell.get('row_id'), cell.get('col_id')
    if block is not None and row is not None and col is not None:
        ids.update(sep.join(map(str, (block, row, col))) for sep in ('/', '.', ':'))
    for flag in data.get('uncertain', []):
        if not isinstance(flag, dict): continue
        if flag.get('where') is not None and str(flag['where']) in ids: return True
        if (row is not None and col is not None and flag.get('row_id') == row and flag.get('col_id') == col
                and (flag.get('block_id') is None or flag['block_id'] == block)): return True
    return False


def claude_adapter(d):
    text = [b.get("text", "") for b in d.get("blocks", []) if b.get("text")] + [str(d.get("printed_page_number") or "")]
    tables = []
    for t in d.get("tables", []):
        cols = [c.get("col_id") for c in t.get("columns", [])]
        paths = [" > ".join(c.get("header_path") or []) for c in t.get("columns", [])]
        cell = {(c.get("row_id"), c.get("col_id")): c.get("raw", "") for c in t.get("cells", [])}
        rows = []
        for r in t.get("rows", []):
            rows.append({"label": source_text(r.get("label", "")), "note": r.get("note_ref"),
                         "uncertain": [False] + [next((uncertain_cell(d, t, x) for x in t.get("cells", []) if x.get("row_id") == r.get("row_id") and x.get("col_id") == c), True) for c in cols],
                         "cells": [source_text(r.get("label", ""))] + [source_text(cell.get((r.get("row_id"), c), "")) for c in cols]})
        tables.append({"columns": [t.get("stub_header") or ""] + paths, "rows": rows, "title": t.get("title")})
        text += [t.get("title") or "", t.get("stub_header") or "", t.get("unit_text") or ""]
        text += [" ".join(paths)] + [r["label"] for r in rows] + [str(r.get("note_ref") or "") for r in t.get("rows", [])]
        text += [" ".join(r["cells"]) for r in rows]   # every cell, so note/text columns are searchable
    figs = []
    for f in d.get("figures", []):
        text.append(f.get("title") or "")
        for p in f.get("datapoints", []):
            figs.append((source_text(p.get("label", "")), source_text(p.get("raw_value", ""))))
            text.append(f"{p.get('label','')} {p.get('raw_value','')} {p.get('series') or ''}")
    return {"text": "\n".join(text), "tables": tables, "figures": figs, "n_blocks": len(d.get("blocks", []))}


def figure_records(data):
    """Keep chart identity, period/series and uncertainty with each printed value."""
    return [{'label': source_text(d.get('label')), 'value': source_text(d.get('raw_value')),
             'series': source_text(d.get('series')), 'figure_title': source_text(f.get('title')),
             'figure_block': f.get('block_id'), 'figure_index': index, 'uncertain': bool(d.get('uncertain')) or d.get('raw_value') is None
                 or any(isinstance(u, dict) and u.get('where') == f.get('block_id') for u in data.get('uncertain', []))}
            for index, f in enumerate(data.get('figures', [])) for d in f.get('datapoints', [])]


def figure_key(point):
    return source_text(point.get('figure_title')).casefold()


def same_datapoint(a, b, aligned=False):
    return ((aligned or bool(figure_key(a)) and figure_key(a) == figure_key(b))
            and sim(a['label'], b['label']) > 0.8 and norm_cell(a['value']) == norm_cell(b['value'])
            and source_text(a.get('series')).lower() == source_text(b.get('series')).lower()
            and not a.get('uncertain') and not b.get('uncertain'))


def align_figures(a, b):
    """One-to-one chart identity; prefix variants also require spatial agreement."""
    norm = lambda s: ' '.join(re.findall(r'\w+', source_text(s).casefold()))
    def variants(data, title):
        full = norm(title); result = {full} if full else set()
        for block in data.get('blocks', []):
            prefix = norm(block.get('text'))
            if block.get('type') in ('title', 'header') and prefix and full.startswith(prefix + ' '):
                rest = full[len(prefix)+1:]
                if len(rest.split()) >= 3: result.add(rest)
        return result
    def box(data, figure):
        blocks = [x for x in data.get('blocks', []) if x.get('id') == figure.get('block_id') and x.get('type') == 'figure']
        v = blocks[0].get('bbox') if len(blocks) == 1 else None
        if not isinstance(v, list) or len(v) != 4 or not all(isinstance(x, (int, float)) for x in v): return None
        return v if 0 <= v[0] < v[2] <= 1000 and 0 <= v[1] < v[3] <= 1000 else None
    def overlaps(x, y):
        if x is None or y is None: return False
        area = lambda v: (v[2]-v[0])*(v[3]-v[1])
        intersection = max(0,min(x[2],y[2])-max(x[0],y[0])) * max(0,min(x[3],y[3])-max(x[1],y[1]))
        return intersection / (area(x)+area(y)-intersection) >= 0.6
    fa, fb = a.get('figures', []), b.get('figures', [])
    pairs = []
    for i, x in enumerate(fa):
        for j, y in enumerate(fb):
            exact = source_text(x.get('title')).casefold()
            exact = bool(exact) and exact == source_text(y.get('title')).casefold()
            variant = (a.get('page_orientation_seen') == b.get('page_orientation_seen')
                       and bool(variants(a, x.get('title')) & variants(b, y.get('title')))
                       and overlaps(box(a,x),box(b,y)))
            if exact or variant: pairs.append((i,j))
    return {i:j for i,j in pairs if sum(x == i for x,y in pairs) == 1 and sum(y == j for x,y in pairs) == 1}


def paddle_adapter(d):
    blocks = []
    def walk(x):
        if isinstance(x, dict):
            if "block_content" in x and ("block_label" in x or "label" in x): blocks.append(x)
            for v in x.values(): walk(v)
        elif isinstance(x, list):
            for v in x: walk(v)
    walk(d)
    text, tables = [], []
    for b in blocks:
        c = str(b.get("block_content", ""))
        if "<table" in c: tables += html_tables(c); text.append(source_text(c))
        else: text.append(c)
    return {"text": "\n".join(text), "tables": tables, "figures": [], "n_blocks": len(blocks)}


GEN_RE = re.compile(r'<(p|div)[^>]*class="img-(?:desc|alt)"[^>]*>.*?</\1>', re.S)
def markup_adapter(s):
    n_gen = len(GEN_RE.findall(s))
    s = GEN_RE.sub(" ", s)
    s = re.sub(r'\salt="[^"]*"', "", s)          # generated alt text is not page content
    tables = html_tables(s) + md_tables(s)
    return {"text": norm_text(s), "tables": tables, "figures": [], "n_blocks": len([l for l in s.splitlines() if l.strip()]), "generated_descriptions": n_gen}


def best_wer(ref, hyp_text):
    """Lowest word error rate of ref against any window of the hypothesis text."""
    r = words(ref); h = words(hyp_text)
    if not r: return 0.0
    n = len(r); best = 1.0
    sm = difflib.SequenceMatcher(None, h, r, autojunk=False)
    starts = set()
    for blk in sm.get_matching_blocks():
        if blk.size: starts.add(max(0, blk.a - blk.b))
    for s in starts or {0}:
        for span in (n - 2, n, n + 2):
            win = " ".join(h[s:s + max(1, span)])
            best = min(best, wer(ref, win))
            if best == 0: return 0.0
    return best


if __name__ == '__main__':
    from legacy_bakeoff import main
    main()
