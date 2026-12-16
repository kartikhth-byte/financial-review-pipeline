#!/usr/bin/env python3
"""Stage C1: label every reconciled value (section, entity, scope, period, restated, unit) and build chunks.
Chunk types: email_message | text_section | table_row | figure. Every chunk lists its source units, so any answer
traces back to email message / page / bbox / table row+column. Every reconciled unit lands in exactly one chunk
(or is listed in reports/unchunked.jsonl with a reason)."""
from reader_validation import paddle_blocks
import argparse, csv, hashlib, json, re
from collections import defaultdict
from pathlib import Path
import lib_read as L
from reader_selection import load_selected
ap = argparse.ArgumentParser(); ap.add_argument("--run", required=True); ap.add_argument("--recon", required=True); ap.add_argument("--out", required=True)
ap.add_argument("--legacy-round1",action="store_true",help="Explicitly use the historical single-report label profile")
a = ap.parse_args(); RUN, REC, OUT = Path(a.run), Path(a.recon), Path(a.out); (OUT).mkdir(parents=True, exist_ok=True)
jl = lambda p: [json.loads(l) for l in open(p)]
pages = [int(r["page"]) for r in csv.DictReader(open(RUN / "manifest/pages.csv")) if r["status"] == "ok"]

# ---- page -> section (running header carried forward), subsection (latest doc_title / paragraph_title)
context_path=RUN/'manifest/document_context.json'
if a.legacy_round1:
    if context_path.exists():raise ValueError('legacy profile cannot label a registered document')
    document_context=None
    historical=json.loads((Path(__file__).parent/'round1_labels.json').read_text())
else:
    if not context_path.is_file():raise ValueError('document_context.json required for document labels')
    document_context=json.loads(context_path.read_text())
    if not isinstance(document_context,dict) or not document_context.get('source_type'):
        raise ValueError('invalid document context')
# Round-1 run only (no document context): its fixed section list is kept so the validated report
# stays byte-identical. Every registered document (upload or email attachment) uses generic labels:
# the latest document title, else running header, printed on the page, carried forward.
SECTIONS = ["Overview", "Performance Report", "Financial Review", "Accountability Report", "Financial Statements", "Annexes", "Trust Statement"]
section, sec = {}, ("Front matter" if document_context is None else "section not identified"); r1 = {}
for p in pages:
    d = json.loads((RUN / f"raw/reader1_paddle/p{p:03d}.json").read_text()); r1[p] = paddle_blocks(d)
    if document_context is None:
        texts = [str(b.get("block_content", "")).strip() for b in r1[p] if b["block_label"] in ("header", "doc_title")]
        for t in texts:
            for s in SECTIONS:
                if t.lower().startswith(s.lower()) or t.lower().startswith("annex a: additional") and s == "Annexes": sec = s
    else:
        titles = [" ".join(str(b.get("block_content", "")).split()) for b in r1[p] if b["block_label"] == "doc_title"]
        headers = [" ".join(str(b.get("block_content", "")).split()) for b in r1[p] if b["block_label"] == "header"]
        found = next((t for t in titles + headers if t and not t.isdigit()), None)
        if found: sec = found[:160]
    section[p] = sec
entity_of = lambda p: document_context.get('entity') if document_context is not None else historical.get(section[p],historical['default'])

# Preserve all observations; the physical page number never depends on this label.
from page_labels import select_label
from reader_selection import sha
from reader_validation import claude_page
page_labels = {}
for p in pages:
    second, source = load_selected(RUN, p)
    path3 = RUN / f'raw/reader2_claude/p{p:03d}.json'
    try:
        third = json.loads(path3.read_text())
    except (FileNotFoundError, json.JSONDecodeError, UnicodeDecodeError):
        third = None  # Reader 3 is advisory; a failed attempt cannot cast a vote.
    if third and (not claude_page(third,RUN,p) or sha(path3) == source['sha256']): third = None
    label = select_label(r1[p], second, third)
    label['reader2_source'] = source
    label['reader1_sha256'] = sha(RUN / f'raw/reader1_paddle/p{p:03d}.json')
    label['reader3_sha256'] = sha(path3) if third else None
    page_labels[p] = label
