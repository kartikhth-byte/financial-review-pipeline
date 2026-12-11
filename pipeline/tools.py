"""The five retrieval/compute tools the answering model may call. Every result carries ids that trace to the source.
search | read | lookup_cells | calculate | get_email_thread"""
import ast, json, operator, re
from decimal import Decimal, getcontext
import db, embed
getcontext().prec = 28
conn = db.connect(); CAST = db.vcast(conn)
if CAST == "::real[]": conn.execute(db.SHIM)
CALCS = {}   # calc_id -> record (the verifier checks calculated claims against these)

def _row(r, cols): return dict(zip(cols, r))
def search(query, kind=None, section=None, entity=None, page_from=None, page_to=None, k=8):
    """Hybrid retrieval: semantic (embedding) + exact words/numbers (full-text), merged by reciprocal rank."""
    f, args = [], []
    if kind: f.append("kind = %s"); args.append(kind)
    if section: f.append("section ILIKE %s"); args.append(f"%{section}%")
    if entity: f.append("entity ILIKE %s"); args.append(f"%{entity}%")
    if page_from: f.append("page >= %s"); args.append(int(page_from))
    if page_to: f.append("page <= %s"); args.append(int(page_to))
    where = (" AND " + " AND ".join(f)) if f else ""
    v = embed.embed([query])[0]
    sem = conn.execute(f"SELECT chunk_id FROM chunks WHERE true{where} ORDER BY embedding <=> %s{CAST} LIMIT 30", args + [v]).fetchall()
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
        r = conn.execute("SELECT chunk_id, kind, page, source_ref, text FROM chunks WHERE chunk_id=%s", (cid,)).fetchone()
        out.append({"chunk_id": r[0], "kind": r[1], "page": r[2], "source_ref": r[3], "text": r[4][:1500]})
    return {"results": out}

def read(page=None, section=None, chunk_id=None, max_chunks=15):
    """Read by position: a physical PDF page (number or 'last'), a section name, or one chunk id."""
    if chunk_id:
        r = conn.execute("SELECT chunk_id, kind, page, source_ref, text FROM chunks WHERE chunk_id=%s", (chunk_id,)).fetchone()
        return {"chunks": [{"chunk_id": r[0], "kind": r[1], "page": r[2], "source_ref": r[3], "text": r[4]}]} if r else {"error": "no such chunk"}
    total = conn.execute("SELECT max(page) FROM pages").fetchone()[0]
    if page is not None:
        p = total if str(page).lower() in ("last", "final", "-1") else int(page)
        meta = conn.execute("SELECT page, printed_page, section FROM pages WHERE page=%s", (p,)).fetchone()
        rows = conn.execute("SELECT chunk_id, kind, source_ref, text FROM chunks WHERE page=%s ORDER BY kind DESC, chunk_id LIMIT %s", (p, int(max_chunks))).fetchall()
        return {"physical_page": p, "total_physical_pages": total, "printed_page_number": meta[1] if meta else None, "section": meta[2] if meta else None,
                "chunks": [{"chunk_id": r[0], "kind": r[1], "source_ref": r[2], "text": r[3]} for r in rows]}
    if section:
        rows = conn.execute("SELECT chunk_id, kind, page, source_ref, text FROM chunks WHERE section ILIKE %s OR text ILIKE %s ORDER BY page LIMIT %s",
                            (f"%{section}%", f"%{section}%", int(max_chunks))).fetchall()
        return {"chunks": [{"chunk_id": r[0], "kind": r[1], "page": r[2], "source_ref": r[3], "text": r[4][:1500]} for r in rows]}
    return {"error": "give page, section or chunk_id"}

def lookup_cells(row_contains, column_contains=None, page=None, table_contains=None, scope=None, period=None, entity=None, restated=None, limit=40):
    """Exact table-cell lookup. Filters are case-insensitive substrings; scope is 'group' or 'core'."""
    f, args = ["row_label ILIKE %s"], [f"%{row_contains}%"]
    if column_contains: f.append("col_header ILIKE %s"); args.append(f"%{column_contains}%")
    if page: f.append("page = %s"); args.append(int(page))
    if table_contains: f.append("coalesce(table_title,'') ILIKE %s"); args.append(f"%{table_contains}%")
    if scope: f.append("scope = %s"); args.append(scope.lower())
    if period: f.append("period ILIKE %s"); args.append(f"%{period}%")
    if entity: f.append("entity ILIKE %s"); args.append(f"%{entity}%")
    if restated is not None: f.append("restated = %s"); args.append(bool(restated))
    cols = ["cell_id", "page", "table_title", "row_label", "col_header", "value", "unit", "scope", "period", "restated", "entity", "verification"]
    rows = conn.execute(f"SELECT {', '.join(cols)} FROM cells WHERE {' AND '.join(f)} ORDER BY page, table_id, row_index, col_index LIMIT %s", args + [int(limit)]).fetchall()
    return {"cells": [_row(r, cols) for r in rows], "note": "values are exactly as printed; (x) means negative; unit applies to every cell of the table"}

def _num(s):
    t = str(s).strip().replace("£", "").replace(",", "").replace(" ", "")
    if t in ("–", "-", "—", ""): return Decimal(0)
    neg = t.startswith("(") and t.endswith(")"); t = t.strip("()").rstrip("%")
    return -Decimal(t) if neg else Decimal(t)

_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv, ast.USub: operator.neg, ast.UAdd: operator.pos}
def calculate(expression, inputs):
    """Exact decimal arithmetic. inputs maps names in the expression to a cell_id (value fetched from the database)
    or to a literal number. Example: expression '(a-b)/b*100', inputs {'a':'p143_t1_r13_c4','b':'p143_t1_r13_c6'}."""
    vals, used = {}, {}
    for name, ref in inputs.items():
        r = conn.execute("SELECT value, unit FROM cells WHERE cell_id=%s", (str(ref),)).fetchone()
        if r: vals[name] = _num(r[0]); used[name] = {"cell_id": ref, "printed": r[0], "unit": r[1]}
        else: vals[name] = Decimal(str(ref)); used[name] = {"literal": str(ref)}
    def ev(n):
        if isinstance(n, ast.Expression): return ev(n.body)
        if isinstance(n, ast.BinOp): return _OPS[type(n.op)](ev(n.left), ev(n.right))
        if isinstance(n, ast.UnaryOp): return _OPS[type(n.op)](ev(n.operand))
        if isinstance(n, ast.Constant): return Decimal(str(n.value))
        if isinstance(n, ast.Name): return vals[n.id]
        raise ValueError("only + - * / and parentheses are allowed")
    res = ev(ast.parse(expression, mode="eval"))
    cid = f"calc{len(CALCS) + 1}"
    CALCS[cid] = {"calc_id": cid, "expression": expression, "inputs": used, "result": str(res), "result_2dp": str(res.quantize(Decimal('0.01')))}
    return CALCS[cid]

def get_email_thread():
    rows = conn.execute("SELECT msg_key, chrono, sent, sender, recipient, subject, body, is_latest FROM messages ORDER BY chrono").fetchall()
    return {"messages": [{"msg_key": r[0], "order": r[1], "sent": r[2].isoformat(), "from": r[3], "to": r[4], "subject": r[5], "body": r[6], "is_latest": r[7]} for r in rows],
            "note": "later messages supersede earlier instructions"}

REGISTRY = {"search": search, "read": read, "lookup_cells": lookup_cells, "calculate": calculate, "get_email_thread": get_email_thread}
