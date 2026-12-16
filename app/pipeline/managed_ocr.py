"""Escalate only rejected local pages, using an explicitly configured Paddle worker template."""
from reader_validation import paddle_blocks
import csv
import json
import math
import os
from datetime import datetime,timedelta,timezone
from pathlib import Path
import re
import shutil
import time
import urllib.request
import uuid
from answer_graph.models import Models,schema
from budget import SliceLedger,BudgetStop
from runpod_client import Jupyter,NoRedirect,run_paddle,TransientError


class StopUnconfirmed(RuntimeError):
    pass


class PodAPI:
    def __init__(self):
        self.key=os.environ['RUNPOD_API_KEY']
        self.template=os.environ['RUNPOD_OCR_TEMPLATE']
        self.gpu=os.environ['RUNPOD_OCR_GPU']
        self.hourly=float(os.environ['RUNPOD_OCR_HOURLY_USD'])
        self.token=os.getenv('PADDLE_JUPYTER_TOKEN') or os.environ['JUPYTER_TOKEN']
        if not all((self.token,self.key,self.template,self.gpu)) or not 0<self.hourly<100:
            raise ValueError('incomplete worker configuration')
        self.opener=urllib.request.build_opener(NoRedirect())

    def _call(self,method,path='',body=None):
        req=urllib.request.Request('https://api.runpod.io/v2/pods'+path,method=method,
              data=json.dumps(body).encode() if body else None,
              headers={'Authorization':'Bearer '+self.key,'Content-Type':'application/json'})
        with self.opener.open(req,timeout=20) as response:
            return json.loads(response.read() or b'{}')

    def start(self,name,deadline):
        result=self._call('POST',body=dict(name=name,templateId=self.template,
            gpu=dict(id=self.gpu,count=1),stopAt=deadline))
        return dict(id=result['id'],cost=result.get('cost'),stopAt=result.get('stopAt'))

    def list(self):
        output=self._call('GET')
        result=[]
        seen=set()
        while True:
            result.extend((p['id'],p['name']) for p in output['pods'])
            page=output.get('pagination',{})
            if page.get('hasNextPage') is False:return result
            cursor=page.get('nextCursor')
            if not cursor or cursor in seen or len(seen)>=100:raise StopUnconfirmed('incomplete pod inventory')
            seen.add(cursor)
            output=self._call('GET','?'+urllib.parse.urlencode({'cursor':cursor}))

    def terminate(self,identifier):
        if not re.fullmatch('[a-zA-Z0-9_-]+',identifier):raise StopUnconfirmed('invalid pod identity')
        self._call('DELETE','/'+identifier)

    def work(self,pod,subset,deadline):
        identifier=pod['id']
        if not re.fullmatch('[a-z0-9]+',identifier):raise ValueError('invalid proxy identity')
        client=Jupyter.__new__(Jupyter)
        client.base='https://'+identifier+'-8888.proxy.runpod.net'
        client.token=self.token
        client.opener=self.opener
        client.deadline=deadline
        attempts=2+max(1,math.ceil((deadline-time.monotonic())/5))
        for attempt in range(attempts):
            if time.monotonic()>=deadline:raise TimeoutError('worker not ready')
            try:client.request('workspace');break
            except (OSError,TransientError):time.sleep(min((1,2,5)[min(attempt,2)],max(0,deadline-time.monotonic())))
        else:raise TimeoutError('worker not ready')
        left=deadline-time.monotonic()
        if left<=0:raise TimeoutError('worker not ready')
        run_paddle(subset,authorized=True,client=client,timeout=left)


