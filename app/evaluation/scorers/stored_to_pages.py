#!/usr/bin/env python3
"""Rebuild, per page, what the pipeline STORED (labelled cells + chunk text + figure points) in the reader JSON shape,
so the gold scorer can score the final pipeline output rather than any single reader. Usage: stored_to_pages.py <run> <outdir>"""
import json, sys
from collections import defaultdict
from pathlib import Path
RUN, OUT = Path(sys.argv[1]), Path(sys.argv[2]); OUT.mkdir(parents=True, exist_ok=True)
jl = lambda p: [json.loads(l) for l in open(p)]
tables = {t["table"]: t for t in jl(RUN / "stageB/canonical/tables.jsonl")}
cells = defaultdict(list); [cells[c["table"]].append(c) for c in jl(RUN / "stageC/cells_labeled.jsonl")]
dps = defaultdict(list); [dps[d["page"]].append(d) for d in jl(RUN / "stageB/canonical/datapoints.jsonl")]
from chunk_source import page_bodies
text = defaultdict(list)
for chunk in jl(RUN / "stageC/chunks.jsonl"):
    for page, body in page_bodies(chunk): text[page].append(body)
pages = defaultdict(lambda: {"blocks": [], "tables": [], "figures": []})
for tid, t in tables.items():
    cs = cells.get(tid, [])
    # Unconsumed Reader-1 fragments have no cell in consumed columns.
    # Do not manufacture empty cells in those columns for the scorer.
    if not cs: continue
    present_cols = {c["col_index"] for c in cs}
    cols = [{"col_id": f"c{i}", "header_path": h.split(" > ")} for i, h in enumerate(t["columns"]) if i > 0 and i in present_cols]
    rows = [{"row_id": f"r{i}", "label": lab} for i, lab in enumerate(t["rows"])]
    pages[t["page"]]["tables"].append({"title": t.get("title"), "stub_header": t["columns"][0] if t["columns"] else "", "columns": cols, "rows": rows,
        "cells": [{"row_id": f"r{c['row_index']}", "col_id": f"c{c['col_index']}", "raw": c["value"]} for c in cs if c["col_index"] > 0]})
import re
strip = lambda x: re.sub(r"\((?:pipeline )?check: [^)]*\)", "", re.sub(r"^\[[^\]\n]*\]\n", "", x))   # drop the chunk's own metadata header line; keep the extracted text
for p, ts in text.items(): pages[p]["blocks"] = [{"text": x} for x in ts]
for p, ds in dps.items(): pages[p]["figures"] = [{"title": "", "datapoints": [{"label": d["label"], "raw_value": d["value"], "series": d.get("series")} for d in ds]}]
for p, d in pages.items(): (OUT / f"p{p:03d}.json").write_text(json.dumps(d))
print(len(pages), "pages written")
