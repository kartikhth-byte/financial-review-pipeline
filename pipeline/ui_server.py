#!/usr/bin/env python3
"""Demo UI server: chat with the stored report, see every number's source on the page image, and the run's evidence.
Standard library only. Every /api and /page request needs the access token printed at start (the page URL carries it).
  python ui_server.py --run <run folder> [--host 127.0.0.1] [--port 8765]"""
import argparse, io, json, mimetypes, os, re, secrets, threading, uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs

ap = argparse.ArgumentParser(); ap.add_argument("--run", required=True); ap.add_argument("--host", default="127.0.0.1"); ap.add_argument("--port", type=int, default=int(os.environ.get("PORT", 8765)))
a = ap.parse_args(); RUN = Path(a.run).resolve(); os.environ["PIPELINE_RUN"] = str(RUN)
os.environ.setdefault("ANSWER_BUDGET_USD", "6")
import chat, tools                                   # after PIPELINE_RUN is set
HERE = Path(__file__).parent; REPO = HERE.parent; TOKEN = os.environ.get("UI_TOKEN") or secrets.token_urlsafe(16)
ASK_LOCK = threading.Lock()                          # one model conversation at a time (shared DB connection, shared budget)
conn = tools.conn
import db
DB_LOCK = threading.Lock()
def ensure_db():
    """Hosted databases drop idle connections; reconnect once and hand the new connection to every module."""
    global conn
    with DB_LOCK:
        try: conn.execute("SELECT 1"); return
        except Exception: pass
        new = db.connect(); tools.conn = chat.conn = conn = new

# ---- where things are on the page (bounding boxes come from Reader 1's layout; pages are the upright renders)
jl = lambda p: [json.loads(l) for l in open(p)] if p.exists() else []
BLOCK_BOX = {f"p{b['page']:03d}_b{b['block_id']}": (b["page"], b.get("bbox")) for b in jl(RUN / "stageB/canonical/blocks.jsonl")}
TABLE_BOX = {}
for c in jl(RUN / "stageB/canonical/cells.jsonl"):
    if c.get("r1_table_bbox"): TABLE_BOX.setdefault(c["table"], c["r1_table_bbox"])
PAGE_SIZE = {}
QUESTIONS = json.loads((HERE / "questions.json").read_text())
IMG_CACHE = {}

import csv as _csv
MANIFEST = {int(r["page"]): r for r in _csv.DictReader(open(RUN / "manifest/pages.csv"))} if (RUN / "manifest/pages.csv").exists() else {}
_PDF = {}
def page_image(p):
    """The upright page image the readers saw: the run's PNG if it is here, else re-rendered from the PDF bytes stored in the
    database with the rotation recorded at render time, and checked against the recorded pixel hash."""
    from PIL import Image
    f = RUN / f"pages/p{p:03d}.png"
    if f.exists(): return Image.open(f).convert("RGB"), "run file"
    if "doc" not in _PDF:
        import pypdfium2
        row = conn.execute("SELECT content FROM sources WHERE kind='attachment' ORDER BY stored_at LIMIT 1").fetchone()
        _PDF["doc"] = pypdfium2.PdfDocument(bytes(row[0]))
    im = _PDF["doc"][p - 1].render(scale=300 / 72).to_pil().convert("RGB")
    ang = int(float(MANIFEST.get(p, {}).get("rotation_applied") or 0))
    if ang: im = im.rotate(-ang, expand=True)
    import hashlib
    same = hashlib.sha256(f"{im.width}x{im.height}:".encode() + im.tobytes()).hexdigest() == MANIFEST.get(p, {}).get("upright_pixel_sha256")
    return im, "re-rendered from stored PDF" + ("; pixels identical to the run" if same else "; pixels differ slightly from the run (renderer version)")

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
        d["page_size"] = page_size(d["page"]); return d
    r = conn.execute("SELECT chunk_id, kind, page, source_ref, text, source_units, section, entity FROM chunks WHERE chunk_id=%s", (sid,)).fetchone()
    if r:
        d = dict(zip(["chunk_id", "kind", "page", "source_ref", "text", "source_units", "section", "entity"], r)); d["type"] = "passage"
        units = d["source_units"] or []
        d["boxes"] = [BLOCK_BOX[u][1] for u in units if u in BLOCK_BOX and BLOCK_BOX[u][1]]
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
    r = conn.execute("SELECT page, msg_key FROM chunks WHERE chunk_id=%s", (sid,)).fetchone()
    if r and r[0]: return {"id": sid, "kind": "text", "page": r[0], "label": f"Page {r[0]}"}
    key = r[1] if r else sid
    m = conn.execute("SELECT sent FROM messages WHERE msg_key=%s", (key,)).fetchone()
    if m: return {"id": sid, "kind": "email", "page": None, "label": "Email of " + m[0].strftime("%-d %b")}
    for c in calcs or []:
        if c.get("calc_id") == sid: return {"id": sid, "kind": "calc", "page": None, "label": "Calculation"}
    return {"id": sid, "kind": "missing", "page": None, "label": "Not found"}

