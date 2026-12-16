#!/usr/bin/env python3
"""Serial, resumable PDF admission and extraction. Browser batches are always offline."""
import argparse
import csv
from portable_lock import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import time
import documents
from upload_jobs import offline_environment,Jobs,Conflict,digest,write_json

HERE=Path(__file__).resolve().parent


def require_reconciled(run):
    """Keep reader evidence for review, publish no unresolved amount or chart point."""
    receipt = json.loads((run/'receipts/b1_reconcile.json').read_text())
    if receipt.get('status')!='ok' or not isinstance(receipt.get('summary'),dict):
        raise Blocked('needs_review','Reconciliation receipt is incomplete')
    reasons = {key:receipt['summary'][key] for key in ('cell_disagree_unresolved','datapoint_disagree_r2_r3',
               'datapoint_r3_missing','visual_without_transcription','unresolved_form_fields') if receipt['summary'].get(key)}
    with (run/'stageC/cells_labeled.jsonl').open() as source:
        unresolved = [c['cell_id'] for c in map(json.loads,source) if str(c.get('verification')).startswith('UNRESOLVED')]
    if unresolved:reasons['unresolved_cells']=len(unresolved)
    write_json(run/'receipts/publication_gate.json',dict(status='held' if reasons else 'ok',
               allowed_unresolved=0,counts=reasons,cell_ids=unresolved))
    if reasons:
        raise Blocked('needs_review','Review unresolved printed figures before publication: '+json.dumps(reasons))


class Blocked(RuntimeError):
    def __init__(self,status,reason):self.status=status;super().__init__(reason)


def scan(source,run,lease_fd=None,queue_fd=None):
    # Email intake and uploads use the same scanner flags, definitions, verdict
    # parser, source hashes, quarantine handling and admission receipt.
    env=offline_environment();env.update(PIPELINE_RUN=str(run),TOOLS_PY=sys.executable)
    for key in ('ANTHROPIC_API_KEY','JUPYTER_TOKEN','PADDLE_JUPYTER_TOKEN'):env.pop(key,None)
    inherited=tuple(fd for fd in (lease_fd,queue_fd) if fd is not None)
    receipt=run/'receipts/a2_admission.json'
    write_json(receipt,{'stage':'a2_admission','status':'running'})
    try:
        result=subprocess.run(['bash',str(HERE/'a2_scan.sh')],env=env,capture_output=True,text=True,timeout=600,pass_fds=inherited)
    except (OSError,subprocess.TimeoutExpired) as error:
        write_json(receipt,{'stage':'a2_admission','status':'held','reason_code':'blocked_scanner','reason':type(error).__name__})
        raise Blocked('blocked_scanner','The existing admission stage could not finish; see the scanner setup and stage logs.') from None
    (run/'logs/a2_admission.log').write_text(result.stdout+result.stderr)
    check=json.loads(receipt.read_text())
    if result.returncode or check.get('status')!='ok':
        raise Blocked(check.get('reason_code','blocked_scanner'),check.get('reason','The existing ClamAV admission stage did not pass.'))
    expected=json.loads((run/'receipts/a1_intake.json').read_text())['input']['sha256']
    try:
        valid=check.get('admitted')==[{'file':source.name,'sha256':expected}] and digest(source)==expected and digest(run/'admitted'/source.name)==expected
    except OSError:valid=False
    if not valid:
        reason='The shared admission receipt or admitted source does not match this upload.'
        check.update(status='held',reason_code='held_integrity',reason=reason);write_json(receipt,check)
        raise Blocked('held_integrity',reason)


def prepare(job,item,folder):
    run=folder/'documents'/f"{item['index']:03d}"
    for name in ('input','admitted','quarantine','manifest','receipts','logs','raw','pages'): (run/name).mkdir(parents=True,exist_ok=True)
    incoming=folder/'incoming'/f"{item['index']:03d}.pdf"
    if digest(incoming)!=item['sha256']:raise ValueError('uploaded source changed')
    source=run/'input/source.pdf'
    if source.exists() and digest(source)!=item['sha256']:raise ValueError('document input differs from upload')
    if not source.exists():shutil.copyfile(incoming,source)
    write_json(run/'receipts/a1_intake.json',{'stage':'a1_intake','status':'ok','source':'direct_pdf_upload','batch_id':job['id'],'case_id':job['case_id'],
               'input':{'file':'source.pdf','kind':'pdf_upload','sha256':item['sha256'],'bytes':item['size']},'original_filename':item['name']})
    write_json(run/'manifest/email_thread.json',[])
    write_json(run/'manifest/document_context.json',{'source_type':'pdf_upload','entity':None,'document_name':item['name']})
    return run,source


