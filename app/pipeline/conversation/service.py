"""Scope case understanding to the new database. No automatic spending without opt-in."""
import json
import os
import uuid
from pathlib import Path
from answer_graph.models import Models,digest
from budget import SliceLedger,BudgetStop
import documents
import multi_document as multi
from .understanding import understand
from .policy import FILE_POLICY_VERSION
from .confirmation import available,begin,inventory,proposal,pending


def store(conn,cid,record):
    if record.get('files'):
        record['inventory']=inventory(conn,cid)
        if any(f['document_id'] not in record['inventory'] for f in record['files'] if available(f)):
            raise ValueError('Attachment missing from verified case inventory.')
        if pending(record['files']):
            previous=current(conn,cid) or {}
            review=previous.get('review') or {}
            if not (review and previous.get('source_digest')==record['source_digest']
                    and previous.get('inventory')==record['inventory'] and review['rows']==proposal(record)):
                begin(conn,cid,record)
    with conn.transaction():
        conn.execute("""CREATE TABLE IF NOT EXISTS pipeline_catalog.conversations
            (case_id text PRIMARY KEY, record jsonb NOT NULL);
            CREATE TABLE IF NOT EXISTS pipeline_catalog.message_acts
            (case_id text, message_id text, act_id text, span_start integer, span_end integer,
             kind text, body jsonb, PRIMARY KEY(case_id,act_id))""")
        # Re-read under the same row lock as confirmation. A concurrent button
        # press must not be undone by an older intake worker finishing later.
        row=conn.execute('SELECT record FROM pipeline_catalog.conversations WHERE case_id=%s FOR UPDATE',[cid]).fetchone()
        previous=row[0] if row else {}
        if (previous.get('review') and previous.get('file_policy_version')==FILE_POLICY_VERSION
                and previous.get('source_digest')==record.get('source_digest')
                and previous.get('inventory')==record.get('inventory')):
            if previous['review']['rows']!=proposal(record):
                raise ValueError('Conflicting analysis of an already reviewed case.')
            record.update(review=previous['review'],files=previous['files'],implied=[])
            # A concurrent reanalysis cannot relabel the review that actually won.
            record.pop('attachment_metrics',None)
            if 'attachment_metrics' in previous:
                record['attachment_metrics']=previous['attachment_metrics']
        if pending(record.get('files',[])) and not record.get('review'):
            raise ValueError('Case changed during attachment review.')
        conn.execute("""INSERT INTO pipeline_catalog.conversations VALUES(%s,%s)
            ON CONFLICT(case_id) DO UPDATE SET record=excluded.record""",[cid,json.dumps(record)])
        conn.execute('DELETE FROM pipeline_catalog.message_acts WHERE case_id=%s',[cid])
        for a in record['acts']:
            conn.execute('INSERT INTO pipeline_catalog.message_acts VALUES(%s,%s,%s,%s,%s,%s,%s)',
                         [cid,a['message_id'],a['id'],*a['span'],a['kind'],json.dumps(a)])


def current(conn,cid):
    if not conn.execute("SELECT to_regclass('pipeline_catalog.conversations')").fetchone()[0]:return None
    row=conn.execute('SELECT record FROM pipeline_catalog.conversations WHERE case_id=%s',[cid]).fetchone()
    if not row:return None
    record=row[0]
    if cid.startswith('shadow-'):
        trial=conn.execute('''SELECT revision,binding,policy,phase,record->>'published_digest'
            FROM pipeline_catalog.shadow_trials WHERE case_id=%s''',[cid]).fetchone()
        if not trial or tuple(trial)!=(record.get('supervised_revision'),record.get('source_digest'),
                                      FILE_POLICY_VERSION,'complete',digest(record)):
            return dict(case_id=cid,status='held',files=[],acts=[],stale_file_policy=True,
                        reason='Supervised review is incomplete or has changed.')
    old_acts = (record.get('acts') and 'file_policy_version' in record and
                record['file_policy_version'] != FILE_POLICY_VERSION)
    if old_acts or record.get('files') and (record.get('file_policy_version')!=FILE_POLICY_VERSION
            or ('inventory' in record and record['inventory']!=inventory(conn,cid))):
        # Do not reauthorize old grants or expose implied answers based on them.
        # This view is transient. Existing ledgers, records and evidence stay intact.
        return dict(case_id=cid,status='held',files=[],acts=[],stale_file_policy=True,
                    reason='Attachment permissions need a new conversation analysis before use.')
    return record


