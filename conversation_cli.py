"""Optional local R4 activation. Use analyze-conversation.sh after offline intake."""
import argparse
import fcntl
import getpass
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import warnings

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "app/pipeline"))

import db
import documents
from admin.screen import ensure_case_proof, screen
from answer_graph.models import Models
from budget import SliceLedger
from conversation import service


class Stop(Exception):
    """Only fixed, operator-safe messages are shown."""


def case_path(value):
    root = ROOT / "cases"
    case = Path(value)
    if (not case.is_absolute() or root.is_symlink() or case.is_symlink()
            or not re.fullmatch(r"email-[0-9a-f]{24}", case.name)
            or case.resolve().parent != root or not case.is_dir()):
        raise Stop("Choose a completed email case in this checkout's cases folder.")
    return case.resolve()


def check(conn, case):
    cid = case.name
    receipts = case / "receipts"
    intake = json.loads((receipts / "process_email.json").read_text())
    source = intake["email"]["sha256"]
    if (not re.fullmatch(r"[0-9a-f]{64}", source) or cid != "email-" + source[:24]
            or intake.get("supervised_revision") or intake.get("case_id") != cid
            or intake.get("status") != "ok" or not intake.get("proof_required")
            or intake.get("proof_pending", True) or intake.get("proof_mismatches") != 0):
        raise Stop("Only a completed, verified offline import can be analyzed.")
    originals = [p for p in (case / "input").iterdir() if p.suffix.lower() in (".eml", ".msg")]
    if len(originals) != 1 or originals[0].is_symlink():
        raise Stop("The case needs exactly one original email.")
    with originals[0].open("rb") as fh:
        if hashlib.file_digest(fh, "sha256").hexdigest() != source:
            raise Stop("The original email no longer matches this case.")
    if conn.execute("SHOW server_encoding").fetchone()[0] != "UTF8":
        raise Stop("The case database must use UTF-8.")
    docs = [d for d in documents.catalog(conn) if d["case_id"] == cid]
    if (not any(d["document_id"] == "thread" and d["source_sha256"] == source for d in docs)
            or any(Path(d["run_path"]).resolve().parent.parent != case for d in docs)):
        raise Stop("The database and the case directory do not match.")
    original = json.loads((receipts / "conversation.json").read_text())
    if (original != {"status": "held", "reason": "intake budget disabled", "cost_usd": 0}
            or service.current(conn, cid) is not None):
        raise Stop("An analysis or review already exists. Open Email questions in the local UI.")
    ledger = case.parent / ".budgets" / (source + ".jsonl")
    if ledger.parent.is_symlink() or ledger.is_symlink() or (ledger.exists() and ledger.stat().st_size):
        raise Stop("Existing budget entries or an invalid ledger path. Inspect the case before any new spend.")
    verified = subprocess.run([sys.executable, "-B", str(ROOT / "verify_case.py"), str(case)],
                              capture_output=True, check=False)
    if verified.returncode:
        raise Stop("The offline receipt check failed. Review the case before analysis.")
    ensure_case_proof(conn, docs)
    proof = screen(conn, case)
    if proof["case_id"] != cid or not proof["rows"] or proof["red"]:
        raise Stop("Current stage checks found a discrepancy. Inspect the Admin dashboard.")
    return ledger


def authorization():
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise Stop("Live analysis requires an interactive terminal.")
    print("Anthropic will receive message text, sender details and attachment names.")
    print("Implied questions may also send permitted source text and page images.")
    print("Use only with permission. No GPU, paid OCR or interactive chat will be enabled.")
    amount = input("One-case budget in USD (0.01 to 2.00, blank cancels): ").strip()
    if not amount:
        return None
    if not re.fullmatch(r"(?:0|1|2)(?:\.[0-9]{1,2})?", amount) or not 0 < float(amount) <= 2:
        raise Stop("Enter a positive USD amount no greater than 2.00 with at most two decimals.")
    print(f"The ledger stops new reservations at 80% of this budget (USD {float(amount)*.8:.3f}).")
    print("The estimate uses bundled rates. Check your provider pricing and account limit first.")
    if input("Type ANALYZE to authorize this one paid analysis: ") != "ANALYZE":
        return None
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        key = getpass.getpass("Anthropic API key (hidden, one process only): ").strip()
    if not key:
        return None
    return amount, key


def activate(conn, case, live):
    # Hold this file lock across the preflight, prompts, inference and publication.
    with (case / "receipts/process_email.json").open("rb") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Stop("Another operator is analyzing this case.") from None
        ledger = check(conn, case)
        print("Local checks passed. No model calls made.")
        if not live:
            return 0
        permission = authorization()
        if not permission:
            print("Cancelled. No model calls made.")
            return 0
        amount, key = permission
        # Repeat the checks after user input. Never reuse another case's policy or ledger.
        if check(conn, case) != ledger:
            raise Stop("The case changed during confirmation.")
        import anthropic
        os.environ.update(SLICE_LEDGER=str(ledger), ANSWER_LEDGER=str(ledger),
                          SLICE_BUDGET_USD=amount, RUN_BUDGET_USD=amount,
                          ANSWER_BUDGET_USD=str(min(.50, float(amount))), OCR_BUDGET_USD="0")
        with anthropic.Anthropic(api_key=key, max_retries=0, timeout=120) as client:
            models = Models(SliceLedger(), "intake", case.name, client)
            result = service.analyze(conn, case, models=models)
        print(f"Conversation {result['status']}. Recorded USD {result['cost_usd']:.6f}.")
        print(f"Messages {len(result['act_counts'])}, actions and statements {len(result['acts'])}, "
              f"open questions {len(result['open_questions'])}, holds {len(result['held'])}.")
        if (result.get("review") or {}).get("status") == "pending":
            print("Attachment review required. Resolve it in the local UI before using the files.")
        print("Open Email questions for the analysis, citations and any holds.")
        return 0 if result["status"] == "ok" else 3


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--run", action="store_true")
    parser.add_argument("case")
    args = parser.parse_args()
    try:
        case = case_path(args.case)
        with db.connect(raw=True) as conn:
            return activate(conn, case, args.run)
    except (KeyboardInterrupt, EOFError):
        print("Interrupted. Check for an existing reservation before retrying.", file=sys.stderr)
    except Stop as exc:
        print("STOP.", exc, file=sys.stderr)
    except Exception as exc:
        print("STOP.", type(exc).__name__, "Inspect the case and budget ledger. No automatic retry.",
              file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