printed = {p: label['value'] for p, label in page_labels.items()}
(OUT / 'page_labels.json').write_text(json.dumps(page_labels, indent=2))

# ---- labels from column header text
def col_labels(h, registered=False):
    hl = (h or "").lower(); out = {}
    if registered:
        # registered documents (audit H16): no fixed scope/measure vocabulary; keep only printed periods and "restated"
        m = re.search(r"\b(?:fy\s?)?(?:19|20)\d\d(?:\s*[/–-]\s*\d{2,4})?\b|\b\d{1,2} [a-z]{3,9} (?:19|20)\d\d\b", hl)
        if m: out["period"] = m.group(0)
        if "restated" in hl: out["restated"] = True
        return out
    if re.search(r"\bgroup\b", hl): out["scope"] = "group"
    if "core department" in hl or re.search(r"\bcore\b", hl): out["scope"] = "core" if "scope" not in out else out["scope"]
    if "core department" in hl and not re.search(r"\bgroup\b", hl): out["scope"] = "core"
    m = re.findall(r"(20\d\d-\d\d)|(\d{1,2} (?:january|february|march|april|may|june|july|august|september|october|november|december) 20\d\d)", hl)
    if m: out["period"] = [x[0] or x[1] for x in m][0]
    if "restated" in hl: out["restated"] = True
    for k in ("outturn", "estimate", "voted", "non-voted", "saving", "prior year"):
        if k in hl: out.setdefault("measure", []).append(k)
    return out
def unit_of(t, candidates=False):
    """Read explicit unit labels without joining unrelated header fields.

    A numeric suffix on a scale label is a flattened footnote marker (e.g.
    £m94). Numeric percentages in headings describe values/quantiles, not
    necessarily the units of their cells. Mixed declarations have no default.
    """
    import re
    found = set()
    fields = [t.get("title"), t.get("unit_text"), t.get("stub_header"), *t.get("columns", [])]
    for field in fields:
        s = str(field or "").lower()
        for volume in re.finditer(r"(?<!\w)m\s*(?:3|³|\^\s*\{\s*3\s*\})(?!\w)", s):
            # £m3 is a monetary scale with footnote 3, not cubic metres.
            if not re.search(r"£\s*$", s[:volume.start()]): found.add("m3")
        # A rotated Paddle row stub can retain this exact reversed spelling
        # of the printed £'000 label (confirmed on the Water table).
        if re.fullmatch(r"\s*000\s*,\s*£\s*", s):
            found.add("GBP thousand"); continue
        for match in re.finditer(r"£", s):
            tail = s[match.end():]
            scale = re.match(r"\s*(?:['’]?\s*000(?:['’]?s)?)(?![\w]|[.,]\d)", tail)
            if scale:
                found.add("GBP thousand"); continue
            scale = re.match(r"\s*(millions?|billions?|bn|m)(?:\d{1,3})?(?![\w]|[.,]\d)", tail)
            if scale:
                found.add("GBP billion" if scale[1] in ("bn", "billion", "billions") else "GBP million")
                continue
            # A bare symbol is a unit only at a field/parenthesis boundary;
            # do not reinterpret malformed scale labels or amounts as GBP.
            if re.match(r"\s*(?:$|[)>\];:])", tail): found.add("GBP")
        for match in re.finditer("%", s):
            prefix = s[:match.start()]
            # A year/date followed by a separate unit marker is a column
            # heading, unlike the numeric percentage in Median (50%).
            period = re.search(
                r"\b(?:20\d{2}(?:[-/](?:20\d{2}|\d{2})(?:-\d{2})?)?"
                r"|[0-3]?\d[/.-][01]?\d[/.-]20\d{2}"
                r"|[0-3]?\d\s+(?:january|february|march|april|may|june|july|august|september|october|november|december)\s+20\d{2})\s+$",
                prefix)
            if period or not re.search(r"\d\s*$", prefix): found.add("percent")
    return found if candidates else next(iter(found)) if len(found) == 1 else None


