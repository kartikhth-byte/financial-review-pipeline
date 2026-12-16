"""The five retrieval/compute tools the answering model may call. Every result carries ids that trace to the source.
search | read | lookup_cells | calculate | get_email_thread"""
import ast, json, operator, re
from decimal import Decimal, getcontext, ROUND_HALF_UP
import db, embed, documents, multi_document as multi
from answer_precision import two_decimal_places
from verification import unresolved
getcontext().prec = 28
import os
conn = db.connect(raw=os.getenv('_LOCAL_INBOX_BOOTSTRAP')=='1'); CAST = db.vcast(conn)
if CAST == "::real[]": conn.execute(db.SHIM)
CALCS = {}   # calc_id -> record (the verifier checks calculated claims against these)

def _row(r, cols): return dict(zip(cols, r))
def search(query, kind=None, section=None, entity=None, page_from=None, page_to=None, k=8, document_id=None):
    """Hybrid retrieval: semantic (embedding) + exact words/numbers (full-text), merged by reciprocal rank."""
    f, args = [], []
    if kind: f.append("kind = %s"); args.append(kind)
    if section: f.append("section ILIKE %s"); args.append(f"%{section}%")
    if entity: f.append("entity ILIKE %s"); args.append(f"%{entity}%")
    if page_from is not None or page_to is not None:
        lower, upper = int(page_from or 1), int(page_to or 2147483647)
        f.append("(page BETWEEN %s AND %s OR EXISTS (SELECT 1 FROM jsonb_array_elements_text(coalesce(metadata->'pages','[]'::jsonb)) AS p(value) WHERE p.value::int BETWEEN %s AND %s))")
        args.extend([lower, upper, lower, upper])
    where = (" AND " + " AND ".join(f)) if f else ""
    doc_filter, doc_args = multi.filter_document(conn, document_id)
    where += doc_filter; args += doc_args
    models = {r[0] for r in conn.execute("SELECT DISTINCT embed_model FROM chunks")}
    if models != {embed.name()}: raise ValueError("query embedding model does not match stored corpus")
    v = embed.embed([query])[0]
    sem = conn.execute(f"SELECT chunk_id FROM chunks WHERE true{where} ORDER BY embedding {db.distance_operator(conn)} %s{CAST} LIMIT 30", args + [v]).fetchall()
    lex = conn.execute(f"""SELECT chunk_id FROM chunks WHERE tsv @@ websearch_to_tsquery('english', %s){where}
                           ORDER BY ts_rank_cd(tsv, websearch_to_tsquery('english', %s)) DESC LIMIT 30""", [query] + args + [query]).fetchall()
    # also an OR-of-terms lexical pass, so long questions still match on their key words / numbers
    terms = " OR ".join(t for t in re.findall(r"[A-Za-z0-9£%][A-Za-z0-9£%.,'-]*", query) if len(t) > 2)
    lex2 = conn.execute(f"""SELECT chunk_id FROM chunks WHERE tsv @@ websearch_to_tsquery('english', %s){where}
                            ORDER BY ts_rank_cd(tsv, websearch_to_tsquery('english', %s)) DESC LIMIT 30""", [terms] + args + [terms]).fetchall() if terms else []
    score = {}
    for lst in (sem, lex, lex2):
        for rank, (cid,) in enumerate(lst): score[cid] = score.get(cid, 0) + 1.0 / (60 + rank)
    top = sorted(score, key=score.get, reverse=True)[:int(k)]
    out = []
    for cid in top:
        r = conn.execute("SELECT chunk_id, kind, page, source_ref, text, metadata FROM chunks WHERE chunk_id=%s", (cid,)).fetchone()
        out.append({"chunk_id": r[0], "kind": r[1], "page": r[2], "source_ref": r[3], "verification": (r[5] or {}).get('verification'), "text": r[4][:1500], "text_truncated": len(r[4]) > 1500, "text_length": len(r[4]), "next_text_offset": 1500 if len(r[4]) > 1500 else None})
    return {"results": out}