def preflight_pdf(source):
    from pdf_probe import probe
    result = probe(source,'preflight')
    if 'value' not in result:raise Blocked('held_limits',result['reason'])
    return result['value']


def cached_readers(run):
    from reader_validation import paddle_page,claude_page
    prompt=hashlib.sha256((HERE/'reader2_prompt.txt').read_bytes()).hexdigest()
    try:
        with (run/'manifest/pages.csv').open() as stream:rows=list(csv.DictReader(stream))
        if not rows:return False
        for row in rows:
            stem=f"p{int(row['page']):03d}"
            if row['status']!='ok' or digest(run/f'pages/{stem}.png')!=row['upright_sha256']:return False
            if not paddle_page(json.loads((run/f'raw/reader1_paddle/{stem}.json').read_text()),run,int(row['page'])):return False
            if not claude_page(json.loads((run/f'raw/reader2_sonnet/{stem}.json').read_text()),run,int(row['page'])):return False
            meta=json.loads((run/f'raw/reader2_sonnet/{stem}.meta.json').read_text())
            if meta.get('model')!='claude-sonnet-5-5' or meta.get('prompt_sha256')!=prompt or meta.get('stop_reason')=='max_tokens':return False
        return True
    except (OSError,ValueError,KeyError,TypeError):return False


def paddle_cached(run):
    from reader_validation import paddle_page
    try:
        with (run/'manifest/pages.csv').open() as stream:rows=list(csv.DictReader(stream))
        return bool(rows) and all(paddle_page(json.loads((run/f"raw/reader1_paddle/p{int(r['page']):03d}.json").read_text()),run,int(r['page'])) for r in rows)
    except (OSError,ValueError,KeyError,TypeError):return False


class Runner:
    def __init__(self,root,budget,allow_runpod=False,lease_fd=None,queue_fd=None,*,managed=False):
        self.managed=managed
        self.root=Path(root);self.budget=budget;self.allow_runpod=allow_runpod;self.lease_fd=lease_fd;self.queue_fd=queue_fd

    def run(self,run,stage,args,extra=None):
        env=offline_environment(database=stage in ('c2_store','c2_verify'))
        env.update(PIPELINE_RUN=str(run),TOOLS_PY=sys.executable,PY=sys.executable,
                   ANSWER_BUDGET_USD='0',READER2_BUDGET_USD='0',
                   READER2_LEDGER=str(self.root/'reader_budget.jsonl'),HF_HUB_OFFLINE='1',TRANSFORMERS_OFFLINE='1')
        if extra:
            if set(extra)-{'READER2_MODEL','READER2_OUT','READER2_STAGE'}:raise ValueError('invalid stage settings')
            env.update(extra)
        if stage=='b3_ink_coverage':
            write_json(run/'receipts/b3_ink_coverage.json',{'stage':stage,'status':'running'})
        log=run/'logs'/f'{stage}_{time.time_ns()}.log'
        with log.open('wb') as out:
            process=subprocess.Popen([str(x) for x in args],cwd=HERE,env=env,stdin=subprocess.DEVNULL,stdout=out,stderr=out,start_new_session=True,pass_fds=tuple(fd for fd in (self.lease_fd,self.queue_fd) if fd is not None))
            try:code=process.wait(timeout=7200)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid,signal.SIGKILL);process.wait()
                raise Blocked('failed',f'{stage} exceeded its time limit; see its stage log')
        if code:
            if stage=='b3_ink_coverage' and code==1:
                try: receipt=json.loads((run/'receipts/b3_ink_coverage.json').read_text())
                except (OSError, ValueError):receipt={}
                if isinstance(receipt,dict) and receipt.get('status')=='needs_review':
                    raise Blocked('needs_review','Review pending ink regions before resuming this cached upload.')
            raise Blocked('failed',f'{stage} stopped with exit {code}; see its stage log')