def default_unit_of(t):
    """Global declarations apply to unmarked columns; sibling overrides do not."""
    declarations = unit_of({k: t.get(k) for k in ("title", "unit_text", "stub_header")}, candidates=True)
    return next(iter(declarations)) if len(declarations) == 1 else None if declarations else unit_of(t)


def cell_unit(c, t):
    """Prefer explicit cell units; keep dates, ratios and mixed headers scoped."""
    import re
    header = str(c.get("col_header") or "")
    leaf = header.rsplit(">", 1)[-1].strip().lower()
    row = str(c.get("row_label") or "").strip().lower()
    # Flattened multi-level headings may incorrectly repeat an amount unit
    # over a projected-date or description column. Never propagate it there.
    date_field = re.fullmatch(r"(?:(?:projected|expected|contractual|expiry|maturity|start|end|termination)\s+)*date(?:\s*\([^)]*\))?", leaf)
    if date_field or leaf in ("description", "project", "name"):
        return None
    explicit = unit_of({"columns": [header]}, candidates=True)
    value = str(c.get("value") if c.get("value") is not None else c.get("r2") or c.get("r1") or "").strip()
    # Reader-1-only residue may contain displaced header cells. Preserve the
    # observed value/ID, but do not assign monetary units to dates or labels.
    month = r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
    if re.fullmatch(r"(?:20\d{2}[-/](?:\d{2}|20\d{2})|(?:\d{1,2}[ /-])?" + month + r"[ -]20\d{2}|\d{1,2}[/.-]\d{1,2}[/.-]20\d{2}|20\d{2}-\d{2}-\d{2})", value, re.I):
        return None
    if c.get("status") == "only_r1" and not row and unit_of({"unit_text": value}):
        if re.fullmatch(r"£\s*(?:['’]?\s*000(?:['’]?s)?|m|bn)|%", value, re.I): return None
    if value and not re.search(r"\d", value) and value.lower() not in ("-", "—", "–", "nil"):
        return None
    amount = re.fullmatch(r"\(?\s*[+−-]?\s*£\s*[+−-]?\s*\d[\d,]*(?:\.\d+)?\s*(m|bn|millions?|billions?)?\s*\)?", value, re.I)
    if amount:
        if amount[1]: return unit_of({"unit_text": "£" + amount[1]})
        # A repeated currency symbol does not cancel the column's scale.
        # A value must explicitly spell out a scale to override that scale.
        if len(explicit) > 1: return None
        context = next(iter(explicit)) if explicit else t.get("default_unit", t.get("unit"))
        if context and not context.startswith("GBP"): return None
        return context or "GBP"
    if re.fullmatch(r"\(?\s*[+−-]?\s*\d[\d,]*(?:\.\d+)?\s*%\s*\)?", value): return "percent"
    if re.fullmatch(r"ratios?", row) or re.fullmatch(r"ratios?", leaf):
        return "percent" if explicit == {"percent"} else "ratio"
    if explicit: return next(iter(explicit)) if len(explicit) == 1 else None
    row_units = unit_of({"stub_header": c.get("row_label")}, candidates=True)
    if row_units: return next(iter(row_units)) if len(row_units) == 1 else None
    return t.get("default_unit", t.get("unit"))

tables = {t["table"]: t for t in jl(REC / "canonical/tables.jsonl")}
# unit/stub text straight from Reader 2 output for each canonical table
for tid, t in tables.items():
    p = t["page"]; j = int(tid.split("_t")[1]) - 1 if "_t" in tid else -1
    d2 = load_selected(RUN, p)[0]
    raw = d2.get("tables", [])[j] if 0 <= j < len(d2.get("tables", [])) else {}
    t.update({"unit_text": raw.get("unit_text"), "stub_header": raw.get("stub_header"), "title": raw.get("title") or t.get("title")})
    t["unit"] = unit_of(t); t["default_unit"] = default_unit_of(t)
    t["section"] = section[p]; t["entity"] = entity_of(p)
cells = jl(REC / "canonical/cells.jsonl")
from b2_arithmetic import inspect as inspect_totals, units_of
arithmetic=REC/'reports/arithmetic_cells.json'
if arithmetic.is_file():
    annotations=json.loads(arithmetic.read_text())
    if (annotations['source_sha256']!=hashlib.sha256((REC/'canonical/cells.jsonl').read_bytes()).hexdigest()
            or annotations['outcomes']!=inspect_totals(cells)[0]):
        raise ValueError('arithmetic checks do not match the reconciled values')
