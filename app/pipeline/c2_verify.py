#!/usr/bin/env python3
"""C2 verify (read-only): does the database still hold, and index, everything this run produced?
Checks every expected chunk is stored, has an embedding and a full-text vector, and that the original
email and PDF bytes read back with the hashes recorded at intake. Writes receipts/c2_verify.json. Changes nothing."""
import argparse, hashlib, json, sys
from pathlib import Path
import db, embed, documents
import storage_contract as contract
ap = argparse.ArgumentParser(); ap.add_argument("--run", required=True); ap.add_argument("--chunks", required=True)
ap.add_argument('--pending-case'); ap.add_argument('--pending-document'); a = ap.parse_args()
RUN, CH = Path(a.run), Path(a.chunks)
try:
    if bool(a.pending_case)!=bool(a.pending_document): raise ValueError('both pending case and document are required')
    conn = db.connect(raw=bool(a.pending_case))
    if a.pending_case: documents.bind(conn,documents.resolve(conn,a.pending_case,a.pending_document,include_pending=True))
    if getattr(conn, '_pipeline_documents', None): raise ValueError('verify one document at a time; unset PIPELINE_DOCUMENT_IDS')
except Exception as e:
    rc = {"stage": "c2_verify", "status": "failed", "reason": f"database unreachable: {type(e).__name__}: {e}"}
    (RUN / "receipts/c2_verify.json").write_text(json.dumps(rc, indent=1)); sys.exit("STOP: " + rc["reason"])
try:
    expected = {json.loads(l)["chunk_id"] for l in open(CH / "chunks.jsonl")}
    stored = {r[0] for r in conn.execute("SELECT chunk_id FROM chunks")}
    indexed = {r[0] for r in conn.execute("SELECT chunk_id FROM chunks WHERE embedding IS NOT NULL AND tsv IS NOT NULL")}
    a1 = json.loads((RUN / "receipts/a1_intake.json").read_text()); a2 = json.loads((RUN / "receipts/a2_admission.json").read_text())
    want = [s[2] for s in contract.source_files(RUN)]
    back = []
    for h in want:
        row = conn.execute("SELECT content FROM sources WHERE sha256=%s", (h,)).fetchone()
        back.append({"sha256": h, "status": "missing" if row is None else ("ok" if hashlib.sha256(bytes(row[0])).hexdigest() == h else "MISMATCH")})
    rc = {"stage": "c2_verify", "chunks_expected": len(expected), "stored": len(stored & expected), "indexed": len(indexed & expected),
          "missing_from_db": sorted(expected - stored)[:20], "chunks_in_db_not_from_this_run": len(stored - expected), "stored_not_indexed": sorted((stored - indexed) & expected)[:20], "source_readback": back}
    rc["chunk_ids_sha256"] = contract.chunk_id_digest(expected)
    rc["unexpected_sources"] = sorted({r[0] for r in conn.execute("SELECT sha256 FROM sources")} - set(want))
    prefix = db.vector_prefix(conn)
    rc["invalid_embeddings"] = [r[0] for r in conn.execute(f"SELECT chunk_id FROM chunks WHERE embed_model IS DISTINCT FROM %s OR {prefix}vector_dims(embedding) != %s OR {prefix}vector_norm(embedding)=0", (embed.name(), db.DIM))]
    if documents.current(conn): rc['document'] = documents.public_info(documents.current(conn))
    rc["record_checks"] = contract.verify_records(conn, contract.load(RUN, CH))
    rc["embed_model"], rc["embed_dim"] = embed.name(), db.DIM
    rc["status"] = "ok" if not rc["unexpected_sources"] and not rc["invalid_embeddings"] and contract.valid(rc["record_checks"]) and not (stored - expected) and rc["chunks_expected"] == rc["stored"] == rc["indexed"] and all(b["status"] == "ok" for b in back) else "failed"
    (RUN / "receipts/c2_verify.json").write_text(json.dumps(rc, indent=1)); print(json.dumps(rc, indent=1))
    sys.exit(0 if rc["status"] == "ok" else 1)
except Exception as e:
    rc = {"stage": "c2_verify", "status": "failed", "reason": f"verification could not complete: {type(e).__name__}: {e}"}
    (RUN / "receipts/c2_verify.json").write_text(json.dumps(rc, indent=1))
    sys.exit("STOP: " + rc["reason"])