def pipeline(run,job,item,runner,cache=None):
    python=sys.executable
    binding=run/'receipts/upload_render_binding.json'
    if binding.exists():
        old=json.loads(binding.read_text())
        if old['source_sha256']!=item['sha256'] or any(digest(run/rel)!=expected for rel,expected in old['files'].items()):
            raise ValueError('rendered artifacts changed; cached readers cannot be reused')
    else:
        if any((run/'raw').glob('reader*/p*.json')):raise ValueError('reader outputs have no upload render binding')
        runner.run(run,'a3_render',[python,HERE/'a3_render.py'])
        with (run/'manifest/pages.csv').open() as stream:rows=list(csv.DictReader(stream))
        paths=[run/'manifest/pages.csv',run/'receipts/a3_render.json']+[run/f"pages/p{int(r['page']):03d}.png" for r in rows]
        write_json(binding,{'source_sha256':item['sha256'],'files':{str(p.relative_to(run)):digest(p) for p in paths}})
    runner.run(run,'local_extraction',[python,HERE/'local_pdf_extract.py','--run',run])
    if cache:runner.run(run,'a35_reader_cache',[python,HERE/'a35_reader_cache.py',cache])
    if not paddle_cached(run):
        from process_email import read_rendered_pdf
        outcome=read_rendered_pdf(run,job['case_id'],job['case_name'],item['document_id'],item['name'],
                                  2,item['pages'],local_ocr=True,managed=runner.managed,direct=True,
                                  pass_fds=tuple(fd for fd in (runner.lease_fd,runner.queue_fd) if fd is not None))
        if outcome['status'] in ('awaiting_ocr_readers','extraction_unavailable'):
            pages=outcome.get('pages_needing_ocr',[])
            raise Blocked('extraction_unavailable',
                          f'Local extraction needs review on pages {pages}. Supply a clearer PDF or ask an '
                          'operator to resume with managed OCR after authorization. '+outcome['reason'])
        if outcome['status']!='ready':raise Blocked(outcome['status'],outcome['reason'])
        return
    # Historical jobs with existing page-bound readings retain their original recovery gates.
    cached_pipeline(run,job,item,runner)


def cached_pipeline(run,job,item,runner):
    python=sys.executable
    # On the Mac this command checks imported/cached results only; it never starts a GPU.
    runner.run(run,'a4_reader1',[python,HERE/'a4_run_paddle.py','--cached-only'])
    # The reader's own $0 guard permits recovery of durably saved responses,
    # but prevents client creation/inference. A cache pre-check here would
    # incorrectly block that recovery when canonical metadata was interrupted.
    receipt=run/'receipts/a5_reader2_sonnet.json'
    def receipt_version():
        try:
            stat=receipt.stat()
            return (stat.st_dev,stat.st_ino,stat.st_mtime_ns,stat.st_ctime_ns,stat.st_size)
        except OSError:return None
    prior_receipt=receipt_version()
    try:
        runner.run(run,'a5_reader2_sonnet',[python,HERE/'a5_reader2_claude.py'],
                   {'READER2_MODEL':'claude-sonnet-5-5','READER2_OUT':'reader2_sonnet','READER2_STAGE':'a5_reader2_sonnet'})
    except Blocked:
        current_receipt=receipt_version()
        try:
            record=json.loads(receipt.read_text()) if current_receipt is not None and current_receipt!=prior_receipt else {}
            problems=record.get('problem_pages',{}) if isinstance(record,dict) else {}
        except (OSError,ValueError):problems={}
        if runner.budget<=0 and isinstance(problems,dict) and 'blocked_budget' in problems.values():
            raise Blocked('blocked_budget','Paddle results are retained. Claude page extraction is blocked by the $0 API budget; the report is not searchable.') from None
        raise
    runner.run(run,'b1_reconcile',[python,HERE/'b1_reconcile.py','--run',run,'--out',run/'stageB'])
    runner.run(run,'b2_arithmetic',[python,HERE/'b2_arithmetic.py','--out',run/'stageB'])
    reviews=run/'receipts/upload_ink_reviews.json'
    if not reviews.exists():write_json(reviews,{'regions':[]})
    runner.run(run,'b3_ink_coverage',[python,HERE/'b3_ink_coverage.py','--run',run,'--pages',run/'pages','--out',run/'stageB/ink','--reviews',reviews])
    runner.run(run,'c1_label_chunk',[python,HERE/'c1_label_chunk.py','--run',run,'--recon',run/'stageB','--out',run/'stageC'])
    require_reconciled(run)
    if not os.getenv('PIPELINE_DSN'):
        raise Blocked('storage_unavailable','Configure the database before resuming this upload.')
    if (run/'stageC/chunks.jsonl').is_file():
        from answer_graph.references import prepare_inventory
        prepare_inventory(run,job['case_id'],item['document_id'],item['name'],{})
    runner.run(run,'c2_store',[python,HERE/'c2_store.py','--run',run,'--chunks',run/'stageC','--case-id',job['case_id'],
               '--case-name',job['case_name'],'--document-id',item['document_id'],'--document-name',item['name'],'--defer-ready'])
    runner.run(run,'c2_verify',[python,HERE/'c2_verify.py','--run',run,'--chunks',run/'stageC',
               '--pending-case',job['case_id'],'--pending-document',item['document_id']])
    check=json.loads((run/'receipts/c2_verify.json').read_text())
    if check['status']!='ok':raise ValueError('independent storage verification did not pass')
    import db
    with db.connect(raw=True) as conn:
        doc=documents.resolve(conn,job['case_id'],item['document_id'],include_pending=True)
        with conn.transaction():documents.ready(conn,doc)


