#!/usr/bin/env python3
"""Score OCR / vision-reader outputs against the verified gold set.

Usage:
  python score.py --gold gold.json --raw /path/to/bakeoff/raw --out results/

Reads raw outputs laid out as in OCR_Bakeoff_Brief.md:
  raw/<model>/p{NNN}.json        Claude schema (opus/sonnet) or PaddleOCR JSON
  raw/<model>/p{NNN}.raw.txt     Claude raw response (used if .json missing)
  raw/<model>/p{NNN}.md|.html    Markdown/HTML output (Chandra, Paddle markdown)
  page 109 also as p109_raw.*    (un-rotated input variant)

Never edits inputs. Writes results/summary.csv, results/errors.csv, results/report.md.
"""
import argparse, csv, difflib, html, json, re, sys
from collections import Counter, defaultdict
from html.parser import HTMLParser
from pathlib import Path

PAGES = [7, 11, 49, 109, 129, 143, 144, 247, 254]
NIL = {"–", "-", "—", "", "nil"}
TEXT_KINDS = {"heading", "paragraph", "text", "legend", "chart_label", "caption", "page_furniture"}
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


def norm_cell(s):
    s = norm_text(s).replace(" ", "")
    s = re.sub(r"^\$+|\$+$", "", s)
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
            self._c = {"text": "", "rs": int(a.get("rowspan", 1) or 1), "cs": int(a.get("colspan", 1) or 1)}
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
        out.append(grid_to_table(G))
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
    return bool(re.fullmatch(r"\(?[£$]?[\d,]+(\.\d+)?(bn|m|%)?\)?|[–—-]", norm_text(s).replace(" ", "")))


def _is_section_row(r):
    """Text only in col 0, or one text repeated across every filled cell (a full-width colspan heading)."""
    vals = [norm_text(c) for c in r]
    filled = [v for v in vals if v]
    if not filled or not vals[0]: return False
    return not any(vals[1:]) or (len(set(filled)) == 1 and not is_num(filled[0]))

def grid_to_table(G):
    """Leading rows with no numeric cell (outside col 0) are header rows, but a row with text only in
    col 0 (a section heading such as 'Voted expenditure') ends the header."""
    h = 0
    while h < len(G) - 1 and not any(is_num(c) for c in G[h][1:] if c) and not _is_section_row(G[h]): h += 1
    ncol = len(G[0])
    paths = []
    for c in range(ncol):
        parts = []
        for r in range(h):
            t = norm_text(G[r][c])
            if t and (not parts or parts[-1] != t): parts.append(t)
        paths.append(" > ".join(parts))
    def label_of(r):
        c0 = norm_text(r[0]); c1 = norm_text(r[1]) if len(r) > 1 else ""
        # a short code (e.g. 'O', 'A1') or empty first cell followed by a text cell: the text cell is the row name
        if (len(c0) <= 3 and not is_num(c0)) and sum(ch.isalpha() for ch in c1) >= 3 and not is_num(c1):
            return c1, c0
        return c0, None
    rows = []
    body = G[h:]
    # Two leading text columns (group | item), e.g. 'Tonnes CO2e' spanning rows: use the item column as the row name.
    two_text = (len(body) >= 3 and sum(1 for r in body if len(r) > 1 and norm_text(r[1]) and not is_num(r[1])) >= 0.6 * len(body)
                and sum(1 for r in body if not norm_text(r[0])) >= 0.4 * len(body))   # col 0 is a sparse group label
    for r in body:
        lab, code = label_of(r)
        if two_text and norm_text(r[1]) and not is_num(r[1]) and code is None:
            lab, code = norm_text(r[1]), norm_text(r[0]) or None
        rows.append({"label": lab, "code": code, "cells": [norm_text(x) for x in r]})
    return {"columns": paths, "rows": rows}


