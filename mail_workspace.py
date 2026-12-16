"""Local operator inbox. The HTTP process never holds a provider client or a paid budget."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import tempfile
import threading
import time

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / 'app/pipeline'))
import conversation_cli as cli
from answer_graph.models import RATES, DEFAULTS, digest
from budget import SliceLedger
from conversation import service
from conversation.confirmation import require_resolved
from admin.screen import ensure_case_proof, screen
import db
import documents
import multi_document as multi

MAX_MAIL = 50 * 1024 * 1024
CASE = re.compile(r'email-[0-9a-f]{24}')
ID = re.compile(r'[A-Za-z0-9_-]{1,96}')


class Refused(ValueError):
    """Only safe operator messages belong in this exception."""


def require(value, message='Invalid request.'):
    if not value:
        raise Refused(message)


def load(path):
    return json.loads(path.read_text(encoding='utf-8'))


def path_for(cid):
    require(isinstance(cid, str) and CASE.fullmatch(cid), 'Choose an email case.')
    return cli.case_path(str(ROOT / 'cases' / cid))


def totals(ledger):
    budget = SliceLedger(ledger)
    _, events = budget._read()
    latest = {e['id']: e for e in events}.values()
    require(all(e['state'] == 'settled' for e in latest),
            'An unsettled charge needs review. Further spending is paused.')
    return sum(e['usd'] for e in latest), sum(e['usd'] for e in latest if e['category'] == 'answer')


def preview(conn, spec):
    """No provider request, even for token counts. Repeated under the case lock on approval."""
    require(isinstance(spec, dict))
    cid = spec.get('case_id')
    case = path_for(cid)
    action = spec.get('action')
    require(action in ('analysis','question'))
    receipt = load(case / 'receipts/process_email.json')
    require(receipt['case_id'] == cid and receipt.get('status') == 'ok'
            and not receipt.get('supervised_revision'), 'Check the import and resolve holds first.')
    thread = load(case / 'manifest/email_thread.json')
    docs = [d for d in documents.catalog(conn) if d['case_id'] == cid]
    require(docs and all(Path(d['run_path']).resolve().parent.parent == case for d in docs),
            'Case and database do not match.')
    original = receipt['email']['sha256']
    require(re.fullmatch('[0-9a-f]{64}',original) and cid == 'email-' + original[:24])
    ledger = case.parent / '.budgets' / (original + '.jsonl')
    require(not ledger.parent.is_symlink() and not ledger.is_symlink())
    policy = service.current(conn,cid)
    auth = case / 'receipts/ui_allowance.json'
    ceiling = 0
    selected = []
    if action == 'analysis':
        require(set(spec) == {'case_id','action'})
        require(not auth.exists(), 'This case already has an authorization. Review its status before retrying.')
        require(cli.check(conn,case) == ledger)
        selected = docs
    else:
        require(set(spec) == {'case_id','action','session','question','documents','resume'})
        require(isinstance(spec['session'],str) and ID.fullmatch(spec['session']))
        require(spec['resume'] is None or isinstance(spec['resume'],str) and ID.fullmatch(spec['resume']))
        require(isinstance(spec['question'],str) and 0 < len(spec['question'].strip()) <= 2000)
        require(isinstance(spec['documents'],list) and all(isinstance(i,str) for i in spec['documents']))
        require(policy and policy.get('case_id') == cid, 'Analyse this email first.')
        require_resolved(policy)
        choice = multi.resolve(conn,cid,spec['documents'])
        ensure_case_proof(conn,choice)
        proof = screen(conn,case)
        require(proof['rows'] and not proof['red'], 'The Admin dashboard has unresolved errors.')
        selected = service.filter_docs(choice,policy['files'],spec['question'])
        require(auth.is_file() and not auth.is_symlink(), 'No UI allowance for this case. Existing results are read-only.')
        saved = load(auth)
        require(saved['case_id']==cid and saved['source']==original)
        ceiling = saved['cents']
        require(type(ceiling) is int and 1 <= ceiling <= 200)
    total, answers = totals(ledger)
    if action=='question':
        remaining = min(ceiling * .008 - total, min(ceiling/100,.5) - answers)
        require(remaining >= .000001, 'The approved case or question allowance is exhausted.')
    else:
        remaining = 1.60
    # Approximate only the initial text pass. Page reads, tool loops and generated answers vary.
    body = sum(len(m['body'].encode('utf8')) for m in thread)
    pin,pout = RATES[DEFAULTS['CHECK_MODEL']]
    estimate = ((body*2/3+1500*(1+len(thread)))*pin*1.25 + (1+len(thread))*700*pout)/1e6
    inventory = [(d['document_id'],d['source_sha256']) for d in docs]
    revision = digest([spec,receipt,thread,inventory,policy,ceiling,
                       hashlib.sha256(ledger.read_bytes()).hexdigest() if ledger.exists() else None,
                       DEFAULTS,RATES])
    return dict(action=action,case_id=cid,revision=revision,subject=docs[0]['case_name'],
                message_count=len(thread),attachment_count=len(receipt['documents'])-1,
                sources=[d['document_name'] for d in selected],estimate=round(estimate,6) if action=='analysis' else None,
                spent=total,remaining=remaining,cents=ceiling,model=DEFAULTS['CHECK_MODEL'] if action=='analysis'
                else DEFAULTS['ANSWER_MODEL'])


def client_for(key):
    import anthropic
    return anthropic.Anthropic(api_key=key,max_retries=0,timeout=120)


def perform(task):
    """One isolated process. Key arrives via stdin, never arguments, environment or disk."""
    spec, cid = task['spec'], task['spec']['case_id']
    case = path_for(cid)
    with (case/'receipts/process_email.json').open('rb') as lock, db.connect(raw=True) as conn:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        quote = preview(conn,spec)
        require(quote['revision']==task['revision'], 'The case changed. Review it again.')
        cents = task['cents']
        require(type(cents) is int and 1 <= cents <= 200)
        if spec['action']=='question':
            require(cents==quote['cents'])
        source = load(case/'receipts/process_email.json')['email']['sha256']
        ledger = case.parent/'.budgets'/(source+'.jsonl')
        os.environ.update(SLICE_LEDGER=str(ledger),ANSWER_LEDGER=str(ledger),RUN_BUDGET_USD=str(cents/100),
                          SLICE_BUDGET_USD=str(cents/100),ANSWER_BUDGET_USD=str(min(.5,cents/100)),
                          OCR_BUDGET_USD='0', PIPELINE_CASE_ID=cid,PIPELINE_DOCUMENT_ID='thread',
                          PIPELINE_RUN=str(case/'documents/thread'))
        with client_for(task.pop('key')) as client:
            if spec['action']=='analysis':
                allowance = case/'receipts/ui_allowance.json'
                with allowance.open('x',encoding='utf-8') as file:
                    json.dump(dict(case_id=cid,source=source,cents=cents),file)
                try:
                    models=cli.Models(SliceLedger(ledger),'intake',cid,client)
                    # Keep the budget-disabled placeholder if no model reading was obtained.
                    # A failed authentication must not mark an empty conversation as analysed.
                    result=service.analyze(conn,case,models=models,persist=False)
                    if not ledger.exists() and not result['acts'] and result['held']:
                        raise Refused('No model reading succeeded. Check the key, model access and budget.')
                    service.publish(conn,case,result)
                except Exception:
                    if not ledger.exists() and service.current(conn,cid) is None:
                        allowance.unlink(missing_ok=True)
                    raise
            else:
                import chat
                from case_session import selected_request
                query={'case_id':[cid],'document_id':spec['documents']}
                with selected_request(query,case/'documents/thread',ledger) as (active,path):
                    require(active is not None and Path(path)==ledger)
                    result=chat.ask_turn(spec['session'],spec['question'],task['request_id'],client,
                                          resume_request_id=spec['resume'],connection=active,ledger_path=path)
        spent,_=totals(ledger)
        return dict(outcome=result['status'],spent=spent,cost=max(0,spent-quote['spent']),
                    request_id=task['request_id'])


def environment():
    allowed={'HOME','PATH','LANG','LC_ALL','PG_BIN','PG_LOCAL','PGPORT','PGDATA_ROOT','PIPELINE_DSN',
             'VENVS','TOOLS_PY','PY','DOCLING_PY','DOCLING_MODELS','EMBED_BACKEND','EMBED_DIM','HF_HOME',
             'OMP_NUM_THREADS','OMP_THREAD_LIMIT','TMPDIR','VIRTUAL_ENV'}
    return dict({k:v for k,v in os.environ.items() if k in allowed},
                HF_HUB_OFFLINE='1',TRANSFORMERS_OFFLINE='1',HF_HUB_DISABLE_TELEMETRY='1',
                LANGSMITH_TRACING='false',LANGCHAIN_TRACING_V2='false',PYTHONDONTWRITEBYTECODE='1',
                RUN_BUDGET_USD='0',SLICE_BUDGET_USD='0',ANSWER_BUDGET_USD='0',OCR_BUDGET_USD='0')


def model_job(task):
    # Do not relay arbitrary output, exceptions, or the provider's response to the browser.
    result=subprocess.run([sys.executable,'-B',str(ROOT/'mail_workspace.py')],cwd=ROOT,
        input=json.dumps(task).encode(),env=environment(),stdout=subprocess.PIPE,stderr=subprocess.DEVNULL)
    if result.returncode==3:
        raise Refused('No model reading succeeded. Check the key, model access and budget.')
    require(result.returncode==0,'Analysis stopped. Inspect the case and its ledger before retrying.')
    return json.loads(result.stdout.splitlines()[-1])


def ingest(case, path):
    try:
        result=subprocess.run(['bash','run.sh',str(path),'--root',str(case.parent)],
               cwd=ROOT/'app',env=environment(),stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        receipt=load(case/'receipts/process_email.json')
        require(receipt['case_id']==case.name, 'Case identity mismatch.')
        if result.returncode or receipt['status']!='ok' or receipt.get('proof_mismatches')!=0:
            if receipt.get('admission',{}).get('status')=='held':
                raise Refused('Admission held this email. Check the scanner and quarantine receipts.')
            raise Refused('Import incomplete. Inspect the intake and admission receipts or the Admin dashboard.')
        return dict(messages=receipt['messages'],files=len(receipt['documents'])-1)
    finally:
        path.unlink(missing_ok=True)


class Inbox:
    """One local operator. Serialize work per case and consume approvals exactly once."""
    def __init__(self):
        self.lock=threading.Lock()
        self.jobs={}
        self.quotes={}

    def schedule(self,cid,kind,fn,*args):
        with self.lock:
            self.jobs={k:v for k,v in self.jobs.items() if v['state']=='running' or time.monotonic()-v['created']<3600}
            running=[j for j in self.jobs.values() if j['state']=='running']
            require(not any(j['case_id']==cid for j in running),'This case is already processing.')
            require(len(running)<3, 'Three jobs are running. Wait for one to finish.')
            job=secrets.token_hex(16)
            self.jobs[job]=dict(job=job,case_id=cid,kind=kind,state='running',created=time.monotonic())
        def run():
            try:
                info=dict(state='done',**fn(*args))
            except Refused as error:
                info=dict(state='failed',error=str(error))
            except Exception:
                info=dict(state='failed',error='The job stopped. Inspect the case receipts before continuing.')
            with self.lock:
                self.jobs[job].update(info)
        threading.Thread(target=run,daemon=True).start()
        return dict(job=job,case_id=cid)

    def upload(self,stream,length,ext):
        require(ext in ('eml','msg') and 0 < length <= MAX_MAIL,'Choose one EML or MSG file up to 50 MiB.')
        base=ROOT/'cases'
        require(not base.is_symlink())
        base.mkdir(exist_ok=True,mode=0o700)
        with tempfile.NamedTemporaryFile(dir=base,suffix='.'+ext,delete=False) as tmp:
            path=Path(tmp.name)
        keep=False
        try:
            h=hashlib.sha256()
            with path.open('wb') as file:
                while length:
                    block=stream.read(min(1024*1024,length))
                    require(block,'The transfer ended early.')
                    h.update(block)
                    file.write(block)
                    length-=len(block)
            cid='email-'+h.hexdigest()[:24]
            case=base/cid
            try:
                case.mkdir(mode=0o700)
            except FileExistsError:
                with self.lock:
                    for job in self.jobs.values():
                        if job['case_id']==cid and job['state']=='running':
                            return dict(job=job['job'],case_id=cid)
                require(not case.is_symlink() and (case/'receipts/process_email.json').is_file(),
                        'A previous import is incomplete. Check the local receipts.')
                record=load(case/'receipts/process_email.json')
                require(record['email']['sha256']==h.hexdigest() and record.get('status')=='ok',
                        'A previous import was held. Review the original case.')
                return dict(case_id=cid,duplicate=True)
            try:
                submitted=self.schedule(cid,'import',ingest,case,path)
            except Exception:
                case.rmdir()
                raise
            keep=True
            return submitted
        finally:
            if not keep:path.unlink(missing_ok=True)

    def quote(self,spec):
        with db.connect(raw=True) as conn:
            output=preview(conn,spec)
        token=secrets.token_urlsafe(32)
        with self.lock:
            now=time.monotonic()
            self.quotes={k:v for k,v in self.quotes.items() if v[0]>now}
            require(len(self.quotes)<100, 'Too many open confirmations. Wait five minutes.')
            self.quotes[token]=(now+300,spec,output)
        return dict(output,token=token)

    def confirm(self,body):
        require(isinstance(body,dict) and set(body)=={'token','cents','key','approved'}
                and body['approved'] is True and isinstance(body['token'],str))
        key, cents=body['key'],body['cents']
        require(isinstance(key,str) and 10<=len(key)<=512 and key.isascii()
                and all(32<ord(c)<127 for c in key),'Enter a valid API key.')
        require(type(cents) is int and 1<=cents<=200,'Enter a budget between $0.01 and $2.00.')
        with self.lock:
            item=self.quotes.pop(body['token'],None)
        require(item and time.monotonic()<item[0],'Approval expired or already used. Review the cost again.')
        _,spec,output=item
        if spec['action']=='question':
            require(cents==output['cents'],'The case allowance cannot be changed.')
        task=dict(key=key,revision=output['revision'],cents=cents,spec=spec,request_id=secrets.token_hex(16))
        return self.schedule(spec['case_id'],spec['action'],model_job,task)

    def handle(self,handler,path):
        if not handler.can_confirm():
            return handler.send(403,{'error':'Local operator only.'})
        origin=handler.headers.get('Origin')
        if origin and origin!='http://'+handler.headers.get('Host',''):
            return handler.send(403,{'error':'Open this page on the local computer.'})
        try:
            if handler.command=='GET':
                match=re.fullmatch('/api/mail/jobs/([0-9a-f]{32})',path)
                require(match,'Job unavailable.')
                with self.lock:
                    job=self.jobs.get(match[1])
                    require(job, 'Job expired. Reopen the case.')
                    return handler.send(200,dict(job))
            require(not handler.headers.get('Transfer-Encoding') and len(handler.headers.get_all('Content-Length',[]))==1)
            length=int(handler.headers['Content-Length'])
            handler.connection.settimeout(60)
            if path=='/api/mail/import':
                require(handler.headers.get_content_type()=='application/octet-stream')
                return handler.send(202,self.upload(handler.rfile,length,handler.headers.get('X-Mail-Format')))
            require(0<length<=16384 and handler.headers.get_content_type()=='application/json')
            body=json.loads(handler.rfile.read(length))
            if path=='/api/mail/quote':return handler.send(200,self.quote(body))
            if path=='/api/mail/confirm':return handler.send(202,self.confirm(body))
            return handler.send(404,{'error':'Unknown inbox request.'})
        except (Refused,cli.Stop) as exc:
            return handler.send(409,{'error':str(exc)})
        except Exception:
            return handler.send(409,{'error':'Request refused. Check the selected case, permissions and storage.'})


if __name__=='__main__':
    os.umask(0o077)
    try:
        result=perform(json.load(sys.stdin))
        print(json.dumps(result),flush=True)
    except Refused as exc:
        sys.exit(3 if str(exc).startswith('No model reading') else 1)
    except Exception:
        sys.exit(1)