def read(page=None, section=None, chunk_id=None, max_chunks=15, offset=0, text_offset=0, text_limit=12000, document_id=None):
    """Read a page, section, or chunk. Follow next_offset for more chunks and next_text_offset for text. Chunk metadata links adjacent passages and lists every source page."""
    max_chunks = max(1, min(int(max_chunks), 100)); offset = max(0, int(offset))
    doc_filter, doc_args = multi.filter_document(conn, document_id, required=not chunk_id)
    if chunk_id:
        r = conn.execute("SELECT chunk_id, kind, page, source_ref, text, metadata FROM chunks WHERE chunk_id=%s"+doc_filter, [chunk_id]+doc_args).fetchone()
        if not r: return {"error": "no such chunk"}
        start = max(0, int(text_offset)); end = start + max(1, min(int(text_limit), 12000))
        return {"chunks": [{"chunk_id": r[0], "kind": r[1], "page": r[2], "source_ref": r[3], "text": r[4][start:end],
                            "metadata": {k: v for k, v in (r[5] or {}).items() if k in ("pages", "printed_pages", "verification", "previous_chunk_id", "next_chunk_id")}, "text_length": len(r[4]), "text_truncated": end < len(r[4]) or start > 0,
                            "next_text_offset": end if end < len(r[4]) else None}]}
    total = conn.execute("SELECT max(page) FROM pages WHERE true"+doc_filter, doc_args).fetchone()[0]
    page_meta = {}
    if page is not None:
        p = total if str(page).lower() in ("last", "final", "-1") else int(page)
        meta = conn.execute("SELECT printed_page, section FROM pages WHERE page=%s"+doc_filter, [p]+doc_args).fetchone()
        page_meta = {"physical_page": p, "total_physical_pages": total, "printed_page_number": meta[0] if meta else None, "section": meta[1] if meta else None}
        where = "(page=%s OR metadata->'pages' @> %s::jsonb)"; args = [p, json.dumps([p])]
    elif section:
        where = "(section ILIKE %s OR text ILIKE %s)"; args = [f"%{section}%", f"%{section}%"]
    else: return {"error": "give page, section or chunk_id"}
    where += doc_filter; args += doc_args
    count = conn.execute(f"SELECT count(*) FROM chunks WHERE {where}", args).fetchone()[0]
    rows = conn.execute(f"SELECT chunk_id, kind, page, source_ref, text, metadata FROM chunks WHERE {where} ORDER BY page, chunk_id LIMIT %s OFFSET %s", args+[max_chunks, offset]).fetchall()
    return {**page_meta, "total_chunks": count, "offset": offset, "has_more": offset+len(rows)<count,
            "next_offset": offset+len(rows) if offset+len(rows)<count else None,
            "chunks": [{"chunk_id": r[0], "kind": r[1], "page": r[2], "source_ref": r[3], "verification": (r[5] or {}).get('verification'), "text": r[4][:1500],
                        "text_truncated": len(r[4])>1500, "next_text_offset": 1500 if len(r[4])>1500 else None} for r in rows]}


def lookup_cells(row_contains, column_contains=None, page=None, table_contains=None, scope=None, period=None, entity=None, restated=None, limit=40, offset=0, document_id=None):
    """Exact table-cell lookup. Filters are case-insensitive substrings matched against the labels stored for each cell."""
    f, args = ["row_label ILIKE %s"], [f"%{row_contains}%"]
    doc_filter, doc_args = multi.filter_document(conn, document_id)
    if doc_filter: f.append(doc_filter.removeprefix(' AND ')); args += doc_args
    if column_contains: f.append("col_header ILIKE %s"); args.append(f"%{column_contains}%")
    if page: f.append("page = %s"); args.append(int(page))
    if table_contains: f.append("coalesce(table_title,'') ILIKE %s"); args.append(f"%{table_contains}%")
    if scope: f.append("scope = %s"); args.append(scope.lower())
    if period: f.append("period ILIKE %s"); args.append(f"%{period}%")
    if entity: f.append("entity ILIKE %s"); args.append(f"%{entity}%")
    if restated is not None: f.append("restated = %s"); args.append(bool(restated))
    cols = ["cell_id", "page", "table_title", "row_label", "col_header", "value", "unit", "scope", "period", "restated", "entity", "verification"]
    limit = max(1, min(int(limit), 100)); offset = max(0, int(offset))
    total = conn.execute(f"SELECT count(*) FROM cells WHERE {' AND '.join(f)}", args).fetchone()[0]
    rows = conn.execute(f"SELECT {', '.join(cols)} FROM cells WHERE {' AND '.join(f)} ORDER BY page, table_id, row_index, col_index LIMIT %s OFFSET %s", args + [limit, offset]).fetchall()
    return {"cells": [_row(r, cols) for r in rows], "total_cells": total, "has_more": offset+len(rows)<total, "next_offset": offset+len(rows) if offset+len(rows)<total else None, "note": "values are exactly as printed; (x) means negative; unit and verification are given per cell"}

