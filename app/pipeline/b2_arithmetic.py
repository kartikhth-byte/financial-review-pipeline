#!/usr/bin/env python3
"""Assess printed totals without overwriting either reader's observations."""
import argparse
from collections import Counter, defaultdict
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path

from t1_text_layer import _dash, is_total_label, cell_unit
from financial_numbers import numeric_value, convention, scale_of, currencies


def units_of(cell):
    """Compare printed units even if a later labeller supplied a null or broad default."""
    raw = str(cell.get("value") or "")
    header = cell.get("col_header") or ""
    label = cell.get("row_label") or ""
    declared = cell.get("unit") or ""
    inferred = cell_unit(raw, header, "", "", label)[0] or ""
    evidence = (raw, header, declared, inferred)
    codes = set(code for field in evidence for code in currencies(field))
    scales = {scale_of(x) for x in evidence} - {None}
    percentage = any("%" in x or "percent" in x.lower() for x in evidence)
    if len(codes) > 1 or len(scales) > 1 or (percentage and (codes or scales)):
        return False
    if percentage:
        return "percent"
    return " ".join([*codes, *scales]) or declared or inferred or None


def inspect(cells):
    tables = defaultdict(dict)
    findings = []
    outcomes = [dict(arith_confirmed=False) for _ in cells]
    for index, cell in enumerate(cells):
        key = (cell["row_index"], cell["col_index"])
        grid = tables[cell["table"]]
        if key in grid:
            raise ValueError("Repeated intersection in reconciled table")
        grid[key] = index

    separators = defaultdict(set)
    for cell in cells:
        sep = convention(cell.get("value"))
        if sep:
            separators[cell["table"]].add(sep)

    def number(cell):
        if cell.get("uncertain") or cell.get("status") not in (
            "agreed",
            "resolved_2of3",
            "only_r2_confirmed_r3",
        ):
            return None
        value = cell.get("value")
        raw = str(value if value is not None else "").strip()
        if not raw or _dash(raw):
            return None
        sep = separators[cell["table"]]
        if len(sep) > 1:
            return None
        try:
            return numeric_value(raw, arithmetic=True, decimal=next(iter(sep), None))
        except ValueError:
            return None

    for name, grid in tables.items():
        for (row, col), index in grid.items():
            total = cells[index]
            for axis, label, dr, dc in (
                ("column", "row_label", 1, 0),
                ("row", "col_header", 0, 1),
            ):
                if not is_total_label(total.get(label)):
                    continue
                members = []
                y, x = row - dr, col - dc
                while (y, x) in grid:
                    part = grid[y, x]
                    if is_total_label(cells[part].get(label)):
                        break
                    members.append(part)
                    y, x = y - dr, x - dc
                gap = (y, x) not in grid and any(
                    (dr and c == x and r < y) or (dc and r == y and c < x)
                    for r, c in grid
                )
                values = [number(cells[i]) for i in members]
                units = {units_of(cells[i]) for i in members + [index]}
                printed = number(total)
                result = "no_numeric"
                if (
                    not gap
                    and printed is not None
                    and len(values) >= 2
                    and None not in values
                    and False not in units
                    and len(units) == 1
                ):
                    computed = sum(values, Decimal(0))
                    result = "pass" if computed == printed else "fail"
                findings.append(
                    dict(
                        table=name,
                        total_row=total.get("row_label"),
                        row=row,
                        col=col,
                        axis=axis,
                        total=total.get("value"),
                        result=result,
                        summed_rows=[cells[i].get(label) for i in reversed(members)],
                    )
                )
                if result == "pass":
                    for i in members + [index]:
                        outcomes[i]["arith_confirmed"] = True
                elif result == "fail":
                    outcomes[index]["arithmetic_status"] = "discrepancy"
                else:
                    outcomes[index].setdefault("arithmetic_status", "unverified")
    for outcome in outcomes:
        if outcome.get("arithmetic_status"):
            outcome["arith_confirmed"] = False
    return outcomes, findings


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True, type=Path)
    folder = ap.parse_args().out
    raw = (folder / "canonical/cells.jsonl").read_bytes()
    cells = [json.loads(line) for line in raw.splitlines()]
    outcomes, checks = inspect(cells)
    reports = folder / "reports"
    reports.mkdir(exist_ok=True)
    sidecar = dict(source_sha256=sha256(raw).hexdigest(), outcomes=outcomes)
    (reports / "arithmetic_cells.json").write_text(json.dumps(sidecar))
    (reports / "arithmetic_checks.jsonl").write_text(
        "".join(json.dumps(row) + "\n" for row in checks)
    )
    summary = dict(
        scope="provisional before unit labelling, recomputed in C1",
        checks=dict(Counter(row["result"] for row in checks)),
        cells_arith_confirmed=sum(row["arith_confirmed"] for row in outcomes),
    )
    (reports / "arithmetic_summary.json").write_text(json.dumps(summary, indent=2))
    print(json.dumps(summary))


if __name__ == "__main__":
    main()
