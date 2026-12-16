"""Independent inventories for a case. No writes to source evidence."""
from collections import Counter
import csv
from email import policy
from email.parser import BytesParser
import json
from pathlib import Path
import pypdfium2 as pdfium
from psycopg import sql
import documents
import storage_contract as contract
from . import inventory


def read(path,default=None):
    return json.loads(path.read_text()) if path.exists() else default


def records(path):
    return list(map(json.loads,path.read_text().splitlines())) if path.is_file() else []


def parts(message,key='1'):
    yield key
    if message.is_multipart():
        for i,child in enumerate(message.iter_parts(),1):
            yield from parts(child,f'{key}.{i}')


def compare(stage,kind,source,expected,actual,holds=None,drops=None):
    before,after=Counter(map(str,expected)),Counter(map(str,actual))
    items=[]
    for outcome,reasons in [('held',holds),('dropped',drops)]:
        for key,reason in (reasons or {}).items():
            if reason and before[str(key)]:
                before[str(key)]-=1
                items.append(dict(item_id=str(key),outcome=outcome,reason=reason))
    for delta,reason in [(before-after,'missing'),(after-before,'unexpected or duplicate')]:
        for key in delta.elements():
            items.append(dict(item_id=key,outcome='unexplained',reason=reason))
    counts=Counter(item['outcome'] for item in items)
    return dict(stage=stage,item_kind=kind,counted_from=source,n_in=before.total()+counts['held']+counts['dropped'],
                n_out=after.total(),n_held=counts['held'],n_dropped=counts['dropped'],items=items,
                red=bool(counts['unexplained']))


class Inventory(list):
    """ID, index flags and complete source records from the registered schema."""
    def __init__(self,chunks,rows):
        super().__init__(chunks)
        self.records=rows


def database_rows(conn,case_id,doc_id):
    doc=documents.resolve(conn,case_id,doc_id)
    query=sql.SQL('SELECT chunk_id,embedding IS NOT NULL,tsv IS NOT NULL FROM {}.chunks').format(
        sql.Identifier(doc['schema_name']))
    data={}
    for name,cols in [('cells',contract.CELL_COLS),('pages',contract.PAGE_COLS),
                      ('messages',contract.MESSAGE_COLS),('chunks',contract.CHUNK_COLS)]:
        fields=sql.SQL(',').join(map(sql.Identifier,cols))
        q=sql.SQL('SELECT {} FROM {}.{}').format(fields,sql.Identifier(doc['schema_name']),sql.Identifier(name))
        data[name]=list(conn.execute(q))
    return Inventory(list(conn.execute(query)),data)


