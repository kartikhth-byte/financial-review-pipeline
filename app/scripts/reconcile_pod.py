"""Offline by default. Reconcile one previously reserved OCR pod after a crash."""

import argparse
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))
from budget import SliceLedger, BudgetStop
from managed_ocr import PodAPI


def recover(ledger, api, name, terminate=False):
    pending = [e for e in ledger.unresolved_pods() if e.get("pod_name") == name]
    if len(pending) != 1 or not re.fullmatch("ocr-[0-9a-f]{32}", name):
        raise BudgetStop("no unique owned lease")
    event = pending[0]
    if ledger.live_owner(event):
        raise BudgetStop("owner is still running")

    def inventory():
        return [(pid, n) for pid, n in api.list() if n == name or pid == event.get("pod_id")]

    live = inventory()
    if live:
        if (
            not terminate
            or len(live) != 1
            or live[0][1] != name
            or event.get("pod_id")
            and live[0][0] != event["pod_id"]
        ):
            raise BudgetStop("pod still present or ambiguous, verify ownership before termination")
        api.terminate(live[0][0])
    # An ambiguous POST without a known identity could still appear. Keep
    # the reservation at least until its requested stop time has passed.
    elif not event.get("pod_id"):
        from datetime import datetime, timezone

        if datetime.fromisoformat(event["stop_at"]) >= datetime.now(timezone.utc):
            raise BudgetStop("creation uncertain, wait for the recorded deadline")
    for _ in range(2):
        time.sleep(2)
        if inventory():
            raise BudgetStop("termination not confirmed")
    return ledger.reconcile_absent(event)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--name", help="Exact lease name. Without this, only list local unresolved reservations.")
    p.add_argument(
        "--terminate",
        action="store_true",
        help="Terminate the uniquely matching owned pod before verification.",
    )
    args = p.parse_args()
    ledger = SliceLedger()
    if args.name:
        recover(ledger, PodAPI(), args.name, args.terminate)
        print("Absence confirmed. Prior charge retained.")
    else:
        for event in ledger.unresolved_pods():
            print(event.get("pod_name"), event.get("stop_at"))