# ---------------------------------------------------------------- adapters
def claude_adapter(d):
    text = [b.get("text", "") for b in d.get("blocks", []) if b.get("text")] + [str(d.get("printed_page_number") or "")]
    tables = []
    for t in d.get("tables", []):
        cols = [c.get("col_id") for c in t.get("columns", [])]
        paths = [" > ".join(c.get("header_path") or []) for c in t.get("columns", [])]
        cell = {(c.get("row_id"), c.get("col_id")): c.get("raw", "") for c in t.get("cells", [])}
        rows = []
        for r in t.get("rows", []):
            rows.append({"label": norm_text(r.get("label", "")), "note": r.get("note_ref"),
                         "cells": [norm_text(r.get("label", ""))] + [norm_text(cell.get((r.get("row_id"), c), "")) for c in cols]})
        tables.append({"columns": [t.get("stub_header") or ""] + paths, "rows": rows, "title": t.get("title")})
        text += [t.get("title") or "", t.get("stub_header") or "", t.get("unit_text") or ""]
        text += [" ".join(paths)] + [r["label"] for r in rows] + [str(r.get("note_ref") or "") for r in t.get("rows", [])]
        text += [" ".join(r["cells"]) for r in rows]   # every cell, so note/text columns are searchable
    figs = []
    for f in d.get("figures", []):
        text.append(f.get("title") or "")
        for p in f.get("datapoints", []):
            figs.append((norm_text(p.get("label", "")), norm_text(p.get("raw_value", ""))))
            text.append(f"{p.get('label','')} {p.get('raw_value','')} {p.get('series') or ''}")
    return {"text": "\n".join(text), "tables": tables, "figures": figs, "n_blocks": len(d.get("blocks", []))}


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
        if "<table" in c: tables += html_tables(c); text.append(norm_text(c))
        else: text.append(c)
    return {"text": "\n".join(text), "tables": tables, "figures": [], "n_blocks": len(blocks)}


GEN_RE = re.compile(r'<(p|div)[^>]*class="img-(?:desc|alt)"[^>]*>.*?</\1>', re.S)
def markup_adapter(s):
    n_gen = len(GEN_RE.findall(s))
    s = GEN_RE.sub(" ", s)
    s = re.sub(r'\salt="[^"]*"', "", s)          # generated alt text is not page content
    tables = html_tables(s) + md_tables(s)
    return {"text": norm_text(s), "tables": tables, "figures": [], "n_blocks": len([l for l in s.splitlines() if l.strip()]), "generated_descriptions": n_gen}


def load_output(mdir, stem):
    """Returns (normalised output, source file, status)."""
    j = mdir / f"{stem}.json"
    if j.exists():
        try:
            d = json.loads(j.read_text())
            if isinstance(d, dict) and ("blocks" in d or "tables" in d): return claude_adapter(d), j.name, "ok"
            return paddle_adapter(d), j.name, "ok"
        except Exception as e:
            pass
    raw = mdir / f"{stem}.raw.txt"
    if raw.exists():
        s = raw.read_text()
        m = re.search(r"\{.*\}", s, re.S)
        if m:
            try: return claude_adapter(json.loads(m.group(0))), raw.name, "ok_from_raw"
            except Exception: return markup_adapter(s), raw.name, "parse_fail_scored_as_text"
        return markup_adapter(s), raw.name, "parse_fail_scored_as_text"
    for ext in ("md", "html", "mmd", "txt"):
        f = mdir / f"{stem}.{ext}"
        if f.exists(): return markup_adapter(f.read_text()), f.name, "ok"
    return None, None, "missing_output"


# ---------------------------------------------------------------- gold indexing
def gold_cells(gold):
    """For each table_cell fact, find its row label, occurrence index and column header."""
    F = {f["fact_id"]: f for f in gold["facts"]}
    out = []
    for f in gold["facts"]:
        if f["kind"] != "table_cell": continue
        fid = f["fact_id"]; m = re.match(r"(P\d+(?:-[A-Z]+)?)-R(\d+)-(C\d+|AMT|NOTE)$", fid)
        if not m: continue
        pre, r, c = m.groups()
        if pre == "P49":
            rl = F[f"P49-R{int(r)}-TYPE"]["raw"]; hdr = F["P49-HDR-C3" if c == "AMT" else "P49-HDR-C4"]["raw"]
        else:
            lab = F.get(f"{pre}-R{r}-LABEL") or F.get(f"{pre}-R{int(r)}-LABEL")
            hd = F.get(f"{pre}-HDR-{c}")
            if not lab or not hd: continue
            rl, hdr = lab["raw"], hd["raw"]
        out.append(dict(f, row_label=rl, header=hdr, group=pre))
    # occurrence index of repeated row labels within a table group
    seen = defaultdict(int); order = {}
    for g in sorted({(x["group"], x["fact_id"].split("-C")[0].split("-AMT")[0].split("-NOTE")[0], x["row_label"]) for x in out}, key=lambda t: t[1]):
        grp, rowkey, rl = g; key = (grp, norm_text(rl).lower())
        order[rowkey] = seen[key]; seen[key] += 1
    for x in out:
        x["occ"] = order[x["fact_id"].split("-C")[0].split("-AMT")[0].split("-NOTE")[0]]
    return out


