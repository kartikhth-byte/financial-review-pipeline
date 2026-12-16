"""Case inventory and per-selection graph records."""
import json
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
import multi_document as multi
from .proof import answer_rows,database_rows,examine,save,read


_analysis = ContextVar('verified_intake_analysis', default=None)


@contextmanager
def intake_analysis(conn, case, result):
    """Only the current intake may ask implied questions before its policy is published."""
    if result.get('red') != 0 or not result.get('rows'):
        raise ValueError('intake analysis requires a clean case screen')
    key=(id(conn), Path(case).resolve(), result['case_id'])
    token=_analysis.set(key)
    try:
        yield
    finally:
        _analysis.reset(token)


def ensure_case_proof(conn, selection):
    """Block incomplete email publication and any unexplained intake/storage mismatch."""
    cid = selection[0]['case_id']
    for root in {Path(d['run_path']).parent.parent for d in selection}:
        process = read(root/'receipts/process_email.json')
        if process is None:
            def from_mail(doc):
                run=Path(doc['run_path'])
                meta=read(run/'receipts/a1_intake.json',{})
                return (meta.get('input',{}).get('kind') in ('email_attachment','email_thread') or
                        meta.get('source') in ('email_attachment','email_thread') or
                        read(run/'manifest/document_context.json',{}).get('source_type')=='email_attachment')
            if (root/'receipts/a1_intake.json').is_file() or any(from_mail(d) for d in selection):
                raise ValueError('case processing incomplete')
            continue  # an independent PDF upload has its own admission path
        if process.get('case_id') != cid or process.get('status') in ('failed','held'):
            raise ValueError('case proof unavailable')
        result = read(root/'receipts/stage_counts.json', {})
        internal = _analysis.get() == (id(conn),root.resolve(),cid)
        if (process.get('proof_pending') and not internal) or process.get('proof_mismatches') or result.get('red'):
            raise ValueError('case proof incomplete or contains unexplained loss')
        if process.get('proof_required') and (result.get('case_id') != cid or result.get('red') != 0 or not result.get('rows') or any(r.get('red') for r in result['rows'])):
            raise ValueError('required case proof unavailable')
        if conn.execute("SELECT to_regclass('pipeline_catalog.stage_counts')").fetchone()[0]:
            if conn.execute("""SELECT EXISTS(SELECT 1 FROM pipeline_catalog.stage_counts
                WHERE case_id=%s AND red AND left(document_id,8)<>'@answer:')""", [cid]).fetchone()[0]:
                raise ValueError('stored case proof contains unexplained loss')


def record_answer(conn, rec):
    cid = multi.selected(conn)[0]['case_id']
    with conn.transaction():
        save(conn, cid, answer_rows(cid, [rec]), [rec])
        conn.execute("""CREATE TABLE IF NOT EXISTS pipeline_catalog.answer_proof
            (case_id text, scope text, checkpoint text, record jsonb, primary key(case_id,scope,checkpoint))""")
        conn.execute("""INSERT INTO pipeline_catalog.answer_proof VALUES (%s,%s,%s,%s)
            ON CONFLICT (case_id,scope,checkpoint) DO UPDATE SET record=excluded.record""",
            [cid,multi.scope_key(conn),rec['checkpoint_id'],json.dumps(rec,default=str)])


def lease_overruns(case):
    result=[]
    base=(case/'documents').resolve()
    for path in base.glob('*/raw/paid_ocr/*/receipts/lease_cost.json'):
        if not path.resolve().is_relative_to(base):
            raise ValueError('invalid OCR lease path')
        call=read(path,{})
        if call.get('overrun'):
            result.append(dict(document=path.relative_to(base).parts[0],
                     **{k:call.get(k) for k in ('id','reserved_usd','usd','model','purpose')}))
    return result


