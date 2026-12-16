"""Validate the customer register and bind each cited test to a completed unittest run."""

from collections import Counter
import json
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
TEST = re.compile(r"\b(test_\w+)\.(test_\w+)\b")
EXPECTED = {
    k + str(i + 1) for k, n in [("H", 54), ("L", 57), ("R", 35)] for i in range(n)
}


def load(root=ROOT):
    rows = []
    register = (root / "docs/ROUND2_PHASE2_4.md").read_text(encoding="utf-8")
    severities = json.loads(
        (root / "docs/audit_severity.json").read_text(encoding="utf-8")
    )
    for line in register.splitlines():
        if not re.match(r"^\| [HLR]\d+ \|", line):
            continue
        code, status, mechanism, refs = [s.strip() for s in line.strip("|").split("|")]
        tests = [".".join(x) for x in TEST.findall(refs)]
        if not tests or status not in ("Fixed", "Partial", "Open") or not mechanism:
            raise ValueError(f"Missing evidence for {code}")
        rows.append(
            dict(
                id=code,
                severity=severities[code],
                result="fixed" if status == "Fixed" else "not fixed",
                scope=mechanism,
                tests=tests,
            )
        )
    if set(severities) != EXPECTED or Counter(r["id"] for r in rows) != Counter(
        EXPECTED
    ):
        raise ValueError("Missing or duplicate audit ID")
    if Counter(severities.values()) != Counter(
        Blocker=20, High=45, Medium=55, Low=26
    ) or any(r["severity"] != "Blocker" for r in rows[:20]):
        raise ValueError("Audit severity mismatch or blockers out of order")
    return rows


def validate(rows, log, required=None):
    # Accept only a complete verbose run with no skips or expected failures.
    summary = re.search(r"^Ran (\d+) tests in [\d.]+s\s+OK\s*\Z", log, re.M)
    if not summary or re.search(
        r"(?:^|\.\.\. )(?:FAIL|ERROR|skipped|expected failure|unexpected success)\b",
        log,
        re.M,
    ):
        raise ValueError("Require a successful unabridged verbose unittest run")
    results = re.findall(r"^(test_\w+) \((test_\w+)\.\w+\.\1\)", log, re.M)
    if len(results) != int(summary[1]):
        raise ValueError(f"Found {len(results)} named tests for {summary[1]} results")
    if required is not None and Counter(required) != Counter(
        re.findall(r"^test_\w+ \((test_\w+\.\w+\.test_\w+)\)", log, re.M)
    ):
        raise ValueError("Run differs from the full discovered test set")
    seen = {module + "." + method for method, module in results}
    missing = {
        r["id"]: [t for t in r["tests"] if t not in seen]
        for r in rows
        if set(r["tests"]) - seen
    }
    if missing:
        raise ValueError(f"No observed test for {missing}")
    return dict(
        suite=int(summary[1]),
        findings=len(rows),
        outcomes=dict(Counter(r["result"] for r in rows)),
        by_severity={
            sev: dict(Counter(r["result"] for r in rows if r["severity"] == sev))
            for sev in ("Blocker", "High", "Medium", "Low")
        },
        evidence=rows,
    )


def fingerprint():
    from hashlib import sha256

    h = sha256()
    candidates = list(ROOT.glob("*"))
    for area in ("tests", "pipeline", "scripts", "demos", "docs", "locks"):
        candidates.extend((ROOT / area).rglob("*"))
    for path in sorted(
        p
        for p in candidates
        if p.is_file()
        and (
            p.suffix
            in (
                ".sh",
                ".py",
                ".html",
                ".txt",
                ".js",
                ".json",
                ".md",
                ".sql",
                ".lock",
                ".toml",
                ".ps1",
                ".css",
                ".yaml",
                ".yml",
            )
            or p.relative_to(ROOT).parts[0] == "locks"
        )
        and "__pycache__" not in p.parts
        and "results" not in p.parts
    ):
        h.update(
            str(path.relative_to(ROOT)).encode()
            + b"\0"
            + sha256(path.read_bytes()).digest()
        )
    return h.hexdigest()


def run_complete_suite(log):
    import io, os, sys, unittest

    # An explicit invocation runs every discovered test and requires each success
    # callback. A pasted log or a filtered list alone is not proof of coverage.
    for name in (
        "ANTHROPIC_API_KEY",
        "RUNPOD_API_KEY",
        "PIPELINE_DSN",
        "PIPELINE_RUN",
        "SLICE_LEDGER",
    ):
        os.environ.pop(name, None)
    os.environ.update(
        HF_HUB_OFFLINE="1",
        LANGSMITH_TRACING="false",
        EMBED_BACKEND="hash",
        ANSWER_BUDGET_USD="0",
        SLICE_BUDGET_USD="0",
        OCR_BUDGET_USD="0",
        RUN_BUDGET_USD="0",
    )
    os.chdir(ROOT / "tests")
    sys.path[:0] = [str(ROOT / "tests"), str(ROOT / "pipeline")]
    before = fingerprint()
    suite = unittest.defaultTestLoader.discover(".")

    def ids(items):
        for item in items:
            if isinstance(item, unittest.TestSuite):
                yield from ids(item)
            else:
                yield item.id()

    required = list(ids(suite))
    successes = []

    class Result(unittest.TextTestResult):
        def addSuccess(self, test):
            successes.append(test.id())
            return super().addSuccess(test)

    with log.open("x", encoding="utf-8") as fh:
        outcome = unittest.TextTestRunner(
            stream=fh, verbosity=2, resultclass=Result
        ).run(suite)
    if (
        not required
        or not outcome.wasSuccessful()
        or Counter(successes) != Counter(required)
    ):
        raise SystemExit("Full offline regression not green. See " + str(log))
    if fingerprint() != before:
        raise SystemExit("Source or tests changed during execution")
    result = validate(load(), log.read_text(encoding="utf-8"), required)
    return dict(result, source_sha256=before, passed=successes)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--run",
        required=True,
        type=Path,
        metavar="NEW_LOG",
        help="Run the full offline suite and write a new verbose test log",
    )
    parser.add_argument("--report", required=True, type=Path, metavar="NEW_JSON")
    ns = parser.parse_args()
    report = ns.report.resolve()
    result = run_complete_suite(ns.run.resolve())
    with report.open("x", encoding="utf-8") as target:
        json.dump(result, target, indent=2, ensure_ascii=False)
    print(result["suite"], "tests passed.", result["outcomes"])
