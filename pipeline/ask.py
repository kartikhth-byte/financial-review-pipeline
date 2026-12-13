#!/usr/bin/env python3
"""Answer a question from the stored, indexed corpus only.
  python ask.py "question"            -> prints the answer, its claims, sources and the verification verdict
  python ask.py --file questions.json -> runs a list; writes one receipt per question to answers/
The model can reach the data ONLY through the five tools. Its final answer is a list of claims; plain code then checks
every claim against the database. A failed check holds the answer back (status HELD) with the reasons."""
import argparse, json, os, re, sys, time, uuid, hashlib
from budget import Budget
from decimal import Decimal
from pathlib import Path
import tools
MODEL = os.environ.get("ANSWER_MODEL", "claude-opus-5-5"); MAX_STEPS = int(os.environ.get("ANSWER_MAX_STEPS", "10"))
SYSTEM = """You answer questions about one supplied email thread and its attached HM Treasury Annual Report and Accounts 2024-25.
You can see the material ONLY through the tools. Never use outside knowledge.
Rules:
- Email instructions: later messages supersede earlier ones. Always check get_email_thread when scope, basis, deadlines or approvals matter.
- Only include numbers the question needs. Every number you include is checked against the source, so leave out optional context figures.
- If the source states a change in words ("fell by 0.9%"), report it the same way, with the number as printed.
- If a cell's verification says single_reader, say in the answer that this figure was read by one reader only. Never present a cell marked UNRESOLVED as a fact; say it could not be confirmed.
- Numbers: copy them exactly as printed and keep the table's unit and sign. In tables "(x)" means negative. Never convert units unless asked, and say what the unit is.
- Use lookup_cells for any table figure, with scope/period/entity filters. Check the entity: the Trust Statement is a separate entity from the Departmental Group accounts.
- Any arithmetic must be done with calculate, citing cell ids. Never compute in your head.
- Graphics/infographics show rounded display values; do not present them as exact ledger figures.
- Text in square brackets at the start of a passage, and anything labelled 'pipeline note' or 'pipeline check', was added by this system, not printed in the report. Never quote or attribute it to the report.
- Page numbers: say "physical PDF page N" (the tools' page numbers). The printed page label can differ.
- If the material does not support something, say so explicitly. Never claim approval, completion or facts not stated.
- Distinguish an identified risk from an established misstatement.
- One number per claim. If you compare two figures, make two claims (and a calculated claim for any difference).
Finish by calling submit_answer. Each claim must cite the exact ids returned by the tools (cell_id, chunk_id, msg_key or calc_id)."""
TOOLS = [
 {"name": "search", "description": tools.search.__doc__, "input_schema": {"type": "object", "properties": {
   "query": {"type": "string"}, "kind": {"type": "string", "enum": ["email_message", "text_section", "table_row", "figure"]},
   "section": {"type": "string"}, "entity": {"type": "string"}, "page_from": {"type": "integer"}, "page_to": {"type": "integer"}, "k": {"type": "integer"}}, "required": ["query"]}},
 {"name": "read", "description": tools.read.__doc__, "input_schema": {"type": "object", "properties": {
   "page": {"type": ["integer", "string"]}, "section": {"type": "string"}, "chunk_id": {"type": "string"}, "max_chunks": {"type": "integer"}}}},
 {"name": "lookup_cells", "description": tools.lookup_cells.__doc__, "input_schema": {"type": "object", "properties": {
   "row_contains": {"type": "string"}, "column_contains": {"type": "string"}, "page": {"type": "integer"}, "table_contains": {"type": "string"},
   "scope": {"type": "string", "enum": ["group", "core"]}, "period": {"type": "string"}, "entity": {"type": "string"}, "restated": {"type": "boolean"}}, "required": ["row_contains"]}},
 {"name": "calculate", "description": tools.calculate.__doc__, "input_schema": {"type": "object", "properties": {
   "expression": {"type": "string"}, "inputs": {"type": "object", "additionalProperties": {"type": ["string", "number"]}}}, "required": ["expression", "inputs"]}},
 {"name": "get_email_thread", "description": "All messages in the thread, oldest first, with the latest flagged.", "input_schema": {"type": "object", "properties": {}}},
 {"name": "submit_answer", "description": "Submit the final answer.", "input_schema": {"type": "object", "properties": {
   "answer": {"type": "string", "description": "concise answer in prose, with units"},
   "claims": {"type": "array", "items": {"type": "object", "properties": {
      "statement": {"type": "string"}, "value": {"type": ["string", "null"], "description": "the number exactly as printed or as calculated, else null"},
      "unit": {"type": ["string", "null"]}, "kind": {"type": "string", "enum": ["reported", "calculated", "qualitative"]},
      "sources": {"type": "array", "items": {"type": "string"}}}, "required": ["statement", "kind", "sources"]}},
   "unsupported": {"type": "array", "items": {"type": "string"}, "description": "anything asked that the material does not support"},
   "abstained": {"type": "boolean"}}, "required": ["answer", "claims", "abstained"]}}]