def examine(case,fetch,answers=()):
    case=Path(case)
    rows=[]
    def add(*args,**kw):
        rows.append(dict(case_id=cid,document_id=did,**compare(*args,**kw)))
    process=read(case/'receipts/process_email.json',{})
    cid=process.get('case_id',case.name)
    did='@email'
    documents_root=case.resolve()/'documents'
    for entry in process.get('documents',[]):
        if entry.get('run'):
            folder=Path(entry['run'])
            if (folder.is_absolute() or '..' in folder.parts or
                    (case/folder).resolve().parent!=documents_root or
                    any(p.is_symlink() for p in (case/folder).rglob('*'))):
                raise ValueError('invalid document directory')
    a1=read(case/'receipts/a1_intake.json',{})
    a2=read(case/'receipts/a2_admission.json',{})
    for name,receipt in [('intake',a1),('admission',a2),('processing',process)]:
        # A known failure is a hold. A missing receipt for a reached stage is loss.
        required = (name != 'admission' or a1.get('status')=='ok'
                    or any(d.get('run') for d in process.get('documents',[])))
        if (name!='processing' and receipt.get('status')!='ok' and
                any(d.get('status','').startswith('ready') for d in process.get('documents',[]))):
            add(name,'contradictory stage outcome','published documents require successful upstream stages',['ok'],[])
        if required and not receipt.get('status'):
            add(name,'missing receipt','processing stages',[name],[])
        elif receipt.get('status')!='ok':
            add(name,'stage outcome','stage receipt',[name],[],
                {name:receipt.get('reason') or receipt.get('status') or 'not reached'})
    if a1.get('status')!='ok':
        return rows + answer_rows(cid, answers)
    emls=[p for p in (case/'input').glob('*') if p.suffix.lower() in ('.eml','.msg')]
    if len(emls)!=1:
        add('intake','original email','input folder',['one email'],[])
        return rows + answer_rows(cid, answers)
    original=emls[0].read_bytes()
    from mail_containers import envelope
    message=envelope(original)
    mime=list(parts(message))
    manifest=read(case/'manifest/mime_parts.json',[])
    add('intake','MIME parts','original email bytes',mime,[x['part'] for x in manifest])
    add('intake','receipt total (count only)','original email bytes',[str(len(mime))],[str(a1.get('mime_parts'))])
    add('intake','MIME disposition','original email bytes',mime,
        [x['part'] for x in manifest if x.get('outcome')])
    inventory.attachments(add,message,manifest,a1)
    attachment_hashes={part:digest for part,role,digest in inventory.mime_leaves(message) if digest}
    members=inventory.archive_inventory(add,message,a1)
    attachment_hashes.update({m['part']:m['sha256'] for m in members})
    if a2.get('status')!='ok':
        return rows + answer_rows(cid, answers)
    attachments=[a['staged_as'] for a in a1.get('attachments',[]) if a.get('staged_as')]
    verdicts=[v for v in a2.get('verdicts',[]) if v.get('attachment')]
    add('admission','attachments','intake receipt',attachments,[v['file'] for v in verdicts if v['clean']],
        {v['file']:v.get('reason') or v['verdict'] for v in verdicts if not v['clean']})
    expected=['thread']+[x['part'] for x in a1.get('attachments',[])+a1.get('not_staged',[])]
    entries=process.get('documents',[])
    add('processing','document outcomes','intake attachments and thread',expected,
        ['thread' if x.get('document_id')=='thread' else x.get('part') for x in entries])
    if members:
        add('processing','archive member provenance','original containers',
            [(m['part'],m['archive_parent'],m['filename'],m['sha256']) for m in members],
            [(m['part'],m['archive_parent'],m['name'],m['sha256']) for m in entries if m.get('archive_parent')])
    for entry in entries:
        did=entry.get('document_id') or entry.get('part') or '@email'
        if entry.get('status') not in ('ready','expanded'):
            add('processing','document status','case receipt',[did],[],{did:entry.get('reason')})
        if not entry.get('status','').startswith('ready'):continue
        if not entry.get('run'):
            add('processing','ready document directory','document receipt',[did],[])
            continue
        run=(case/entry['run']).resolve()
        if not run.is_relative_to((case/'documents').resolve()):raise ValueError('invalid document directory')
        if not run.is_dir():
            add('processing','ready document directory','document receipt',[did],[])
            continue
        chunks=records(run/'stageC/chunks.jsonl')
        cells=records(run/'stageC/cells_labeled.jsonl')
        expected_units=[]
        if did=='thread':
            from email_thread import parse_email
            thread=read(case/'manifest/email_thread.json',[])
            expected_units=[m['message_id'] for m in thread]
            parsed=parse_email(original)['messages']
            def keys(messages):
                return [(m['msg_key'],m['message_id'],inventory.fingerprint(m['body'])) for m in messages]
            add('reader','messages','original email message identities and body hashes',keys(parsed),keys(thread))
            add('intake','message keys','original email thread',[m['msg_key'] for m in parsed],
                [m['msg_key'] for m in a1.get('messages',[])])
            add('chunking','message bodies','original message hashes',
                [(m['msg_key'],inventory.fingerprint(m['body'] or '(empty message body)')) for m in parsed],
                [(ch['msg_key'],inventory.fingerprint(ch['text'].partition('\n')[2])) for ch in chunks])
        elif (run/'admitted/source.pdf').is_file():
            from hashlib import sha256
            path=run/'admitted/source.pdf'
            original_hash=attachment_hashes.get(entry.get('part'))
            admitted_hash=sha256(path.read_bytes()).hexdigest()
            add('admission','PDF attachment bytes','decoded original MIME payload',
                [original_hash],[admitted_hash])
            if original_hash!=admitted_hash:
                continue
            pdf=pdfium.PdfDocument(str(path))
            try:pages=list(range(1,len(pdf)+1))
            finally:pdf.close()
            images=sorted(int(p.stem[1:]) for p in (run/'pages').glob('p[0-9]*.png') if p.stem[1:].isdigit())
            add('rendering','images','PDF page tree',pages,images)
            try:
                with (run/'manifest/pages.csv').open() as f:
                    manifest_pages=[int(r['page']) for r in csv.DictReader(f)]
            except (OSError,ValueError,KeyError,TypeError,csv.Error):
                manifest_pages=[]
            add('rendering','manifest','PDF page tree',pages,manifest_pages)
            raw=[read(p) for p in sorted((run/'raw/text_layer').glob('p[0-9]*.json'))]
            add('reader','text and OCR','rendered images',images,[x['info']['page'] for x in raw])
            layout=read(run/'raw/layout/layout.json',{})
            t0=read(run/'receipts/t0_layout.json',{})
            if t0.get('status')=='ok':
                add('reader','layout page count','rendered images',images,range(1,t0.get('pages_in_document',0)+1))
                for kind, identities in inventory.layout_ids(layout).items():
                    add('reader',kind+' (count only)','layout receipt',range(t0.get(kind,0)),range(len(identities)))
                    if 'layout_ids' in t0:
                        add('reader',kind+' identities','layout page, object ID and hash',t0['layout_ids'][kind],identities)
            else:
                add('reader','layout','rendered images',images,[],{p:t0.get('reason') for p in images})
            for x in raw:
                info=x['info']
                p=info['page']
                if info['class']=='needs_ocr':
                    add('reader','awaiting OCR','page image',[p],[],{p:info.get('reason')})
                    continue
                for prefix,field in [('l','lines'),('ocr','ocr_only')]:
                    expected_units.extend(f'p{p:03d}_{prefix}{i}' for i in range(len(x[field])))
                if info['class']=='no_text':expected_units.append(f'p{p:03d}_page')
            receipt=read(run/'receipts/t1_text_layer.json',{})
            if not receipt:
                add('reader','missing receipt','ready PDF',['t1_text_layer'],[])
            if not t0:
                add('reader','missing layout disposition','ready PDF',['t0_layout'],[])
            inventory.pdf_content(add,run,raw,layout,cells,chunks)
            for page in raw:
                n=page['info']['page']
                detail=inventory.page_counts(page,layout,[c for c in cells if c['page']==n])
                if 'page_counts' in receipt:
                    expected=receipt['page_counts'].get(str(n),{})
                    add('reader','page '+str(n)+' reader inventory','reader snapshot versus outputs',
                        sorted(expected.items()),sorted(detail.items()))
                else:
                    add('reader','page '+str(n)+' inventory','legacy observation only',[],[])
                rows[-1].update(page=n,counts=detail)
            if 'chunks' in receipt:
                add('chunking','chunk count','pre-storage chunk receipt',range(receipt['chunks']),range(len(chunks)))
            if 'cells' in receipt:
                add('reconcile','reader cell count (count only)','pre-storage text reader receipt',
                    range(receipt['cells']),range(len(cells)))
            if 'units' in receipt:
                add('reconcile','raw line and cell count (count only)','text reader inventory',
                    range(receipt['units']),range(len(expected_units)+len(cells)))
            held={c['cell_id']:c['verification'] for c in cells if c['verification'].startswith(
                ('layout_uncertain:','note_reference:','possible_reference:'))}
            ids=[i for chunk in chunks for i in chunk.get('cells',[])]
            add('reconcile','table cells','table member IDs versus labelled records',ids,
                [c['cell_id'] for c in cells if c['cell_id'] not in held],held)
            expected_units.extend(c['cell_id'] for c in cells)
        elif (run/'manifest/native_units.json').is_file():
            expected_units=read(run/'manifest/native_units.json')
            office=read(run/'receipts/o1_office.json',{})
            inventory.office_content(add,run,office,expected_units,chunks,cells)
            for i,item in enumerate(office.get('not_read',[])):
                add('reader','native exclusions','Office receipt',[i],[],{i:str(item)})
        else:
            add('reader','unsupported audit source','registered file',[did],[])
            expected_units=None
        if expected_units is not None:
            add('chunking','source units','raw lines, labelled cells or email manifest',expected_units,
                [k for ch in chunks for k in ch['source_units']])
        stored=fetch(cid,did)
        if isinstance(stored,Inventory):
            for table,(_,expected_rows) in contract.load(run,run/'stageC').items():
                if table=='cells' and (run/'admitted/source.pdf').is_file():
                    add('storage','stored cell identities','labelled cells',
                        [r[0] for r in expected_rows],[r[0] for r in stored.records[table]])
                def identities(records):
                    return [(row[0],tuple(contract.canonical(v) for v in row)) for row in records]
                # Compare complete records without copying potentially large content into the audit.
                from hashlib import sha256
                def fingerprints(records):
                    return [str(key)+'@'+sha256(repr(v).encode()).hexdigest() for key,v in identities(records)]
                add('storage',table+' records','source manifests and chunk files',fingerprints(expected_rows),
                    fingerprints(stored.records[table]))
        keys=[k for k,_,_ in stored]
        add('storage','chunks','chunk file',[ch['chunk_id'] for ch in chunks],keys)
        for i,name in [(1,'vectors'),(2,'full text')]:
            add('indexing',name,'stored chunks',keys,[r[0] for r in stored if r[i]])
    return rows + answer_rows(cid, answers)


