#!/usr/bin/env python3
"""Conversation layer over ask.answer(): follow-up questions, clarifying questions, replay by request id.
Ideas taken from the Needle conversational search (not its code): turns persisted per session; the next question sees the
last few turns as compact context (question, short answer, cited ids; never raw tool output); context is dropped when the
stored corpus changed; the same request id replays its saved answer with no model call.
  python chat.py --session demo "What was total income?"      then      python chat.py --session demo "And the year before?"
"""
import argparse, json, os, uuid
import tools, ask, documents, multi_document as multi
MAX_CONTEXT_TURNS = 4
conn = tools.conn
if not multi.many(conn): conn.execute(documents.CHAT_DDL)

def corpus_fp(connection=None):
    return ask.replay_scope(connection if connection is not None else conn)

def _summary(rec):
    a = rec.get("answer") or {}
    srcs = [s for c in a.get("claims", []) for s in c.get("sources", [])]
    return {"question": rec["question"], "status": rec["status"], "answer": a.get("answer") or rec.get("reason", ""),
            "clarify": a.get("clarify") if rec["status"] == "CLARIFY" else None, "sources": list(dict.fromkeys(srcs))}

def _history(session_id,connection=None):
    conn = connection if connection is not None else tools.conn
    table,where,args = storage(conn)
    rows = conn.execute(f"SELECT request_id, turn_no, question, status, record, corpus_fp, context_used, created_at FROM {table} WHERE {where}session_id=%s ORDER BY turn_no", args+[session_id]).fetchall()
    return [{"request_id": r[0], "turn_no": r[1], "question": r[2], "status": r[3], "record": r[4], "corpus_fp": r[5], "context_used": r[6], "created_at": str(r[7])} for r in rows]

def history(session_id):
    # Applies to both the history view and the graph export endpoint.
    fp=corpus_fp()
    return [t for t in _history(session_id) if t["corpus_fp"]==fp]


def storage(connection=None):
    conn = connection if connection is not None else tools.conn
    return ('pipeline_catalog.multi_chat_turns','scope_key=%s AND ',[multi.scope_key(conn)]) if multi.many(conn) else ('chat_turns','',[])

def ask_turn(session_id, question, request_id=None, client=None, *, resume_request_id=None, connection=None, ledger_path=None):
    request_id = request_id or uuid.uuid4().hex
    args = session_id, question, request_id, client, resume_request_id
    if connection is None:
        return _turn(conn, {}, *args)
    from case_session import turn_lock
    with turn_lock(connection,session_id,request_id):
        return _turn(connection,dict(connection=connection,ledger_path=ledger_path),*args)


def _turn(conn, options, session_id, question, request_id, client, resume_request_id):
    table,where,args=storage(conn)
    fp = corpus_fp(conn)
    old = conn.execute(f"SELECT session_id, question, record, corpus_fp FROM {table} WHERE {where}request_id=%s", args+[request_id]).fetchone()
    if old:   # replay: same request id -> same saved answer, no model call
        if old[0] != session_id or old[1] != question: raise ValueError("request id already used for a different question")
        if old[2].get('resumes') != resume_request_id:
            raise ValueError('request id already used for a different clarification')
        if old[3]!=fp: raise ValueError("request belongs to a different corpus or policy")
        return {**old[2], "replayed": True, "request_id": request_id}
    prior = _history(session_id,conn)
    usable = [t for t in prior if t["corpus_fp"] == fp and t["status"] in ("VERIFIED", "CLARIFY", "HELD")]
    dropped = len([t for t in prior if t["corpus_fp"] != fp])
    context = [_summary(t["record"]) for t in usable[-MAX_CONTEXT_TURNS:]]
    if resume_request_id is not None:
        from answer_graph.continuation import resolve
        original, continuation = resolve(prior, fp, resume_request_id, question)
        rec = ask.answer(original, client=client, chat=True, continuation=continuation, **options)
        rec['resumes'] = resume_request_id
        rec['clarification'] = question
        context = prior[-1].get('context_used') or []
    else:
        rec = ask.answer(question, client=client, context=context or None, chat=True, **options)
    cuts=rec.setdefault('truncations',[])
    if resume_request_id is None and len(usable)>len(context):
        cuts.append(dict(tool='chat',reason='conversation window',omitted=len(usable)-len(context),
                         turns=[t['turn_no'] for t in usable[:-len(context)]]))
    if dropped:cuts.append(dict(tool='chat',reason='corpus or permission changed',omitted=dropped))
    if len(prior)>len(usable)+dropped:
        cuts.append(dict(tool='chat',reason='prior answer status excluded',omitted=len(prior)-len(usable)-dropped))
    if multi.selected(conn) and fp!=corpus_fp(conn):
        raise ValueError("corpus or policy changed while answering")
    rec.update({"session_id": session_id, "request_id": request_id, "context_turns": len(context), "context_dropped_changed_data": dropped, "corpus_fp": fp})
    if cuts and rec.get('checkpoint_id') and multi.selected(conn):
        from admin.screen import record_answer
        record_answer(conn,rec)
    turn_no = (prior[-1]["turn_no"] + 1) if prior else 1
    prefix='scope_key, ' if args else ''
    conn.execute(f"INSERT INTO {table} ({prefix}request_id, session_id, turn_no, question, status, record, corpus_fp, context_used) VALUES ({','.join(['%s']*(8+len(args)))})",
                 args+[request_id, session_id, turn_no, question, rec["status"], json.dumps(rec, default=str), fp, json.dumps(context)])
    return rec

if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("question"); ap.add_argument("--session", default="cli"); ap.add_argument("--request-id")
    a = ap.parse_args(); rec = ask_turn(a.session, a.question, a.request_id)
    if rec["status"] == "CLARIFY": print("\n=== CLARIFY ===", rec["answer"]["clarify"])
    else: ask.show(rec)
    print(f"(context turns used: {rec.get('context_turns', 0)}{', replayed' if rec.get('replayed') else ''})")
