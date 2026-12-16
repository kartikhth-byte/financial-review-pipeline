#!/usr/bin/env python3
"""Stage B1: reconcile Reader 1 (PaddleOCR-VL) and Reader 2 (Claude) page by page; Reader 3 (Haiku) breaks ties.
Outputs (never edits any reader output):
  canonical/cells.jsonl       every table cell with both readings and a status
  canonical/blocks.jsonl      every text block (Paddle) with agreement against Reader 2
  canonical/datapoints.jsonl  chart / infographic values (Reader 2) checked against Reader 3
  canonical/missing_in_r1.jsonl  Reader 2 text not found in Reader 1 (possible Reader 1 omissions)
  reports/reconcile_summary.json, reports/disagreements.csv
Statuses: agreed | resolved_2of3 | disagree_unresolved | only_r1 | only_r2"""
from reader_validation import paddle_blocks
import argparse, csv, json, re, sys
from collections import Counter, defaultdict
from pathlib import Path
import lib_read as L
from reader_validation import paddle_page, claude_page, resolved_field
from reader_selection import selected, load_selected, sha

ap = argparse.ArgumentParser()
ap.add_argument("--run", required=True, help="stage A run folder (receipts/, raw/, manifest/)")
ap.add_argument("--r2", default="raw/reader2_sonnet"); ap.add_argument("--r3", default="raw/reader2_claude")
ap.add_argument("--out", required=True)
a = ap.parse_args()
RUN, OUT = Path(a.run), Path(a.out)
(RUN / "receipts").mkdir(parents=True, exist_ok=True)
(RUN / "receipts/b1_reconcile.json").write_text(json.dumps({"stage": "b1_reconcile", "status": "running"}))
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
# A historical success receipt is not sufficient when reusing cached output.
# Validate the artifacts consumed by this stage, even if no reader is rerun.
invalid = {}
for folder, validator in (("raw/reader1_paddle", paddle_page), (a.r2, claude_page)):
    bad = []
    for p in pages:
        try:
            path = selected(RUN, p, folder)[0] if folder == a.r2 else RUN / folder / f"p{p:03d}.json"
            ok = validator(json.loads(path.read_text()),RUN,p)
        except (OSError, ValueError, TypeError, KeyError): ok = False
        if not ok: bad.append(p)
    if bad: invalid[folder] = bad
if invalid: stop("cached reader output fails schema validation", invalid=invalid)

r3_invalid = []
r3_missing = [p for p in pages if not (RUN / a.r3 / f"p{p:03d}.json").exists()]

def load_r1(p):
    d = json.loads((RUN / f"raw/reader1_paddle/p{p:03d}.json").read_text())
    return d
def load_claude(folder, p):
    f = RUN / folder / f"p{p:03d}.json"
    if f.exists():
        try: return json.loads(f.read_text())
        except (OSError, ValueError):
            # A third reader is advisory and must never vote from malformed data.
            r3_invalid.append(p)
            return None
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
    """Row-matching key preserving meaningful prefixes such as UK and US."""
    k = L.source_text(label)
    return re.sub(r"\s+", " ", k.lower().replace("{", "").replace("}", "")).strip()