def find_cell(out, g):
    """Locate the candidate cell for a gold cell by row label (nth occurrence) and best header match."""
    best = None
    want_rl = norm_text(g["row_label"]).lower()
    gh = toks(g["header"])
    for ti, t in enumerate(out["tables"]):
        exact = [ri for ri, r in enumerate(t["rows"]) if norm_text(r["label"]).lower() == want_rl]
        # exact label match first; fuzzy (>=0.92, best-scoring only) only if the reader produced no exact match
        if exact: hits = exact
        else:
            sc = [(sim(r["label"], g["row_label"]), ri) for ri, r in enumerate(t["rows"])]
            top = max([x for x, _ in sc], default=0)
            hits = [ri for x, ri in sc if x >= 0.92 and x == top]
        if len(hits) <= g["occ"]: continue
        ri = hits[g["occ"]]
        for ci, path in enumerate(t["columns"]):
            if ci == 0: continue
            ct = toks(path)
            score = len(gh & ct) / max(1, len(gh | ct))
            neg = {"core", "group", "trust"} & (ct - gh) & {"core", "group"}  # wrong scope present
            score -= 0.5 * bool(neg)
            if best is None or score > best[0]:
                best = (score, ti, ri, ci)
    if not best or best[0] < 0.34: return None
    _, ti, ri, ci = best
    row = out["tables"][ti]["rows"][ri]
    return {"value": row["cells"][ci] if ci < len(row["cells"]) else "", "row": row["cells"], "table": ti, "col": ci}


