#!/usr/bin/env python3
"""Stage C2: store sources, messages, pages, labelled cells and chunks in Postgres; embed and index every chunk.
Idempotent: re-running with the same inputs changes nothing (upserts keyed by content). Verifies:
 - original email and PDF bytes read back from the database with identical SHA-256
 - count(chunks) == count(chunks with embedding) == count(chunks with full-text vector)"""
import argparse, csv, hashlib, json, sys, time, math
from pathlib import Path
import db, embed, documents
import storage_contract as contract
ap = argparse.ArgumentParser(); ap.add_argument("--run", required=True); ap.add_argument("--chunks", required=True)
ap.add_argument('--case-id'); ap.add_argument('--document-id'); ap.add_argument('--document-name'); ap.add_argument('--case-name')
ap.add_argument('--defer-ready', action='store_true', help='Keep a newly registered document hidden until independent verification')
a = ap.parse_args()
RUN, CH = Path(a.run), Path(a.chunks)
registering = any((a.case_id, a.document_id, a.document_name, a.case_name))
if registering and not all((a.case_id, a.document_id, a.document_name)):
    ap.error('--case-id, --document-id and --document-name are required together')
conn = db.connect(raw=registering)
if getattr(conn, '_pipeline_documents', None): sys.exit('STOP: store one document at a time; unset PIPELINE_DOCUMENT_IDS')
conn.execute("BEGIN")
conn.execute("SELECT pg_advisory_xact_lock(71853409)")
if registering:
    document = documents.register(conn, a.case_id, a.document_id, a.document_name, RUN, a.case_name)
    documents.bind(conn, document, creating=True)
elif documents.current(conn) and Path(documents.current(conn)['run_path']) != RUN.resolve():
    sys.exit('STOP: selected document belongs to a different run')
V = db.vtype(conn); CAST = db.vcast(conn)
if V == "real[]": sys.exit("STOP: pgvector extension is required; real[] fallback is not acceptable for this execution")
conn.execute(f"""
CREATE TABLE IF NOT EXISTS sources (sha256 text PRIMARY KEY, kind text, filename text, size bigint, content bytea, stored_at timestamptz DEFAULT now());
CREATE TABLE IF NOT EXISTS messages (msg_key text PRIMARY KEY, message_id text, sent timestamptz, sender text, recipient text, subject text, body text, is_latest boolean, chrono int);
CREATE TABLE IF NOT EXISTS pages (page int PRIMARY KEY, printed_page text, section text, rotation_applied int, orientation_flag text);
CREATE TABLE IF NOT EXISTS cells (cell_id text PRIMARY KEY, page int, table_id text, table_title text, row_label text, row_index int, col_header text, col_index int,
  value text, r1 text, r2 text, r3 text, status text, verification text, scope text, period text, restated boolean, unit text, entity text, section text, association text);
CREATE TABLE IF NOT EXISTS chunks (chunk_id text PRIMARY KEY, kind text, page int, msg_key text, section text, entity text, table_id text, row_label text,
  unit text, source_ref text, text text, source_units jsonb, embedding {V}, embed_model text,
  metadata jsonb,
  tsv tsvector GENERATED ALWAYS AS (to_tsvector('english', coalesce(text,''))) STORED);
CREATE INDEX IF NOT EXISTS chunks_tsv ON chunks USING gin(tsv);
CREATE INDEX IF NOT EXISTS cells_lookup ON cells (page, table_id, row_label);
CREATE TABLE IF NOT EXISTS receipts (stage text, at timestamptz DEFAULT now(), body jsonb);
""")
conn.execute("ALTER TABLE chunks ADD COLUMN IF NOT EXISTS metadata jsonb")
conn.execute("ALTER TABLE cells ADD COLUMN IF NOT EXISTS association text")
conn.execute("CREATE TABLE IF NOT EXISTS corpus_identity (singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton), digest text NOT NULL)")
if 'vector' in V:
    try: conn.execute(f"CREATE INDEX IF NOT EXISTS chunks_vec ON chunks USING hnsw (embedding {db.vector_prefix(conn)}vector_cosine_ops)")
    except Exception as e: sys.exit(f"STOP: HNSW index could not be created: {e}")
sha = lambda b: hashlib.sha256(b).hexdigest()
# 1) original bytes, with readback
a1 = json.loads((RUN / "receipts/a1_intake.json").read_text()); a2 = json.loads((RUN / "receipts/a2_admission.json").read_text())
srcs = contract.source_files(RUN)
records = contract.load(RUN, CH)
digest = contract.identity(records, [x[2] for x in srcs])
old = conn.execute("SELECT digest FROM corpus_identity WHERE singleton=true").fetchone()
if old and old[0] != digest:
    sys.exit("STOP: database belongs to a different input or extraction. Use a fresh database; existing data was not changed.")
if not old and conn.execute("SELECT count(*) FROM chunks").fetchone()[0]:
    if not contract.valid(contract.verify_records(conn, records)):
        sys.exit("STOP: existing database does not exactly match this run. Use a fresh database.")
