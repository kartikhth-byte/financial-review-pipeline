"""Case-scoped attachment review. Only an authenticated operator can resume it."""
from contextlib import contextmanager
from datetime import datetime, timezone
import json
from typing import TypedDict
from uuid import uuid4

from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.graph import StateGraph, START, END
from langgraph.types import Command, interrupt

import documents
from answer_graph.models import digest
from .policy import FILE_POLICY_VERSION, matches_purpose


def available(f):
    return bool(f.get('document_id') and f['document_id']!='thread'
                and f.get('status','ready') in ('ready','ready_except_scanned_pages'))


def pending(files):
    return any(available(f) and f['decision']=='uncertain' for f in files)


def require_resolved(record):
    if record and (record.get('stale_file_policy') or pending(record['files'])):
        raise ValueError(record.get('reason') or 'Confirm attachment permissions before asking questions.')


def inventory(conn,cid):
    return {d['document_id']:d['source_sha256'] for d in documents.catalog(conn) if d['case_id']==cid}


def proposal(record):
    """An editable proposal is never an access grant. Keep denials and scope ceilings."""
    rows=[]
    for f in record['files']:
        if not available(f):continue
        permitted=['ignore']
        if f['decision']!='ignore' and not f.get('locked'):
            permitted.append('limited')
            if not f.get('purpose'):permitted.append('consider')
        rows.append(dict(document_id=f['document_id'],name=f['name'],reason=f['reason'],
                         decision=f['decision'],purpose=f.get('purpose') or '',options=permitted,
                         message=f.get('message'),quote=f.get('evidence','')))
    if len({r['document_id'] for r in rows})!=len(rows):
        raise ValueError('Duplicate attachment identity needs a new intake review.')
    return rows


def validate(rows,choices):
    if not isinstance(choices,list) or len(choices)!=len(rows):
        raise ValueError('Review every attachment exactly once.')
    expected={r['document_id']:r for r in rows}
    decisions={}
    for item in choices:
        if not isinstance(item,dict) or set(item)!={'document_id','decision','purpose'}:
            raise ValueError('Invalid attachment choice.')
        key,mode,purpose=item['document_id'],item['decision'],item['purpose']
        if not isinstance(key,str) or key not in expected or key in decisions:
            raise ValueError('Unknown or duplicate attachment.')
        row=expected[key]
        if mode not in row['options'] or not isinstance(purpose,str):
            raise ValueError('Select an allowed action for each attachment.')
        if mode=='limited':
            purpose=purpose.strip()
            if (not purpose or len(purpose)>160 or not purpose.isprintable()
                    or (row['purpose'] and row['purpose']!=purpose)
                    or not matches_purpose(purpose,purpose)):
                raise ValueError('Enter a specific permitted measure, preserving existing restrictions.')
        elif purpose:
            raise ValueError('A purpose can only accompany limited use.')
        decisions[key]=dict(decision=mode,purpose=purpose or None)
    return decisions


class ReviewState(TypedDict, total=False):
    case_id:str
    revision:str
    rows:list
    decisions:dict


def review_step(state):
    reply=interrupt({k:state[k] for k in ('case_id','revision','rows')})
    return {'decisions':validate(state['rows'],reply)}


def workflow(saver):
    graph=StateGraph(ReviewState)
    graph.add_node('confirm_attachments',review_step)
    graph.add_edge(START,'confirm_attachments')
    graph.add_edge('confirm_attachments',END)
    return graph.compile(checkpointer=saver)


@contextmanager
def checkpoint_schema(conn):
    # A selected document may have its own search_path. Never install
    # checkpoint tables inside a document or temporary schema.
    previous=conn.execute('SHOW search_path').fetchone()[0]
    conn.execute('SET search_path TO public, pg_catalog')
    try:
        yield PostgresSaver(conn)
    finally:
        conn.execute("SELECT set_config('search_path',%s,false)",[previous])


def begin(conn,cid,record):
    if not pending(record['files']):return
    rows=proposal(record)
    revision=digest([cid,FILE_POLICY_VERSION,record['inventory'],rows,record['source_digest'],uuid4().hex])
    config={'configurable':{'thread_id':'attachments-'+revision}}
    with checkpoint_schema(conn) as saver:
        saver.setup()
        app=workflow(saver)
        outcome=app.invoke(dict(case_id=cid,revision=revision,rows=rows),config)
        if not outcome.get('__interrupt__'):raise ValueError('Attachment review did not pause.')
    record['review']=dict(revision=revision,status='pending',rows=rows)


def confirm(conn,cid,revision,choices,*,visible_ms=None):
    """Serialize decisions and the checkpoint transition in the same database transaction."""
    with conn.transaction():
        result=conn.execute('SELECT record FROM pipeline_catalog.conversations WHERE case_id=%s FOR UPDATE',[cid]).fetchone()
        record=result[0] if result else {}
        review=record.get('review') or {}
        if (record.get('case_id')!=cid or review.get('status')!='pending' or not revision
                or review.get('revision')!=revision or record.get('file_policy_version')!=FILE_POLICY_VERSION
                or record.get('inventory')!=inventory(conn,cid) or review['rows']!=proposal(record)):
            raise ValueError('This review is stale or already resolved. Reload the case.')
        decisions=validate(review['rows'],choices)
        config={'configurable':{'thread_id':'attachments-'+revision}}
        with checkpoint_schema(conn) as saver:
            app=workflow(saver)
            previous=app.get_state(config)
            if (not previous.interrupts or previous.values.get('case_id')!=cid
                    or previous.values.get('rows')!=review['rows'] or previous.values.get('revision')!=revision):
                raise ValueError('Attachment review checkpoint mismatch.')
            answer=app.invoke(Command(resume=choices),config)
            if answer.get('decisions')!=decisions:raise ValueError('Attachment review mismatch.')
        for f in record['files']:
            if available(f):
                f.update(**decisions[f['document_id']],reason='Confirmed by case operator',review_revision=revision)
        # Timing is advisory. It can never grant, reject or delay a permission.
        if record.get('attachment_metrics') and type(visible_ms) is int and 0<=visible_ms<=86400000:
            review['visible_ms']=visible_ms
        review.update(status='confirmed',confirmed_at=datetime.now(timezone.utc).isoformat(),choices=decisions)
        # Preserve intake findings and the original receipt for audit, never replay
        # an answer assembled under different permissions.
        record['implied']=[]
        conn.execute('UPDATE pipeline_catalog.conversations SET record=%s WHERE case_id=%s',[json.dumps(record),cid])
        return dict(case_id=cid,review=review)
