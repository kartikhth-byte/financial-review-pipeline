#!/usr/bin/env python3
"""Offline test of the conversation layer with a scripted stand-in for the model (no API calls, no spend).
Checks: follow-up gets earlier turns as context; clarify outcome; replay by request id makes no model call;
context is dropped when the stored data changes; a wrong number is still HELD in chat mode.
Run from pipeline/:  PIPELINE_RUN=<run> ANSWER_BUDGET_USD=1 python ../tests/test_chat_offline.py"""
import json, sys, types, uuid
sys.path.insert(0, ".")
import chat, tools

class Block(types.SimpleNamespace): pass
class Resp:
    def __init__(self, blocks): self.content = blocks; self.usage = types.SimpleNamespace(input_tokens=1000, output_tokens=100)
    def model_dump_json(self): return json.dumps({"scripted": True, "content": [b.__dict__ for b in self.content]})
class Scripted:
    """Each script is a function(messages) -> list of (tool_name, input). Records what the model was shown."""
    def __init__(self, script): self.script, self.calls, self.seen = script, 0, []
    @property
    def messages(self): return self
    def count_tokens(self, **k): return types.SimpleNamespace(input_tokens=1000)
    def create(self, **k):
        self.calls += 1; self.seen.append(k["messages"])
        return Resp([Block(type="tool_use", id=uuid.uuid4().hex, name=n, input=i) for n, i in self.script(k["messages"])])

def last_result(msgs):
    return json.loads(msgs[-1]["content"][0]["content"])
def cell(rows, col):
    return next(r for r in rows if col in (r.get("col_header") or ""))

def income_script(year_col, sources_override=None, value_override=None):
    def s(msgs):
        if len(msgs) == 1: return [("lookup_cells", {"row_contains": "Total operating income", "page": 143})]
        rows = last_result(msgs)["cells"]; c = cell(rows, year_col)
        return [("submit_answer", {"answer": f"Total operating income was {c['value']} ({c['unit']}).", "abstained": False,
                 "claims": [{"statement": f"Total operating income {year_col}", "kind": "reported", "value": value_override or c["value"], "unit": c["unit"],
                             "sources": sources_override or [c["cell_id"]]}]})]
    return s

S = "test-" + uuid.uuid4().hex[:6]; results = {}
m1 = Scripted(income_script("2024-25 > Departmental Group")); r1 = chat.ask_turn(S, "What was the Departmental Group's total operating income in 2024-25?", "r1", client=m1)
results["turn1_verified"] = r1["status"] == "VERIFIED" and r1["context_turns"] == 0
m2 = Scripted(income_script("2023-24 > Departmental Group")); r2 = chat.ask_turn(S, "And the year before?", "r2", client=m2)
shown = m2.seen[0][0]["content"]
results["turn2_saw_turn1"] = "Turn 1 question: What was the Departmental Group" in shown and r1["answer"]["claims"][0]["sources"][0] in shown
results["turn2_verified_with_context"] = r2["status"] == "VERIFIED" and r2["context_turns"] == 1
m3 = Scripted(lambda msgs: [("submit_answer", {"answer": "", "claims": [], "abstained": True,
        "clarify": "Do you mean total assets for the Departmental Group, the core Treasury, or the Trust Statement?"})])
r3 = chat.ask_turn(S, "What were total assets?", "r3", client=m3)
results["turn3_clarify"] = r3["status"] == "CLARIFY" and "Trust Statement" in r3["answer"]["clarify"]
m4 = Scripted(lambda msgs: 1 / 0); r4 = chat.ask_turn(S, "And the year before?", "r2", client=m4)
results["replay_no_model_call"] = r4.get("replayed") is True and m4.calls == 0 and r4["status"] == "VERIFIED"
m5 = Scripted(income_script("2024-25 > Departmental Group", value_override="9,999"))
r5 = chat.ask_turn(S, "Group total operating income 2024-25 again?", "r5", client=m5)
results["wrong_number_held"] = r5["status"] == "HELD" and r5["context_turns"] == 3
chat._FP["v"] = "data-changed"           # simulate the stored corpus changing
m6 = Scripted(income_script("2024-25 > Departmental Group")); r6 = chat.ask_turn(S, "And the year before?", "r6", client=m6)
results["context_dropped_when_data_changed"] = r6["context_turns"] == 0 and r6["context_dropped_changed_data"] == 4 and "Turn 1" not in m6.seen[0][0]["content"]
try: chat.ask_turn(S, "a different question", "r1", client=Scripted(lambda m: 1 / 0)); results["request_id_reuse_refused"] = False
except ValueError: results["request_id_reuse_refused"] = True
print(json.dumps(results, indent=1)); print("ALL PASS" if all(results.values()) else "FAILURES"); sys.exit(0 if all(results.values()) else 1)
