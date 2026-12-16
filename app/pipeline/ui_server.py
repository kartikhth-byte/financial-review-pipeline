#!/usr/bin/env python3
"""Demo UI server: chat with the stored report, see every number's source on the page image, and the run's evidence.
Standard library only. Every /api and /page request needs the access token in a header.
  python ui_server.py --run <run folder> [--host 127.0.0.1] [--port 8765]"""
import argparse, io, json, mimetypes, os, re, secrets, threading, uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs

ap = argparse.ArgumentParser(); ap.add_argument("--run", required=True); ap.add_argument("--host", default="127.0.0.1"); ap.add_argument("--port", type=int, default=int(os.environ.get("PORT", 8765)))
ap.add_argument("--inbox", action="store_true", help="Enable the local email workspace")
a = ap.parse_args(); RUN = Path(a.run).resolve(); os.environ["PIPELINE_RUN"] = str(RUN)
os.environ.setdefault("ANSWER_BUDGET_USD", "0")
if a.inbox:
    if a.host != '127.0.0.1' or RUN != Path(__file__).resolve().parents[2]/'cases':
        raise SystemExit('The inbox requires the local checkout and loopback address.')
    os.umask(0o077)
    for key in ('PIPELINE_CASE_ID','PIPELINE_DOCUMENT_ID','ANTHROPIC_API_KEY','RUNPOD_API_KEY','OPENAI_API_KEY','SLICE_LEDGER','ANSWER_LEDGER'):
        os.environ.pop(key,None)
    os.environ.update(SLICE_BUDGET_USD='0',RUN_BUDGET_USD='0',ANSWER_BUDGET_USD='0',OCR_BUDGET_USD='0')
import db, documents, multi_document as multi
os.environ.pop('PIPELINE_DOCUMENT_IDS',None)
# Bootstrap the legacy modules using the explicitly supplied run. HTTP requests
# still require their own unambiguous selection, independent of this default.
with db.connect(raw=True) as bootstrap:
    candidates = documents.catalog(bootstrap)
    if a.inbox and candidates:
        RUN=Path(candidates[0]['run_path']).resolve()
        os.environ['PIPELINE_RUN']=str(RUN)
    if documents.exists(bootstrap) and (not a.inbox or candidates):
        selected = [d for d in candidates if Path(d['run_path']) == RUN]
        if len(selected) != 1: raise ValueError('--run must name a registered document run')
        os.environ['PIPELINE_CASE_ID'] = selected[0]['case_id']
        os.environ['PIPELINE_DOCUMENT_ID'] = selected[0]['document_id']
if a.inbox:
    os.environ['_LOCAL_INBOX_BOOTSTRAP']='1'
import chat, tools                                   # after PIPELINE_RUN is set
os.environ.pop('_LOCAL_INBOX_BOOTSTRAP',None)
HERE = Path(__file__).parent; REPO = HERE.parent; TOKEN = os.environ.pop("UI_TOKEN", "")
if not TOKEN:raise SystemExit("Set UI_TOKEN with a hidden terminal prompt before launching")
tls=None
if a.host not in ('localhost','127.0.0.1','::1'):
    import math
    daily=float(os.getenv('DAILY_CAP_USD','10'))
    if not math.isfinite(daily) or daily<=0:raise SystemExit("Public serving requires a finite positive daily cap")
    os.environ['DAILY_CAP_USD']=str(daily)
    import ssl
    cert,key=os.getenv('UI_TLS_CERT'),os.getenv('UI_TLS_KEY')
    if not cert or not key:raise SystemExit('Public serving requires TLS certificates or a loopback-only reverse proxy')
    tls=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.minimum_version=ssl.TLSVersion.TLSv1_2
    tls.load_cert_chain(cert,key)
LAUNCH_RUN=RUN
LAUNCH_LEDGER=os.getenv('SLICE_LEDGER') or os.getenv('ANSWER_LEDGER')
if LAUNCH_LEDGER and os.getenv('ANSWER_LEDGER') and Path(LAUNCH_LEDGER).resolve()!=Path(os.environ['ANSWER_LEDGER']).resolve():
    raise SystemExit('Inconsistent operator ledger paths')
from upload_jobs import Jobs,Conflict,public_job,digest as upload_digest
UPLOADS=Jobs(os.environ.get('PIPELINE_UPLOAD_ROOT',str(REPO/'uploads')))
ASK_LOCK = threading.RLock()                         # selection + data access are one atomic request
conn = tools.conn
import db
DB_LOCK = threading.Lock()
def ensure_db():
    """Hosted databases drop idle connections; reconnect once and hand the new connection to every module."""
    global conn
    with DB_LOCK:
        try: conn.execute("SELECT 1"); return
        except Exception: pass
        new = db.connect(raw=a.inbox); tools.conn = chat.conn = conn = new

