#!/usr/bin/env python3
"""Stage C2: store sources, messages, pages, labelled cells and chunks in Postgres; embed and index every chunk.
Idempotent: re-running with the same inputs changes nothing (upserts keyed by content). Verifies:
 - original email and PDF bytes read back from the database with identical SHA-256
 - count(chunks) == count(chunks with embedding) == count(chunks with full-text vector)"""
import argparse, csv, hashlib, json, sys, time
from pathlib import Path
import db, embed
ap = argparse.ArgumentParser(); ap.add_argument("--run", required=True); ap.add_argument("--chunks", required=True); a = ap.parse_args()
RUN, CH = Path(a.run), Path(a.chunks)
conn = db.connect(); V = db.vtype(conn); CAST = db.vcast(conn)
if V == "real[]": sys.exit("STOP: pgvector extension is required; real[] fallback is not acceptable for this execution")
conn.execute(f"""
CREATE TABLE IF NOT EXISTS sources (sha256 text PRIMARY KEY, kind text, filename text, size bigint, content bytea, stored_at timestamptz DEFAULT now());
CREATE TABLE IF NOT EXISTS messages (msg_key text PRIMARY KEY, message_id text, sent timestamptz, sender text, recipient text, subject text, body text, is_latest boolean, chrono int);
CREATE TABLE IF NOT EXISTS pages (page int PRIMARY KEY, printed_page text, section text, rotation_applied int, orientation_flag text);
CREATE TABLE IF NOT EXISTS cells (cell_id text PRIMARY KEY, page int, table_id text, table_title text, row_label text, row_index int, col_header text, col_index int,
  value text, r1 text, r2 text, r3 text, status text, verification text, scope text, period text, restated boolean, unit text, entity text, section text);
CREATE TABLE IF NOT EXISTS chunks (chunk_id text PRIMARY KEY, kind text, page int, msg_key text, section text, entity text, table_id text, row_label text,
  unit text, source_ref text, text text, source_units jsonb, embedding {V}, embed_model text,
  tsv tsvector GENERATED ALWAYS AS (to_tsvector('english', coalesce(text,''))) STORED);
CREATE INDEX IF NOT EXISTS chunks_tsv ON chunks USING gin(tsv);
CREATE INDEX IF NOT EXISTS cells_lookup ON cells (page, table_id, row_label);
CREATE TABLE IF NOT EXISTS receipts (stage text, at timestamptz DEFAULT now(), body jsonb);
""")
if V.startswith("vector"):
    try: conn.execute("CREATE INDEX IF NOT EXISTS chunks_vec ON chunks USING hnsw (embedding vector_cosine_ops)")
    except Exception as e: sys.exit(f"STOP: HNSW index could not be created: {e}")
sha = lambda b: hashlib.sha256(b).hexdigest()
# 1) original bytes, with readback
a1 = json.loads((RUN / "receipts/a1_intake.json").read_text()); a2 = json.loads((RUN / "receipts/a2_admission.json").read_text())
srcs = [("email", Path(a.run) / "input" / a1["input"]["file"], a1["input"]["sha256"])] + \
       [("attachment", Path(a.run) / "admitted" / x["file"], x["sha256"]) for x in a2["admitted"]]
readback = []
for kind, path, expect in srcs:
    if not path.exists():
        sys.exit(f"STOP: original source file is missing: {path}")
    b = path.read_bytes()
    if sha(b) != expect: sys.exit(f"STOP: {path.name} hash differs from intake receipt")
    conn.execute("INSERT INTO sources (sha256, kind, filename, size, content) VALUES (%s,%s,%s,%s,%s) ON CONFLICT (sha256) DO NOTHING", (expect, kind, path.name, len(b), b))
    back = conn.execute("SELECT content FROM sources WHERE sha256=%s", (expect,)).fetchone()[0]
    readback.append({"kind": kind, "file": path.name, "status": "ok" if sha(bytes(back)) == expect else "MISMATCH", "sha256": expect})
