"""Import multiple RFC 5322 messages through the ordinary case and scan path."""

from email.utils import parsedate_to_datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

# mboxrd escapes all body lines starting with zero or more > followed by From.
# Refuse ambiguous archives instead of treating an arbitrary From line as mail.
ENVELOPE = re.compile(
    rb"From \S+ (?:Mon|Tue|Wed|Thu|Fri|Sat|Sun) [A-Za-z]{3} +\d{1,2} "
    rb"\d\d:\d\d(?::\d\d)?(?: [^\r\n]+)?\r?\n"
)


def envelopes(path):
    if path.suffix.lower() in (".eml",".msg"):
        if not path.is_file():raise ValueError('Email input file does not exist')
        yield path.read_bytes()
        return
    if path.suffix.lower() != ".mbox":
        raise ValueError("Provide EML, Outlook MSG or mboxrd for import")
    current = None
    with path.open("rb") as source:
        for line in source:
            if line.startswith(b"From "):
                if not ENVELOPE.fullmatch(line):
                    raise ValueError("Ambiguous mbox separator")
                try:
                    date = line.split(None, 2)[2].decode("ascii").strip()
                    if not re.search(r"\b[0-9]{4}\b", date):
                        raise ValueError("missing year")
                    parsedate_to_datetime(date)
                except (UnicodeError, ValueError, OverflowError, TypeError) as exc:
                    raise ValueError("Invalid mbox envelope date") from exc
                if current is not None:
                    yield bytes(current)
                current = bytearray()
            elif current is None:
                raise ValueError("Invalid mbox preamble")
            else:
                current.extend(re.sub(rb"^>(?=>*From )", b"", line))
    if current is None:
        raise ValueError("Empty mailbox")
    yield bytes(current)


def deliver(raw, root):
    digest = sha256(raw).hexdigest()
    case_id = "email-" + digest[:24]
    with tempfile.TemporaryDirectory(prefix="mail-input-") as tmp:
        from mail_containers import OLE
        message = Path(tmp) / (digest + (".msg" if raw.startswith(OLE) else ".eml"))
        message.write_bytes(raw)
        child = subprocess.run(
            [
                sys.executable,
                str(Path(__file__).with_name("process_email.py")),
                "--eml",
                str(message),
                "--root",
                str(root),
            ],
            env={
                **os.environ,
                "PIPELINE_LOCAL_OCR": "1",
                "PIPELINE_CASE_PROOF": "1",
                "SLICE_BUDGET_USD": "0",
                "ANSWER_BUDGET_USD": "0",
                "OCR_BUDGET_USD": "0",
                "RUN_BUDGET_USD": "0",
            },
        )
    return dict(case_id=case_id, exit=child.returncode)


def batch(paths, root):
    root = root.resolve()
    if any((d / ".supervised").exists() for d in (root, *root.parents)):
        raise ValueError("Supervised cases require the supervised intake")
    root.mkdir(parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix="mail-batch-", dir=root))
    receipt = folder / "inventory.json"
    report = dict(status="running", messages=[])
    seen = {}

    def publish():
        temp = receipt.with_suffix(".tmp")
        temp.write_text(json.dumps(report, indent=2))
        temp.replace(receipt)

    publish()
    for index, path in enumerate(paths, 1):
        try:
            for position, raw in enumerate(envelopes(path), 1):
                digest = sha256(raw).hexdigest()
                record = dict(
                    input=index, position=position, sha256=digest, status="pending"
                )
                report["messages"].append(record)
                publish()
                if digest in seen:
                    record.update(status="duplicate", original=seen[digest])
                elif not raw.strip():
                    record.update(status="held", reason="empty message")
                else:
                    seen[digest] = [index, position]
                    out = deliver(raw, root)
                    record.update(
                        **out,
                        status="processed" if out["exit"] == 0 else "needs_review"
                    )
                publish()
        except (OSError, ValueError) as error:
            report["messages"].append(
                dict(
                    input=index,
                    status="held",
                    reason=(
                        str(error)
                        if isinstance(error, ValueError)
                        else type(error).__name__
                    ),
                )
            )
            publish()
    report["status"] = (
        "ok"
        if report["messages"]
        and all(r["status"] in ("processed", "duplicate") for r in report["messages"])
        else "needs_review"
    )
    publish()
    return receipt, report


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("inputs", nargs="+", type=Path)
    ap.add_argument("--root", required=True, type=Path)
    args = ap.parse_args()
    path, record = batch(args.inputs, args.root)
    print(path)
    sys.exit(0 if record["status"] == "ok" else 1)