def same_item(k1, k2):
    first1, first2 = (k1.split() or [""])[0], (k2.split() or [""])[0]
    if first1 != first2 and first1.isalpha() and first2.isalpha() and len(first1) <= 3 and len(first2) <= 3: return False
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
    gh = L.header_tokens(header); best = (-1, None)
    for ci, path in enumerate(cols):
        if ci == 0: continue
        ct = L.header_tokens(path)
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
from reader_audit import compare_page
reader_counts = []
stats = Counter()
for p in pages:
    d1 = load_r1(p); B1 = paddle_blocks(d1)
    d2, provenance = load_selected(RUN, p, a.r2); d3 = load_claude(a.r3, p)
    # The same saved artifact is one reading, never two independent votes.
    reader_counts.append(compare_page(p,B1,d2))
    if p not in r3_missing and (not d3 or not claude_page(d3,RUN,p) or sha(RUN / a.r3 / f"p{p:03d}.json") == provenance["sha256"]):
        if p not in r3_invalid:r3_invalid.append(p)
        d3 = None
    T1, T2, T3 = r1_tables(B1), c_tables(d2), c_tables(d3)
    consumed1 = defaultdict(set)
    # Canonical table structure (rows, header paths, unit) comes from Reader 2; every value is checked
    # against Reader 1 at the column where Reader 1's matching values actually sit (vote across rows),
    # so a dropped/shifted Reader-1 header cannot move a number under the wrong name.
    for j, t2 in enumerate(T2):
        ov1, i1 = best_table(t2, T1); t1 = T1[i1] if i1 is not None and ov1 >= 0.3 else None
        ov3, i3 = best_table(t2, T3); t3 = T3[i3] if i3 is not None and ov3 >= 0.3 else None
        M1 = align_rows(t2, t1) if t1 else {}; M3 = align_rows(t2, t3) if t3 else {}
        C1 = col_map(t2, t1, M1) if t1 else {}; C3 = col_map(t2, t3, M3) if t3 else {}
        tid = f"p{p:03d}_t{j+1}"
        hdr_conf = []
        for ci, path in enumerate(t2["columns"]):
            if ci == 0 or ci not in C1: continue
            h1 = t1["columns"][C1[ci]] if C1[ci] < len(t1["columns"]) else ""
            if L.header_tokens(path) and not (L.header_tokens(path) <= L.header_tokens(h1) or L.header_tokens(h1) <= L.header_tokens(path)):
                h3 = t3["columns"][C3[ci]] if t3 is not None and ci in C3 and C3[ci] < len(t3["columns"]) else None
                hdr_conf.append({"col": ci, "r2_header": path, "r1_header": h1, "r3_header": h3,
                                 "r3_supports": "r2" if h3 is not None and L.header_tokens(h3) == L.header_tokens(path) else ("r1" if h3 is not None and L.header_tokens(h3) == L.header_tokens(h1) else "none")})
        if hdr_conf:
            stats["table_header_conflicts"] += len(hdr_conf)
            for h in hdr_conf: disagree.append({"page": p, "table": tid, "status": "header_conflict_r3_" + h["r3_supports"],
                                                 "col_header": h["r2_header"], "r1": h["r1_header"], "r2": h["r2_header"], "r3": h["r3_header"]})
        tables_out.append({"table": tid, "page": p, "title": t2.get("title"), "columns": t2["columns"],
                           "rows": [r["label"] for r in t2["rows"]], "r1_bbox": t1.get("bbox") if t1 else None,
                           "r1_layout": t1.get("layout") if t1 else None, "matched_r1": t1 is not None, "matched_r3": t3 is not None, "header_conflicts": hdr_conf, "reader2_source": provenance})
        for ri, r in enumerate(t2["rows"]):
            lab = L.source_text(r["label"])
            for ci, v2 in enumerate(r["cells"]):
                if ci == 0: continue
                v1 = None
                if t1 is not None and ri in M1 and ci in C1:
                    row1 = t1["rows"][M1[ri]]["cells"]; v1 = row1[C1[ci]] if C1[ci] < len(row1) else ""
                n1 = L.norm_cell(v1) if v1 is not None else None; n2 = L.norm_cell(v2)
                uncertain = bool(r.get("uncertain", [False] * len(r["cells"]))[ci])
                if t1 is not None and ri in M1 and ci in C1:
                    consumed1[i1].add((M1[ri], C1[ci]))
                rec = {"page": p, "table": tid, "row_label": lab, "row_index": ri, "col_header": t2["columns"][ci] if ci < len(t2["columns"]) else "",
                       "col_index": ci, "r1": v1, "r2": v2, "reader2_source": provenance, "r1_table_bbox": t1.get("bbox") if t1 else None}
                if v1 is None: st = "only_r2"
                elif n1 == n2: st = "agreed"
                else:
                    v3 = None
                    if t3 is not None and ri in M3 and ci in C3:
                        source3 = t3["rows"][M3[ri]]; row3 = source3["cells"]
                        v3 = row3[C3[ci]] if C3[ci] < len(row3) else None
                        flags3 = source3.get('uncertain', [])
                        rec['r3_uncertain'] = C3[ci] >= len(flags3) or flags3[C3[ci]]
                    rec["r3"] = v3; n3 = L.norm_cell(v3) if v3 is not None else None
                    if rec.get('r3_uncertain'): n3 = None
                    if n3 is not None and n3 == n1: st, rec["value"] = "resolved_2of3", v1
                    elif n3 is not None and n3 == n2: st, rec["value"] = "resolved_2of3", v2
                    else: st = "disagree_unresolved"
                if st in ("agreed", "only_r2"): rec["value"] = v2
                if st == "only_r2" and v2 is not None:
                    v3 = None
                    if t3 is not None and ri in M3 and ci in C3:
                        source3 = t3["rows"][M3[ri]]; row3 = source3["cells"]
                        v3 = row3[C3[ci]] if C3[ci] < len(row3) else None
                        flags3 = source3.get('uncertain', [])
                        rec['r3_uncertain'] = C3[ci] >= len(flags3) or flags3[C3[ci]]
                    rec["r3"] = v3
                    if v3 is not None and not rec.get('r3_uncertain') and L.norm_cell(v3) == n2: st = "only_r2_confirmed_r3"
                conflicts = [h for h in hdr_conf if h["col"] == ci and h["r3_supports"] != "r2"]
                if conflicts: st = "disagree_unresolved"; rec["header_conflicts"] = conflicts
                if uncertain: st = "disagree_unresolved"; rec["uncertain"] = True
                rec["status"] = st; stats["cell_" + st] += 1; cells.append(rec)
                if st not in ("agreed", "only_r2_confirmed_r3"): disagree.append(rec)
    # Every Reader-1 cell not consumed above, including extra rows/columns of matched tables.
    for i, t1 in enumerate(T1):
        tid1 = f"p{p:03d}_r1t{i+1}"
        tables_out.append({"table": tid1, "page": p, "title": t1.get("title"), "columns": t1["columns"], "reader": "r1", "r1_layout": t1.get("layout"), "rows": [r["label"] for r in t1["rows"]]})
        for ri, r in enumerate(t1["rows"]):
            for ci, v in enumerate(r["cells"]):
                if (ri, ci) in consumed1[i]: continue
                if ci == 0 or L.source_text(v) in (L.source_text(r["label"]), r.get("code") or "\0"): continue
                rec = {"page": p, "table": f"p{p:03d}_r1t{i+1}", "row_label": L.source_text(r["label"]), "row_index": ri,
                       "col_header": t1["columns"][ci] if ci < len(t1["columns"]) else "", "col_index": ci, "r1": v, "r2": None,
                       "status": "only_r1", "value": v}
                stats["cell_only_r1"] += 1; cells.append(rec); disagree.append(rec)
    # Preserve a disposition for every non-tabular visual, even when
    # the first reader had no transcription to compare with the second.
    # The geometry is evidence of an observation, never a confirmed figure.
    for b in B1:
        if b['block_label'] in ('image', 'chart', 'figure'):
            stats['visual_blocks'] += 1
            stats['visual_' + b['block_label']] += 1
            if not str(b.get('block_content') or '').strip():
                stats['visual_without_transcription'] += 1
                stats['unread_visual_' + b['block_label']] += 1
                disagree.append(dict(page=p, block_id=b.get('block_id'), bbox=b.get('block_bbox'),
                    status='visual_without_transcription', text=b['block_label']))
    # text blocks
    r2_text = L.claude_adapter(d2)["text"] if d2 else ""
    for b in B1:
        if b["block_label"] in ("table",): continue
        txt = str(b.get("block_content") or "").strip()
        if not txt: continue
        w = L.best_wer(L.comparison_text(txt), L.comparison_text(r2_text)) if r2_text else 1.0
        st = "agreed" if w == 0 else ("minor_diff" if w <= 0.1 else "disagree")
        stats["block_" + st] += 1
        rec = {"page": p, "block_id": b.get("block_id"), "label": b["block_label"], "bbox": b.get("block_bbox"),
               "text": txt, "r2_wer": round(w, 3), "status": st, "reader2_source": provenance}
        blocks_out.append(rec)
        if st != "agreed":
            rec["reader2_page_text"]=r2_text
            disagree.append({**rec, "r1": txt, "r2": r2_text})
    # Reader-2 text that Reader 1 lacks (possible Reader-1 omissions)
    r1_text = " ".join(L.comparison_text(b.get("block_content")) for b in B1)
    if d2:
        for b in d2.get("blocks", []):
            t = b.get("text") or ""
            if b.get('type')=='field':
                stats['form_fields'] += 1
                if not resolved_field(b):
                    stats['unresolved_form_fields'] += 1
            if bool(L.source_text(t)) and L.best_wer(L.comparison_text(t), r1_text) > 0:
                miss.append({"page": p, "r2_block": b.get("id"), "type": b.get("type"), "text": t, "reader2_source": provenance}); stats["r2_text_not_in_r1"] += 1
    # chart / infographic values: Reader 2 vs Reader 3
    f2 = L.figure_records(d2) if d2 else []
    f3 = L.figure_records(d3) if d3 else []
    figure_map = L.align_figures(d2, d3) if d2 and d3 else {}
    for point in f2:
        # Model block IDs are local to each reader. Corroborate only within
        # an unambiguous title match, never by coincidentally equal values.
        partner = figure_map.get(point['figure_index'])
        ok3 = partner is not None and any(other['figure_index'] == partner and L.same_datapoint(point, other, aligned=True) for other in f3)
        st = "agreed_r2_r3" if ok3 else ("r3_missing" if not f3 else "disagree_r2_r3")
        stats["datapoint_" + st] += 1
        dps.append({"page": p, **point, "status": st, "reader2_source": provenance})
        if st != "agreed_r2_r3": disagree.append({"page": p, "row_label": point["label"], "r2": point["value"], "status": st})