# ---- where things are on the page (bounding boxes come from Reader 1's layout; pages are the upright renders)
jl = lambda p: [json.loads(l) for l in open(p)] if p.exists() else []
BLOCK_BOX = {f"p{b['page']:03d}_b{b['block_id']}": (b["page"], b.get("bbox")) for b in jl(RUN / "stageB/canonical/blocks.jsonl")}
TABLE_BOX = {}
for c in jl(RUN / "stageB/canonical/cells.jsonl"):
    if c.get("r1_table_bbox"): TABLE_BOX.setdefault(c["table"], c["r1_table_bbox"])
PAGE_SIZE = {}
def recorded_questions():
    # Use only records in the selected report. Never borrow examples from another run.
    directory=RUN / ('answers_final_code' if (RUN/'answers_final_code').is_dir() else 'answers')
    out=[]
    for path in sorted(directory.glob('*.json')):
        if not re.fullmatch(r'[A-Za-z0-9_-]+',path.stem):continue
        record=json.loads(path.read_text())
        if isinstance(record,dict) and record.get('question'):
            out.append(dict(id=path.stem,question=record['question']))
    return out
IMG_CACHE = {}

import csv as _csv
MANIFEST = {int(r["page"]): r for r in _csv.DictReader(open(RUN / "manifest/pages.csv"))} if (RUN / "manifest/pages.csv").exists() else {}
_PDF = {}
def select_document(q):
    """Called under ASK_LOCK for every data request, including page images."""
    global RUN, BLOCK_BOX, TABLE_BOX, MANIFEST
    previous=multi.scope_key(conn)
    ids=q.get('document_id') or []
    if len(ids)>1:
        docs=multi.resolve(conn,(q.get('case_id') or [None])[0],ids)
        multi.bind(conn,docs); doc=docs[0]
    else:
        doc = documents.resolve(conn, (q.get('case_id') or [None])[0], (ids or [None])[0])
        if doc: documents.bind(conn, doc)
    if doc is None: return
    if previous!=multi.scope_key(conn): tools.CALCS.clear()
    tools.CAST = db.vcast(conn)
    run = Path(doc['run_path'])
    if run != RUN:
        # Never keep page/bounding-box caches when document identity changes.
        blocks = {f"p{b['page']:03d}_b{b['block_id']}": (b['page'], b.get('bbox')) for b in jl(run/'stageB/canonical/blocks.jsonl')}
        tables = {}
        for c in jl(run/'stageB/canonical/cells.jsonl'):
            if c.get('r1_table_bbox'): tables.setdefault(c['table'], c['r1_table_bbox'])
        manifest={}
        if (run/'manifest/pages.csv').exists():
            with (run/'manifest/pages.csv').open() as stream:
                manifest = {int(r['page']): r for r in _csv.DictReader(stream)}
        RUN, BLOCK_BOX, TABLE_BOX, MANIFEST = run, blocks, tables, manifest
        PAGE_SIZE.clear(); IMG_CACHE.clear(); _PDF.clear(); tools.CALCS.clear()
    from select_run import ledger_for
    ledger=ledger_for(RUN,LAUNCH_RUN,LAUNCH_LEDGER)
    os.environ.update(PIPELINE_RUN=str(RUN),SLICE_LEDGER=str(ledger),ANSWER_LEDGER=str(ledger))


def scoped_source(sid, calcs=None):
    if '::' in sid:
        doc=multi.source_document(conn,sid)
        sid=multi.split(sid)[2]
    result = source(sid, calcs)
    doc = documents.current(conn)
    if doc: result['document'] = documents.public_info(doc)
    return result

def page_image(p):
    from source_images import page_image as checked_image
    return checked_image(RUN, MANIFEST, conn, p)

def page_size(p):
    if p not in PAGE_SIZE:
        px = MANIFEST.get(p, {}).get("px", "")
        if "x" in px:
            w, h = map(int, px.split("x")); ang = int(float(MANIFEST[p].get("rotation_applied") or 0))
            PAGE_SIZE[p] = (h, w) if ang in (90, 270) else (w, h)
        else: PAGE_SIZE[p] = page_image(p)[0].size
    return PAGE_SIZE[p]

def page_jpeg(p):
    if p not in IMG_CACHE:
        from PIL import Image
        im, _ = page_image(p); w = 1200
        im = im.resize((w, round(im.height * w / im.width))); buf = io.BytesIO(); im.save(buf, "JPEG", quality=82)
        IMG_CACHE[p] = buf.getvalue()
        if len(IMG_CACHE) > 60: IMG_CACHE.pop(next(iter(IMG_CACHE)))
    return IMG_CACHE[p]