for c in cells:
    t = tables.get(c["table"], {}); p = c["page"]
    c.update({"section": section[p], "entity": entity_of(p), "unit": cell_unit(c, t), "table_title": t.get("title"), **col_labels(c.get("col_header"), document_context is not None)})
    if not c.get("period"):   # period stated only in the table title / unit line, e.g. 'Summary table, 2024-25'
        m = re.search(r"20\d\d-\d\d", " ".join(str(x or "") for x in (t.get("title"), t.get("unit_text"))))
        if m: c["period"] = m.group(0); c["period_source"] = "table_title"
    c["cell_id"] = f"{c['table']}_r{c['row_index']}_c{c['col_index']}"
    c["value"] = c.get("value", c.get("r2") if c.get("r2") is not None else c.get("r1"))
    if not c.get("unit") and c["status"] in ("agreed", "resolved_2of3", "only_r2_confirmed_r3"):
        from financial_numbers import numeric_value
        if numeric_value(c["value"]) is not None and str(c["value"]).strip() not in ("–","—","-"):
            c["unit"] = units_of(c) or None
# The pre-labelling report is diagnostic. Always validate again with final units.
for c, result in zip(cells, inspect_totals(cells)[0]):
    c.pop('arithmetic_status', None)
    c.update(result)
    c["verification"] = ("two_readers" if c["status"] == "agreed" else "majority_2of3" if c["status"] == "resolved_2of3"
                         else "reader2+reader3" if c["status"] == "only_r2_confirmed_r3" else "single_reader" if c["status"] in ("only_r1", "only_r2")
                         else "UNRESOLVED") + ("+arithmetic" if c.get("arith_confirmed") and c["status"] in ("agreed", "resolved_2of3", "only_r2_confirmed_r3") else "")
    if c.get('arithmetic_status')=='discrepancy':
        c['verification']='UNRESOLVED: arithmetic discrepancy in printed total'
    elif c.get('arithmetic_status')=='unverified':
        c['verification']+=' (sum unverified)'
with open(OUT / "cells_labeled.jsonl", "w") as f:
    for c in cells: f.write(json.dumps(c, ensure_ascii=False) + "\n")

chunks, unchunked = [], []
def add(kind, text, meta, units):
    # unique even when two chunks have identical text (e.g. two 'Total' rows): include the first source unit id
    cid = f"{kind}:{meta.get('page', meta.get('msg_key'))}:{hashlib.sha256((text + '|' + str(units[0] if units else '')).encode()).hexdigest()[:16]}"
    if meta.get('page') in page_labels:
        meta['page_label_provenance'] = {str(p): page_labels[p] for p in meta.get('pages', [meta['page']])}
    chunks.append({"chunk_id": cid, "kind": kind, "text": text, **meta, "source_units": units})

# ---- email messages: one chunk each
thread = json.loads((RUN / "manifest/email_thread.json").read_text())
for m in thread:
    head = f"Email {m['msg_key']} (message {m['chronological_order']} of {len(thread)}{', LATEST' if m.get('is_latest') else ''}) | sent {m['sent']} | from {m['from']} | to {m['to']} | subject {m['subject']}"
    add("email_message", head + "\n" + m["body"], {"msg_key": m["msg_key"], "sent": m["sent"], "is_latest": bool(m.get("is_latest")), "source_ref": f"email {m['msg_key']} sent {m['sent']}"}, [m["message_id"]])

# Preserve table titles, headings and text-only rows as explicit structural units.
# A structural unit is separate from each cell unit; neither is silently lost.
structure_units = []
for tid, t in tables.items():
    p = t["page"]; uid = tid + "_structure"; structure_units.append(uid)
    text = "\n".join(str(v) for v in [t.get("title"), t.get("unit_text"), t.get("stub_header"), *t.get("columns", []), *t.get("rows", [])] if v)
    add("text_section", f"[PDF page {p} | table structure | pipeline check: single_reader]\n" + text,
        {"page": p, "section": section[p], "entity": entity_of(p), "table": tid, "verification": "single_reader", "source_ref": f"PDF page {p}, table {tid} structure"}, [uid])