from reviewed_text import load as load_reviewed_text
reviewed = load_reviewed_text(RUN)

def dump(name, rows):
    with open(OUT / "canonical" / name, "w") as f:
        for r in rows: f.write(json.dumps(r, ensure_ascii=False) + "\n")
dump("reviewed_text.jsonl", reviewed)
dump("cells.jsonl", cells); dump("tables.jsonl", tables_out); dump("blocks.jsonl", blocks_out); dump("datapoints.jsonl", dps); dump("missing_in_r1.jsonl", miss)
with open(OUT / "reports/disagreements.csv", "w", newline="") as f:
    cols = ["page", "cell_id", "block_id", "bbox", "status", "table", "row_label", "col_header", "r1", "r2", "r3", "text"]
    w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
    w.writeheader()
    for item in disagree:
        if 'row_index' in item and 'col_index' in item:
            item=dict(item,cell_id=f"{item['table']}_r{item['row_index']}_c{item['col_index']}")
        w.writerow(item)
summary = {"pages": len(pages), "reader_counts": reader_counts, "reader3_invalid_pages": r3_invalid, "reader3_pages_missing": r3_missing, **dict(sorted(stats.items()))}
(OUT / "reports/reconcile_summary.json").write_text(json.dumps(summary, indent=1))
print(json.dumps(summary, indent=1))
import platform, time
review_counts = {k:stats[k] for k in ('cell_disagree_unresolved','cell_only_r1','cell_only_r2',
    'block_minor_diff','block_disagree','r2_text_not_in_r1','visual_without_transcription',
    'datapoint_r3_missing','datapoint_disagree_r2_r3','table_header_conflicts','unresolved_form_fields') if stats[k]}
outliers=sum(row["outlier"] for row in reader_counts)
if outliers:review_counts["reader_outliers"]=outliers
review_needed = bool(review_counts or miss or r3_invalid or r3_missing)
(RUN / "receipts/b1_reconcile.json").write_text(json.dumps(
    dict(stage="b1_reconcile",status="ok",summary=summary,review_required=review_needed,review_counts=review_counts,
         host=platform.node(),written_at=time.strftime("%Y-%m-%dT%H:%M:%S%z")),indent=1))
