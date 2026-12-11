#!/usr/bin/env python3
"""Stage C1: label every reconciled value (section, entity, scope, period, restated, unit) and build chunks.
Chunk types: email_message | text_section | table_row | figure. Every chunk lists its source units, so any answer
traces back to email message / page / bbox / table row+column. Every reconciled unit lands in exactly one chunk
(or is listed in reports/unchunked.jsonl with a reason)."""
import argparse, csv, hashlib, json, re
from collections import defaultdict
from pathlib import Path
import lib_read as L
ap = argparse.ArgumentParser(); ap.add_argument("--run", required=True); ap.add_argument("--recon", required=True); ap.add_argument("--out", required=True)
a = ap.parse_args(); RUN, REC, OUT = Path(a.run), Path(a.recon), Path(a.out); (OUT).mkdir(parents=True, exist_ok=True)
jl = lambda p: [json.loads(l) for l in open(p)]
pages = [int(r["page"]) for r in csv.DictReader(open(RUN / "manifest/pages.csv")) if r["status"] == "ok"]

# ---- page -> section (running header carried forward), subsection (latest doc_title / paragraph_title)
SECTIONS = ["Overview", "Performance Report", "Financial Review", "Accountability Report", "Financial Statements", "Annexes", "Trust Statement"]
section, sec = {}, "Front matter"; r1 = {}
for p in pages:
    d = json.loads((RUN / f"raw/reader1_paddle/p{p:03d}.json").read_text()); r1[p] = d["parsing_res_list"]
    texts = [str(b.get("block_content", "")).strip() for b in r1[p] if b["block_label"] in ("header", "doc_title")]
    for t in texts:
        for s in SECTIONS:
            if t.lower().startswith(s.lower()) or t.lower().startswith("annex a: additional") and s == "Annexes": sec = s
    section[p] = sec
entity_of = lambda p: "HM Treasury Trust Statement" if section[p] == "Trust Statement" else "HM Treasury (Departmental resource accounts)"

# printed page number (Reader 1 'number' block) for page-label questions
printed = {p: next((str(b["block_content"]).strip() for b in r1[p] if b["block_label"] == "number"), None) for p in pages}

# ---- labels from column header text
def col_labels(h):
    hl = (h or "").lower(); out = {}
    if "departmental group" in hl or re.search(r"\bgroup\b", hl): out["scope"] = "group"
    if "core department" in hl or re.search(r"\bcore\b", hl): out["scope"] = "core" if "scope" not in out else out["scope"]
    if "core department" in hl and "departmental group" not in hl: out["scope"] = "core"
    m = re.findall(r"(20\d\d-\d\d)|(\d{1,2} (?:january|march|april|september|december) 20\d\d)", hl)
    if m: out["period"] = [x[0] or x[1] for x in m][0]
    if "restated" in hl: out["restated"] = True
    for k in ("outturn", "estimate", "voted", "non-voted", "saving", "prior year"):
        if k in hl: out.setdefault("measure", []).append(k)
    return out
def unit_of(t):
    s = " ".join(str(x or "") for x in (t.get("title"), t.get("unit_text"), t.get("stub_header"), " ".join(t.get("columns", [])))).lower()
    if "£000" in s or "£'000" in s or "£ 000" in s: return "GBP thousand"
    if "£m" in s or "£ m" in s or "£million" in s: return "GBP million"
    if "£bn" in s: return "GBP billion"
    if "%" in s: return "percent"
    return None

tables = {t["table"]: t for t in jl(REC / "canonical/tables.jsonl")}
# unit/stub text straight from Reader 2 output for each canonical table
for tid, t in tables.items():
    p = t["page"]; j = int(tid.split("_t")[1]) - 1
    d2 = json.loads((RUN / f"raw/reader2_sonnet/p{p:03d}.json").read_text())
    raw = d2.get("tables", [])[j] if j < len(d2.get("tables", [])) else {}
    t.update({"unit_text": raw.get("unit_text"), "stub_header": raw.get("stub_header"), "title": raw.get("title") or t.get("title")})
    t["unit"] = unit_of(t); t["section"] = section[p]; t["entity"] = entity_of(p)