existing_sources = {r[0] for r in conn.execute("SELECT sha256 FROM sources")}
if existing_sources and existing_sources != {x[2] for x in srcs}:
    sys.exit("STOP: database contains sources from another input; use a fresh database")
readback = []
for kind, path, expect in srcs:
    if not path.exists(): sys.exit(f"STOP: original source file is missing: {path}")
    b = path.read_bytes()
    if sha(b) != expect: sys.exit(f"STOP: {path.name} hash differs from intake receipt")
    conn.execute("INSERT INTO sources (sha256, kind, filename, size, content) VALUES (%s,%s,%s,%s,%s) ON CONFLICT (sha256) DO NOTHING", (expect, kind, path.name, len(b), b))
    back = conn.execute("SELECT content FROM sources WHERE sha256=%s", (expect,)).fetchone()[0]
    readback.append({"kind": kind, "file": path.name, "status": "ok" if sha(bytes(back)) == expect else "MISMATCH", "sha256": expect})
for table, (cols, rows) in records.items():
    for row in rows:
        values = [json.dumps(v) if isinstance(v, (dict, list)) else v for v in row]
        conn.execute(f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({', '.join(['%s']*len(cols))}) ON CONFLICT ({cols[0]}) DO NOTHING", values)
chunks = [json.loads(l) for l in open(CH / "chunks.jsonl")]
have = {r[0] for r in conn.execute("SELECT chunk_id FROM chunks WHERE embedding IS NOT NULL AND embed_model=%s", (embed.name(),))}
# Old sentence-transformer receipts cannot prove that tokens beyond the
# first window were seen. Reuse only vectors with matching, saved coverage.
previous = CH / "store_receipt.json"
coverage = {}
if previous.is_file():
    prior = json.loads(previous.read_text())
    if prior.get("embed_model") == embed.name() and prior.get("status") == "ok":
        coverage = prior.get("embedding_windows", {})
todo = [c for c in chunks if c["chunk_id"] not in have or c["chunk_id"] not in coverage]
t0 = time.time()
for i in range(0, len(todo), 64):
    batch = todo[i:i+64]
    observations = []
    vecs = embed.embed([c["text"] for c in batch], coverage=observations)
    for chunk, observation in zip(batch, observations, strict=True):
        coverage[chunk["chunk_id"]] = observation
    if len(vecs) != len(batch): raise RuntimeError("embedding count mismatch")
    for c, v in zip(batch, vecs):
        if len(v) != db.DIM or not all(math.isfinite(x) for x in v) or not any(v): raise ValueError("invalid embedding vector")
        conn.execute(f"UPDATE chunks SET embedding=%s{CAST}, embed_model=%s WHERE chunk_id=%s", (v, embed.name(), c["chunk_id"]))
checks = contract.verify_records(conn, records)
if not contract.valid(checks): sys.exit("STOP: stored records do not match run: " + json.dumps(checks))
conn.execute("INSERT INTO corpus_identity VALUES (true,%s) ON CONFLICT DO NOTHING", (digest,))
# 4) reconciliation
ids_expected = {c["chunk_id"] for c in chunks}
stored = {r[0] for r in conn.execute("SELECT chunk_id FROM chunks")}
indexed = {r[0] for r in conn.execute("SELECT chunk_id FROM chunks WHERE embedding IS NOT NULL AND tsv IS NOT NULL")}
rec = {"chunks_expected": len(ids_expected), "chunks_stored": len(stored & ids_expected), "chunks_indexed": len(indexed & ids_expected),
       "missing_from_db": sorted(ids_expected - stored)[:20], "stored_not_indexed": sorted((stored - indexed) & ids_expected)[:20],
       "cells": conn.execute("SELECT count(*) FROM cells").fetchone()[0], "messages": conn.execute("SELECT count(*) FROM messages").fetchone()[0],
       "pages": conn.execute("SELECT count(*) FROM pages").fetchone()[0], "source_readback": readback, "vector_backend": V, "embed_model": embed.name(),
       "embedded_this_run": len(todo), "seconds": round(time.time() - t0, 1)}
rec["embedding_windows"] = {key: coverage[key] for key in sorted(ids_expected)}
rec["status"] = "ok" if rec["chunks_expected"] == rec["chunks_stored"] == rec["chunks_indexed"] and all(r["status"] == "ok" for r in readback) else "failed"
if documents.current(conn) and rec['status'] == 'ok':
    if not a.defer_ready: documents.ready(conn, documents.current(conn))
    rec['document'] = documents.public_info(documents.current(conn))
conn.execute("INSERT INTO receipts (stage, body) VALUES (%s,%s)", ("c2_store", json.dumps(rec)))
conn.execute("COMMIT" if rec["status"] == "ok" else "ROLLBACK")
(CH / "store_receipt.json").write_text(json.dumps(rec, indent=2) + "\n")
print(json.dumps({k: v for k, v in rec.items() if k != "embedding_windows"}, indent=1))
sys.exit(0 if rec["status"] == "ok" else 1)