# ---- text sections: Reader-1 blocks in reading order, split at headings, <= ~350 words
blocks = defaultdict(list)
for b in jl(REC / "canonical/blocks.jsonl"): blocks[b["page"]].append(b)
from text_chunking import group_blocks
text_ids = []
for group in group_blocks(blocks, pages, section, r1):
    ps = list(dict.fromkeys(b["page"] for b in group)); p = ps[0]
    heading = next((L.source_text(b["text"]) for b in group if b["label"] in ("doc_title", "paragraph_title")), None)
    locations = [{"page": b["page"], "bbox": b["bbox"], "unit_id": f"p{b['page']:03d}_b{b['block_id']}",
                  "status": b.get("status", "unknown")} for b in group]
    confidence = "two_readers" if all(b.get("status") == "agreed" for b in group) else "UNRESOLVED"
    ref = "PDF page" + ("s " if len(ps) > 1 else " ") + ", ".join(map(str, ps))
    # Page markers preserve a boundary without inventing or deleting source text.
    text = "\n".join(f"[PDF page {b['page']}] " + L.source_text(b["text"]) for b in group)
    add("text_section", f"[{section[p]} | {ref} | pipeline check: {confidence}]\n" + text,
        {"page": p, "pages": ps, "printed_page": printed[p], "printed_pages": {str(x): printed[x] for x in ps},
         "section": section[p], "entity": entity_of(p), "heading": heading, "verification": confidence,
         "locations": locations, "reader_differences": [
             {"unit_id": loc["unit_id"], "page": b["page"], "status": b.get("status"),
              "reader_one": b["text"], "reader_two_page": b.get("reader2_page_text"), "word_error_rate": b.get("r2_wer")}
             for b,loc in zip(group,locations) if b.get("status") != "agreed"], "bboxes": [x["bbox"] for x in locations], "source_ref": ref}, [x["unit_id"] for x in locations])
    if all(b["label"] not in ("header", "footer", "number", "page_number") for b in group): text_ids.append(len(chunks)-1)
for prev, nxt in zip(text_ids, text_ids[1:]):
    if chunks[prev]["section"] == chunks[nxt]["section"]:
        chunks[prev]["next_chunk_id"] = chunks[nxt]["chunk_id"]
        chunks[nxt]["previous_chunk_id"] = chunks[prev]["chunk_id"]

# ---- text that only Reader 2 read (Reader 1 lacks it): indexed too, marked single-reader so answers can say so
for i, m in enumerate(jl(REC / "canonical/missing_in_r1.jsonl")):
    p = m["page"]; uid = f"p{p:03d}_r2only{i}"; m["unit_id"] = uid
    add("text_section", f"[{section[p]} | PDF page {p} | read by Reader 2 only, not confirmed by Reader 1]\n" + L.source_text(m["text"]),
        {"page": p, "printed_page": printed[p], "section": section[p], "entity": entity_of(p), "heading": None, "verification": "single_reader",
         "source_ref": f"PDF page {p} (Reader 2 only)", "reader2_source": m.get("reader2_source")}, [uid])
r2only = [f"p{m['page']:03d}_r2only{i}" for i, m in enumerate(jl(REC / "canonical/missing_in_r1.jsonl"))]

# Explicit source corrections are retained as separate, auditable units.
reviewed_units = []
review_file = REC / "canonical/reviewed_text.jsonl"
for m in (jl(review_file) if review_file.exists() else []):
    p = m['page']; uid = 'reviewed:' + m['id']; reviewed_units.append(uid)
    context = f"[Reviewer source context: {m['context']}]\n" if m.get('context') else ''
    add(m.get('kind', 'text_section'), f"[PDF page {p} | visually reviewed transcription]\n" + context + m['text'],
        {'page': p, 'printed_page': printed[p], 'section': section[p], 'entity': entity_of(p),
         'verification': 'visual_review', 'correction': m,
         'source_ref': f"PDF page {p}, reviewed source region", 'bboxes': [m['bbox']]}, [uid])

