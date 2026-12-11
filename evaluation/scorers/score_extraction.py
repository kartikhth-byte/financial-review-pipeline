#!/usr/bin/env python3
"""Extraction accuracy of what the pipeline STORED, against the hand-verified gold set (9 pages, 668 scored facts).
  score_extraction.py --run <run folder> --gold gold_v1.json --out <dir>
Recall  = gold facts correctly present ÷ all gold facts (the existing scorer; missing and wrong both count against it).
Precision (numeric) = numbers stored for the gold pages that match a gold number on that page ÷ all numbers stored for those pages.
  Gold is a complete transcription of those pages, so a stored number with no gold counterpart is an extra (false positive).
Per-page and per-fact errors are written out. Covers the 9 gold pages only: it does not establish full-document accuracy."""
import argparse, collections, json, re, subprocess, sys
from pathlib import Path
ap = argparse.ArgumentParser(); ap.add_argument("--run", required=True); ap.add_argument("--gold", required=True); ap.add_argument("--out", required=True); a = ap.parse_args()
HERE = Path(__file__).parent; OUT = Path(a.out); OUT.mkdir(parents=True, exist_ok=True)
subprocess.run([sys.executable, str(HERE / "stored_to_pages.py"), a.run, str(OUT / "stored/raw/pipeline")], check=True, capture_output=True)
r = subprocess.run([sys.executable, str(Path(__file__).resolve().parent / "gold_scorer" / "score.py"), "--gold", a.gold, "--raw", str(OUT / "stored/raw"), "--out", str(OUT / "recall")], capture_output=True, text=True)
summ = list(__import__("csv").DictReader(open(OUT / "recall/summary.csv")))
rows_p = [x for x in summ if x.get("model") == "pipeline" and not x["page"].endswith("_raw")]
cells = [tuple(map(int, x["cells"].split("/"))) for x in rows_p if "/" in x["cells"]]
row = {"correct": sum(int(x["correct"]) for x in rows_p), "total": sum(int(x["items"]) for x in rows_p),
       "table_cells": f"{sum(c[0] for c in cells)}/{sum(c[1] for c in cells)}",
       "errors": {k: sum(int(x[k]) for x in rows_p) for k in ("wrong_column", "sign_error", "wrong_value", "not_located", "text_errors", "invented")}}
G = json.loads(Path(a.gold).read_text())["facts"]; pages = sorted({f["page"] for f in G})
NUM = re.compile(r"\(?-?£?\d[\d,]*\.?\d*%?\)?(?:bn)?")
def norm(t):
    t = t.replace(",", "").replace("£", "").replace("bn", "").replace("%", "")
    neg = t.startswith("(") and t.endswith(")"); t = t.strip("()")
    try: return (-1 if neg else 1) * float(t)
    except ValueError: return None
gold_nums = collections.defaultdict(collections.Counter)
for f in G:
    for t in NUM.findall(str(f.get("raw") or "") + " " + str(f.get("label") or "")):
        v = norm(t)
        if v is not None: gold_nums[f["page"]][abs(v)] += 1
jl = lambda p: [json.loads(l) for l in open(p)]
stored = collections.defaultdict(collections.Counter)
for c in jl(Path(a.run) / "stageC/cells_labeled.jsonl"):
    if c["page"] in gold_nums:
        v = norm(str(c["value"] or ""))
        if v is not None: stored[c["page"]][abs(v)] += 1
for c in jl(Path(a.run) / "stageC/chunks.jsonl"):
    if c.get("page") in gold_nums and c["kind"] != "table_row":       # table rows are counted from the cells above
        body = re.sub(r"^\[[^\]\n]*\]\n", "", c["text"])               # drop the chunk's own metadata header
        body = re.sub(r"\((?:pipeline )?check: [^)]*\)", "", body)                    # and the pipeline's own agreement notes
        for t in NUM.findall(body):
            v = norm(t)
            if v is not None: stored[c["page"]][abs(v)] += 1
per_page, tp, pred = [], 0, 0
for p in pages:
    s, g = stored[p], gold_nums[p]; m = sum((s & g).values()); n = sum(s.values())
    extras = sorted((s - g).elements())[:15]; tp += m; pred += n
    per_page.append({"page": p, "numbers_stored": n, "match_gold": m, "extras_not_in_gold": sum((s - g).values()), "extra_examples": extras})
prec = tp / pred if pred else None; rec = int(row["correct"]) / int(row["total"]) if "correct" in row else None
res = {"scope": "9 hand-verified gold pages; not a full-document claim", "gold_sha256": __import__("hashlib").sha256(Path(a.gold).read_bytes()).hexdigest(),
       "recall_facts": {"correct": row.get("correct"), "total": row.get("total")}, "table_cells": row["table_cells"], "error_counts": row["errors"],
       "numeric_precision": round(prec, 4) if prec else None, "numbers_stored": pred, "numbers_matching_gold": tp,
       "f1": round(2 * prec * rec / (prec + rec), 4) if prec and rec else None, "per_page": per_page}
(OUT / "extraction_score.json").write_text(json.dumps(res, indent=1)); print(json.dumps({k: v for k, v in res.items() if k != "per_page"}, indent=1))
for x in per_page: print(x)