def lease(api,ledger,scope,pages,subset,seconds=900):
    """Reserve the whole lease plus shutdown overhead. Unknown delivery retains the reservation."""
    if not pages or seconds<=0:raise ValueError('invalid OCR plan')
    upper=(seconds+180)*api.hourly/3600
    name='ocr-'+uuid.uuid4().hex
    deadline=(datetime.now(timezone.utc)+timedelta(seconds=seconds)).isoformat()
    api.list()  # ensure that the credentials permit independent verification before provisioning
    ticket=ledger.reserve('ocr',scope,upper,'RunPod','Paddle OCR',pages=pages,expected_gpu_minutes=seconds/60,
                          planned_usd=upper,stop_at=deadline,pod_name=name)
    start=time.monotonic()
    pod=None
    verified=False
    rate=api.hourly
    try:
        pod=api.start(name,deadline)
        rate=float(pod['cost'])
        try:
            stop=datetime.fromisoformat(pod['stopAt'])
            bounded=datetime.now(timezone.utc)<stop<=datetime.fromisoformat(deadline)
        except (KeyError,TypeError,ValueError):bounded=False
        if not (0<rate<=api.hourly) or not bounded:raise BudgetStop('worker price or deadline unconfirmed')
        api.work(pod,subset,min(start+seconds,time.monotonic()+(stop-datetime.now(timezone.utc)).total_seconds()))
    finally:
        try:
            # On an ambiguous POST, discover only the unique name owned by this lease.
            ids=[pod['id']] if pod else []
            if not ids:
                for _ in range(5):
                    ids=[pid for pid,n in api.list() if n==name]
                    if ids:break
                    time.sleep(2)
                if not ids:raise StopUnconfirmed('ambiguous creation, no identity confirmed')
            for pid in ids:
                try:api.terminate(pid)
                except Exception:pass  # DELETE can time out after being accepted. Check independently.
            for _ in range(5):
                if not any(pid in ids or n==name for pid,n in api.list()):
                    verified=True
                    break
                time.sleep(2)
        except Exception:
            verified=False
        elapsed=math.ceil(time.monotonic()-start)
        cost=max(0,elapsed*rate/3600) if verified and pod and math.isfinite(rate) and rate>0 else upper
        settlement=ledger.settle(ticket,cost,gpu_seconds=elapsed,pod_id=pod['id'] if pod else None,
                      termination_confirmed=verified,cost_basis='elapsed upper estimate' if pod and verified else 'reserved amount')
        if settlement.get('overrun'):
            from upload_jobs import write_json
            write_json(Path(subset)/'receipts/lease_cost.json',settlement)
        if not verified:raise StopUnconfirmed('STOP: pod termination could not be confirmed for '+name)


def subset_for(run,pages):
    """The existing worker expects a consecutive inventory. Bind back via the saved mapping."""
    subset=run/'raw'/'paid_ocr'/uuid.uuid4().hex
    for folder in ('manifest','pages','receipts'):(subset/folder).mkdir(parents=True)
    with (run/'manifest/pages.csv').open() as f:
        inventory={int(r['page']):r for r in csv.DictReader(f)}
    with (subset/'manifest/pages.csv').open('w') as f:
        writer=csv.DictWriter(f,fieldnames=list(inventory[pages[0]]))
        writer.writeheader()
        for i,p in enumerate(pages,1):
            writer.writerow(dict(inventory[p],page=i))
            shutil.copyfile(run/f'pages/p{p:03d}.png',subset/f'pages/p{i:03d}.png')
    receipt=json.loads((run/'receipts/a3_render.json').read_text())
    (subset/'receipts/a1_intake.json').write_text(json.dumps(dict(input=dict(sha256=receipt['pdf_sha256']))))
    (subset/'receipts/a3_render.json').write_text(json.dumps(dict(receipt,pages_rendered=len(pages),
        pdf_page_count=len(pages),original_pages=pages)))
    return subset


def plan_pages(wanted, hourly, rates, remaining):
    """Estimate a lease and one vision request per page. Never increase a limit.
    The ledger still checks actual token counts before every generation.
    """
    pin,pout=rates
    if not all(type(n) in (int,float) and math.isfinite(n) and 0<n<1e5 for n in (hourly,pin,pout)):
        raise BudgetStop('Invalid OCR planning rates')
    if not math.isfinite(remaining):raise BudgetStop('Invalid remaining OCR allowance')
    gpu=hourly*1080/3600
    per_page=((4000*1.15+128)*pin*1.25+6000*pout)/1e6
    n=min(len(wanted),max(0,math.floor((remaining-gpu)/per_page)))
    return dict(requested=wanted,planned=wanted[:n],held=wanted[n:],lease_usd=gpu,
                vision_estimate_per_page=per_page,estimated_total_usd=gpu+per_page*len(wanted),
                assumed_input_tokens=4000,output_limit=6000,remaining_usd=remaining)