def enrich(rec):
    calcs = rec.get("calculations", [])
    ids = {s for c in (rec.get("answer") or {}).get("claims", []) for s in c.get("sources", [])}
    rec["source_info"] = {s: brief(s, calcs) for s in ids}
    return rec

def summary():
    """Plain-language checklist of what the run proved, built only from its receipts."""
    J = lambda p: json.loads(p.read_text()) if p.exists() else {}
    a3, r1, r2 = J(RUN / "receipts/a3_render.json"), J(RUN / "receipts/a4_reader1.json"), J(RUN / "receipts/a5_reader2_sonnet.json")
    ch, st, ver = J(RUN / "stageC/chunk_summary.json"), J(RUN / "receipts/c2_store.json"), J(RUN / "receipts/c2_verify.json")
    ink, idem, rst, adm = J(RUN / "receipts/b3_ink_coverage.json"), J(RUN / "receipts/c2_idempotency.json"), J(RUN / "receipts/restart_unchanged.json"), J(RUN / "receipts/a2_admission.json")
    demos = J(HERE.parent / "demos/results/results.json") or []
    acc = J(RUN / "accuracy/summary.json") or J(REPO / "evaluation/results/final_code_summary.json")
    n = a3.get("pdf_page_count")
    items = [
        ("The email was virus-scanned before anything was opened", adm.get("status") == "ok", adm.get("summary", "")),
        (f"All {n} pages were read by two different readers", r1.get("status") == "ok" and r2.get("status") == "ok", f"Reader 1: {r1.get('summary','')}; reader 2: {r2.get('summary','')}"),
        ("Nothing extracted was lost on the way into the database", ch.get("units_missing") == 0 and ver.get("status") == "ok",
            f"{ch.get('units_total','?')} pieces, {ch.get('units_missing','?')} missing; {ver.get('stored','?')} of {ver.get('chunks_expected','?')} stored and searchable"),
        ("Every printed area of every page was accounted for", ink.get("status") == "ok", f"{ink.get('ink_covered_pct','?')}% covered by extracted text; the rest reviewed by eye"),
        ("Running it twice, or restarting the database, changes nothing", idem.get("status") == "ok" and rst.get("status") == "ok", ""),
    ]
    if acc and "gold" in acc:
        g, an, su = acc["gold"], acc.get("answers", {}), acc.get("suite", {})
        items.append((f"{g['correct']} of {g['total']} hand-checked facts read correctly", g["correct"] == g["total"], f"{g.get('cells', '')} table cells; numeric precision {g.get('precision', '')}; 9 pages checked by hand"))
        if an: items.append((f"{an['correct']} of {an['total']} answer fields match the frozen answer key", an["correct"] == an["total"], f"key {an.get('key', '')}; {an.get('v1_score', '')} before one logged correction; {an.get('must_not_pass')}/{an.get('must_not_total')} 'must not' rules kept"))
        if su: items.append((f"{su['after_log']} of {su['total']} question types answered correctly", su["after_log"] == su["total"], f"{su['frozen_pass']}/{su['total']} by the frozen rules; {su.get('note', '')}"))
    elif acc: items.append((f"{acc['correct']} of {acc['total']} hand-checked facts read correctly", acc["correct"] == acc["total"], acc.get("note", "")))
    if demos: items.append((f"{sum(d['pass'] for d in demos)} of {len(demos)} break-it tests stopped safely", all(d["pass"] for d in demos),
                            ", ".join(d["demo"].replace("_", " ") for d in demos)))
    return {"items": [{"text": t, "ok": bool(ok), "detail": d} for t, ok, d in items], "demos": demos}

def assessment():
    """The email's questions as the batch run answered them, each field next to the frozen key's expected value."""
    sf = next((f for f in (RUN / "accuracy/answer_score.json", REPO / "evaluation/results/final_code_answers/answer_score_reviewed.json") if f.exists()), None)
    sc = json.loads(sf.read_text()) if sf else {"fields": []}
    adir = RUN / "answers_final_code" if (RUN / "answers_final_code").is_dir() and sf and "final_code" in str(sf) else RUN / "answers"
    by = {}
    for r in sc["fields"]: by.setdefault(r["question"], []).append(r)
    out = []
    for q in QUESTIONS:
        f = adir / f"{q['id']}.json"
        if not f.exists(): continue
        rec = enrich(json.loads(f.read_text()))
        out.append({"id": q["id"], "question": q["question"], "record": rec, "fields": by.get(q["id"], [])})
    return {"questions": out, "key": sc.get("summary", {}).get("answer_key_sha256", "")}

DAILY_CAP = float(os.environ.get("DAILY_CAP_USD", "0") or 0)   # 0 = no daily cap (local use)
def spent_today():
    rows = conn.execute("SELECT record->'usage' FROM chat_turns WHERE created_at > now() - interval '1 day'").fetchall()
    return sum(((u or {}).get("in", 0) * 4 + (u or {}).get("out", 0) * 20) / 1e6 for (u,) in rows)