def _num(s):
    t = str(s).strip().replace("£", "").replace("$", "").replace("€", "").replace("−", "-").replace(",", "").replace(" ", "")
    if t in ("–", "-", "—"): return Decimal(0)
    if not t: raise ValueError("blank is not a numeric zero")
    neg = t.startswith("(") and t.endswith(")"); t = t.strip("()").rstrip("%")
    return -Decimal(t) if neg else Decimal(t)

_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv, ast.USub: operator.neg, ast.UAdd: operator.pos}
def calculate(expression, inputs):
    """Exact decimal arithmetic. inputs maps names in the expression to a cell_id (value fetched from the database)
    only. Scaling constants such as 100 are allowed only in multiplication/division.
    round(expression, places) uses decimal half-up rounding, with 0..6 places.
    Calculated percentages must use result_2dp in both the submitted value and
    prose (exactly two decimal places); result retains the full-precision value.
    Do not round intermediate values or call round in percentage expressions.
    For display rounding use 'round(a/1000,1)'; for its difference in the original
    unit use 'round(a/1000,1)*1000-a'. Example: expression '(a-b)/b*100', inputs {'a':'p143_t1_r13_c4','b':'p143_t1_r13_c6'}."""
    vals, used = {}, {}
    for name, ref in inputs.items():
        r = conn.execute("SELECT value, unit, verification FROM cells WHERE cell_id=%s", (str(ref),)).fetchone()
        if not r: raise ValueError("calculation inputs must be source cell IDs; arbitrary literals are not evidence")
        if unresolved(r[2]): raise ValueError("cannot calculate from an unresolved source cell")
        vals[name] = _num(r[0]); used[name] = {"cell_id": ref, "printed": r[0], "unit": r[1], "verification": r[2]}
    if not vals: raise ValueError("calculation requires source cells")
    from checked_math import evaluate
    return evaluate(expression, vals, used, CALCS)


def get_email_thread(document_id=None):
    doc_filter, args = multi.filter_document(conn, document_id, required=True)
    rows = conn.execute("SELECT msg_key, chrono, sent, sender, recipient, subject, body, is_latest FROM messages WHERE true"+doc_filter+" ORDER BY chrono",args).fetchall()
    # date status lives with the message's chunk: an unconverted date is reported as written, never as an instant
    meta = {r[0]: r[1] or {} for r in conn.execute("SELECT msg_key, metadata FROM chunks WHERE kind='email_message' AND msg_key IS NOT NULL").fetchall()}
    def date_fields(r):
        m = meta.get(r[0], {})
        if r[2]: return {"sent": r[2].isoformat(), "sent_status": m.get('sent_status') or 'exact', "sent_note": None}
        return {"sent": None, "sent_raw": m.get('sent_raw'), "sent_status": m.get('sent_status') or 'unknown',
                "sent_note": "date not converted to UTC (" + (m.get('sent_status') or 'unknown') + ")"
                             + (f"; possible readings: {', '.join(m['sent_readings'])}" if m.get('sent_readings') else '')
                             + (f"; possible UTC times: {', '.join(m['sent_candidates_utc'])}" if m.get('sent_candidates_utc') else '')}
    return {"messages": [{"msg_key": r[0], "order": r[1], **date_fields(r), "from": r[3], "to": r[4], "subject": r[5], "body": r[6], "is_latest": r[7]} for r in rows],
            "note": "later messages supersede earlier instructions"}

def document_result(function):
    """The model receives the full source identity alongside local source IDs."""
    from functools import wraps
    @wraps(function)
    def scoped(*args, **kwargs):
        from conversation.service import require_legacy_access
        require_legacy_access(conn, thread_tool=function.__name__=='get_email_thread')
        result = function(*args, **kwargs)
        doc = documents.current(conn)
        if doc:
            result['document'] = documents.public_info(doc)
            for key in ('results', 'chunks', 'cells', 'messages'):
                for row in result.get(key, []): row['document'] = documents.public_info(doc)
        elif multi.many(conn):
            result['documents'] = [documents.public_info(d) for d in multi.selected(conn)]
            for key in ('results','chunks','cells','messages'):
                for row in result.get(key,[]):
                    sid = row.get('chunk_id') or row.get('cell_id') or row.get('msg_key')
                    row['document'] = documents.public_info(multi.source_document(conn,sid))
        return result
    return scoped

search, read, lookup_cells, calculate, get_email_thread = map(document_result, (search, read, lookup_cells, calculate, get_email_thread))
REGISTRY = {"search": search, "read": read, "lookup_cells": lookup_cells, "calculate": calculate, "get_email_thread": get_email_thread}