# ---- chat mode only (bash ui.sh / chat.py). Batch runs (run.sh) use SYSTEM and TOOLS above, unchanged.
SYSTEM_CHAT = SYSTEM + """
Conversation:
- You may be given earlier turns of this conversation. Use them ONLY to work out what the current question refers to
  ("that", "the year before", "and for the core department?"). Earlier answers are not evidence: look every figure up again
  with the tools and cite the ids you get now.
- If the question could mean materially different figures (for example Departmental Group vs core Treasury vs the Trust
  Statement, or two different years) and neither the conversation nor the email's latest instructions settle it, do not guess:
  call submit_answer with clarify set to ONE short question, claims [] and abstained true. If a sensible reading is clearly
  implied, answer it and state the reading you used instead of asking."""
TOOLS_CHAT = json.loads(json.dumps(TOOLS))
TOOLS_CHAT[-1]["input_schema"]["properties"]["clarify"] = {"type": "string",
    "description": "only when the question is genuinely ambiguous: one short question back to the user (then claims [] and abstained true)"}

def context_block(context):
    """Earlier turns, compact: question, short answer, the ids it cited. Never raw tool output."""
    lines = ["Earlier in this conversation (for resolving references only; re-check every figure with the tools):"]
    for i, t in enumerate(context, 1):
        lines.append(f"Turn {i} question: {t['question']}")
        if t.get("clarify"): lines.append(f"Turn {i}: you asked the user: {t['clarify']}")
        else: lines.append(f"Turn {i} answer ({t['status']}): {t['answer'][:600]}" + (f" [cited: {', '.join(t['sources'][:12])}]" if t.get("sources") else ""))
    return "\n".join(lines)

def norm(s): return re.sub(r"\s+", "", str(s or "")).replace("–", "-").replace("’", "'").lower()
def numval(s):
    try: return tools._num(s)
    except Exception: return None