PAGE_HTML = (HERE / "ui.html").read_text()

class H(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args): pass
    def send(self, code, body, ctype="application/json"):
        b = body if isinstance(body, bytes) else (json.dumps(body, default=str) if ctype == "application/json" else body).encode()
        self.send_response(code); self.send_header("Content-Type", ctype); self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-store"); self.end_headers(); self.wfile.write(b)
    def authed(self, q):
        return secrets.compare_digest(self.headers.get("X-Token") or (q.get("token") or [""])[0], TOKEN)
    def do_GET(self):
        u = urlparse(self.path); q = parse_qs(u.query)
        if u.path == "/": return self.send(200, PAGE_HTML, "text/html; charset=utf-8")
        if u.path == "/favicon.ico": return self.send(204, b"", "image/x-icon")
        if u.path == "/healthz":
            try: ensure_db(); return self.send(200, {"ok": True})
            except Exception as e: return self.send(503, {"ok": False, "error": type(e).__name__})
        if not self.authed(q): return self.send(403, {"error": "missing or wrong token"})
        try: ensure_db()
        except Exception as e: return self.send(503, {"error": f"database unreachable: {type(e).__name__}"})
        m = re.match(r"^/page/(\d+)\.jpg$", u.path)
        if m:
            p = int(m.group(1))
            return self.send(200, page_jpeg(p), "image/jpeg") if p in MANIFEST or (RUN / f"pages/p{p:03d}.png").exists() else self.send(404, {"error": "no such page"})
        if u.path == "/api/meta":
            ev = (RUN / "evidence.json"); stages = json.loads(ev.read_text())["stages"] if ev.exists() else {}
            return self.send(200, {"run": RUN.name, "questions": QUESTIONS, "stages": stages})
        if u.path == "/api/evidence":
            demos = HERE.parent / "demos/results/DEMOS.md"
            acc = RUN / "accuracy/report.md"
            return self.send(200, {"evidence": (RUN / "EVIDENCE.md").read_text() if (RUN / "EVIDENCE.md").exists() else "No EVIDENCE.md in this run.",
                                   "demos": demos.read_text() if demos.exists() else "Failure demos not run yet.",
                                   "accuracy": acc.read_text() if acc.exists() else ""})
        if u.path == "/api/history":
            turns = chat.history((q.get("session") or [""])[0])
            for t in turns: enrich(t["record"])
            return self.send(200, {"turns": turns})
        if u.path == "/api/summary": return self.send(200, summary())
        if u.path == "/api/assessment": return self.send(200, assessment())
        if u.path == "/api/source":
            sid = (q.get("id") or [""])[0]; calcs = []
            rid = (q.get("request_id") or [""])[0]
            if rid.startswith("batch:"):
                f = RUN / "answers" / (rid[6:] + ".json")
                calcs = json.loads(f.read_text()).get("calculations", []) if f.exists() and "/" not in rid[6:] else []
            elif rid:
                row = conn.execute("SELECT record FROM chat_turns WHERE request_id=%s", (rid,)).fetchone()
                calcs = (row[0] or {}).get("calculations", []) if row else []
            return self.send(200, source(sid, calcs))
        return self.send(404, {"error": "not found"})
    def do_POST(self):
        u = urlparse(self.path); q = parse_qs(u.query)
        if not self.authed(q): return self.send(403, {"error": "missing or wrong token"})
        try: ensure_db()
        except Exception as e: return self.send(503, {"error": f"database unreachable: {type(e).__name__}"})
        if u.path != "/api/ask": return self.send(404, {"error": "not found"})
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        question = (body.get("question") or "").strip()[:2000]
        if not question: return self.send(400, {"error": "empty question"})
        if DAILY_CAP and spent_today() >= DAILY_CAP: return self.send(429, {"error": f"today's question budget (${DAILY_CAP:.2f}) is used up; try again tomorrow"})
        if not ASK_LOCK.acquire(timeout=300): return self.send(503, {"error": "another question is still being answered"})
        try:
            rec = chat.ask_turn(body.get("session") or "ui", question, body.get("request_id") or uuid.uuid4().hex)
            return self.send(200, enrich(rec))
        except Exception as e:
            return self.send(500, {"error": f"{type(e).__name__}: {e}"})
        finally: ASK_LOCK.release()

shown = "<the UI_TOKEN you set>" if os.environ.get("UI_TOKEN") and os.environ.get("HIDE_TOKEN") else TOKEN
print(f"Demo UI for run {RUN.name}\n  open: http://{'localhost' if a.host in ('127.0.0.1', '0.0.0.0') else a.host}:{a.port}/?token={shown}\n  (keep this token private: it allows paid questions within ANSWER_BUDGET_USD={os.environ.get('ANSWER_BUDGET_USD')}, daily cap {DAILY_CAP or 'off'})", flush=True)
ThreadingHTTPServer((a.host, a.port), H).serve_forever()
