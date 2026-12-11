#!/usr/bin/env python3
"""Stage B1: reconcile Reader 1 (PaddleOCR-VL) and Reader 2 (Claude) page by page; Reader 3 (Haiku) breaks ties.
Outputs (never edits any reader output):
  canonical/cells.jsonl       every table cell with both readings and a status
  canonical/blocks.jsonl      every text block (Paddle) with agreement against Reader 2
  canonical/datapoints.jsonl  chart / infographic values (Reader 2) checked against Reader 3
  canonical/missing_in_r1.jsonl  Reader 2 text not found in Reader 1 (possible Reader 1 omissions)
  reports/reconcile_summary.json, reports/disagreements.csv
Statuses: agreed | resolved_2of3 | disagree_unresolved | only_r1 | only_r2"""
import argparse, csv, json, re, sys
from collections import Counter, defaultdict
from pathlib import Path
import lib_read as L

ap = argparse.ArgumentParser()
ap.add_argument("--run", required=True, help="stage A run folder (receipts/, raw/, manifest/)")
ap.add_argument("--r2", default="raw/reader2_sonnet"); ap.add_argument("--r3", default="raw/reader2_claude")
ap.add_argument("--out", required=True)
a = ap.parse_args()
RUN, OUT = Path(a.run), Path(a.out)
(OUT / "canonical").mkdir(parents=True, exist_ok=True); (OUT / "reports").mkdir(parents=True, exist_ok=True)
pages = [int(r["page"]) for r in csv.DictReader(open(RUN / "manifest/pages.csv")) if r["status"] == "ok"]

# ---- gate: both main readers must have finished every page; Reader 3 (tie-breaker) may be incomplete, which is recorded
def receipt(stage):
    f = RUN / "receipts" / f"{stage}.json"
    return json.loads(f.read_text()) if f.exists() else {"status": "missing"}
def stop(reason, **kw):
    (RUN / "receipts").mkdir(exist_ok=True)
    (RUN / "receipts/b1_reconcile.json").write_text(json.dumps({"stage": "b1_reconcile", "status": "failed", "reason": reason, **kw}, indent=1))
    sys.exit("STOP: " + reason)
all_pages = [int(r["page"]) for r in csv.DictReader(open(RUN / "manifest/pages.csv"))]
if len(pages) != len(all_pages): stop("some pages were not rendered", pages_not_ok=sorted(set(all_pages) - set(pages)))
for st in ("a4_reader1", "a5_reader2_sonnet"):
    if receipt(st)["status"] != "ok": stop(f"reader stage {st} is not ok ({receipt(st)['status']})")
gone = {rd: [p for p in pages if not (RUN / rd / f"p{p:03d}.json").exists()] for rd in ("raw/reader1_paddle", a.r2)}
if any(gone.values()): stop("reader output missing for some pages", missing={k: v for k, v in gone.items() if v})
r3_missing = [p for p in pages if not (RUN / a.r3 / f"p{p:03d}.json").exists()]

def load_r1(p):
    d = json.loads((RUN / f"raw/reader1_paddle/p{p:03d}.json").read_text())
    return d
def load_claude(folder, p):
    f = RUN / folder / f"p{p:03d}.json"
    if f.exists():
        try: return json.loads(f.read_text())
        except Exception: return None
    return None

def r1_tables(blocks):
    out = []
    for b in blocks:
        if b["block_label"] == "table":
            for t in L.html_tables(b["block_content"]):
                t["bbox"] = b.get("block_bbox"); out.append(t)
    return out

def c_tables(d):
    if not d: return []
    return L.claude_adapter(d)["tables"]

def key(label):
    """Row-matching key: normalised, without a leading row code ('A Core Treasury' -> 'core treasury')."""
    k = L.norm_text(label)
    k = re.sub(r"^[A-Z]{1,2}\d?\s+(?=[A-Z(])", "", k)
    return re.sub(r"\s+", " ", k.lower().replace("{", "").replace("}", "")).strip()

