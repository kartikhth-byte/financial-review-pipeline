#!/usr/bin/env python3
"""Fingerprint the stored corpus (row counts + SHA-256 over every row, in key order). Used to prove a repeat run or a
database restart changed nothing, and by chat.py to drop conversation context if the data changed.
Usage: fingerprint.py <out.json>"""
import hashlib, json, sys
import db
TABLES = [("sources", "sha256", "sha256, size"), ("messages", "msg_key", "msg_key, sent, body"), ("pages", "page", "page, printed_page, section"),
          ("cells", "cell_id", "cell_id, value, unit, entity, period"), ("chunks", "chunk_id", "chunk_id, text, embed_model, embedding IS NOT NULL")]
def compute(conn):
    fp = {}
    for t, key, cols in TABLES:
        h = hashlib.sha256(); n = 0
        for row in conn.execute(f"SELECT {cols} FROM {t} ORDER BY {key}"): h.update(repr(row).encode()); n += 1
        fp[t] = {"count": n, "sha256": h.hexdigest()}
    return fp
def short(fp): return hashlib.sha256(json.dumps(fp, sort_keys=True).encode()).hexdigest()[:16]
if __name__ == "__main__":
    fp = compute(db.connect())
    open(sys.argv[1], "w").write(json.dumps(fp, indent=1)); print(json.dumps({k: v["count"] for k, v in fp.items()}))