def screen(conn,case,*,persist=False,answers=()):
    process=read(case/'receipts/process_email.json')
    if not process:raise ValueError('case receipt unavailable')
    cid=process['case_id']
    rows=examine(case,lambda c,d:database_rows(conn,c,d),answers)
    if persist:save(conn,cid,rows,answers)
    from collections import Counter
    reasons=Counter((a.get('reason') or 'No reason recorded') for a in answers if a.get('status')=='HELD')
    return dict(case_id=cid,rows=rows,held_by_reason=dict(reasons),red=sum(r['red'] for r in rows),
                overruns=lease_overruns(case)+[dict(checkpoint_id=rec['checkpoint_id'],number=step.get('number'),
                               **{k:call.get(k) for k in ('reserved_usd','usd','model','purpose')})
                          for rec in answers for step in rec.get('steps_log',[])
                          for call in step.get('calls',[]) if call.get('overrun')],
                conversation=read(case/'receipts/conversation.json'),
                answers=[{k:a.get(k) for k in ('checkpoint_id','question','cost_usd','status','reason',
                                               'held_back','truncations','searches')} for a in answers])


def reader_warnings(run, document_id, render):
    from reader_audit import review
    _, warnings = review(run)
    for warning in warnings:
        yield dict(document=document_id,**warning)
    scripts={s['page']:s for s in render.get('script_observations',[])}
    for p in render.get('orientation_uncertain_pages',[]):
        if type(p) is not int or p < 1:raise ValueError('Invalid orientation page')
        source=run/'raw/reader2_sonnet'/f'p{p:03d}.json'
        observed=read(source,{}).get('page_orientation_seen') if source.is_file() else None
        yield dict(document=document_id,page=p,script=scripts.get(p,{}),reader_orientation=observed,
                   reason=('Reader reports upright. Initial orientation uncertain.' if observed=='upright' else
                           'Orientation conflict. Review the page.' if observed else
                           'Orientation uncertain. Independent orientation unavailable.'))
    # Keep every exclusion and region decision visible, including sub-threshold marks.
    from .proof import records
    for folder in (run/'stageB/ink',run/'stageB/reports',run/'ink'):
        if not folder.is_dir():continue
        for path in sorted(folder.glob('p*_excluded.json')):
            for item in read(path,[]):
                yield dict(document=document_id,page=path.stem.split('_')[0],region=item,
                           reason=item['reason'])
        for item in records(folder/'ink_uncovered_regions.jsonl'):
            yield dict(document=document_id,page=item['page'],region=item,reason=item.get('verdict','unclassified'))