cells = jl(REC / "canonical/cells.jsonl")
for c in cells:
    t = tables.get(c["table"], {}); p = c["page"]
    c.update({"section": section[p], "entity": entity_of(p), "unit": t.get("unit"), "table_title": t.get("title"), **col_labels(c.get("col_header"))})
    if not c.get("period"):   # period stated only in the table title / unit line, e.g. 'Summary table, 2024-25'
        m = re.search(r"20\d\d-\d\d", " ".join(str(x or "") for x in (t.get("title"), t.get("unit_text"))))
        if m: c["period"] = m.group(0); c["period_source"] = "table_title"
    c["cell_id"] = f"{c['table']}_r{c['row_index']}_c{c['col_index']}"
    c["value"] = c.get("value", c.get("r2") if c.get("r2") is not None else c.get("r1"))
    c["verification"] = ("two_readers" if c["status"] == "agreed" else "majority_2of3" if c["status"] == "resolved_2of3"
                         else "reader2+reader3" if c["status"] == "only_r2_confirmed_r3" else "single_reader" if c["status"] in ("only_r1", "only_r2")
                         else "UNRESOLVED") + ("+arithmetic" if c.get("arith_confirmed") else "")
with open(OUT / "cells_labeled.jsonl", "w") as f:
    for c in cells: f.write(json.dumps(c, ensure_ascii=False) + "\n")

chunks, unchunked = [], []
def add(kind, text, meta, units):
    # unique even when two chunks have identical text (e.g. two 'Total' rows): include the first source unit id
    cid = f"{kind}:{meta.get('page', meta.get('msg_key'))}:{hashlib.sha256((text + '|' + str(units[0] if units else '')).encode()).hexdigest()[:16]}"
    chunks.append({"chunk_id": cid, "kind": kind, "text": text, **meta, "source_units": units})

# ---- email messages: one chunk each
thread = json.loads((RUN / "manifest/email_thread.json").read_text())
for m in thread:
    head = f"Email {m['msg_key']} (message {m['chronological_order']} of {len(thread)}{', LATEST' if m.get('is_latest') else ''}) | sent {m['sent']} | from {m['from']} | to {m['to']} | subject {m['subject']}"
    add("email_message", head + "\n" + m["body"], {"msg_key": m["msg_key"], "sent": m["sent"], "is_latest": bool(m.get("is_latest")), "source_ref": f"email {m['msg_key']} sent {m['sent']}"}, [m["message_id"]])

# ---- text sections: Reader-1 blocks in reading order, split at headings, <= ~350 words
blocks = defaultdict(list)
for b in jl(REC / "canonical/blocks.jsonl"): blocks[b["page"]].append(b)
for p in pages:
    cur, cur_units, cur_bbox, heading = [], [], [], None
    def flush():
        if cur:
            txt = "\n".join(cur)
            add("text_section", f"[{section[p]} | PDF page {p}{' (printed '+printed[p]+')' if printed[p] else ''}{' | '+heading if heading else ''}]\n" + txt,
                {"page": p, "printed_page": printed[p], "section": section[p], "entity": entity_of(p), "heading": heading,
                 "bboxes": cur_bbox, "source_ref": f"PDF page {p}"}, list(cur_units))
    for b in blocks[p]:
        lab = b["label"]; txt = L.norm_text(b["text"]); uid = f"p{p:03d}_b{b['block_id']}"
        if lab in ("paragraph_title", "doc_title") and cur and sum(len(x.split()) for x in cur) > 40:
            flush(); cur, cur_units, cur_bbox = [], [], []
        if lab in ("paragraph_title", "doc_title"): heading = txt[:120]
        cur.append(txt); cur_units.append(uid); cur_bbox.append(b["bbox"])
        if sum(len(x.split()) for x in cur) > 350: flush(); cur, cur_units, cur_bbox = [], [], []
    flush()

