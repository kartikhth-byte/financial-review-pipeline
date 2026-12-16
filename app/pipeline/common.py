"""Shared paths, hashing, receipts and stage gates for the pipeline run."""
import hashlib, json, os, sys, time, platform
from pathlib import Path

RUN = Path(os.environ.get("PIPELINE_RUN") or Path.cwd() / "pipeline_run")
D = {k: RUN / k for k in ["input", "staging", "quarantine", "admitted", "pages", "raw", "receipts", "manifest", "logs"]}
def prepare_run():
    """Only a stage launch may initialise directories."""
    for path in D.values():
        path.mkdir(parents=True, exist_ok=True)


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