def source(sid, calcs=None):
    """Everything needed to show one cited id: what it is, its value, and where it sits on which page."""
    r = conn.execute("""SELECT cell_id, page, table_id, table_title, row_label, col_header, value, r1, r2, r3, status, verification, unit, entity, period, scope, restated
                        FROM cells WHERE cell_id=%s""", (sid,)).fetchone()
    if r:
        k = ["cell_id", "page", "table_id", "table_title", "row_label", "col_header", "value", "reader1", "reader2", "reader3", "status", "verification", "unit", "entity", "period", "scope", "restated"]
        d = dict(zip(k, r)); d["type"] = "table cell"; box = TABLE_BOX.get(d["table_id"])
        d["boxes"] = [box] if box else []; d["box_note"] = "table outlined; the cell is the row × column shown" if box else "table position not recorded; whole page shown"
        d["page_size"] = page_size(d["page"])
        cell_file=RUN/'stageC/cells_labeled.jsonl'
        if cell_file.is_file() and d["page"] in MANIFEST:
            cell=next((c for c in jl(cell_file) if c['cell_id']==sid),None)
            if cell and cell.get('bbox_pt'):
                scale=d["page_size"][0]/float(MANIFEST[d["page"]]['width_pt'])
                d["boxes"]=[[v*scale for v in cell['bbox_pt']]]
                d["box_note"]="Printed source cell"
        return d
    r = conn.execute("SELECT chunk_id, kind, page, source_ref, text, source_units, section, entity, metadata FROM chunks WHERE chunk_id=%s", (sid,)).fetchone()
    if r:
        d = dict(zip(["chunk_id", "kind", "page", "source_ref", "text", "source_units", "section", "entity", "metadata"], r)); d["type"] = "passage"
        units = d["source_units"] or []
        meta = d.get("metadata") or {}
        d["pages"] = meta.get("pages", [d["page"]] if d["page"] else [])
        d["locations"] = meta.get("locations") or ([{"page": d["page"], "bbox": box} for box in meta.get("bboxes", [])] if meta.get("bboxes") else [{"page": BLOCK_BOX[u][0], "bbox": BLOCK_BOX[u][1]} for u in units if u in BLOCK_BOX])
        d["page_sizes"] = {str(p): page_size(p) for p in d["pages"]}
        d["boxes"] = [x["bbox"] for x in d["locations"] if x.get("page") == d["page"] and x.get("bbox")]
        tables = {u.rsplit("_r", 1)[0] for u in units if re.match(r"p\d+_t\d+_r\d+_c\d+$", u)}
        d["boxes"] += [TABLE_BOX[t] for t in sorted(tables) if t in TABLE_BOX]
        if d["page"]: d["page_size"] = page_size(d["page"])
        return d
    r = conn.execute("SELECT msg_key, sent, sender, recipient, subject, body, is_latest FROM messages WHERE msg_key=%s", (sid,)).fetchone()
    if r:
        d = dict(zip(["msg_key", "sent", "from", "to", "subject", "body", "is_latest"], r)); d["type"] = "email"; d["sent"] = str(d["sent"]); return d
    for c in calcs or []:
        if c.get("calc_id") == sid: return {"type": "calculation", **c}
    return {"type": "unknown", "id": sid, "note": "this id does not exist in the database"}

def brief(sid, calcs=None):
    """Short, plain label for a source button: what it is and where (no internal ids)."""
    r = conn.execute("SELECT page, row_label, col_header FROM cells WHERE cell_id=%s", (sid,)).fetchone()
    if r: return {"id": sid, "kind": "table", "page": r[0], "label": f"Page {r[0]}"}
    r = conn.execute("SELECT page, msg_key, metadata FROM chunks WHERE chunk_id=%s", (sid,)).fetchone()
    if r and r[0]: return {"id": sid, "kind": "text", "page": r[0], "label": "Pages " + ", ".join(map(str, (r[2] or {}).get("pages", [r[0]])))}
    key = r[1] if r else sid
    m = conn.execute("SELECT sent FROM messages WHERE msg_key=%s", (key,)).fetchone()
    if m: return {"id": sid, "kind": "email", "page": None, "label": "Email of " + (m[0].strftime('%d %b').lstrip('0') if m[0] else 'unknown date')}
    for c in calcs or []:
        if c.get("calc_id") == sid: return {"id": sid, "kind": "calc", "page": None, "label": "Calculation"}
    return {"id": sid, "kind": "missing", "page": None, "label": "Not found"}

def enrich(rec):
    if "steps_log" in rec:
        return rec
    calcs = rec.get("calculations", [])
    ids = {s for c in (rec.get("answer") or {}).get("claims", []) for s in c.get("sources", [])}
    rec["source_info"] = {s: brief(s, calcs) for s in ids}
    doc = documents.current(conn)
    if doc:
        identity = documents.public_info(doc)
        if rec.get('document') not in (None, identity): raise ValueError('answer belongs to another document')
        rec['document'] = identity
        for info in rec['source_info'].values():
            info['document'] = identity
            info['label'] = doc['document_name'] + ' · ' + info['label']
    elif multi.many(conn):
        selection=[documents.public_info(d) for d in multi.selected(conn)]
        if rec.get('documents') not in (None,selection): raise ValueError('answer belongs to another document selection')
        rec['documents']=selection
        for sid,info in rec['source_info'].items():
            if info['kind']=='calc': continue
            doc=multi.source_document(conn,sid)
            info['document']=documents.public_info(doc)
            name=doc['document_name']
            if sum(d['document_name']==name for d in selection)>1: name+=' ['+doc['document_id']+']'
            info['label']=name+' · '+info['label']
    return rec