def needs_policy(doc):
    root=Path(doc['run_path']).parent.parent
    return doc['document_id']=='thread' or any((root/name).exists() for name in (
        'documents/thread','manifest/email_thread.json','receipts/a1_intake.json','receipts/process_email.json'))


def require_legacy_access(conn, *, thread_tool=False):
    """Only the graph can authorize file reads in an email case."""
    selection=multi.selected(conn)
    if not selection:return
    if thread_tool and all(doc['document_id']=='thread' for doc in selection):return
    if any(map(needs_policy,selection)) or current(conn,selection[0]['case_id']) is not None:
        raise ValueError('email cases require the policy-aware answer graph')


def filter_docs(selection,choices,question=''):
    from .policy import matches_purpose
    allowed = {'thread'}
    seen=set()
    for f in choices:
        if not available(f):continue
        if f['document_id'] in seen:raise ValueError('Duplicate attachment identity.')
        seen.add(f['document_id'])
        if (f['decision']=='consider' or
                (f['decision']=='limited' and matches_purpose(f['purpose'],question))):
            allowed.add(f['document_id'])
    keep=[d for d in selection if d['document_id'] in allowed]
    if not keep:raise ValueError('selected documents are ignored or awaiting clarification')
    return keep


def analyze(conn,case,models=None,persist=True):
    case=Path(case).resolve()
    case_receipt=json.loads((case/'receipts/process_email.json').read_text())
    cid=case_receipt['case_id']
    if case_receipt.get('supervised_revision') or cid.startswith('shadow-'):
        raise ValueError('Supervised permissions cannot be replaced by conversation analysis.')
    thread=json.loads((case/'manifest/email_thread.json').read_text())
    files=[dict(name=d['name'],document_id=d.get('document_id'),part=d.get('part'),status=d['status'],
                **({'carrier_message': d['carrier_message']} if d.get('carrier_message') else {}))
           for d in case_receipt['documents'] if d.get('document_id')!='thread']
    docs=[d for d in documents.catalog(conn) if d['case_id']==cid]
    if not docs or any(Path(d['run_path']).parent.parent!=case for d in docs):
        raise ValueError('database and case folder must match')
    if persist and files:
        previous=current(conn,cid) or {}
        source=digest([sorted(thread,key=lambda m:m['chronological_order']),files])
        if previous.get('review') and previous.get('source_digest')==source:
            # A review already exists for this email and exact document set.
            return dict(previous,calls=[],cost_usd=0,reused_review=True)
    models=models or Models(SliceLedger(),'intake',cid)
    def ask(question,choices,ids,acts):
        from answer_graph.service import answer
        from answer_graph.models import Models
        from budget import SliceLedger
        # An implied answer has both a question ceiling and the enclosing email ceiling.
        class Subledger(SliceLedger):
            def __init__(self,path):
                super().__init__(path)
                self.used=0
            def reserve(self,category,scope,upper,model,purpose,**details):
                if upper+self.used>min(.50,float(os.getenv('ANSWER_BUDGET_USD','0'))):
                    raise BudgetStop('implied answer budget')
                ticket=super().reserve('intake',cid,upper,model,purpose,**details)
                self.used+=upper
                return ticket
            def settle(self,ticket,actual,**details):
                event=super().settle(ticket,actual,**details)
                self.used+=actual-ticket['usd']
                return event
        filtered=filter_docs(docs,choices,question)
        multi.bind(conn,filtered)
        sub=Models(Subledger(models.ledger.path),'intake',cid,models.client)
        try:
            return answer(conn,question,thread_id=digest([cid,question,ids,choices]),models=sub,
                          conversation_override={'files':choices,'acts':acts,'file_policy_version':FILE_POLICY_VERSION})
        finally:models.calls.extend(sub.calls)
    result=understand(thread,files,models,ask,check_permissions=True,
                      measure_permissions=os.getenv('RR6_TELEMETRY')=='1')
    result['case_id']=cid
    if persist:
        publish(conn,case,result)
    return result


def publish(conn,case,result):
    """Share identical approval and receipt handling with the local operator UI."""
    store(conn,result['case_id'],result)
    target=case/'receipts/conversation.json'
    tmp=target.with_suffix('.'+uuid.uuid4().hex)
    tmp.write_text(json.dumps(result,default=str,indent=2))
    tmp.replace(target)