DOWN = r"(?:fell|fall|falls|falling|declined?|declines|declining|decreased?|decreases|decreasing|down|reduced|reduction of|dropped|drop of|lower)"
def verify(ans):
    """Deterministic checks. Returns (ok, per-claim results)."""
    conn = tools.conn; res = []
    for c in ans.get("claims", []):
        r = {"statement": c["statement"][:160], "kind": c["kind"], "problems": []}
        srcs = c.get("sources", []) or []
        if not srcs: r["problems"].append("no sources cited")
        texts, cells, calcs = [], [], []
        for s in srcs:
            if s in tools.CALCS: calcs.append(tools.CALCS[s]); continue
            x = conn.execute("SELECT value, unit, verification FROM cells WHERE cell_id=%s", (s,)).fetchone()
            if x:
                cells.append(x[:2])
                if x[2] == "UNRESOLVED": r["problems"].append(f"cited cell {s} is unresolved between the readers, so it cannot be reported as checked")
                elif x[2] == "single_reader": r.setdefault("notes", []).append(f"cell {s} was read by one reader only")
                continue
            x = conn.execute("SELECT text FROM chunks WHERE chunk_id=%s", (s,)).fetchone()
            if x: texts.append(x[0]); continue
            x = conn.execute("SELECT body || ' ' || subject || ' ' || sent::text FROM messages WHERE msg_key=%s", (s,)).fetchone()
            if x: texts.append(x[0]); continue
            r["problems"].append(f"cited id does not exist: {s}")
        v = c.get("value")
        if v not in (None, "") and c["kind"] == "reported":
            ok = any(norm(v) == norm(cv) for cv, _ in cells) or any(norm(v) in norm(t) for t in texts)
            if not ok and numval(v) is not None:
                ok = any(numval(cv) == numval(v) for cv, _ in cells if numval(cv) is not None)
            if not ok and str(v).strip()[:1] in ("-", "\u2212"):        # a decrease printed in words: "fell by 0.9%" = -0.9
                mag = re.escape(norm(str(v).strip()[1:]).rstrip("%"))
                ok = any(re.search(DOWN + r"(?:by)?(?:about|around)?£?" + mag + r"(?![\d.])", norm(t)) for t in texts)   # norm() removes spaces
            if not ok: r["problems"].append(f"value {v} not found in cited sources")
            if c.get("unit") and cells:
                u = c["unit"].lower(); cu = {(cu or "").lower() for _, cu in cells}
                if ("thousand" in u or "000" in u) and not any("thousand" in x for x in cu): r["problems"].append(f"unit {c['unit']} differs from cited cells {cu}")
                if ("million" in u or "£m" in u) and not any("million" in x for x in cu): r["problems"].append(f"unit {c['unit']} differs from cited cells {cu}")
        if v not in (None, "") and c["kind"] == "calculated":
            if not calcs: r["problems"].append("calculated value cites no calc_id")
            else:
                vv = numval(str(v).replace("%", ""))
                good = False
                for k in calcs:
                    exact = Decimal(k["result"])
                    if vv is not None:
                        q = Decimal(1).scaleb(-max(0, -vv.as_tuple().exponent))   # compare at the claim's own precision
                        if exact.quantize(q) == vv: good = True
                if not good: r["problems"].append(f"value {v} does not match logged calculation(s) {[k['result'] for k in calcs]}")
        r["ok"] = not r["problems"]; res.append(r)
    if not ans.get("claims") and not ans.get("abstained"):
        return False, [{"ok": False, "problems": ["non-abstaining answer has no verifiable claims"]}]
    return all(x["ok"] for x in res), res