# ---- table rows: one chunk per row, headers + unit + entity carried inside the text
rows = defaultdict(list)
for c in cells: rows[(c["table"], c["row_index"])].append(c)
for (tid, ri), cs in sorted(rows.items(), key=lambda x: (x[1][0]["page"], x[0])):
    c0 = cs[0]; t = tables.get(tid, {})
    row_units = {c.get("unit") for c in cs}
    row_unit = next(iter(row_units)) if len(row_units) == 1 else None
    parts = [f"{c['col_header'] or 'col'+str(c['col_index'])}: {c['value']} (unit: {c.get('unit') or 'not stated'}; pipeline check: {c['verification']})" for c in sorted(cs, key=lambda c: c["col_index"])]
    txt = (f"[{c0['section']} | {c0['entity']} | PDF page {c0['page']} | table: {t.get('title') or tid} | unit: {row_unit or 'not stated'}]\n"
           f"Row: {c0['row_label']}\n" + "\n".join(parts))
    add("table_row", txt, {"page": c0["page"], "section": c0["section"], "entity": c0["entity"], "table": tid, "row_index": ri,
                           "row_label": c0["row_label"], "unit": row_unit, "source_ref": f"PDF page {c0['page']}, table {tid}, row '{c0['row_label']}'"},
        [c["cell_id"] for c in cs])

# ---- figures / infographics: Reader 2 datapoints, checked against Reader 3
dps = defaultdict(list)
for i, d in enumerate(jl(REC / "canonical/datapoints.jsonl")): d["dp_id"] = f"p{d['page']:03d}_dp{i}"; dps[d["page"]].append(d)
for p, ds in dps.items():
    # A disputed point must not invalidate every other figure/value on a page.
    # Preserve title/series and keep each original unit in exactly one chunk.
    for d in ds:
        titles = [d['figure_title']] if d.get('figure_title') else []
        txt = (f"[{section[p]} | PDF page {p} | figure/visual: {'; '.join(titles) or 'untitled'} | pipeline note: values copied from a graphic]\n"
               + f"{d['figure_title']} | {d['label']} | {d['series']}: {d['value']}  (pipeline check: {d['status']})")
        add("figure", txt, {"page": p, "section": section[p], "entity": entity_of(p), "source_ref": f"PDF page {p}, figure", "figure_titles": titles, "datapoints": [d], "verification": "two_readers" if d["status"] == "agreed_r2_r3" else "UNRESOLVED"},
            [d["dp_id"]])

# ---- conservation check: every reconciled unit must be in exactly one chunk
seen = defaultdict(int)
for ch in chunks:
    for u in ch["source_units"]: seen[u] += 1
all_units = [c["cell_id"] for c in cells] + [f"p{b['page']:03d}_b{b['block_id']}" for v in blocks.values() for b in v] + \
            [d["dp_id"] for v in dps.values() for d in v] + [m["message_id"] for m in thread] + r2only + structure_units + reviewed_units
missing = [u for u in all_units if seen[u] == 0]; dup = [u for u in all_units if seen[u] > 1]
ids = [c["chunk_id"] for c in chunks]; dup_ids = len(ids) - len(set(ids))
with open(OUT / "chunks.jsonl", "w") as f:
    from answer_graph.references import index_chunk
    for ch in chunks: f.write(json.dumps(index_chunk(ch), ensure_ascii=False) + "\n")
summ = {"chunks": len(chunks), "by_kind": dict(__import__("collections").Counter(c["kind"] for c in chunks)),
        "units_total": len(all_units), "units_in_exactly_one_chunk": sum(1 for u in all_units if seen[u] == 1),
        "units_missing": len(missing), "units_duplicated": len(dup), "duplicate_chunk_ids": dup_ids, "sections": dict(__import__("collections").Counter(section.values()))}
(OUT / "chunk_summary.json").write_text(json.dumps(summ, indent=1)); print(json.dumps(summ, indent=1))
if missing or dup or dup_ids: print("CONSERVATION FAILURE", missing[:5], dup[:5], dup_ids); raise SystemExit(1)