# 2) messages, pages, cells
for m in json.loads((RUN / "manifest/email_thread.json").read_text()):
    conn.execute("""INSERT INTO messages VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (msg_key) DO UPDATE SET body=EXCLUDED.body""",
                 (m["msg_key"], m["message_id"], m["sent"], m["from"], m["to"], m["subject"], m["body"], bool(m.get("is_latest")), m["chronological_order"]))
chunks = [json.loads(l) for l in open(CH / "chunks.jsonl")]
pp = {c["page"]: c.get("printed_page") for c in chunks if c.get("page") and c["kind"] == "text_section"}
sec = {c["page"]: c["section"] for c in chunks if c.get("page")}
for r in csv.DictReader(open(RUN / "manifest/pages.csv")):
    p = int(r["page"])
    conn.execute("INSERT INTO pages VALUES (%s,%s,%s,%s,%s) ON CONFLICT (page) DO NOTHING", (p, pp.get(p), sec.get(p), int(r["rotation_applied"] or 0), r["orientation_flag"]))
with conn.cursor() as cur:
    for c in map(json.loads, open(CH / "cells_labeled.jsonl")):
        cur.execute("""INSERT INTO cells VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (cell_id) DO NOTHING""",
            (c["cell_id"], c["page"], c["table"], c.get("table_title"), c["row_label"], c["row_index"], c["col_header"], c["col_index"], c["value"],
             c.get("r1"), c.get("r2"), c.get("r3"), c["status"], c["verification"], c.get("scope"), c.get("period"), bool(c.get("restated")), c.get("unit"), c["entity"], c["section"]))
# 3) chunks + embeddings (only chunks not already embedded with this model)
have = {r[0] for r in conn.execute("SELECT chunk_id FROM chunks WHERE embedding IS NOT NULL AND embed_model=%s", (embed.name(),))}
todo = [c for c in chunks if c["chunk_id"] not in have]
t0 = time.time()
for i in range(0, len(todo), 64):
    batch = todo[i:i + 64]; vecs = embed.embed([c["text"] for c in batch])
    with conn.cursor() as cur:
        for c, v in zip(batch, vecs):
            cur.execute(f"""INSERT INTO chunks (chunk_id, kind, page, msg_key, section, entity, table_id, row_label, unit, source_ref, text, source_units, embedding, embed_model)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s{CAST},%s) ON CONFLICT (chunk_id) DO UPDATE SET embedding=EXCLUDED.embedding, embed_model=EXCLUDED.embed_model""",
                (c["chunk_id"], c["kind"], c.get("page"), c.get("msg_key"), c.get("section"), c.get("entity"), c.get("table"), c.get("row_label"), c.get("unit"),
                 c["source_ref"], c["text"], json.dumps(c["source_units"]), v, embed.name()))
# 4) reconciliation
ids_expected = {c["chunk_id"] for c in chunks}
stored = {r[0] for r in conn.execute("SELECT chunk_id FROM chunks")}
indexed = {r[0] for r in conn.execute("SELECT chunk_id FROM chunks WHERE embedding IS NOT NULL AND tsv IS NOT NULL")}
rec = {"chunks_expected": len(ids_expected), "chunks_stored": len(stored & ids_expected), "chunks_indexed": len(indexed & ids_expected),
       "missing_from_db": sorted(ids_expected - stored)[:20], "stored_not_indexed": sorted((stored - indexed) & ids_expected)[:20],
       "cells": conn.execute("SELECT count(*) FROM cells").fetchone()[0], "messages": conn.execute("SELECT count(*) FROM messages").fetchone()[0],
       "pages": conn.execute("SELECT count(*) FROM pages").fetchone()[0], "source_readback": readback, "vector_backend": V, "embed_model": embed.name(),
       "embedded_this_run": len(todo), "seconds": round(time.time() - t0, 1)}
rec["status"] = "ok" if rec["chunks_expected"] == rec["chunks_stored"] == rec["chunks_indexed"] and all(r["status"] == "ok" for r in readback) else "failed"
conn.execute("INSERT INTO receipts (stage, body) VALUES (%s,%s)", ("c2_store", json.dumps(rec)))
(CH / "store_receipt.json").write_text(json.dumps(rec, indent=2) + "\n")
print(json.dumps(rec, indent=1))
sys.exit(0 if rec["status"] == "ok" else 1)
