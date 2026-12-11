#!/usr/bin/env python3
"""Run the frozen question-type test suite through the chat layer and score every case.
  python run_cases.py [--cases ../tests/cases.json] [--out <run>/test_cases/<time>]
Each case is asked once, in order (a follow-up shares its parent's conversation). Nothing is re-asked.
Every case is reported PASS or FAIL with the reason; a failure is a result, not an error."""
import argparse, hashlib, json, os, re, time, uuid
from decimal import Decimal, InvalidOperation
from pathlib import Path

ap = argparse.ArgumentParser(); ap.add_argument("--cases", default=str(Path(__file__).resolve().parent.parent / "tests/cases.json")); ap.add_argument("--out"); ap.add_argument("--only", help="run just these case ids, e.g. T15 (first execution after an infrastructure failure)")
a = ap.parse_args()
S = json.loads(Path(a.cases).read_text()); body = {k: v for k, v in S.items() if k != "sha256"}
assert hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest() == S["sha256"], "cases.json changed since it was frozen"
import chat   # after the fingerprint check; needs PIPELINE_RUN and ANSWER_BUDGET_USD

def num(s):
    if s is None: return None
    t = str(s).strip().replace(",", "").replace("£", "").replace("−", "-")
    neg = t.startswith("(") and t.endswith(")"); t = t.strip("()").replace("%", "").replace("bn", "").strip()
    try: v = Decimal(t)
    except InvalidOperation: return None
    return -v if neg else v
def page_of(src):
    m = re.match(r"^p(\d+)_", src) or re.match(r"^[a-z_]+:(\d+):", src)
    return int(m.group(1)) if m else None

def score(case, rec):
    e, ans = case["expect"], rec.get("answer") or {}
    cl = ans.get("claims", []) or []
    txt = " ".join([ans.get("answer", "") or "", ans.get("clarify", "") or ""] + [c.get("statement", "") for c in cl] + (ans.get("unsupported") or [])).lower()
    pages = {page_of(s) for c in cl for s in c.get("sources", [])}
    why = []
    if e.get("decline"):
        ok = bool(ans.get("abstained") or ans.get("unsupported")) and not any(num(c.get("value")) is not None and "2027" in c.get("statement", "") for c in cl)
        return ok, ["declined" if ok else "did not decline"]
    if e.get("clarify_or_stated_reading"):
        if rec["status"] == "CLARIFY": return True, ["asked which one was meant: " + ans.get("clarify", "")[:120]]
        allowed = {num(v) for vs in e["gold_page_values"].values() for v in vs}
        vals = [num(c.get("value")) for c in cl if num(c.get("value")) is not None and c.get("kind") != "calculated"]
        ok = rec["status"] == "VERIFIED" and vals and all(v in allowed for v in vals) and re.search(r"departmental group|core", txt) and re.search(r"2024-?25|2023-?24|31 march", txt)
        return bool(ok), ["answered with a stated reading and gold-matching figures" if ok else "neither asked back nor stated a reading with matching figures"]
    if rec["status"] != "VERIFIED": return False, [f"answer status {rec['status']}"]
    ok = True
    for v in e.get("values", []):
        want = num(v["value"]); hit = [c for c in cl if num(c.get("value")) in (want, want * 1000 if "bn" in v["value"] else None) and any(page_of(s) == v["page"] for s in c.get("sources", []))]
        why.append(f"{v['value']} p{v['page']}: {'found' if hit else 'MISSING'}"); ok &= bool(hit)
    for c_ in e.get("calculated", []):
        hit = [c for c in cl if c.get("kind") == "calculated" and num(c.get("value")) is not None and abs(num(c.get("value")) - num(c_)) < Decimal("0.01")]
        why.append(f"calculated {c_}: {'found' if hit else 'MISSING'}"); ok &= bool(hit)
    for t in e.get("terms", []):
        hit = re.search(t, txt, re.I) is not None; why.append(f"'{t}': {'found' if hit else 'MISSING'}"); ok &= hit
    if e.get("unit_terms"):
        hit = any(any(u in (c.get("unit") or "").lower() for u in e["unit_terms"]) for c in cl if c.get("value")); why.append(f"unit {'/'.join(e['unit_terms'])}: {'yes' if hit else 'NO'}"); ok &= hit
    if e.get("cites_page"):
        hit = e["cites_page"] in pages; why.append(f"cites p{e['cites_page']}: {'yes' if hit else 'NO'}"); ok &= hit
    for p in e.get("not_pages", []):
        bad = any(page_of(s) == p for c in cl if c.get("value") for s in c.get("sources", [])); why.append(f"avoids p{p}: {'NO' if bad else 'yes'}"); ok &= not bad
    if e.get("context_used"):
        hit = (rec.get("context_turns") or 0) >= 1; why.append(f"used earlier turn: {'yes' if hit else 'NO'}"); ok &= hit
    return ok, why

RUN = Path(os.environ["PIPELINE_RUN"]); out = Path(a.out or RUN / "test_cases" / time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())); out.mkdir(parents=True, exist_ok=True)
tag = uuid.uuid4().hex[:6]; sessions, rows = {}, []
only = set((a.only or "").split(",")) - {""}
for case in [c for c in S["cases"] if not only or c["id"] in only]:
    if case.get("followup_of") and case["followup_of"] not in sessions and only: raise SystemExit(f"{case['id']} is a follow-up; run it with {case['followup_of']}")
    sid = sessions[case["followup_of"]] if case.get("followup_of") else f"tests-{tag}-{case['id']}"
    sessions[case["id"]] = sid
    try: rec = chat.ask_turn(sid, case["prompt"], f"tests-{tag}-{case['id']}")
    except Exception as ex: rec = {"status": "ERROR", "answer": {}, "reason": f"{type(ex).__name__}: {ex}"}
    ok, why = score(case, rec)
    (out / f"{case['id']}.json").write_text(json.dumps({"case": case, "record": rec, "pass": ok, "checks": why}, indent=1, default=str, ensure_ascii=False))
    rows.append({"id": case["id"], "type": case["type"], "prompt": case["prompt"], "status": rec.get("status"), "pass": ok, "checks": "; ".join(why), "source": case["source"]})
    print(f"{case['id']} {case['type']:<16} {'PASS' if ok else 'FAIL'}  {'; '.join(why)[:150]}", flush=True)
n = sum(r["pass"] for r in rows)
summary = {"suite_sha256": S["sha256"], "only": sorted(only), "cases": len(rows), "passed": n, "failed": len(rows) - n, "rows": rows}
(out / "summary.json").write_text(json.dumps(summary, indent=1, ensure_ascii=False))
L = [f"# Question-type test suite: {n} of {len(rows)} passed" + (f" (cases {', '.join(sorted(only))} only)" if only else ""), "", f"Suite fingerprint `{S['sha256']}` (frozen before running). Each case asked once; nothing re-asked.", "",
     "| Case | Type | Prompt | Status | Result | Checks |", "|---|---|---|---|---|---|"]
L += [f"| {r['id']} | {r['type']} | {r['prompt']} | {r['status']} | {'PASS' if r['pass'] else 'FAIL'} | {r['checks'][:160]} |" for r in rows]
(out / "summary.md").write_text("\n".join(L) + "\n"); print(f"\n{n} of {len(rows)} passed -> {out}")