def existing(job,item,run=None):
    # Never probe the default server for an upload without an explicit database.
    if not os.getenv('PIPELINE_DSN'):return False
    import db
    with db.connect(raw=True) as conn:
        choices=[d for d in documents.catalog(conn,include_pending=True) if d['case_id']==job['case_id'] and d['document_id']==item['document_id']]
        if not choices:return False
        doc=choices[0]
        if doc['source_sha256']!=item['sha256']:raise ValueError('document ID conflicts with a different source')
        ready=conn.execute('SELECT ready FROM pipeline_catalog.documents WHERE case_id=%s AND document_id=%s',
                           (job['case_id'],item['document_id'])).fetchone()[0]
        if ready:return True
        if run is not None and Path(doc['run_path']).resolve()==Path(run).resolve():return False
        original=Path(doc['run_path']).resolve()
        related=''
        if run is not None and original.is_relative_to(Path(run).resolve().parents[2]) and original.parent.name=='documents':
            import re
            if re.fullmatch('[0-9a-f]{32}',original.parent.parent.name):related=' (batch '+original.parent.parent.name+')'
        raise Blocked('pending_document','This PDF already has pending storage in this case'+related+
                      '. Resume the original upload to finish verification; no new extraction was started.')


def validate_managed(cache,lease_fd):
    if not os.getenv('PIPELINE_DSN'):
        raise ValueError('Configure the upload database before requesting managed OCR')
    if lease_fd is not None or cache or not os.getenv('SLICE_LEDGER'):
        raise ValueError('Managed OCR requires an operator session and a shared ledger')
    for variable in ('OCR_BUDGET_USD','SLICE_BUDGET_USD'):
        cap=float(os.getenv(variable,'0'))
        if not math.isfinite(cap) or cap<=0:raise ValueError('Managed OCR needs explicit positive budgets')


