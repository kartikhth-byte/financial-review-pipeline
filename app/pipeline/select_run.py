"""Bind an explicit document run to the identity it was stored under."""

import json
import re
import sys
from pathlib import Path
from documents import identifier


def selection(run):
    run = Path(run).resolve()
    if json.loads((run / "receipts/c2_verify.json").read_text()).get("status") != "ok":
        raise ValueError("storage verification did not pass")
    root = run.parent.parent
    receipt = root / "receipts/process_email.json"
    if run.parent.name == "documents" and receipt.exists():
        data = json.loads(receipt.read_text())
        docs = [
            d
            for d in data["documents"]
            if d.get("run") and (root / d["run"]).resolve() == run and d.get("status", "").startswith("ready")
        ]
        sha = data["email"]["sha256"]
        if len(docs) != 1 or not re.fullmatch("[0-9a-f]{64}", sha):
            raise ValueError("ambiguous case receipt")
        return identifier(data["case_id"]), identifier(docs[0]["document_id"]), sha
    if run.parent.name == "documents":
        job = json.loads((root / "job.json").read_text())
        docs = [d for d in job["files"] if f"{d['index']:03d}" == run.name and d["status"] == "ready"]
        if len(docs) != 1:
            raise ValueError("upload not ready")
        return identifier(job["case_id"]), identifier(docs[0]["document_id"]), ""
    return ()


def ledger_for(run, launch_run, launch_ledger):
    """Keep an explicitly configured launch ledger within its original case."""
    run,launch_run=Path(run).resolve(),Path(launch_run).resolve()
    same_case=(run==launch_run or run.parent.name=='documents' and run.parent==launch_run.parent)
    if same_case and launch_ledger:return Path(launch_ledger)
    if run.parent.name=='documents':
        root=run.parent.parent
        receipt=root/'receipts/process_email.json'
        if receipt.exists():
            digest=json.loads(receipt.read_text())['email']['sha256']
            if not re.fullmatch(r'[0-9a-f]{64}',digest):raise ValueError('invalid case identity')
            return root.parent/'.budgets'/(digest+'.jsonl')
        return root/'logs/slice.jsonl'
    return run/'logs/slice.jsonl'


if __name__ == "__main__":
    try:
        print(*selection(sys.argv[1]))
    except (KeyError, OSError, ValueError, TypeError) as exc:
        raise SystemExit("STOP: select a case with a complete verified receipt") from exc