def same_item(k1, k2):
    return k1 == k2 or (len(k1) >= 6 and k2.endswith(": " + k1)) or (len(k2) >= 6 and k1.endswith(": " + k2)) \
        or (len(k1) >= 8 and len(k2) >= 8 and L.sim(k1, k2) >= 0.92)

def align_rows(t1, t2):
    """Order-preserving alignment of row names (handles repeated names like 'Resource'/'Capital').
    Exact key matches first (difflib), then pair leftovers inside each gap by same_item."""
    import difflib
    k1 = [key(r["label"]) for r in t1["rows"]]; k2 = [key(r["label"]) for r in t2["rows"]]
    m = {}
    sm = difflib.SequenceMatcher(None, k1, k2, autojunk=False)
    for op, a1, a2, b1, b2 in sm.get_opcodes():
        if op == "equal":
            for i in range(a2 - a1): m[a1 + i] = b1 + i
        else:
            j = b1
            for i in range(a1, a2):
                for jj in range(j, b2):
                    if k1[i] and same_item(k1[i], k2[jj]): m[i] = jj; j = jj + 1; break
    return m

def table_match(t1, cands):
    best = (0, None)
    for j, t2 in enumerate(cands):
        m = align_rows(t1, t2); n = sum(1 for r in t1["rows"] if r["label"])
        ov = len(m) / max(1, min(n, sum(1 for r in t2["rows"] if r["label"])))
        if ov > best[0]: best = (ov, j)
    return best

def best_col(cols, header):
    gh = L.toks(header); best = (-1, None)
    for ci, path in enumerate(cols):
        if ci == 0: continue
        ct = L.toks(path)
        s = len(gh & ct) / max(1, len(gh | ct))
        if s > best[0]: best = (s, ci)
    return best

def best_table(t, cands):
    best = (0, None)
    for j, c in enumerate(cands):
        m = align_rows(t, c)
        n = min(sum(1 for r in t["rows"] if r["label"]), sum(1 for r in c["rows"] if r["label"]))
        ov = len(m) / max(1, n)
        if ov > best[0]: best = (ov, j)
    return best

def col_map(ta, tb, rowmap):
    """Map columns of ta to columns of tb by where equal values sit, voting over aligned rows."""
    import difflib
    votes = defaultdict(Counter)
    for ra, rb in rowmap.items():
        A = [L.norm_cell(x) for x in ta["rows"][ra]["cells"]]; B = [L.norm_cell(x) for x in tb["rows"][rb]["cells"]]
        sm = difflib.SequenceMatcher(None, A, B, autojunk=False)
        for blk in sm.get_matching_blocks():
            for k in range(blk.size):
                ia, ib = blk.a + k, blk.b + k
                if ia > 0 and A[ia] != "-": votes[ia][ib] += 1
    m = {ia: c.most_common(1)[0][0] for ia, c in votes.items()}
    # columns with no non-empty matches: fall back to header-token match
    for ci in range(1, len(ta["columns"])):
        if ci not in m:
            s, cb = best_col(tb["columns"], ta["columns"][ci])
            if cb is not None and s >= 0.5: m[ci] = cb
    return m

def cell_at(t, ri, header):
    s, ci = best_col(t["columns"], header)
    if ci is None or s < 0.34: return None
    row = t["rows"][ri]["cells"]
    return row[ci] if ci < len(row) else ""

