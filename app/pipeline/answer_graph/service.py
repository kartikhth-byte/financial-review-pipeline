import os
import uuid
from pathlib import Path
from langgraph.checkpoint.postgres import PostgresSaver
from budget import SliceLedger
import db, multi_document as multi
from .models import Models,digest
from .graph import run_graph
from .retrieval import Corpus


def authorized_corpus(conn,question,context=None,resume=None,conversation_override=None):
    selection=multi.selected(conn)
    if not selection:raise ValueError('select a registered case before answering')
    from admin.screen import ensure_case_proof
    ensure_case_proof(conn,selection)
    from conversation.service import current,filter_docs,needs_policy
    conversation=conversation_override or current(conn,selection[0]['case_id'])
    if conversation and conversation.get('stale_file_policy'):raise ValueError(conversation['reason'])
    if not conversation and any(map(needs_policy,selection)):
        raise ValueError('conversation policy unavailable, case needs intake analysis')
    if conversation:
        from conversation.confirmation import require_resolved
        require_resolved(conversation)
        selection=filter_docs(selection,conversation['files'],question)
        # Do not carry information from a previous, differently scoped question.
        if any(f['decision']=='limited' for f in conversation['files']):
            context=None
            if resume is not None:
                raise ValueError('Submit the complete question for purpose-limited attachments.')
    corpus=Corpus(conn,selection)
    if conversation:
        corpus.requires_thread_policy=True
        corpus.policy_fingerprint=digest([conversation.get('file_policy_version'),conversation['files'],conversation.get('acts',[])])
        from conversation.policy import matches_purpose
        corpus.limits={}
        for f in conversation['files']:
            d=f.get('document_id')
            if f['decision']!='limited' or d not in corpus.docs:continue
            # Expose only cells of the authorized measure. Page context stays inside the visual check.
            corpus.limits[d]=f['purpose']
            for k,row in list(corpus.rows.items()):
                if row['document_id']!=d:continue
                if row['kind']=='cell' and matches_purpose(f['purpose'],' '.join(str(row.get(k) or '') for k in ('row','period','column')),cell=True):
                    row['allowed_purpose']=f['purpose']
                    continue
                corpus.blocked.add(k)
            for key in corpus.pages:
                if key[0]==d:corpus.pages[key]=[k for k in corpus.pages[key] if k not in corpus.blocked]
    if conversation and 'thread' in corpus.docs:
        bind_thread_acts(corpus,conversation.get('acts',[]))
        bind_attachments(corpus,conversation['files'])
    return corpus, conversation, context


def expand_record(record,corpus):
    """Resolve the exact historical result. Reject drift or newly forbidden data."""
    from copy import deepcopy
    from .graph import restore_evidence_request
    expanded=deepcopy(record)
    for step in expanded['steps_log']:
        for item in (step.get('output') or {}).get('results',[]):
            if 'row_sha256' not in item:continue
            row=corpus.authorize(item['source_id'],item['document_id'])
            if digest(row)!=item['row_sha256']:
                raise ValueError('The historical source changed')
            item.update(deepcopy(row))
        inputs=step.get('inputs') or {}
        if inputs.get('evidence_requests'):
            inputs['resolved_requests']=[restore_evidence_request(r,corpus) for r in inputs['evidence_requests']]
    return expanded


def export_record(conn,record):
    from conversation.service import current
    corpus,policy,_=authorized_corpus(conn,record['question'])
    try:
        expanded=expand_record(record,corpus)
        if current(conn,multi.selected(conn)[0]['case_id'])!=policy:
            raise ValueError('Permissions changed during export')
        return expanded
    finally:
        corpus.close()


def answer(conn,question,context=None,*,thread_id=None,resume=None,replay=False,models=None,conversation_override=None,ledger_path=None):
    from conversation.service import current
    corpus,conversation,context=authorized_corpus(conn,question,context,resume,conversation_override)
    selection=multi.selected(conn)
    thread_id=thread_id or uuid.uuid4().hex
    scope=digest([multi.scope_key(conn),thread_id])
    try:
        models=models or Models(SliceLedger(ledger_path),'answer',scope)
        with PostgresSaver.from_conn_string(db.DSN) as saver:
            saver.setup()
            rec=run_graph(corpus,models,saver,question,thread_id,context,resume=resume,replay=replay)
            if conversation:
                for fact in rec.get('facts',{}).values():
                    source=fact['source']
                    corpus.authorize(source['source_id'],source['document_id'])
                if conversation_override is None and current(conn,selection[0]['case_id'])!=conversation:
                    raise ValueError('Attachment permissions changed while answering.')
            rec['model']=models.name('ANSWER_MODEL')
            if conversation:
                rec['file_decisions']=[{k:v for k,v in f.items() if k!='evidence'} for f in conversation['files']]
            if not replay:
                from admin.screen import record_answer
                record_answer(conn,rec)
            return rec
    finally:
        corpus.close()


def bind_attachments(corpus, files):
    """The carrier and the author of a later instruction can be different."""
    for file in files:
        doc_id = file.get('document_id')
        if doc_id not in corpus.docs or file.get('decision') not in ('consider','limited'):
            continue
        link = dict(document_id=doc_id, name=corpus.docs[doc_id]['document_name'],
                    decision=file['decision'], part=file.get('part'))
        for field, role in [('carrier_message','attached'),('message','instruction')]:
            if not file.get(field):
                continue
            key = multi.ref(corpus.docs['thread'], file[field])
            if key not in corpus.rows or corpus.rows[key]['kind'] != 'message':
                raise ValueError('Unknown message in file attribution')
            corpus.rows[key].setdefault('attachments', []).append(dict(link, role=role))


def bind_thread_acts(corpus,acts):
    """Validate each quotation once, then project message spans into header-prefixed chunks."""
    for act in acts:
        key=multi.ref(corpus.docs['thread'],act['message'])
        row=corpus.rows.get(key)
        if not row or row['kind']!='message':raise ValueError('act references missing message')
        start,end=act['span']
        if start<0 or start>=end or row['text'][start:end]!=act['quote']:
            raise ValueError('conversation span differs from stored message')
        row.setdefault('acts',[]).append({k:act[k] for k in ('id','span','kind','state','topic','entities') if k in act})
    for row in corpus.rows.values():
        if row['kind']!='email_message' or row['document_id']!='thread':continue
        parent=corpus.rows.get(row.get('message'))
        if not parent or parent['kind']!='message':
            raise ValueError('thread chunk lacks a message')
        body=parent['text'] or '(empty message body)'
        if not row['text'].endswith('\n'+body):
            raise ValueError('chunk body differs from stored message')
        offset=len(row['text'])-len(body)
        row['acts']=[dict(act,span=[x+offset for x in act['span']]) for act in parent.get('acts',[])]