# ---------------------------------------------------------------- scoring
def score_page(gold, gcells, page, out):
    res = []
    facts = [f for f in gold["facts"] if f["page"] == page]
    if out is None:
        for f in facts: res.append((f, "missing_output", "", 1.0))
        return res
    page_text = out["text"]
    for g in [c for c in gcells if c["page"] == page]:
        hit = find_cell(out, g)
        if hit is None:
            res.append((g, "cell_not_located", "", 1.0)); continue
        got, exp = norm_cell(hit["value"]), norm_cell(g["raw"])
        if got == exp: res.append((g, "correct", hit["value"], 0.0))
        elif exp in [norm_cell(x) for x in hit["row"]]: res.append((g, "wrong_column", hit["value"], 1.0))
        elif got.strip("()") == exp.strip("()") and got != exp: res.append((g, "sign_error", hit["value"], 1.0))
        else: res.append((g, "wrong_value", hit["value"], 1.0))
    for f in facts:
        k = f["kind"]
        if k == "table_cell": continue
        if f["fact_id"] == "P11-EMPTY":
            extra = [w for w in words(page_text) if w not in {"10"}]
            res.append((f, "correct" if not extra else "invented_content", " ".join(extra)[:120], 0.0 if not extra else 1.0)); continue
        if k in ("chart_datapoint", "infographic_datapoint"):
            lab = re.sub(r"^Figure 2 \| | \|.*$", "", f["label"]).split(" (")[0]
            if "TOTAL" in f["fact_id"]: lab = "HM Treasury Assets"
            def vtoks(v):
                out_ = []
                for t in re.findall(r"\(?[£$]?[\d][\d.,]*(?:bn|m|%)?\)?", norm_text(v)):
                    if t.startswith("(") and not t.endswith(")"): t = t[1:]
                    if t.endswith(")") and not t.startswith("("): t = t[:-1]
                    out_.append(norm_cell(t))
                return out_
            want = norm_cell(f["raw"])
            ok = any(sim(l, lab) > 0.7 and (norm_cell(v) == want or want in vtoks(v)) for l, v in out["figures"])
            if not ok:  # fall back: value appears within 120 chars after its label in the page text
                t = norm_text(page_text).lower(); v = norm_text(f["raw"]).lower()
                for m in re.finditer(re.escape(lab.lower().split(" | ")[0][:25]), t):
                    if v in t[max(0, m.start() - 60): m.end() + 120]: ok = True; break
                if not ok and k == "infographic_datapoint":
                    ok = v in t and any(w in t for w in words(f["label"])[:2])
            res.append((f, "correct" if ok else "value_or_pairing_missing", "", 0.0 if ok else 1.0)); continue
        if k == "structure":
            res.append((f, "not_scored_automatically", "", None)); continue
        ref = f["raw"]
        if k == "table_header" and " > " in ref:
            parts = [p for p in ref.replace(" [superscript 72]", "").replace(" [superscript 73]", "").split(" > ")]
            ok = all(norm_text(p).lower() in norm_text(page_text).lower() or wer(p, page_text) < 1 and best_wer(p, page_text) == 0 for p in parts)
            res.append((f, "correct" if ok else "text_missing_or_wrong", "", 0.0 if ok else 1.0)); continue
        w = best_wer(ref, page_text)
        res.append((f, "correct" if w == 0 else ("text_minor_errors" if w <= 0.1 else "text_missing_or_wrong"), "", w))
    return res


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


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--gold", required=True); ap.add_argument("--raw", required=True); ap.add_argument("--out", required=True)
    a = ap.parse_args()
    gold = json.loads(Path(a.gold).read_text()); gcells = gold_cells(gold)
    outdir = Path(a.out); outdir.mkdir(parents=True, exist_ok=True)
    rawdir = Path(a.raw)
    models = sorted(p.name for p in rawdir.iterdir() if p.is_dir())
    summary, errors = [], []
    for m in models:
        for page in PAGES + ["109_raw"]:
            stem = f"p{page:03d}" if isinstance(page, int) else "p109_raw"
            pnum = page if isinstance(page, int) else 109
            out, src, status = load_output(rawdir / m, stem)
            res = score_page(gold, gcells, pnum, out)
            c = Counter(r[1] for r in res)
            scored = [r for r in res if r[3] is not None]
            by_kind = defaultdict(lambda: [0, 0])
            for f, verdict, got, err in scored:
                by_kind[f["kind"]][1] += 1; by_kind[f["kind"]][0] += verdict == "correct"
            summary.append(dict(model=m, page=stem, file=src or "", load_status=status, items=len(scored),
                                correct=c["correct"], accuracy=round(c["correct"] / max(1, len(scored)), 4),
                                cells=f"{by_kind['table_cell'][0]}/{by_kind['table_cell'][1]}",
                                wrong_column=c["wrong_column"], sign_error=c["sign_error"], wrong_value=c["wrong_value"],
                                not_located=c["cell_not_located"], text_errors=c["text_missing_or_wrong"] + c["text_minor_errors"],
                                invented=c["invented_content"], generated_descriptions=(out or {}).get("generated_descriptions", 0)))
            for f, verdict, got, err in res:
                if verdict not in ("correct", "not_scored_automatically"):
                    errors.append(dict(model=m, page=stem, fact_id=f["fact_id"], kind=f["kind"], verdict=verdict,
                                       expected=f["raw"][:200], got=str(got)[:200], word_error_rate=err))
    with open(outdir / "summary.csv", "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(summary[0])); w.writeheader(); w.writerows(summary)
    with open(outdir / "errors.csv", "w", newline="") as fh:
        fields = ["model", "page", "fact_id", "kind", "verdict", "expected", "got", "word_error_rate"]
        w = csv.DictWriter(fh, fieldnames=fields); w.writeheader(); w.writerows(errors)
    # report
    lines = ["# Bake-off scores", "", "| Model | Items correct | Accuracy | Table cells | Wrong column | Sign errors | Invented |", "|---|---|---|---|---|---|---|"]
    for m in models:
        rows = [s for s in summary if s["model"] == m and s["page"] != "p109_raw"]
        it = sum(s["items"] for s in rows); co = sum(s["correct"] for s in rows)
        cc = [tuple(map(int, s["cells"].split("/"))) for s in rows]
        lines.append(f"| {m} | {co}/{it} | {co/max(1,it):.1%} | {sum(x for x,_ in cc)}/{sum(y for _,y in cc)} | "
                     f"{sum(s['wrong_column'] for s in rows)} | {sum(s['sign_error'] for s in rows)} | {sum(s['invented'] for s in rows)} |")
    lines += ["", "Page 109 un-rotated input (p109_raw) is scored separately in summary.csv.", "Every non-correct item is listed in errors.csv."]
    (outdir / "report.md").write_text("\n".join(lines))
    print("\n".join(lines))


if __name__ == "__main__":
    main()
