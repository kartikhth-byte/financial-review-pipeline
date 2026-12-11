#!/usr/bin/env python3
"""C2 verify (read-only): does the database still hold, and index, everything this run produced?
Checks every expected chunk is stored, has an embedding and a full-text vector, and that the original
email and PDF bytes read back with the hashes recorded at intake. Writes receipts/c2_verify.json. Changes nothing."""
import argparse, hashlib, json, sys
from pathlib import Path
import db
ap = argparse.ArgumentParser(); ap.add_argument("--run", required=True); ap.add_argument("--chunks", required=True); a = ap.parse_args()
RUN, CH = Path(a.run), Path(a.chunks)
try:
    conn = db.connect()
except Exception as e:
    rc = {"stage": "c2_verify", "status": "failed", "reason": f"database unreachable: {type(e).__name__}: {e}"}
    (RUN / "receipts/c2_verify.json").write_text(json.dumps(rc, indent=1)); sys.exit("STOP: " + rc["reason"])
expected = {json.loads(l)["chunk_id"] for l in open(CH / "chunks.jsonl")}
stored = {r[0] for r in conn.execute("SELECT chunk_id FROM chunks")}
indexed = {r[0] for r in conn.execute("SELECT chunk_id FROM chunks WHERE embedding IS NOT NULL AND tsv IS NOT NULL")}
a1 = json.loads((RUN / "receipts/a1_intake.json").read_text()); a2 = json.loads((RUN / "receipts/a2_admission.json").read_text())
want = [a1["input"]["sha256"]] + [x["sha256"] for x in a2["admitted"]]
back = []
for h in want:
    row = conn.execute("SELECT content FROM sources WHERE sha256=%s", (h,)).fetchone()
    back.append({"sha256": h, "status": "missing" if row is None else ("ok" if hashlib.sha256(bytes(row[0])).hexdigest() == h else "MISMATCH")})
rc = {"stage": "c2_verify", "chunks_expected": len(expected), "stored": len(stored & expected), "indexed": len(indexed & expected),
      "missing_from_db": sorted(expected - stored)[:20], "chunks_in_db_not_from_this_run": len(stored - expected), "stored_not_indexed": sorted((stored - indexed) & expected)[:20], "source_readback": back}
rc["status"] = "ok" if rc["chunks_expected"] == rc["stored"] == rc["indexed"] and all(b["status"] == "ok" for b in back) else "failed"
(RUN / "receipts/c2_verify.json").write_text(json.dumps(rc, indent=1)); print(json.dumps(rc, indent=1))
sys.exit(0 if rc["status"] == "ok" else 1)
