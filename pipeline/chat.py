#!/usr/bin/env python3
"""Conversation layer over ask.answer(): follow-up questions, clarifying questions, replay by request id.
Ideas taken from the Needle conversational search (not its code): turns persisted per session; the next question sees the
last few turns as compact context (question, short answer, cited ids; never raw tool output); context is dropped when the
stored corpus changed; the same request id replays its saved answer with no model call.
  python chat.py --session demo "What was total income?"      then      python chat.py --session demo "And the year before?"
"""
import argparse, json, os, uuid
import tools, ask, fingerprint
MAX_CONTEXT_TURNS = 4
conn = tools.conn
conn.execute("""CREATE TABLE IF NOT EXISTS chat_turns (request_id text PRIMARY KEY, session_id text NOT NULL, turn_no int NOT NULL,
  question text NOT NULL, status text, record jsonb, corpus_fp text, context_used jsonb, created_at timestamptz DEFAULT now())""")
conn.execute("CREATE INDEX IF NOT EXISTS chat_turns_session ON chat_turns (session_id, turn_no)")
_FP = {}
def corpus_fp():
    if "v" not in _FP: _FP["v"] = fingerprint.short(fingerprint.compute(conn))
    return _FP["v"]

def _summary(rec):
    a = rec.get("answer") or {}
    srcs = [s for c in a.get("claims", []) for s in c.get("sources", [])]
    return {"question": rec["question"], "status": rec["status"], "answer": a.get("answer") or rec.get("reason", ""),
            "clarify": a.get("clarify") if rec["status"] == "CLARIFY" else None, "sources": list(dict.fromkeys(srcs))}

def history(session_id):
    rows = conn.execute("SELECT request_id, turn_no, question, status, record, corpus_fp, context_used, created_at FROM chat_turns WHERE session_id=%s ORDER BY turn_no", (session_id,)).fetchall()
    return [{"request_id": r[0], "turn_no": r[1], "question": r[2], "status": r[3], "record": r[4], "corpus_fp": r[5], "context_used": r[6], "created_at": str(r[7])} for r in rows]

def ask_turn(session_id, question, request_id=None, client=None):
    request_id = request_id or uuid.uuid4().hex
    old = conn.execute("SELECT session_id, question, record FROM chat_turns WHERE request_id=%s", (request_id,)).fetchone()
    if old:   # replay: same request id -> same saved answer, no model call
        if old[0] != session_id or old[1] != question: raise ValueError("request id already used for a different question")
        return {**old[2], "replayed": True, "request_id": request_id}
    fp = corpus_fp(); prior = history(session_id)
    usable = [t for t in prior if t["corpus_fp"] == fp and t["status"] in ("VERIFIED", "CLARIFY", "HELD")]
    dropped = len([t for t in prior if t["corpus_fp"] != fp])
    context = [_summary(t["record"]) for t in usable[-MAX_CONTEXT_TURNS:]]
    rec = ask.answer(question, client=client, context=context or None, chat=True)
    rec.update({"session_id": session_id, "request_id": request_id, "context_turns": len(context), "context_dropped_changed_data": dropped, "corpus_fp": fp})
    turn_no = (prior[-1]["turn_no"] + 1) if prior else 1
    conn.execute("INSERT INTO chat_turns (request_id, session_id, turn_no, question, status, record, corpus_fp, context_used) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
                 (request_id, session_id, turn_no, question, rec["status"], json.dumps(rec, default=str), fp, json.dumps(context)))
    return rec

if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("question"); ap.add_argument("--session", default="cli"); ap.add_argument("--request-id")
    a = ap.parse_args(); rec = ask_turn(a.session, a.question, a.request_id)
    if rec["status"] == "CLARIFY": print("\n=== CLARIFY ===", rec["answer"]["clarify"])
    else: ask.show(rec)
    print(f"(context turns used: {rec.get('context_turns', 0)}{', replayed' if rec.get('replayed') else ''})")