def work(jobs,job_id,budget=0,cache=None,allow_runpod=False,lease_fd=None,*,managed=False):
    if budget!=0 or allow_runpod:raise ValueError('Direct upload is offline only. Use managed OCR for paid reads.')
    if managed:validate_managed(cache,lease_fd)
    # A second worker waits safely; a new submission cannot disappear in a queue race.
    with jobs.execution(job_id,lease_fd) as worker_fd:
        with (jobs.root/'worker.lock').open('a') as serial:
            fcntl.flock(serial,fcntl.LOCK_EX)
            with jobs.lock(job_id):
                job=jobs.get(job_id)
                if job['status']=='ready':return job
                if job['status'] not in ('queued','running'):raise Conflict('submit the complete batch before running it')
                job.update(status='running',api_budget_usd=float(os.environ['OCR_BUDGET_USD']) if managed else 0);jobs.save(job)
                runner=Runner(jobs.root,budget,allow_runpod,worker_fd,serial.fileno(),managed=managed);seen={}
                for item in job['files']:
                    if item['sha256'] in seen:
                        item.update(status='duplicate',duplicate_of=seen[item['sha256']]);jobs.save(job);continue
                    seen[item['sha256']]=item['index']
                    if item['status']=='ready':continue
                    item.update(status='processing',preview_available=False);item.pop('reason',None);jobs.save(job)
                    run=None
                    try:
                        if existing(job,item,jobs.folder(job_id)/'documents'/f"{item['index']:03d}"):item.update(status='ready',reused=True);jobs.save(job);continue
                        owner=jobs.claim_source(job,item)
                        if (owner['job_id'],owner['index'])!=(job_id,item['index']):
                            raise Blocked('pending_document','This PDF already belongs to an earlier upload in this case (batch '+owner['job_id']+
                                          '). Resume that original upload; no new scan or extraction was started.')
                        run,source=prepare(job,item,jobs.folder(job_id))
                        scan(source,run,lease_fd=worker_fd,queue_fd=serial.fileno())
                        if digest(source)!=item['sha256']:raise ValueError('source changed during scanning')
                        admitted=run/'admitted/source.pdf'
                        if digest(admitted)!=item['sha256']:raise ValueError('admission copy did not preserve source bytes')
                        item['pages']=preflight_pdf(admitted);jobs.save(job)
                        pipeline(run,job,item,runner,cache)
                        item.update(status='ready',reason='All extraction and storage gates passed.')
                    except Blocked as error:item.update(status=error.status,reason=str(error))
                    except Exception as error:item.update(status='failed',reason=f'{type(error).__name__}: document processing failed; see the worker log');print(type(error).__name__,str(error),flush=True)
                    if run is not None:
                        try:
                            admitted=json.loads((run/'receipts/a2_admission.json').read_text()).get('status')=='ok'
                            item['preview_available']=admitted and json.loads((run/'receipts/local_extraction.json').read_text()).get('status')=='ok'
                        except (OSError,ValueError,TypeError):pass
                    jobs.save(job)
                primary=[f for f in job['files'] if f['status']!='duplicate']
                job['status']='ready' if all(f['status']=='ready' for f in primary) else 'partial' if any(f['status']=='ready' for f in primary) else 'held'
                jobs.save(job);return job


if __name__=='__main__':
    ap=argparse.ArgumentParser();ap.add_argument('--root',required=True);ap.add_argument('--job',required=True)
    ap.add_argument('--reader-budget',type=float,default=0,help='Deprecated. Only zero is accepted')
    ap.add_argument('--cache',help='Operator-selected prior run; reader reuse is bound to rendered pixels')
    ap.add_argument('--runpod',action='store_true',help='Deprecated. Use managed OCR')
    ap.add_argument('--lease-fd',type=int,help=argparse.SUPPRESS)
    ap.add_argument('--managed-ocr',action='store_true',help='Operator only. Escalate unresolved pages under the configured shared ledger')
    ap.add_argument('--resume',action='store_true',help='Resubmit a held batch after its prerequisite has been resolved')
    args=ap.parse_args()
    if args.reader_budget!=0 or args.runpod:ap.error('legacy paid flags are disabled, use --managed-ocr with a shared OCR ledger')
    if args.managed_ocr and not args.resume:ap.error('managed OCR is an explicit operator resume only')
    if args.managed_ocr:
        try:validate_managed(args.cache,args.lease_fd)
        except ValueError as exc:ap.error(str(exc))
    jobs=Jobs(args.root)
    if args.resume:jobs.submit(args.job)
    result=work(jobs,args.job,args.reader_budget,args.cache,args.runpod,args.lease_fd,managed=args.managed_ocr)
    print(json.dumps({'job':result['id'],'status':result['status'],'api_budget_usd':result['api_budget_usd']}))