# ---- text that only Reader 2 read (Reader 1 lacks it): indexed too, marked single-reader so answers can say so
for i, m in enumerate(jl(REC / "canonical/missing_in_r1.jsonl")):
    p = m["page"]; uid = f"p{p:03d}_r2only{i}"; m["unit_id"] = uid
    add("text_section", f"[{section[p]} | PDF page {p} | read by Reader 2 only, not confirmed by Reader 1]\n" + L.norm_text(m["text"]),
        {"page": p, "printed_page": printed[p], "section": section[p], "entity": entity_of(p), "heading": None, "verification": "single_reader",
         "source_ref": f"PDF page {p} (Reader 2 only)"}, [uid])
r2only = [f"p{m['page']:03d}_r2only{i}" for i, m in enumerate(jl(REC / "canonical/missing_in_r1.jsonl"))]

# ---- table rows: one chunk per row, headers + unit + entity carried inside the text
rows = defaultdict(list)
for c in cells: rows[(c["table"], c["row_index"])].append(c)
for (tid, ri), cs in sorted(rows.items(), key=lambda x: (x[1][0]["page"], x[0])):
    c0 = cs[0]; t = tables.get(tid, {})
    parts = [f"{c['col_header'] or 'col'+str(c['col_index'])}: {c['value']}" for c in sorted(cs, key=lambda c: c["col_index"])]
    txt = (f"[{c0['section']} | {c0['entity']} | PDF page {c0['page']} | table: {t.get('title') or tid} | unit: {t.get('unit') or 'not stated'}]\n"
           f"Row: {c0['row_label']}\n" + "\n".join(parts))
    add("table_row", txt, {"page": c0["page"], "section": c0["section"], "entity": c0["entity"], "table": tid, "row_index": ri,
                           "row_label": c0["row_label"], "unit": t.get("unit"), "source_ref": f"PDF page {c0['page']}, table {tid}, row '{c0['row_label']}'"},
        [c["cell_id"] for c in cs])

# ---- figures / infographics: Reader 2 datapoints, checked against Reader 3
dps = defaultdict(list)
for i, d in enumerate(jl(REC / "canonical/datapoints.jsonl")): d["dp_id"] = f"p{d['page']:03d}_dp{i}"; dps[d["page"]].append(d)
for p, ds in dps.items():
    d2 = json.loads((RUN / f"raw/reader2_sonnet/p{p:03d}.json").read_text())
    titles = [f.get("title") for f in d2.get("figures", []) if f.get("title")]
    txt = (f"[{section[p]} | PDF page {p} | figure/visual: {'; '.join(titles) or 'untitled'} | pipeline note: values copied from a graphic]\n"
           + "\n".join(f"{d['label']}: {d['value']}  (pipeline check: {d['status']})" for d in ds))
    add("figure", txt, {"page": p, "section": section[p], "entity": entity_of(p), "source_ref": f"PDF page {p}, figure", "figure_titles": titles},
        [d["dp_id"] for d in ds])

# ---- conservation check: every reconciled unit must be in exactly one chunk
seen = defaultdict(int)
for ch in chunks:
    for u in ch["source_units"]: seen[u] += 1
all_units = [c["cell_id"] for c in cells] + [f"p{b['page']:03d}_b{b['block_id']}" for v in blocks.values() for b in v] + \
            [d["dp_id"] for v in dps.values() for d in v] + [m["message_id"] for m in thread] + r2only
missing = [u for u in all_units if seen[u] == 0]; dup = [u for u in all_units if seen[u] > 1]
ids = [c["chunk_id"] for c in chunks]; dup_ids = len(ids) - len(set(ids))
with open(OUT / "chunks.jsonl", "w") as f:
    for ch in chunks: f.write(json.dumps(ch, ensure_ascii=False) + "\n")
summ = {"chunks": len(chunks), "by_kind": dict(__import__("collections").Counter(c["kind"] for c in chunks)),
        "units_total": len(all_units), "units_in_exactly_one_chunk": sum(1 for u in all_units if seen[u] == 1),
        "units_missing": len(missing), "units_duplicated": len(dup), "duplicate_chunk_ids": dup_ids, "sections": dict(__import__("collections").Counter(section.values()))}
(OUT / "chunk_summary.json").write_text(json.dumps(summ, indent=1)); print(json.dumps(summ, indent=1))
if missing or dup or dup_ids: print("CONSERVATION FAILURE", missing[:5], dup[:5], dup_ids); raise SystemExit(1)
