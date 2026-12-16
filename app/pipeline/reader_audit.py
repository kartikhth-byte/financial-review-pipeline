"""Reader output counts and outstanding review obligations. Never infer consensus from absence."""

import csv
import json
import re
from pathlib import Path


def compare_page(page, blocks, reading):
    first = [re.sub(r"<[^>]+>", " ", str(b["block_content"])) for b in blocks]
    second = [b.get("text") or "" for b in reading["blocks"]]
    second.extend(
        str(c.get("raw") if c.get("raw") is not None else "") for t in reading["tables"] for c in t["cells"]
    )
    second.extend(str(c.get("value", "")) for f in reading["figures"] for c in f["datapoints"])

    def count(parts):
        return sum(len(re.findall(r"\d+(?:[.,]\d+)*", s)) for s in parts)

    def outlier(a, b):
        return max(a, b) > 0 and (min(a, b) == 0 or max(a, b) > 2 * min(a, b) and max(a, b) >= 4)

    b1, b2 = len(first), len(reading["blocks"])
    n1, n2 = count(first), count(second)
    return dict(page=page, blocks=[b1, b2], numbers=[n1, n2], outlier=outlier(b1, b2) or outlier(n1, n2))


def review(run):
    root = Path(run)
    reports = root / "stageB/reports"
    summary = reports / "reconcile_summary.json"
    receipt = root / "receipts/b1_reconcile.json"
    data = {}
    if summary.is_file():
        data = json.loads(summary.read_text())
    elif receipt.is_file():
        candidate = json.loads(receipt.read_text()).get("summary")
        if isinstance(candidate, dict):
            data = candidate
    warnings = []
    for key in ("reader3_pages_missing", "reader3_invalid_pages"):
        for page in data.get(key, []):
            warnings.append(dict(page=page, reason=key))
    for row in data.get("reader_counts", []):
        if row.get("outlier"):
            warnings.append(dict(reason="reader count discrepancy", **row))
    path = reports / "disagreements.csv"
    if path.exists():
        with path.open(newline="") as stream:
            for row in csv.DictReader(stream):
                status = row.get("status", "")
                if status in (
                    "agreed",
                    "only_r2_confirmed_r3",
                    "agreed_r2_r3",
                    "agree_r1_r3",
                    "agree_r2_r3",
                ):
                    continue
                if row.get("table") or row.get("cell_id") or "unresolved" in status:
                    warnings.append(
                        dict(
                            page=int(row["page"]),
                            reason=status or "no decision",
                            cell=row.get("cell_id"),
                            table=row.get("table"),
                            row=row.get("row_label"),
                            column=row.get("col_header"),
                        )
                    )
    return data, warnings