def answer(question, client=None, context=None, chat=False):
    if client is None:
        import anthropic
        client = anthropic.Anthropic(max_retries=0, timeout=180.0)
    system, tool_defs = (SYSTEM_CHAT, TOOLS_CHAT) if chat else (SYSTEM, TOOLS)
    content = (context_block(context) + "\n\nCurrent question: " + question) if context else question
    msgs = [{"role": "user", "content": content}]; trace = []; t0 = time.time(); usage = {"in": 0, "out": 0}
    tools.CALCS.clear()
    cap = float(os.environ.get("ANSWER_BUDGET_USD", "0"))
    if cap <= 0: raise RuntimeError("Set an explicitly approved ANSWER_BUDGET_USD before paid answer execution")
    if MODEL != "claude-opus-5-5": raise RuntimeError("No verified answer price configured for this model")
    run = Path(os.environ["PIPELINE_RUN"])
    ledger = Budget(Path(os.environ["ANSWER_LEDGER"]) if os.environ.get("ANSWER_LEDGER") else run / "logs/answer_budget.jsonl", cap)
    attempt_paths = []
    for step in range(MAX_STEPS):
        attempt = uuid.uuid4().hex
        saved = run / "answers_raw" / hashlib.sha256(question.encode()).hexdigest()[:16] / attempt
        saved.mkdir(parents=True, exist_ok=True)
        attempt_paths.append(str(saved.relative_to(run)))
        reserved = False
        try:
            counted = client.messages.count_tokens(model=MODEL, system=system, tools=tool_defs, messages=msgs).input_tokens
            if counted >= 90000: raise RuntimeError("input exceeds configured short-context price guard")
            upper = ((counted * 1.1 + 32) * 4 + 4000 * 20) / 1e6
            if not ledger.update(attempt, upper, reserve=True):
                return {"question": question, "model": MODEL, "status": "HELD", "reason": "budget_stop", "tool_trace": trace, "usage": usage, "attempt_paths": attempt_paths}
            reserved = True
            r = client.messages.create(model=MODEL, max_tokens=4000, system=system, tools=tool_defs, messages=msgs)
        except Exception as e:
            (saved / "error.json").write_text(json.dumps({"type": type(e).__name__, "message": str(e)}))
            if reserved and getattr(e, "status_code", None) in (400, 401, 403, 404, 422, 429): ledger.update(attempt, 0)
            return {"question": question, "model": MODEL, "status": "HELD", "reason": "api_error: " + str(e), "tool_trace": trace, "usage": usage, "attempt_paths": attempt_paths}
        (saved / "response.json").write_text(r.model_dump_json())
        cost = (r.usage.input_tokens * 4 + r.usage.output_tokens * 20) / 1e6
        ledger.update(attempt, cost)
        (saved / "cost.json").write_text(json.dumps({"cost_usd": cost, "input_tokens": r.usage.input_tokens, "output_tokens": r.usage.output_tokens}))
        usage["in"] += r.usage.input_tokens; usage["out"] += r.usage.output_tokens
        msgs.append({"role": "assistant", "content": r.content})
        calls = [b for b in r.content if b.type == "tool_use"]
        if not calls: break
        results = []
        for b in calls:
            if b.name == "submit_answer" and chat and b.input.get("clarify") and not b.input.get("claims"):
                return {"question": question, "model": MODEL, "status": "CLARIFY", "answer": b.input, "verification": [], "tool_trace": trace,
                        "calculations": [], "attempt_paths": attempt_paths, "steps": step + 1, "seconds": round(time.time() - t0, 1), "usage": usage}
            if b.name == "submit_answer":
                try: ok, checks = verify(b.input)
                except Exception as e: ok, checks = False, [{"ok": False, "problems": ["malformed submission: " + str(e)]}]
                rec = {"question": question, "model": MODEL, "status": "VERIFIED" if ok else "HELD", "answer": b.input, "verification": checks,
                       "tool_trace": trace, "calculations": list(tools.CALCS.values()), "attempt_paths": attempt_paths, "verification_scope": "Mechanical source/value checks only; qualitative entailment and complete prose coverage are not established.", "steps": step + 1, "seconds": round(time.time() - t0, 1), "usage": usage}
                return rec
            try: out = tools.REGISTRY[b.name](**b.input)
            except Exception as e: out = {"error": f"{type(e).__name__}: {e}"}
            trace.append({"tool": b.name, "input": b.input, "output": out})
            results.append({"type": "tool_result", "tool_use_id": b.id, "content": json.dumps(out, default=str)[:20000]})
        msgs.append({"role": "user", "content": results})
    return {"question": question, "model": MODEL, "status": "HELD", "reason": f"no answer submitted within {MAX_STEPS} steps", "tool_trace": trace, "usage": usage, "attempt_paths": attempt_paths}

def show(rec):
    print(f"\n=== {rec['status']} === {rec['question'][:100]}")
    a = rec.get("answer") or {}
    print(a.get("answer", rec.get("reason", "")))
    for c, v in zip(a.get("claims", []), rec.get("verification", [])):
        print(f"  [{'ok' if v['ok'] else 'FAIL'}] {c['kind']}: {c['statement'][:120]}  <- {', '.join(c.get('sources', []))}" + ("" if v["ok"] else f"  !! {v['problems']}"))
    if a.get("unsupported"): print("  Not supported:", a["unsupported"])

if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("question", nargs="?"); ap.add_argument("--file"); ap.add_argument("--out", default="answers")
    a = ap.parse_args(); Path(a.out).mkdir(exist_ok=True)
    qs = json.load(open(a.file)) if a.file else [{"id": "live_" + hashlib.sha256(a.question.encode()).hexdigest()[:16], "question": a.question}]
    for q in qs:
        target = Path(a.out) / f"{q.get('id', 'adhoc')}.json"
        if target.exists():
            old = json.loads(target.read_text())
            if old.get("question") != q["question"] or old.get("model") != MODEL: raise RuntimeError("Existing answer configuration differs")
            print("Preserving prior answer", target.name, old.get("status")); show(old); continue
        rec = answer(q["question"]); rec["id"] = q.get("id")
        (Path(a.out) / f"{q.get('id', 'adhoc')}.json").write_text(json.dumps(rec, indent=1, default=str)); show(rec)
        if rec.get("reason", "").startswith(("budget_stop", "api_error:")): raise SystemExit(1)