def escalate(run,pages,scope,api=None,ledger=None,models=None):
    wanted=[p for p,x in pages.items() if x['info']['class']=='needs_ocr']
    if not wanted:return []
    problems=[]
    try:
        ledger=ledger or SliceLedger()
        available=ledger.preflight('ocr',scope)
        if not models and not os.getenv('ANTHROPIC_API_KEY'):raise BudgetStop('OCR reader credentials unavailable')
        api=api or PodAPI()
        models=models or Models(ledger,'ocr',scope)
        if isinstance(models,Models) and isinstance(ledger,SliceLedger):
            from answer_graph.models import RATES
            from upload_jobs import write_json
            rates={**RATES,**json.loads(os.getenv('MODEL_PRICES_JSON','{}'))}
            model=models.name('VISION_MODEL')
            if model not in rates:raise BudgetStop('No configured OCR model price')
            used,local=available
            key,limit=ledger.limits['ocr']
            remaining=min(ledger.cap-used,min(float(os.getenv(key,'0')),limit)-local)
            plan=plan_pages(wanted,api.hourly,rates[model],remaining)
            write_json(Path(run)/'receipts/ocr_plan.json',plan)
            if plan['held']:
                problems.append(dict(pages=plan['held'],reason='OCR estimate exceeds remaining allowance'))
            wanted=plan['planned']
            if not wanted:return problems
    except (KeyError,ValueError,BudgetStop) as exc:
        return [dict(pages=wanted,reason=str(exc) if isinstance(exc,BudgetStop) else 'RunPod configuration unavailable')]
    subset=subset_for(run,wanted)
    try:
        lease(api,ledger,scope,wanted,subset)
    except StopUnconfirmed:raise
    except Exception as e:
        return problems+[dict(attempt=1,pages=wanted,reason=str(e) if isinstance(e,(BudgetStop,TimeoutError)) else type(e).__name__)]

    for i,p in enumerate(wanted,1):
        try:
            raw=paddle_blocks(json.loads((subset/f'raw/reader1_paddle/p{i:03d}.json').read_text()))
            image=(subset/f'pages/p{i:03d}.png').read_bytes()
            reading=models.request('VISION_MODEL','Transcribe all printed text as separate lines. Preserve every digit.',
                                   dict(page=p),schema(lines=['string']),image=image,limit=6000)
            (subset/f'reader2_{i}.json').write_text(json.dumps(reading))
            blocks=[dict(text=b['block_content'],bbox_px=b['block_bbox'],min_conf=None) for b in raw
                    if isinstance(b['block_content'],str) and b['block_content'].strip()]
            normalize=lambda s:re.sub(r'\s+','',s)
            if not blocks or normalize(''.join(b['text'] for b in blocks))!=normalize(''.join(reading['lines'])):
                raise ValueError('paid reader disagreement')
            x=pages[p]
            x.update(lines=[],printed=None,ocr_only=blocks,ocr_nums=[])
            x['info'].update({'class':'paid_ocr','reason':'two_readers: Paddle and visual transcription agree',
                              'ocr_only_lines':len(blocks)})
        except Exception as e:
            problems.append(dict(page=p,reason=str(e) if isinstance(e,(ValueError,BudgetStop)) else type(e).__name__))
    return problems


def _binding(run, requested):
    """The credentialed reader accepts only rejected, hash-bound rendered pages."""
    from upload_jobs import digest
    render = json.loads((run/'receipts/a3_render.json').read_text())
    intake = json.loads((run/'receipts/a1_intake.json').read_text())
    admission = json.loads((run/'receipts/a2_admission.json').read_text())
    source = intake['input']['sha256']
    if (render.get('status') != 'ok' or render['pdf_sha256'] != source or
            admission.get('status') != 'ok' or admission.get('admitted') != [{'file':'source.pdf','sha256':source}]):
        raise ValueError('OCR source differs from admission')
    with (run/'manifest/pages.csv').open() as stream:
        rows = {int(r['page']):r for r in csv.DictReader(stream)}
    bindings = {}
    for page in requested:
        if type(page) is not int or page < 1 or page not in rows or str(page) in bindings:
            raise ValueError('invalid OCR page request')
        image = run / f'pages/p{page:03d}.png'
        if image.is_symlink() or image.resolve().parent != run.resolve()/'pages':
            raise ValueError('invalid OCR image path')
        checksum = digest(image)
        if rows[page]['status'] != 'ok' or checksum != rows[page]['upright_sha256']:
            raise ValueError('OCR image differs from render manifest')
        bindings[str(page)] = checksum
    return dict(source=source, images=bindings, case=intake['case_id'])


