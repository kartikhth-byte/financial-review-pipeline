"""Shared paths, hashing, receipts and stage gates for the pipeline run."""
import hashlib, json, os, sys, time, platform
from pathlib import Path

RUN = Path(os.environ.get("PIPELINE_RUN", "/workspace/pipeline_run"))
D = {k: RUN / k for k in ["input", "staging", "quarantine", "admitted", "pages", "raw", "receipts", "manifest", "logs"]}
for p in D.values(): p.mkdir(parents=True, exist_ok=True)

EXPECTED = {  # supplied test input; a different input is allowed but is recorded as "unexpected"
    "eml_sha256": "a65dec29efd2665601dd9417ecf84f124a651a520e6eb1427367a1724086a805",
    "pdf_sha256": "fe89016601a8cee2c78a991c6269a2227c7e395a7dfa87435008db8c4ef35369",
}

def sha256_file(p, buf=1 << 20):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        while b := f.read(buf): h.update(b)
    return h.hexdigest()

def now(): return time.strftime("%Y-%m-%dT%H:%M:%S%z")

def write_receipt(stage, status, **fields):
    """Every stage ends by writing exactly one receipt. status: ok | failed | held."""
    r = {"stage": stage, "status": status, "written_at": now(), "host": platform.node(), **fields}
    p = D["receipts"] / f"{stage}.json"
    tmp = p.with_suffix(".tmp"); tmp.write_text(json.dumps(r, indent=1, ensure_ascii=False)); tmp.replace(p)
    print(f"[{stage}] {status.upper()}", {k: v for k, v in fields.items() if k in ("reason", "summary")})
    return r

def require(stage):
    """Gate: refuse to run unless the named earlier stage succeeded."""
    p = D["receipts"] / f"{stage}.json"
    if not p.exists(): sys.exit(f"STOP: stage '{stage}' has no receipt. Run it first.")
    r = json.loads(p.read_text())
    if r["status"] != "ok": sys.exit(f"STOP: stage '{stage}' status is '{r['status']}' ({r.get('reason','')}). Nothing downstream may run.")
    return r