def summary():
    """Plain-language checklist of what the run proved, built only from its receipts."""
    J = lambda p: json.loads(p.read_text()) if p.exists() else {}
    a3, r1, r2 = J(RUN / "receipts/a3_render.json"), J(RUN / "receipts/a4_reader1.json"), J(RUN / "receipts/a5_reader2_sonnet.json")
    ch, st, ver = J(RUN / "stageC/chunk_summary.json"), J(RUN / "receipts/c2_store.json"), J(RUN / "receipts/c2_verify.json")
    ink, idem, rst, adm = J(RUN / "receipts/b3_ink_coverage.json"), J(RUN / "receipts/c2_idempotency.json"), J(RUN / "receipts/restart_unchanged.json"), J(RUN / "receipts/a2_admission.json")
    # Historical repository-wide demos are not proof for the selected report.
    # Only evidence recorded within this run may contribute a passed check.
    demos = J(RUN / "demos/results/results.json") or []
    intake = J(RUN / "receipts/a1_intake.json").get('input', {})
    admission_label = ("The uploaded PDF passed virus scanning" if intake.get('kind') == 'pdf_upload'
                       else "This attachment passed virus scanning with its email" if intake.get('kind') == 'email_attachment'
                       else "The email passed virus scanning" if intake.get('kind') == 'email_thread'
                       else "The email and its attachments passed virus scanning" if str(intake.get('file', '')).lower().endswith('.eml')
                       else "The input files passed virus scanning")
    n = a3.get("pdf_page_count")
    items = [(admission_label,adm.get("status")=="ok",adm.get("summary",""))]
    t1=J(RUN/"receipts/t1_text_layer.json")
    office=J(RUN/"receipts/o1_office.json")
    if t1:
        pending=t1.get("needs_ocr_pages",[])
        items.append(("Document text and local OCR",t1.get("status")=="ok" and not pending,
                      f"{t1.get('pages',n)} pages. {len(pending)} waiting for OCR."))
    if office:
        items.append(("Office extraction",office.get("status")=="ok",office.get("summary","")))
    if r1 or r2:
        items.append((f"All {n} pages were read by two different readers" if n else "Reader checks",
                      r1.get("status")=="ok" and r2.get("status")=="ok",
                      f"Reader 1 {r1.get('summary','')}. Reader 2 {r2.get('summary','')}"))
    if st or ver or ch or t1 or office:
        items.append(("Stored chunks passed verification",ver.get("status")=="ok" and ch.get("units_missing",0)==0,
                      f"{ver.get('stored','?')} of {ver.get('chunks_expected','?')} stored and searchable"))
    if ink:
        items.append(("Ink coverage review",ink.get("status")=="ok",f"{ink.get('ink_covered_pct','?')}% of detected ink lies inside reader boxes"))
    for title,receipt in (("Repeat delivery",idem),("Database restart",rst)):
        if receipt:items.append((title,receipt.get("status")=="ok",receipt.get("summary","")))
    # A legacy score file by itself cannot authenticate this corpus.
    # Matched per-question fields remain available via assessment().
    if demos: items.append((f"{sum(d['pass'] for d in demos)} of {len(demos)} break-it tests stopped safely", all(d["pass"] for d in demos),
                            ", ".join(d["demo"].replace("_", " ") for d in demos)))
    return {"items": [{"text": t, "ok": bool(ok), "detail": d} for t, ok, d in items], "demos": demos}

def assessment():
    """The email's questions as the batch run answered them, each field next to the frozen key's expected value."""
    import hashlib
    from pathlib import Path
    sf = RUN / "accuracy/answer_score.json"
    sc = json.loads(sf.read_text()) if sf.exists() else {"fields": []}
    adir = RUN / ("answers_final_code" if (RUN / "answers_final_code").is_dir() else "answers")
    # Bundles may move between machines. Only select known directories inside
    # this run; exact answer bytes below still have to match the local score.
    scored_dir = Path(sc.get('summary', {}).get('answers_dir', '')).name
    if scored_dir in ('answers', 'answers_final_code'): adir = RUN / scored_dir
    by = {}
    for r in sc["fields"]: by.setdefault(r["question"], []).append(r)
    out = []
    for q in recorded_questions():
        f = adir / f"{q['id']}.json"
        if not f.exists(): continue
        raw = f.read_bytes()
        rec = enrich(json.loads(raw))
        matched = sc.get('answer_sha256', {}).get(q['id']) == hashlib.sha256(raw).hexdigest()
        out.append({"id": q["id"], "question": q["question"], "record": rec, "fields": by.get(q["id"], []) if matched else []})
    return {"questions": out, "key": sc.get("summary", {}).get("answer_key_sha256", "")}