def selected_screen(conn):
    docs=multi.selected(conn)
    if not docs:return {}
    roots={Path(d['run_path']).parent.parent for d in docs}
    if len(roots)!=1:return {}
    case=roots.pop()
    process=read(case/'receipts/process_email.json')
    if not process:
        if not (case/'receipts/a1_intake.json').exists():return {}
        cid=docs[0]['case_id']
        rows=examine(case,lambda c,d:[])
        return dict(case_id=cid,rows=rows,red=sum(r['red'] for r in rows),answers=[])
    cid=docs[0]['case_id']
    if process['case_id']!=cid:raise ValueError('case path mismatch')
    answers=[]
    if conn.execute("SELECT to_regclass('pipeline_catalog.answer_proof')").fetchone()[0]:
        answers=[x[0] for x in conn.execute('SELECT record FROM pipeline_catalog.answer_proof WHERE case_id=%s AND scope=%s',
                                            [cid,multi.scope_key(conn)])]
    result=screen(conn,case,answers=answers)
    # A newly discovered case loss must block use on subsequent requests.
    # Never clear an existing red snapshot without an explicit validation run.
    intake=[r for r in result['rows'] if not r['document_id'].startswith('@answer:')]
    if any(r['red'] for r in intake):
        save(conn,cid,intake)
    mime={p['part']:p for p in read(case/'manifest/mime_parts.json',[])}
    files={v['file']:v for v in read(case/'receipts/a2_admission.json',{}).get('verdicts',[])}
    outcomes={e.get('document_id') or e.get('part'):e for e in process.get('documents',[])}
    from .proof import records
    lookup={}
    for row in result['rows']:
        did=row['document_id']
        d=outcomes.get(did,{})
        if row['items'] and d.get('run') and did not in lookup:
            by_id={}
            for chunk in records(case/d['run']/'stageC/chunks.jsonl'):
                k=chunk['chunk_id']
                by_id[k]=k
                for u in chunk.get('source_units',[]):by_id[u]=k
                for cell in chunk.get('cells',[]):by_id[cell]=cell
                for page in chunk.get('pages') or [chunk.get('page')]:
                    if page:by_id.setdefault(str(page),k)
            lookup[did]=by_id
        for item in row['items']:
            key=item['item_id']
            local=key.rsplit('@',1)[0] if row['stage']=='storage' else key
            source=lookup.get(did,{}).get(local)
            if source:item['source_id']=source
            elif row['stage']=='intake':item['detail']=mime.get(key,dict(part=key,reason=item['reason']))
            elif row['stage']=='admission':item['detail']=files.get(key,dict(file=key,reason=item['reason']))
            elif d:item['detail']=d
    result['mime_parts']=list(mime.values())
    result['scan_results']=list(files.values())
    result['document_outcomes']=[{k:entry.get(k) for k in ('name','status','part','reason','pages','pages_awaiting_ocr','carrier_message','archive_path','archive_parent')}
                                 for entry in outcomes.values()]
    result['reader_warnings']=[]
    for entry in outcomes.values():
        if not entry.get('run'):continue
        run=(case/entry['run']).resolve()
        if not run.is_relative_to(case.resolve()):raise ValueError('invalid run path')
        render=read(run/'receipts/a3_render.json',{})
        result['reader_warnings'].extend(reader_warnings(run,entry.get('document_id'),render))
        for c in records(run/'stageC/cells_labeled.jsonl'):
            if c.get('arithmetic_status') or c.get('status')=='blank':
                result['reader_warnings'].append(dict(document=entry.get('document_id'),page=c['page'],
                    cell=c['cell_id'],reason=c.get('arithmetic_status') or 'blank intersection'))
    from conversation.service import current
    result['conversation']=current(conn,cid) or result['conversation']
    return result


def simulate_loss(conn,case_id,stage):
    """Use a temporary case, SQLite snapshot and answer copies. Never publish a simulation."""
    import tempfile
    from .inject import STAGES, inject
    docs=multi.selected(conn)
    roots={Path(d['run_path']).resolve().parent.parent for d in docs}
    if stage not in STAGES or len(roots)!=1 or any(d['case_id']!=case_id for d in docs):
        raise ValueError('invalid case or stage')
    case=roots.pop()
    process=read(case/'receipts/process_email.json',{})
    if process.get('case_id')!=case_id:raise ValueError('case mismatch')
    ensure_case_proof(conn,docs)
    answers=[]
    if conn.execute("SELECT to_regclass('pipeline_catalog.answer_proof')").fetchone()[0]:
        answers=[x[0] for x in conn.execute('SELECT record FROM pipeline_catalog.answer_proof WHERE case_id=%s AND scope=%s',
                                            [case_id,multi.scope_key(conn)])]
    def fetch(cid,did):
        if cid!=case_id:raise ValueError('foreign case')
        return database_rows(conn,cid,did)
    with tempfile.TemporaryDirectory(prefix='proof-control-') as tmp:
        try:
            _,rows=inject(case,stage,fetch,answers,parent=tmp)
        except (StopIteration,IndexError):
            return dict(stage=stage,outcome='unavailable',rows=[])
    red=[{**{k:r[k] for k in ('stage','document_id','item_kind','n_in','n_out','n_held','n_dropped')},
          'missing':[x['item_id'] for x in r['items'] if x['outcome']=='unexplained']}
         for r in rows if r['stage']==stage and r['red']]
    return dict(stage=stage,outcome='detected' if red else 'missed',rows=red)