def answer_rows(cid, answers):
    """Answer traces are self-contained. Do not reopen the intake or original PDF here."""
    rows=[]
    def add(*args, **kwargs):
        rows.append(dict(case_id=cid,document_id=did,**compare(*args,**kwargs)))
    for rec in answers:
        did='@answer:'+rec['checkpoint_id']
        proposals=[]
        steps=rec.get('steps_log', [])
        if 'steps' in rec:
            add('answer','numbered steps','declared graph length',range(1,rec['steps']+1),
                [s.get('number') for s in steps])
        # Bind the published lines to the final check and calculations to
        # their tool results in the last attempt, never to an earlier retry.
        if 'final' in rec:
            from answer_graph.models import digest
            checked=next((step.get('outputs') or {} for step in reversed(steps)
                          if step.get('node')=='final_check'),{})
            add('answer','released lines','final check',
                [digest(checked.get('final'))],[digest(rec['final'])])
            if rec['final']:
                text=' '.join(line['text'] for line in rec['final'])
                add('answer','answer text','released lines',[digest(text)],
                    [digest((rec.get('answer') or {}).get('answer'))])
            attempt=[]
            for step in steps:
                if step.get('node')=='plan':attempt=[]
                if step.get('tool')=='calculate':attempt.append(step)
            verified=next(((step.get('outputs') or {}).get('derived',{}) for step in reversed(steps)
                           if step.get('node') in ('verify','plan')), {})
            derived=rec.get('derived') or {}
            if derived or verified:
                def signature(item):
                    return digest([item.get(k) for k in ('formula','inputs','unit','value')])
                add('calculation','calculated claims','verification step',
                    [(k,signature(v)) for k,v in verified.items()],
                    [(k,signature(v)) for k,v in derived.items()])
                expected=[signature(v) for v in derived.values()]
                actual=[]
                for step in attempt:
                    args=step.get('input') or {}
                    for value in (step.get('output') or {}).get('results',[]):
                        result=value.get('result_2dp' if value.get('unit')=='percent' else 'result')
                        actual.append(digest([args.get('expression'),args.get('inputs'),value.get('unit'),result]))
                add('calculation','tool results','calculated claims',expected,actual)
        search_steps=[step for step in steps if step.get('tool')=='search' and step.get('output')]
        if search_steps and not rec.get('searches') and any('attempt' in step for step in search_steps):
            add('retrieval','missing search summary','search callbacks',[s.get('number') for s in search_steps],[])
        if rec.get('searches'):
            expected=[(q['document'],q['query']) for q in rec['searches']]
            seen=[(s.get('input',{}).get('document_id'),s.get('input',{}).get('query'))
                  for s in steps if s.get('tool')=='search' and s.get('output')]
            add('retrieval','search log','answer search inventory',set(expected),set(expected)&set(seen))
            # Compare the latest search pass separately from prior attempts.
            # Earlier retries and resumed turns still have their own node inventories.
            from answer_graph.models import digest
            def check_searches(summary,actual):
                def expected(q):
                    return (q.get('document'),q.get('query'),q.get('attempt'),q.get('cursor',0),
                            q.get('total'),q.get('returned'),q.get('next_cursor'),q.get('result_hash'))
                def observed(step):
                    args=step.get('input') or {}
                    result=step.get('output') or {}
                    return (args.get('document_id'),args.get('query'),step.get('attempt'),args.get('cursor',0),
                            result.get('total'),result.get('returned'),result.get('next_cursor'),
                            digest([r.get('source_id') for r in result.get('results',[])]))
                if any('result_hash' in q for q in summary):
                    add('retrieval','independent search totals and identities','summary versus tool callback',
                        [expected(q) for q in summary],[observed(x) for x in actual])
                elif summary and all('returned' in q and 'total' in q for q in summary):
                    add('retrieval','legacy search totals','summary versus tool callback',
                        [expected(q)[:2]+expected(q)[3:7] for q in summary],
                        [observed(x)[:2]+observed(x)[3:7] for x in actual])
            window=[]
            for step in steps:
                if step.get('tool')=='search':window.append(step)
                if step.get('node')=='retrieve':
                    summaries=(step.get('outputs') or {}).get('searches')
                    if summaries is not None:check_searches(summaries,window)
                    if not summaries and any('attempt' in s for s in window):
                        add('retrieval','missing attempt summary','retrieve callbacks',[s['number'] for s in window],[])
                    window=[]
            logs=[step for step in steps if step.get('tool')=='search']
            check_searches(rec['searches'],logs[-len(rec['searches']):])
        if rec.get('pages_used'):
            expected={(p['document'],p['page']) for p in rec['pages_used']}
            seen={(s['input'].get('document_id'),s['input'].get('page')) for s in steps
                  if s.get('tool')=='read_page' and s.get('output')}
            add('retrieval','pages consulted','visited page inventory',expected,expected & seen)
        if rec.get('page_checks'):
            expected={x['source_id'] for x in rec['page_checks']}
            seen={x['source_id'] for s in steps if s.get('node')=='page_check'
                  for x in s.get('outputs',{}).get('checks',[])}
            add('page_check','check log','summary check identities',expected,expected & seen)
        for i,step in enumerate(steps):
            number=step.get('number',i+1)
            for call in step.get('calls', []):
                if call.get('overrun'):
                    add('answer','cost overrun','settlement and reservation',[number],[],
                        {number:f"USD {call['usd']} exceeds reserved USD {call['reserved_usd']}"})
            tool=step.get('tool')
            if tool in ('search','read_page','lookup_cells','read_note','get_email_thread'):
                if not isinstance(step.get('output'),dict) or not {'total','returned','results'}<=step['output'].keys():
                    add('retrieval','missing tool output','trace step',[number],[],
                        {number:step['error']} if step.get('error') else {})
                    continue
                o=step['output']
                args=step['input']
                cursor=args.get('cursor',0)
                total=o['total']
                returned=o['returned']
                observed=[x.get('source_id') for x in o['results']]
                if tool=='search' and 'source_ids' in step:
                    add('retrieval','step search identities','step anchors versus output',
                        step['source_ids'],list(dict.fromkeys(observed)))
                expected=step.get('result_ids')
                if expected is not None:
                    add('retrieval',tool+' result identities','tool callback source IDs',expected,observed)
                following=o.get('next_cursor')
                remainder=max(0,total-cursor-returned)
                continued=following is not None and following==cursor+returned and any(
                    later.get('tool')==tool and later.get('input')==dict(args,cursor=following)
                    and later.get('attempt')==step.get('attempt')
                    and later.get('output',{}).get('total')==total for later in steps[i+1:])
                cut=any(t.get('tool')==tool and t.get('document')==args.get('document_id')
                        and t.get('returned')==returned and t.get('query')==args.get('query')
                        and (tool!='search' or (t.get('attempt')==step.get('attempt') and t.get('cursor',0)==cursor))
                        and t.get('total')==total and t.get('omitted')==remainder for t in rec.get('truncations',[]))
                count=returned if continued else total-cursor
                omitted=remainder if cut and not continued else 0
                row=compare('retrieval',tool+' matches (count only)','window and recorded omissions',
                            range(count-omitted),range(len(observed)))
                row.update(n_in=count,n_dropped=omitted)
                if omitted:
                    row['items'].append(dict(item_id=str(number),outcome='truncated',reason=f'{omitted} beyond cursor'))
                if returned!=len(observed) or cursor>total or (following is not None and following!=cursor+returned):
                    row['red']=True
                    row['items'].append(dict(item_id=str(number),outcome='unexplained',reason='invalid paging metadata'))
                rows.append(dict(case_id=cid,document_id=did,**row))
            out=step.get('outputs') or {}
            held=out.get('held') or []
            if step.get('node')=='draft_facts':
                proposals=out.get('proposed',[])
            if step.get('node')=='page_check':
                checks=out.get('checks',[])
                ids=[x['source_id'] for x in proposals if x.get('kind')=='cell']
                failed={x['source_id']:x.get('reason') or 'page mismatch' for x in checks if x.get('outcome')=='page_mismatch'}
                failed.update({x['source_id']:x['reason'] for x in held if x.get('source_id') and x.get('reason')})
                if out.get('status')=='HELD' and not checks:
                    for key in ids:
                        failed.setdefault(key,out.get('reason') or step.get('decision'))
                add('page_check','figures','proposed cell IDs',ids,
                    [x['source_id'] for x in checks if x['source_id'] not in failed],failed)
            if step.get('decision')=='HELD' or step.get('error') or out.get('status')=='HELD' or held:
                reason=step.get('error') or out.get('reason') or '; '.join(str(x.get('reason')) for x in held if x.get('reason'))
                add('answer','held step','graph trace',[number],[],
                    {number:reason or rec.get('reason') or step.get('decision') or 'held'})
    return rows


