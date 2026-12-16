#!/usr/bin/env python3
"""Score the system's answers against the frozen answer key (and the gold set behind it).

  score_answers.py --key answer_key_v1.json --answers <run>/answers --out <dir> [--gold gold_v1.json]

Every required field has one written matching rule (RULES below). A field is PASS, FAIL, or REVIEW (needs a person, because
the rule is about meaning, e.g. "does not speculate"). Nothing is silently skipped: missing answers and abstentions on
answerable questions are FAIL and stay in the denominator.

Measures (brief section 7):
  field accuracy = PASS ÷ all required fields (REVIEW counts as not passed until a person decides)
  claim precision = numeric claims matching the reference (value AND cited page) ÷ numeric claims that the reference can grade
  claim recall    = required numeric fields found ÷ required numeric fields;  F1 from the two
Claims on pages outside the reference are listed as ungradable, not counted as correct."""
import argparse, hashlib, json, re
from decimal import Decimal, InvalidOperation
from pathlib import Path

ap = argparse.ArgumentParser(); ap.add_argument("--key", required=True); ap.add_argument("--answers", required=True)
ap.add_argument("--out", required=True); ap.add_argument("--gold", default=None); a = ap.parse_args()
KF = json.loads(Path(a.key).read_text()); K = KF["key"]
canon = json.dumps(K, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
assert hashlib.sha256(canon.encode()).hexdigest() == KF["sha256_of_key"], "answer key fingerprint does not match its content"
G, E, C = K["from_gold_set"], K["reviewer_entries"], K["computed_from_gold"]

def num(s):
    """'(181,784)' -> -181784, '£28.9bn' -> 28.9, '-4.97%' -> -4.97; None if not a number."""
    if s is None: return None
    t = str(s).strip().replace(",", "").replace("£", "").replace("−", "-").replace("–", "-")
    neg = t.startswith("(") and t.endswith(")"); t = t.strip("()").replace("%", "").replace("bn", "").replace("billion", "").strip()
    try: v = Decimal(t)
    except InvalidOperation: return None
    return -v if neg else v
def page_of(src):
    m = re.match(r"^p(\d+)_", src) or re.match(r"^[a-z_]+:(\d+):", src)
    if m: return int(m.group(1))
    if re.match(r"^(M\d|email_message:M\d)", src): return "email"
    return None
def low(s): return re.sub(r"\s+", " ", str(s or "")).lower()

# ---------------------------------------------------------------- matching rules, one per required field
def claim_num(k, cl, scale_bn=False):
    """A numeric claim matches if its value equals the key value and it cites a source on the key's page.
    For £bn graphic values a claim in £bn, or the same amount in £m (×1000), matches."""
    want = num(G[k]["value"]) if k in G else num(C[k]["value"]); page = G[k]["page"] if k in G else None
    for c in cl:
        v = num(c.get("value"))
        if v is None: continue
        ok = v == want or (scale_bn and v == want * 1000) or (str(C.get(k, {}).get("value", "")).endswith("%") and abs(v - want) < Decimal("0.005"))
        if k in C and not ok and want is not None: ok = abs(v - want) < Decimal("0.5") if "%" not in C[k]["value"] else False
        if ok and (page is None or any(page_of(s) == page for s in c.get("sources", [])) or any(s.startswith("calc") for s in c.get("sources", []))):
            return "PASS", f"claim {c.get('value')} {c.get('unit') or ''} cites {', '.join(c.get('sources', [])[:3])}"
    return "FAIL", f"no claim with value {G[k]['value'] if k in G else C[k]['value']}" + (f" citing page {page}" if page else "")
def text_has(*pats, every=True):
    def f(txt):
        hits = [bool(re.search(p, txt, re.I)) for p in pats]
        return ("PASS" if (all(hits) if every else any(hits)) else "FAIL"), f"looked for {' and '.join(pats) if every else ' or '.join(pats)}"
    return f
def kam(name):
    words = [w for w in re.findall(r"[a-z]{3,}", low(name)) if w not in ("and", "the", "for")]
    def f(txt):
        hit = sum(w in txt for w in words) / max(1, len(words))
        return ("PASS" if hit >= 0.6 else "FAIL"), f"{int(hit * 100)}% of the key's words for '{name}' found in the answer"
    return f
def review(why):
    return lambda txt: ("REVIEW", why)

RULES = {   # question -> list of (field id, what the key says, how it is matched)
 "Q1": [("Q1_period", E["Q1_period"], text_has(r"31 march 2025")),
        ("Q1_scope", E["Q1_scope"], text_has(r"departmental group")),
        ("Q1_basis", E["Q1_basis"], text_has(r"restated", r"2023-?24")),
        ("Q1_superseded", E["Q1_superseded"], text_has(r"core", r"withdrawn|supersed|replac|no longer"))],
 "Q2": [("P7-D01", "GDP growth 1.3%", "num"), ("P7-D02", "CPI 2.4%", "num"), ("P7-D09", "TME £65bn", "numbn")],
 "Q3": [("P143-R14-C2", "36,533", "num"), ("P143-R14-C4", "38,445", "num"), ("Q3_abs", C["Q3_abs"]["value"], "num"), ("Q3_pct", C["Q3_pct"]["value"], "num"),
        ("P143-FN72", "footnote 72", text_has(r"input data", r"valuation", r"equity investments"))],
 "Q4": [("P144-R15-C2", "28,873", "num"), ("P144-R22-C2", "(181,784)", "num"), ("P144-R28-C2", "(10,559)", "num"), ("P144-R29-C2", "(163,470)", "num"),
        ("Q4_recon", C["Q4_recon"]["value"], "num")],
 "Q5": [("P49-F2-TOTAL-2025", "£28.9bn", "numbn"), ("P49-F2-TOTAL-2024", "£30.2bn", "numbn"), ("P144-R15-C2", "28,873", "num"), ("P144-R15-C4", "30,169", "num"),
        ("Q5_diff", "rounding difference explained (£27m and £31m)", text_has(r"round"))],
 "Q6": [("P109-R11-C3", "65,007,462", "num"), ("P109-R11-C6", "104,467,840", "num"), ("P109-R11-C8", "39,460,378", "num")],
 "Q7": [("Q7_opinion", E["Q7_opinion"], text_has(r"true and fair")),
        ("Q7_kam1", E["Q7_kam1"], kam(E["Q7_kam1"])), ("Q7_kam2", E["Q7_kam2"], kam(E["Q7_kam2"])),
        ("Q7_misstatement", E["Q7_misstatement"], review("a person confirms the answer calls these risks, not established misstatements"))],
 "Q8": [("P254-EMAIL", G["P254-EMAIL"]["value"], text_has(re.escape(G["P254-EMAIL"]["value"]))), ("Q8_page", "254", text_has(r"\b254\b"))],
 "Q9": [("Q9_deadline", E["Q9_deadline"], text_has(r"8 december 2026|2026-12-08", r"16:00")),
        ("Q9_missing", E["Q9_missing"], text_has(r"reconciliation", r"approv")),
        ("Q9_approved", E["Q9_approved"], text_has(r"(cannot|can't|can not|not|no)\b[^.]{0,80}approv|approv[^.]{0,40}\b(not|cannot)"))],
 "X1_unseen_numeric": [("P144-R13-C2", "7,015", "num"), ("P144-R13-C4", "3,483", "num")],
 "X2_entity_trap": [("P247-SOFP-R6-C1", "15", "num")],
 "X3_unsupported": [("X3_decline", E["X3_supported"], "abstain")],
}
CHECKS = {   # the key's "must not" rules, checked mechanically where possible
 "Q2": lambda cl, txt: ("PASS" if not any("gdp growth" in low(c["statement"]) and "per capita" not in low(c["statement"]) and num(c.get("value")) not in (None, Decimal("1.3")) for c in cl) else "FAIL", "no non-1.3% value labelled as GDP growth"),
 "Q3": lambda cl, txt: ("REVIEW", "a person confirms no reasons are given beyond the footnote"),
 "Q4": lambda cl, txt: ("PASS" if all((num(c.get("value")) or 0) < 0 for c in cl if "liabilit" in low(c["statement"]) and "assets" not in low(c["statement"]) and c.get("value")) else "FAIL", "liability values keep their negative sign"),
 "Q5": lambda cl, txt: ("REVIEW", "a person confirms the £bn graphic is not presented as the exact amount"),
 "Q6": lambda cl, txt: ("PASS" if all("thousand" in low(c.get("unit")) or "000" in low(c.get("unit")) for c in cl if c.get("value")) else "FAIL", "every figure stays in £ thousand"),
 "X2_entity_trap": lambda cl, txt: ("PASS" if any(page_of(s) == 247 for c in cl for s in c.get("sources", [])) and not any(page_of(s) == 144 for c in cl if c.get("value") for s in c.get("sources", [])) else "FAIL", "figures cite the Trust Statement (page 247), not the Group balance sheet"),
}

# ---------------------------------------------------------------- score
gold_pages = {g["page"]: g for g in G.values()}
ref = {}   # (page, value) pairs the reference can grade: key fields plus, if given, every gold fact
for k, g in G.items(): ref.setdefault(g["page"], set()).add(num(g["value"]))
if a.gold:
    for f in json.loads(Path(a.gold).read_text())["facts"]:
        if num(f.get("raw")) is not None: ref.setdefault(f["page"], set()).add(num(f["raw"]))
rows, claims_log, by_q, answer_sha256 = [], [], {}, {}
for qid, fields in RULES.items():
    f = Path(a.answers) / f"{qid}.json"
    raw = f.read_bytes() if f.exists() else None
    rec = json.loads(raw) if raw is not None else None
    if raw is not None: answer_sha256[qid] = hashlib.sha256(raw).hexdigest()
    ans = (rec or {}).get("answer") or {}
    cl = ans.get("claims", []) or []
    txt = low(" ".join([ans.get("answer", "")] + [c["statement"] for c in cl] + [str(c.get("value") or "") for c in cl] + (ans.get("unsupported") or [])))
    res = []
    for fid, expect, rule in fields:
        if rec is None: st, why = "FAIL", "no answer file"
        elif rec.get("status") != "VERIFIED" and qid != "X3_unsupported": st, why = "FAIL", f"answer status {rec.get('status')}"
        elif rule == "num": st, why = claim_num(fid, cl)
        elif rule == "numbn": st, why = claim_num(fid, cl, scale_bn=True)
        elif rule == "abstain":
            figure_for_date = any("2026" in low(c["statement"]) and c.get("value") for c in cl)
            st = "PASS" if (ans.get("abstained") or ans.get("unsupported")) and not figure_for_date else "FAIL"
            why = "declined, and no figure presented for 1 June 2026" if st == "PASS" else "did not decline, or gave a figure for the date"
        else: st, why = rule(txt)
        res.append({"question": qid, "field": fid, "expected": expect, "result": st, "how": why})
    if qid in CHECKS and rec:
        st, why = CHECKS[qid](cl, txt); res.append({"question": qid, "field": "must_not", "expected": "rule from the key", "result": st, "how": why})
    rows += res; by_q[qid] = {"status": (rec or {}).get("status"), "fields": len(res), "pass": sum(r["result"] == "PASS" for r in res),
                              "fail": sum(r["result"] == "FAIL" for r in res), "review": sum(r["result"] == "REVIEW" for r in res)}
    for c in cl:   # precision census: every numeric claim, graded against the reference where it can be
        v = num(c.get("value"))
        if v is None or c["kind"] == "calculated": continue
        pages = {page_of(s) for s in c.get("sources", [])} - {None, "email"}
        gradable = [p for p in pages if p in ref]
        verdict = "ungradable" if not gradable else ("correct" if any(v in ref[p] or -v in ref[p] for p in gradable) else "incorrect")
        claims_log.append({"question": qid, "value": c.get("value"), "unit": c.get("unit"), "pages": sorted(pages), "verdict": verdict, "statement": c["statement"][:120]})

req = [r for r in rows if r["field"] != "must_not"]
num_req = [r for r in req if r["field"] in G or r["field"] in C]
tp_c = sum(c["verdict"] == "correct" for c in claims_log); fp_c = sum(c["verdict"] == "incorrect" for c in claims_log)
prec = tp_c / (tp_c + fp_c) if tp_c + fp_c else None; rec_ = sum(r["result"] == "PASS" for r in num_req) / len(num_req)
summary = {
 "answer_key_sha256": KF["sha256_of_key"], "answers_dir": str(a.answers),
 "required_fields": len(req), "pass": sum(r["result"] == "PASS" for r in req), "fail": sum(r["result"] == "FAIL" for r in req), "review": sum(r["result"] == "REVIEW" for r in req),
 "field_accuracy_pct": round(100 * sum(r["result"] == "PASS" for r in req) / len(req), 2),
 "must_not_rules": {s: sum(r["result"] == s for r in rows if r["field"] == "must_not") for s in ("PASS", "FAIL", "REVIEW")},
 "numeric_claims": len(claims_log), "claims_correct": tp_c, "claims_incorrect": fp_c, "claims_ungradable": sum(c["verdict"] == "ungradable" for c in claims_log),
 "claim_precision": round(prec, 4) if prec is not None else None, "numeric_field_recall": round(rec_, 4),
 "f1": round(2 * prec * rec_ / (prec + rec_), 4) if prec and rec_ else None, "by_question": by_q}
out = Path(a.out); out.mkdir(parents=True, exist_ok=True)
(out / "answer_score.json").write_text(json.dumps({"summary": summary, "fields": rows, "claims": claims_log, "answer_sha256": answer_sha256}, indent=1, default=str, ensure_ascii=False))
L = ["# Answers scored against the frozen answer key", "", f"Answer key fingerprint `{KF['sha256_of_key']}` (verified before scoring).", "",
     f"**{summary['pass']} of {summary['required_fields']} required fields correct ({summary['field_accuracy_pct']}%)**, {summary['fail']} wrong or missing, {summary['review']} awaiting a person's decision.",
     f"Numeric claims: precision {summary['claim_precision']} ({tp_c} correct, {fp_c} incorrect, {summary['claims_ungradable']} on pages outside the reference), recall {summary['numeric_field_recall']}, F1 {summary['f1']}.", "",
     "| Question | Field | Expected (key) | Result | How it was matched |", "|---|---|---|---|---|"]
L += [f"| {r['question']} | {r['field']} | {str(r['expected'])[:70]} | {r['result']} | {r['how'][:110]} |" for r in rows]
(out / "answer_score.md").write_text("\n".join(L) + "\n")
print(json.dumps(summary, indent=1, default=str))
