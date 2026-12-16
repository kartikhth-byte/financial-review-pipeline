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

from lib_read import norm_text, norm_cell, words, wer, toks, sim, claude_adapter, paddle_adapter, markup_adapter, best_wer, NIL
PAGES = [7, 11, 49, 109, 129, 143, 144, 247, 254]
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