DAILY_CAP = float(os.environ.get("DAILY_CAP_USD", "0") or 0)   # 0 = no daily cap (local use)
def spent_today(connection=None):
    active=connection if connection is not None else conn
    from psycopg import sql
    docs = documents.catalog(active)
    if docs:
        rows = []
        for doc in docs:
            rows.extend(active.execute(sql.SQL("SELECT record->'usage' FROM {}.chat_turns WHERE created_at > now() - interval '1 day'").format(sql.Identifier(doc['schema_name']))).fetchall())
        if active.execute("SELECT to_regclass('pipeline_catalog.multi_chat_turns')").fetchone()[0]:
            rows.extend(active.execute("SELECT record->'usage' FROM pipeline_catalog.multi_chat_turns WHERE created_at > now() - interval '1 day'").fetchall())
    else:
        rows = active.execute("SELECT record->'usage' FROM chat_turns WHERE created_at > now() - interval '1 day'").fetchall()
    return sum(((u or {}).get("in", 0) * 4 + (u or {}).get("out", 0) * 20) / 1e6 for (u,) in rows)

PAGE_HTML = (HERE / "ui.html").read_text()

INBOX = None
if a.inbox:
    import sys
    sys.path.insert(0,str(REPO.parent))
    from mail_workspace import Inbox
    INBOX = Inbox()
    PAGE_HTML = re.sub(r'<link [^>]*fonts\.google[^>]*>', '', PAGE_HTML)
    PAGE_HTML = PAGE_HTML.replace('</head>', '<style>'+(HERE/'inbox.css').read_text()+'</style></head>')
    PAGE_HTML = PAGE_HTML.replace('<body>', '<body class="workspace landing">'+(HERE/'inbox.html').read_text())
    PAGE_HTML = PAGE_HTML.replace('/* local inbox */', (HERE/'inbox.js').read_text())


