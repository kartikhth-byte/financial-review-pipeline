#!/usr/bin/env python3
"""Bind legacy batch outcomes to the requests recorded before answering."""
import argparse
import hashlib
import json
from pathlib import Path
import re


def requests(rows):
    if not isinstance(rows, list) or not rows:
        raise ValueError("Missing request list")
    result = {}
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("Invalid request")
        key, question = row.get("id"), row.get("question")
        status = row.get("expected_status", "VERIFIED")
        if (not isinstance(key, str) or not re.fullmatch(r"[\w-][\w.-]*", key)
                or key in result or not isinstance(question, str) or not question.strip()
                or status not in ("VERIFIED", "ABSTAINED")):
            raise ValueError("Invalid or duplicate request or outcome policy")
        result[key] = (question, status)
    return result


def record(path, source, policy=None):
    rows = json.loads(source.read_text())
    expected = requests(rows)
    if policy:
        for key, rule in json.loads(policy.read_text()).items():
            if (key not in expected or
                    hashlib.sha256(expected[key][0].encode()).hexdigest() != rule["question_sha256"]):
                raise ValueError("Outcome policy is for another request")
            next(q for q in rows if q["id"] == key)["expected_status"] = rule["expected_status"]
    requests(rows)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        if rows != json.loads(path.read_text()):
            raise ValueError("Run already has different requests")
        return
    with path.open("x") as stream:
        json.dump(rows, stream, indent=2)


def accepted(status, row):
    if row.get("status") != status:
        return False
    answer = row.get("answer") or {}
    if not isinstance(answer, dict):
        return False
    if status == "ABSTAINED":
        return answer.get("abstained") is True and not answer.get("claims")
    return not answer.get("abstained")


def reconcile(run, path):
    errors, expected, records = [], {}, {}
    try:
        expected = requests(json.loads(path.read_text()))
    except (OSError, ValueError):
        errors.append("Missing or invalid run request manifest")
    for file in (run / "answers").glob("*.json"):
        try:
            row = json.loads(file.read_text())
            if not isinstance(row, dict) or not isinstance(row.get("status"), str):
                raise ValueError("Invalid answer")
            records[file.stem] = row
        except (OSError, ValueError):
            errors.append("Invalid answer record " + file.stem)
    missing = sorted(expected.keys() - records.keys()) if expected else ["manifest/questions.json"]
    extra = sorted(records.keys() - expected.keys())
    common = expected.keys() & records.keys()
    mismatch = sorted(k for k in common if records[k].get("id", k) != k
                      or records[k].get("question") != expected[k][0])
    unexpected = sorted(k for k in common if not accepted(expected[k][1], records[k]))
    counts = {}
    for row in records.values():
        counts[row["status"]] = counts.get(row["status"], 0) + 1
    ok = not (errors or missing or extra or mismatch or unexpected)
    receipt = dict(stage="c3_answers", status="ok" if ok else "held", errors=errors,
                   expected=len(expected), expected_ids=sorted(expected), missing=missing,
                   unexpected=extra, question_mismatch=mismatch, unexpected_outcomes=unexpected,
                   counts=counts, summary=f"{counts.get('VERIFIED', 0)} verified, "
                   f"{counts.get('ABSTAINED', 0)} abstained, "
                   f"{len(unexpected)} unexpected outcomes among {len(expected)} expected answers")
    (run / "receipts").mkdir(exist_ok=True)
    (run / "receipts/c3_answers.json").write_text(json.dumps(receipt, indent=1))
    return ok


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("run", type=Path)
    parser.add_argument("--record", type=Path)
    parser.add_argument("--policy", type=Path)
    args = parser.parse_args()
    manifest = args.run / "manifest/questions.json"
    if args.record:
        record(manifest, args.record, args.policy)
    else:
        raise SystemExit(0 if reconcile(args.run, manifest) else 1)