def save(conn,case_id,rows,answers=()):
    """Persist a complete intake snapshot or replace only the specified answer audit."""
    with conn.transaction():
        conn.execute("""CREATE SCHEMA IF NOT EXISTS pipeline_catalog;
            CREATE TABLE IF NOT EXISTS pipeline_catalog.stage_counts
            (case_id text,document_id text,stage text,item_kind text,counted_from text,
             n_in int,n_out int,n_dropped int,n_held int,red boolean);
            CREATE TABLE IF NOT EXISTS pipeline_catalog.stage_items
            (case_id text,document_id text,stage text,item_kind text,item_id text,outcome text,reason text);
            CREATE TABLE IF NOT EXISTS pipeline_catalog.truncations
            (case_id text,document_id text,detail jsonb)""")
        keys={r['document_id'] for r in rows} | {'@answer:'+rec['checkpoint_id'] for rec in answers}
        for name in ['stage_counts','stage_items','truncations']:
            cmd=sql.SQL('DELETE FROM pipeline_catalog.{} WHERE case_id=%s AND document_id=ANY(%s)').format(sql.Identifier(name))
            conn.execute(cmd,[case_id,list(keys)])
            if '@email' in keys:
                conn.execute(sql.SQL("DELETE FROM pipeline_catalog.{} WHERE case_id=%s AND left(document_id,8)<>'@answer:'").format(sql.Identifier(name)),[case_id])
        for r in rows:
            conn.execute('INSERT INTO pipeline_catalog.stage_counts VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)',
                [r[k] for k in 'case_id document_id stage item_kind counted_from n_in n_out n_dropped n_held red'.split()])
            for item in r['items']:
                conn.execute('INSERT INTO pipeline_catalog.stage_items VALUES (%s,%s,%s,%s,%s,%s,%s)',
                    [case_id,r['document_id'],r['stage'],r['item_kind'],item['item_id'],item['outcome'],item['reason']])
        for rec in answers:
            for cut in rec['truncations']:
                conn.execute('INSERT INTO pipeline_catalog.truncations VALUES (%s,%s,%s)',
                             [case_id,'@answer:'+rec['checkpoint_id'],json.dumps(cut)])