class H(BaseHTTPRequestHandler):
    inbox = INBOX
    def log_message(self, fmt, *args): pass
    def send(self, code, body, ctype="application/json"):
        b = body if isinstance(body, bytes) else (json.dumps(body, default=str) if ctype == "application/json" else body).encode()
        self.send_response(code); self.send_header("Content-Type", ctype); self.send_header("Content-Length", str(len(b)))
        if INBOX:
            self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src 'self' data: blob:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
            self.send_header("Referrer-Policy","no-referrer")
            self.send_header("X-Content-Type-Options","nosniff")
        self.send_header("Cache-Control", "no-store"); self.end_headers(); self.wfile.write(b)
    def authed(self, q):
        from urllib.parse import unquote
        raw=self.headers.get('X-Token','')
        # New clients use UTF-8 percent encoding for non-ASCII header values.
        if self.headers.get('X-Code-Encoding')=='percent':
            try:raw=unquote(raw,errors='strict')
            except UnicodeError:return False
        return bool(raw) and secrets.compare_digest(raw.encode(),TOKEN.encode())
    def can_confirm(self):
        # The shared public demo code must never confer operator privileges.
        return (a.host in ('127.0.0.1','::1','localhost') and self.client_address[0] in ('127.0.0.1','::1')
                and not any(k.lower().startswith(('forwarded','x-forwarded-')) for k in self.headers)
                and self.headers.get('Host','').split(':')[0] in ('127.0.0.1','localhost'))

    def do_GET(self):
        path=urlparse(self.path).path
        if getattr(self,"inbox",None) and path.startswith('/api/mail/'):
            if not self.authed({}):return self.send(403,{'error':'Access code required.'})
            return self.inbox.handle(self,path)
        with ASK_LOCK:
            self.get_selected()
    def get_selected(self):
        u = urlparse(self.path); q = parse_qs(u.query)
        if u.path == "/": return self.send(200, PAGE_HTML, "text/html; charset=utf-8")
        if u.path == "/favicon.ico": return self.send(204, b"", "image/x-icon")
        if u.path == "/healthz":
            try: ensure_db(); return self.send(200, {"ok": True})
            except Exception as e: return self.send(503, {"ok": False, "error": type(e).__name__})
        if not self.authed(q): return self.send(403, {"error": "missing or wrong token"})
        if u.path.startswith('/api/uploads'):return self.get_upload(u.path,q)
        try: ensure_db()
        except Exception as e: return self.send(503, {"error": f"database unreachable: {type(e).__name__}"})
        if u.path == '/api/documents':
            return self.send(200, {'documents': [documents.public_info(d) for d in documents.catalog(conn)]})
        try: select_document(q)
        except (ValueError, OSError) as e: return self.send(409, {'status': 'CLARIFY', 'error': str(e)})
        if multi.many(conn) and (u.path.startswith('/page/') or u.path in ('/api/source','/api/summary','/api/evidence','/api/assessment','/api/meta')):
            return self.send(409, {'status':'CLARIFY','error':'Select one document to open its source pages or recorded checks.'})
        if u.path=='/api/permissions':
            from conversation.service import current
            from admin.screen import ensure_case_proof
            selection=multi.selected(conn)
            if not selection:return self.send(200,{})
            cid=selection[0]['case_id']
            record=current(conn,cid)
            if not record:return self.send(200,{})
            try:ensure_case_proof(conn,selection)
            except (ValueError,OSError):return self.send(409,{'error':'Case checks block review.'})
            if record.get('stale_file_policy'):return self.send(409,{'error':record['reason']})
            return self.send(200,dict(case_id=cid,review=record.get('review'),can_confirm=self.can_confirm(),
                                      measure_review=bool(record.get('attachment_metrics'))))
        if u.path.startswith('/page/') or u.path in ('/api/source','/api/assessment','/api/meta','/api/evidence'):
            from conversation.service import current,filter_docs,needs_policy
            from conversation.confirmation import require_resolved
            selection=multi.selected(conn)
            if selection and selection[0]['document_id']!='thread':
                record=current(conn,selection[0]['case_id'])
                try:
                    if record:
                        require_resolved(record)
                        filter_docs(selection,record['files'])
                    elif needs_policy(selection[0]):
                        raise ValueError('Attachment policy unavailable.')
                except ValueError:
                    return self.send(409,{'error':'Attachment permissions do not allow unrestricted source access.'})
        m = re.match(r"^/page/(\d+)\.jpg$", u.path)
        if m:
            p = int(m.group(1))
            try:
                return self.send(200, page_jpeg(p), "image/jpeg") if p in MANIFEST else self.send(404, {"error": "no such page"})
            except Exception as e: return self.send(409, {"error": str(e)})
        if u.path == "/api/meta":
            ev = (RUN / "evidence.json"); stages = json.loads(ev.read_text())["stages"] if ev.exists() else {}
            return self.send(200, {"run": RUN.name, "questions": recorded_questions(), "stages": stages})
        if u.path == "/api/evidence":
            demos = RUN / "demos/results/DEMOS.md"
            acc = RUN / "accuracy/report.md"
            return self.send(200, {"evidence": (RUN / "EVIDENCE.md").read_text() if (RUN / "EVIDENCE.md").exists() else "No EVIDENCE.md in this run.",
                                   "demos": demos.read_text() if demos.exists() else "No failure-demo evidence recorded for this run.",
                                   "accuracy": acc.read_text() if acc.exists() else ""})
        if u.path == '/api/conversation':
            from conversation.service import current
            selection=multi.selected(conn)
            if not selection:return self.send(200,{})
            cid=selection[0]['case_id']
            path=Path(selection[0]['run_path']).parent.parent
            record=current(conn,cid)
            if record:
                from admin.screen import ensure_case_proof
                try:ensure_case_proof(conn,selection)
                except (OSError,ValueError):return self.send(409,{'error':'Case checks block conversation answers'})
            if not record and (path/'receipts/process_email.json').is_file():
                record=dict(case_id=cid,status='held',reason='Conversation understanding has not run.')
            return self.send(200,record or {})
        if u.path == '/api/proof':
            from admin.screen import selected_screen
            from admin.inject import STAGES
            try:
                proof=selected_screen(conn)
                if proof and self.can_confirm() and not proof.get('red'):proof['controls']=STAGES
                return self.send(200,proof)
            except Exception as error:return self.send(409,{'error':'Case proof unavailable: '+type(error).__name__})
        if u.path == '/api/export':
            from answer_graph.export import render_pdf
            rid=(q.get('request_id') or [''])[0]
            session=(q.get('session') or [''])[0]
            try:turns=chat.history(session)
            except (OSError,ValueError):return self.send(409,{'error':'Current case checks or file policy block export'})
            rec=next((t['record'] for t in turns if t['request_id']==rid),None)
            if not rec and rid.startswith('implied-') and multi.selected(conn):
                from conversation.service import current
                c=current(conn,multi.selected(conn)[0]['case_id']) or {}
                rec=next((item['answer'] for item in c.get('implied',[])
                          if 'implied-'+item['answer'].get('checkpoint_id','')==rid),None)
            if not rec or 'steps_log' not in rec:return self.send(404,{'error':'No graph record for this selection'})
            if q.get('format')==['trace']:
                from answer_graph.accounting import timeline
                return self.send(200,timeline(rec))
            from answer_graph.service import export_record
            try:rec=export_record(conn,rec)
            except (ValueError, KeyError, OSError):return self.send(409,{'error':'Evidence changed or access is restricted'})
            if q.get('format')==['pdf']:return self.send(200,render_pdf(rec),'application/pdf')
            return self.send(200,rec)
        if u.path == "/api/history":
            try:turns = chat.history((q.get("session") or [""])[0])
            except (OSError,ValueError):return self.send(409,{'error':'Current case checks or file policy block history'})
            for t in turns: enrich(t["record"])
            return self.send(200, {"turns": turns})
        if u.path == "/api/summary": return self.send(200, summary())
        if u.path == "/api/assessment": return self.send(200, assessment())
        if u.path == "/api/source":
            sid = (q.get("id") or [""])[0]; calcs = []
            rid = (q.get("request_id") or [""])[0]
            if rid.startswith("batch:"):
                folder = "answers_final_code" if (RUN / "answers_final_code").is_dir() else "answers"
                f = RUN / folder / (rid[6:] + ".json")
                calcs = json.loads(f.read_text()).get("calculations", []) if f.exists() and "/" not in rid[6:] else []
            elif rid:
                row = conn.execute("SELECT record FROM chat_turns WHERE request_id=%s", (rid,)).fetchone()
                calcs = (row[0] or {}).get("calculations", []) if row else []
            try: return self.send(200, scoped_source(sid, calcs))
            except ValueError as e: return self.send(409, {'error':str(e)})
        return self.send(404, {"error": "not found"})
    def do_POST(self):
        u = urlparse(self.path); q = parse_qs(u.query)
        if not self.authed(q): return self.send(403, {"error": "missing or wrong token"})
        if getattr(self,"inbox",None) and u.path.startswith('/api/mail/'):
            return self.inbox.handle(self,u.path)
        if getattr(self,"inbox",None) and u.path=='/api/ask':
            return self.send(403,{'error':'Review the question and cost in the inbox first.'})
        if u.path.startswith('/api/uploads'):return self.post_upload(u.path)
        if u.path=='/api/proof/simulate':
            if not self.can_confirm() or self.headers.get_content_type()!='application/json':
                return self.send(403,{'error':'Local operator only.'})
            from admin.screen import simulate_loss
            try:
                length=int(self.headers.get('Content-Length') or 0)
                if not 0<length<=1024:raise ValueError()
                body=json.loads(self.rfile.read(length))
                if not isinstance(body,dict) or set(body)!={'stage','case_id'} or not all(isinstance(x,str) for x in body.values()):
                    raise ValueError()
                with ASK_LOCK:
                    ensure_db()
                    select_document(q)
                    result=simulate_loss(conn,body['case_id'],body['stage'])
                return self.send(200,result)
            except Exception:
                return self.send(409,{'error':'Cannot simulate this stage. Reload the case and check its receipts.'})
        if u.path=='/api/permissions':
            if not self.can_confirm():return self.send(403,{'error':'Confirm permissions in the local operator UI.'})
            from conversation.confirmation import confirm
            from admin.screen import ensure_case_proof
            try:
                length=int(self.headers.get('Content-Length') or 0)
                if not 0<length<=65536:raise ValueError('Invalid review length.')
                body=json.loads(self.rfile.read(length))
                if not isinstance(body,dict) or set(body)-{'visible_ms'}!={'case_id','revision','choices'}:
                    raise ValueError('Invalid attachment review.')
                with ASK_LOCK:
                    ensure_db()
                    select_document(q)
                    selection=multi.selected(conn)
                    if not selection or body['case_id']!=selection[0]['case_id']:
                        raise ValueError('Review does not belong to this case.')
                    ensure_case_proof(conn,selection)
                    result=confirm(conn,body['case_id'],body['revision'],body['choices'],visible_ms=body.get('visible_ms'))
                return self.send(200,result)
            except (OSError,ValueError,TypeError) as error:
                return self.send(409,{'error':str(error) if isinstance(error,ValueError) else 'Review is unavailable.'})
            except Exception:
                return self.send(503,{'error':'Unable to save attachment decisions. Reload the case.'})
        if u.path != "/api/ask": return self.send(404, {"error": "not found"})
        try:
            length = int(self.headers.get('Content-Length') or 0)
            if not 0 <= length <= 16384: raise ValueError('invalid body size')
            body = json.loads(self.rfile.read(length) or b'{}')
            if not isinstance(body, dict) or not isinstance(body.get('question', ''), str): raise ValueError('invalid question')
        except (ValueError, TypeError): return self.send(400, {'error': 'invalid request body'})
        question = (body.get("question") or "").strip()
        if len(question) > 2000: return self.send(400, {"error": "question exceeds 2000 characters; nothing was submitted"})
        if not question: return self.send(400, {"error": "empty question"})
        from case_session import selected_request
        # SliceLedger atomically reserves the global day allowance across
        # cases. Hold locks for competing turns only, never for another case.
        try:
            with selected_request(q,LAUNCH_RUN,LAUNCH_LEDGER) as (active, ledger):
                if active is not None:
                    from conversation.confirmation import require_resolved
                    from conversation.service import current
                    require_resolved(current(active,multi.selected(active)[0]['case_id']))
                    if DAILY_CAP and spent_today(active)>=DAILY_CAP:
                        return self.send(429,{'error':'Daily budget exhausted'})
                    rec=chat.ask_turn(body.get("session") or "ui",question,body.get("request_id") or uuid.uuid4().hex,
                        resume_request_id=body.get('resume_request_id'),connection=active,ledger_path=ledger)
                    return self.send(200,rec)
        except (ValueError,OSError) as e:return self.send(409,{'status':'CLARIFY','error':str(e)})
        except chat.ask.AnswerBudgetRequired as e:return self.send(500,{'error':str(e)})
        except Exception as e:return self.send(500,{'error':type(e).__name__})
        if not ASK_LOCK.acquire(timeout=300): return self.send(503, {"error": "another question is still being answered"})
        try:
            ensure_db()
            try: select_document(q)
            except (ValueError, OSError) as e: return self.send(409, {'status': 'CLARIFY', 'error': str(e)})
            from conversation.confirmation import require_resolved
            from conversation.service import current
            selection=multi.selected(conn)
            if selection:
                try:require_resolved(current(conn,selection[0]['case_id']))
                except ValueError as error:return self.send(409,{'error':str(error)})
            if DAILY_CAP and spent_today() >= DAILY_CAP: return self.send(429, {"error": f"today's question budget (${DAILY_CAP:.2f}) is used up; try again tomorrow"})
            rec = chat.ask_turn(body.get("session") or "ui", question, body.get("request_id") or uuid.uuid4().hex,
                                **({'resume_request_id':body['resume_request_id']} if 'resume_request_id' in body else {}))
            return self.send(200, enrich(rec))
        except Exception as e:
            return self.send(500, {"error": f"{type(e).__name__}: {e}"})
        finally: ASK_LOCK.release()

    def get_upload(self,path,q):
        try:
            if path=='/api/uploads':return self.send(200,{'jobs':[public_job(j) for j in UPLOADS.list((q.get('case_id') or [None])[0])]})
            match=re.fullmatch(r'/api/uploads/([0-9a-f]{32})',path)
            if match:return self.send(200,public_job(UPLOADS.state(match[1])))
            match=re.fullmatch(r'/api/uploads/([0-9a-f]{32})/files/(\d+)/preview',path)
            if match:
                job=UPLOADS.get(match[1]);index=int(match[2]);page=int((q.get('page') or ['1'])[0])
                if not 0<=index<len(job['files']) or not 1<=page<=job['files'][index].get('pages',0):raise ValueError('no such extracted page')
                run=UPLOADS.folder(match[1])/'documents'/f'{index:03d}'
                admission=json.loads((run/'receipts/a2_admission.json').read_text())
                if admission.get('status')!='ok':raise ValueError('document is not admitted')
                receipt=json.loads((run/'receipts/local_extraction.json').read_text())
                name=f'p{page:03d}.json';source=run/'raw/local_text'/name
                if receipt['status']!='ok' or upload_digest(source)!=receipt['artifact_sha256'].get(name):raise ValueError('preview integrity check failed')
                data=json.loads(source.read_text())
                if data.get('source_sha256')!=job['files'][index]['sha256']:raise ValueError('preview belongs to another document')
                for field in ('native_text','ocr_text'):
                    if len(data[field])>100000:data[field]=data[field][:100000];data['text_truncated']=True
                return self.send(200,data)
            return self.send(404,{'error':'upload route not found'})
        except (ValueError,KeyError,OSError) as error:return self.send(409,{'error':'Upload or preview is unavailable: '+type(error).__name__})

    def post_upload(self,path):
        try:
            length=int(self.headers.get('Content-Length') or 0)
            match=re.fullmatch(r'/api/uploads/([0-9a-f]{32})/files/(\d+)',path)
            if match:
                old_timeout=self.connection.gettimeout();self.connection.settimeout(60)
                try:job=UPLOADS.receive(match[1],int(match[2]),self.rfile,length)
                finally:self.connection.settimeout(old_timeout)
                return self.send(200,public_job(job))
            if not 0<=length<=16384:raise ValueError('invalid upload request size')
            body=json.loads(self.rfile.read(length) or b'{}')
            if not isinstance(body,dict):raise ValueError('invalid upload request')
            if path=='/api/uploads':
                if set(body)-{'case_id','case_name','files'}:raise ValueError('unexpected upload setting; budgets and execution settings cannot be supplied here')
                return self.send(201,public_job(UPLOADS.create(body.get('case_id'),body.get('files'),body.get('case_name'))))
            match=re.fullmatch(r'/api/uploads/([0-9a-f]{32})/start',path)
            if match:
                if body:raise ValueError('start does not accept execution settings')
                job=UPLOADS.submit(match[1]);UPLOADS.launch(match[1]);return self.send(202,public_job(job))
            return self.send(404,{'error':'upload route not found'})
        except Conflict as error:return self.send(409,{'error':str(error)})
        except (ValueError,TypeError,OSError) as error:return self.send(400,{'error':str(error) if isinstance(error,ValueError) else 'upload could not be completed'})

server=ThreadingHTTPServer((a.host,a.port),H)
if tls:server.socket=tls.wrap_socket(server.socket,server_side=True)
scheme='https' if tls else 'http'
print(f"Demo UI for run {RUN.name} at {scheme}://localhost:{a.port}/ (access code required)",flush=True)
server.serve_forever()