def read_rejected(run, case_id, destination):
    from upload_jobs import write_json
    receipt = json.loads((run/'receipts/t1_text_layer.json').read_text())
    requested = receipt['needs_ocr_pages']
    if receipt['status'] not in ('needs_ocr','partial') or not requested:
        raise ValueError('No local OCR rejections to escalate')
    bound = _binding(run, requested)
    if bound['case'] != case_id:
        raise ValueError('incorrect OCR case')
    pages = {p:dict(info=dict(page=p, **{'class':'needs_ocr'})) for p in requested}
    issues = escalate(run, pages, case_id)
    accepted = {str(p):v['ocr_only'] for p,v in pages.items() if v['info']['class']=='paid_ocr'}
    write_json(destination, dict(binding=bound, accepted=accepted, issues=issues))


def apply_readings(run, pages, destination):
    """Import only the results requested by this invocation and still pending locally."""
    data = json.loads(destination.read_text())
    wanted = [p for p,x in pages.items() if x['info']['class']=='needs_ocr']
    if data['binding'] != _binding(run, wanted) or not data['accepted'].keys() <= data['binding']['images'].keys():
        raise ValueError('OCR response no longer matches this document')
    for key, blocks in data['accepted'].items():
        if not blocks or not all(b['text'].strip() for b in blocks):
            raise ValueError('OCR response missing text')
        page = pages[int(key)]
        page.update(lines=[], printed=None, ocr_only=blocks, ocr_nums=[])
        page['info'].update({'class':'paid_ocr', 'reason':'two_readers: Paddle and visual transcription agree',
                             'ocr_only_lines':len(blocks)})
    return data['issues']


def run_isolated(run, case_id, *, pass_fds=()):
    """Launch only after the uncredentialed reader exits. Never parse PDFs here."""
    import subprocess
    import sys
    from upload_jobs import offline_environment
    env = offline_environment()
    for key in ('ANTHROPIC_API_KEY','RUNPOD_API_KEY','JUPYTER_TOKEN','PADDLE_JUPYTER_TOKEN',
                'RUNPOD_OCR_TEMPLATE','RUNPOD_OCR_GPU','RUNPOD_OCR_HOURLY_USD',
                'OCR_BUDGET_USD','SLICE_BUDGET_USD','SLICE_LEDGER','ANSWER_LEDGER',
                'VISION_MODEL','MODEL_PRICES_JSON'):
        if key in os.environ:env[key]=os.environ[key]
    if not all(0 < float(env.get(k,'0')) < math.inf for k in ('SLICE_BUDGET_USD','OCR_BUDGET_USD')):
        raise BudgetStop('managed OCR requires explicit positive OCR and slice budgets')
    if (run/'receipts/pod_stop_required.json').exists():
        raise SystemExit('STOP: check unresolved OCR lease before retrying')
    destination = run/'receipts'/('managed_ocr_'+uuid.uuid4().hex+'.json')
    command = [sys.executable, str(Path(__file__).resolve()), str(run), case_id, str(destination)]
    with (run/'logs/managed_ocr.log').open('ab') as out:
        result = subprocess.run(command, env=env, pass_fds=pass_fds, stdout=out, stderr=subprocess.STDOUT,
                                stdin=subprocess.DEVNULL)
    if result.returncode == 75 or (run/'receipts/pod_stop_required.json').exists():
        raise SystemExit('STOP: cannot confirm RunPod termination. Inspect the slice ledger immediately.')
    if result.returncode or not destination.is_file():
        raise RuntimeError('managed OCR did not complete, check the ledger before retrying')
    return destination


if __name__=='__main__':
    import sys
    from upload_jobs import write_json
    root=Path(sys.argv[1])
    try:
        read_rejected(root, sys.argv[2], Path(sys.argv[3]))
    except StopUnconfirmed as exc:
        write_json(root/'receipts/pod_stop_required.json', dict(reason=str(exc)))
        sys.exit(75)