cells, blocks_out, dps, miss, disagree, tables_out = [], [], [], [], [], []
stats = Counter()
for p in pages:
    d1 = load_r1(p); B1 = d1["parsing_res_list"]
    d2 = load_claude(a.r2, p); d3 = load_claude(a.r3, p)
    T1, T2, T3 = r1_tables(B1), c_tables(d2), c_tables(d3)
    used1 = set()
    # Canonical table structure (rows, header paths, unit) comes from Reader 2; every value is checked
    # against Reader 1 at the column where Reader 1's matching values actually sit (vote across rows),
    # so a dropped/shifted Reader-1 header cannot move a number under the wrong name.
    for j, t2 in enumerate(T2):
        ov1, i1 = best_table(t2, T1); t1 = T1[i1] if i1 is not None and ov1 >= 0.3 else None
        if t1 is not None: used1.add(i1)
        ov3, i3 = best_table(t2, T3); t3 = T3[i3] if i3 is not None and ov3 >= 0.3 else None
        M1 = align_rows(t2, t1) if t1 else {}; M3 = align_rows(t2, t3) if t3 else {}
        C1 = col_map(t2, t1, M1) if t1 else {}; C3 = col_map(t2, t3, M3) if t3 else {}
        tid = f"p{p:03d}_t{j+1}"
        hdr_conf = []
        for ci, path in enumerate(t2["columns"]):
            if ci == 0 or ci not in C1: continue
            h1 = t1["columns"][C1[ci]] if C1[ci] < len(t1["columns"]) else ""
            if L.toks(path) and not (L.toks(path) <= L.toks(h1) or L.toks(h1) <= L.toks(path)):
                h3 = t3["columns"][C3[ci]] if t3 is not None and ci in C3 and C3[ci] < len(t3["columns"]) else None
                hdr_conf.append({"col": ci, "r2_header": path, "r1_header": h1, "r3_header": h3,
                                 "r3_supports": "r2" if h3 is not None and L.toks(h3) == L.toks(path) else ("r1" if h3 is not None and L.toks(h3) == L.toks(h1) else "none")})
        if hdr_conf:
            stats["table_header_conflicts"] += len(hdr_conf)
            for h in hdr_conf: disagree.append({"page": p, "table": tid, "status": "header_conflict_r3_" + h["r3_supports"],
                                                 "col_header": h["r2_header"], "r1": h["r1_header"], "r2": h["r2_header"], "r3": h["r3_header"]})
        tables_out.append({"table": tid, "page": p, "title": t2.get("title"), "columns": t2["columns"],
                           "rows": [r["label"] for r in t2["rows"]], "r1_bbox": t1.get("bbox") if t1 else None,
                           "matched_r1": t1 is not None, "matched_r3": t3 is not None, "header_conflicts": hdr_conf})
        for ri, r in enumerate(t2["rows"]):
            lab = L.norm_text(r["label"])
            for ci, v2 in enumerate(r["cells"]):
                if ci == 0: continue
                v1 = None
                if t1 is not None and ri in M1 and ci in C1:
                    row1 = t1["rows"][M1[ri]]["cells"]; v1 = row1[C1[ci]] if C1[ci] < len(row1) else ""
                n1 = L.norm_cell(v1) if v1 is not None else None; n2 = L.norm_cell(v2)
                if n2 == "-" and n1 in (None, "-"): continue
                rec = {"page": p, "table": tid, "row_label": lab, "row_index": ri, "col_header": t2["columns"][ci] if ci < len(t2["columns"]) else "",
                       "col_index": ci, "r1": v1, "r2": v2, "r1_table_bbox": t1.get("bbox") if t1 else None}
                if v1 is None: st = "only_r2"
                elif n1 == n2: st = "agreed"
                else:
                    v3 = None
                    if t3 is not None and ri in M3 and ci in C3:
                        row3 = t3["rows"][M3[ri]]["cells"]; v3 = row3[C3[ci]] if C3[ci] < len(row3) else ""
                    rec["r3"] = v3; n3 = L.norm_cell(v3) if v3 is not None else None
                    if n3 is not None and n3 == n1: st, rec["value"] = "resolved_2of3", v1
                    elif n3 is not None and n3 == n2: st, rec["value"] = "resolved_2of3", v2
                    else: st = "disagree_unresolved"
                if st in ("agreed", "only_r2"): rec["value"] = v2
                if st == "only_r2" and v2 is not None:
                    v3 = None
                    if t3 is not None and ri in M3 and ci in C3:
                        row3 = t3["rows"][M3[ri]]["cells"]; v3 = row3[C3[ci]] if C3[ci] < len(row3) else ""
                    rec["r3"] = v3
                    if v3 is not None and L.norm_cell(v3) == n2: st = "only_r2_confirmed_r3"
                rec["status"] = st; stats["cell_" + st] += 1; cells.append(rec)
                if st not in ("agreed", "only_r2_confirmed_r3"): disagree.append(rec)
    # Reader-1 tables Reader 2 did not produce at all
    for i, t1 in enumerate(T1):
        if i in used1: continue
        for ri, r in enumerate(t1["rows"]):
            for ci, v in enumerate(r["cells"]):
                if ci == 0 or L.norm_cell(v) == "-" or L.norm_text(v) in (L.norm_text(r["label"]), r.get("code") or "\0"): continue
                rec = {"page": p, "table": f"p{p:03d}_r1t{i+1}", "row_label": L.norm_text(r["label"]), "row_index": ri,
                       "col_header": t1["columns"][ci] if ci < len(t1["columns"]) else "", "col_index": ci, "r1": v, "r2": None,
                       "status": "only_r1", "value": v}
                stats["cell_only_r1"] += 1; cells.append(rec); disagree.append(rec)
    # text blocks
    r2_text = L.claude_adapter(d2)["text"] if d2 else ""
    for b in B1:
        if b["block_label"] in ("table", "image", "chart"): continue
        txt = str(b.get("block_content") or "").strip()
        if not txt: continue
        w = L.best_wer(txt, r2_text) if r2_text else 1.0
        st = "agreed" if w == 0 else ("minor_diff" if w <= 0.1 else "disagree")
        stats["block_" + st] += 1
        rec = {"page": p, "block_id": b.get("block_id"), "label": b["block_label"], "bbox": b.get("block_bbox"),
               "text": txt, "r2_wer": round(w, 3), "status": st}
        blocks_out.append(rec)
        if st == "disagree": disagree.append({**rec, "r1": txt[:200], "r2": ""})
    # Reader-2 text that Reader 1 lacks (possible Reader-1 omissions)
    r1_text = " ".join(str(b.get("block_content") or "") for b in B1)
    if d2:
        for b in d2.get("blocks", []):
            t = b.get("text") or ""
            short_ok = len(L.words(t)) == 1 and (b.get("type") in ("footer", "header") or L.is_num(t))   # lone page numbers / running heads
            if (len(L.words(t)) >= 2 or short_ok) and L.best_wer(t, r1_text) > 0.34:
                miss.append({"page": p, "r2_block": b.get("id"), "type": b.get("type"), "text": t}); stats["r2_text_not_in_r1"] += 1
    # chart / infographic values: Reader 2 vs Reader 3
    f3 = L.claude_adapter(d3)["figures"] if d3 else []
    for lab, v in (L.claude_adapter(d2)["figures"] if d2 else []):
        ok3 = any(L.sim(l3, lab) > 0.8 and L.norm_cell(v3) == L.norm_cell(v) for l3, v3 in f3)
        st = "agreed_r2_r3" if ok3 else ("r3_missing" if not f3 else "disagree_r2_r3")
        stats["datapoint_" + st] += 1
        dps.append({"page": p, "label": lab, "value": v, "status": st})
        if st != "agreed_r2_r3": disagree.append({"page": p, "row_label": lab, "r2": v, "status": st})

def dump(name, rows):
    with open(OUT / "canonical" / name, "w") as f:
        for r in rows: f.write(json.dumps(r, ensure_ascii=False) + "\n")
dump("cells.jsonl", cells); dump("tables.jsonl", tables_out); dump("blocks.jsonl", blocks_out); dump("datapoints.jsonl", dps); dump("missing_in_r1.jsonl", miss)
with open(OUT / "reports/disagreements.csv", "w", newline="") as f:
    cols = ["page", "status", "table", "row_label", "col_header", "r1", "r2", "r3", "text"]
    w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore"); w.writeheader(); w.writerows(disagree)
summary = {"pages": len(pages), "reader3_pages_missing": r3_missing, **dict(sorted(stats.items()))}
(OUT / "reports/reconcile_summary.json").write_text(json.dumps(summary, indent=1))
print(json.dumps(summary, indent=1))
(RUN / "receipts/b1_reconcile.json").write_text(json.dumps({"stage": "b1_reconcile", "status": "ok", "summary": summary}, indent=1))
