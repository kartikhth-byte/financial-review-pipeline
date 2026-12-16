"""Durable PDF upload jobs. No PDF parser or model runs in the HTTP process."""
from contextlib import contextmanager
from portable_lock import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
import uuid
import documents

def offline_environment(database=False):
    # Parsing and admission do not need any provider credentials.
    allowed={'PATH','HOME','TMPDIR','TEMP','TMP','LANG','LC_ALL','LC_CTYPE','TZ',
             'EMBED_BACKEND','EMBED_DIM','HF_HOME','DOCLING_PY','DOCLING_MODELS','PYTHONPATH','TESSDATA_PREFIX','PIPELINE_ROW_LABELS','PIPELINE_OCR_LANGUAGES','PIPELINE_OSD_CONFIDENCE','PIPELINE_RENDER_WORKERS',
             'CLAM_MAX_FILESIZE','CLAM_MAX_SCANSIZE','TEST_FRESHCLAM_EXIT','CLAMSCAN','CLAMAV_DB','CLAMAV_DATABASE','SSL_CERT_FILE','PYTHONDONTWRITEBYTECODE'}
    if database:allowed.add('PIPELINE_DSN')
    env={k:v for k,v in os.environ.items() if k in allowed or k.startswith('TEST_CLAM_')}
    env.update(RUN_BUDGET_USD='0',SLICE_BUDGET_USD='0',OCR_BUDGET_USD='0',HF_HUB_OFFLINE='1',TRANSFORMERS_OFFLINE='1',ANSWER_BUDGET_USD='0',
               READER2_BUDGET_USD='0',READER_BUDGET_USD='0',BATCH_READER_BUDGET_USD='0')
    return env


MAX_FILES=20
MAX_FILE_BYTES=50*1024*1024
MAX_BATCH_BYTES=200*1024*1024


class Conflict(ValueError): pass


def write_json(path, value):
    path=Path(path); path.parent.mkdir(parents=True,exist_ok=True)
    temp=path.with_name(path.name+'.'+uuid.uuid4().hex+'.tmp')
    with temp.open('x') as stream:
        json.dump(value,stream,indent=2,ensure_ascii=False);stream.write('\n');stream.flush();os.fsync(stream.fileno())
    os.replace(temp,path)


def digest(path):
    h=hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda:stream.read(1024*1024),b''):h.update(block)
    return h.hexdigest()


class Jobs:
    def __init__(self,root):
        self.root=Path(root).resolve();self.root.mkdir(parents=True,exist_ok=True)

    def folder(self,job_id):
        if not isinstance(job_id,str) or not re.fullmatch('[0-9a-f]{32}',job_id):raise ValueError('invalid upload job ID')
        path=self.root/job_id
        if path.is_symlink() or not path.is_dir():raise ValueError('upload job not found')
        return path

    @contextmanager
    def lock(self,job_id):
        with (self.folder(job_id)/'job.lock').open('a') as stream:
            try:fcntl.flock(stream,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError:raise Conflict('this upload job is already being processed')
            yield

    def get(self,job_id):return json.loads((self.folder(job_id)/'job.json').read_text())

    @staticmethod
    def _busy(path):
        with path.open('a') as stream:
            try:fcntl.flock(stream,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError:return True
            return False

    @contextmanager
    def execution(self,job_id,inherited_fd=None):
        """A kernel lease covers queued workers and their active stage children.

        Locks disappear on process exit/reboot, unlike persisted PID/status
        fields. Launch acquires this lease before spawning and passes the same
        open file description to the worker, so there is no spawn/recovery gap.
        """
        path=self.folder(job_id)/'execution.lock'
        if inherited_fd is None:stream=path.open('a')
        else:
            actual=os.fstat(inherited_fd);expected=path.stat()
            if (actual.st_dev,actual.st_ino)!=(expected.st_dev,expected.st_ino):raise ValueError('worker lease belongs to another job')
            stream=os.fdopen(inherited_fd,'a')
        with stream:
            try:fcntl.flock(stream,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError:raise Conflict('this upload already has a live worker or processing stage')
            yield stream.fileno()

    def state(self,job_id):
        """Persisted status plus live lease state; querying never starts work."""
        folder=self.folder(job_id)
        active=self._busy(folder/'execution.lock') or self._busy(folder/'job.lock')
        job=self.get(job_id)
        job['worker_active']=active
        job['recoverable']=not active and (job['status'] in ('queued','running') or
                job['status'] in ('held','partial') and any(
                    f['status'] in ('failed','blocked_scanner','storage_unavailable') for f in job['files']))
        if not active and job['status'] in ('queued','running'):job['status']='interrupted'
        return job

    def save(self,job):
        job['updated_at']=time.time();write_json(self.folder(job['id'])/'job.json',job)

    def create(self,case_id,files,case_name=None):
        documents.identifier(case_id)
        if not isinstance(files,list) or not 1<=len(files)<=MAX_FILES:raise ValueError('select between 1 and 20 PDFs')
        if case_name is not None and (not isinstance(case_name,str) or not 1<=len(case_name.strip())<=240):raise ValueError('invalid case name')
        entries=[]
        for index,info in enumerate(files):
            if not isinstance(info,dict):raise ValueError('invalid file metadata')
            name,size=info.get('name'),info.get('size')
            if not isinstance(name,str) or not name.lower().endswith('.pdf') or len(name)>240 or any(c in name for c in ('/','\\','\x00','\n','\r')):
                raise ValueError('each filename must be a PDF basename, without path components')
            if type(size) is not int or not 1<=size<=MAX_FILE_BYTES:raise ValueError('each PDF must be nonempty and at most 50 MiB')
            entries.append({'index':index,'name':name,'size':size,'status':'waiting_upload'})
        if sum(f['size'] for f in entries)>MAX_BATCH_BYTES:raise ValueError('batch exceeds 200 MiB')
        job_id=uuid.uuid4().hex;folder=self.root/job_id;folder.mkdir(mode=0o700)
        (folder/'incoming').mkdir()
        job={'id':job_id,'case_id':case_id,'case_name':case_name or case_id,'status':'uploading',
             'created_at':time.time(),'files':entries,'api_budget_usd':0}
        self.save(job);return job

    def receive(self,job_id,index,stream,length):
        with self.lock(job_id):
            job=self.get(job_id)
            if job['status']!='uploading':raise Conflict('job has already been submitted')
            if type(index) is not int or not 0<=index<len(job['files']):raise ValueError('invalid file index')
            item=job['files'][index]
            if length!=item['size']:raise ValueError('uploaded size differs from the declared size')
            folder=self.folder(job_id)/'incoming';temp=folder/(uuid.uuid4().hex+'.part')
            remaining=length;h=hashlib.sha256();head=b''
            try:
                with temp.open('xb') as out:
                    while remaining:
                        block=stream.read(min(1024*1024,remaining))
                        if not block:raise ValueError('incomplete file upload')
                        if len(block)>remaining:raise ValueError('file exceeds declared size')
                        if len(head)<8:head=(head+block)[:8]
                        h.update(block);out.write(block);remaining-=len(block)
                    out.flush();os.fsync(out.fileno())
                if not head.startswith(b'%PDF-'):raise ValueError('file does not have a PDF header')
                checksum=h.hexdigest();target=folder/f'{index:03d}.pdf'
                if item.get('sha256'):
                    if item['sha256']!=checksum or not target.exists() or digest(target)!=checksum:
                        raise Conflict('uploaded bytes differ from the previously received file')
                else:
                    os.replace(temp,target)
                    item.update(status='uploaded',sha256=checksum,document_id='pdf-'+checksum[:60])
                    self.save(job)
                return job
            finally:temp.unlink(missing_ok=True)

    def submit(self,job_id):
        with self.lock(job_id):
            if self._busy(self.folder(job_id)/'execution.lock'):raise Conflict('this upload already has a live worker or processing stage')
            job=self.get(job_id)
            if job['status']=='ready':return job
            if any(not f.get('sha256') for f in job['files']):raise Conflict('upload every file before starting extraction')
            for item in job['files']:
                if digest(self.folder(job_id)/'incoming'/f"{item['index']:03d}.pdf")!=item['sha256']:
                    raise ValueError('uploaded source changed; extraction refused')
            job.setdefault('submitted_at',time.time())
            job['status']='queued';self.save(job);return job

    def list(self,case_id=None):
        if case_id:documents.identifier(case_id)
        jobs=[self.state(p.name) for p in self.root.iterdir() if p.is_dir() and not p.is_symlink() and re.fullmatch('[0-9a-f]{32}',p.name)]
        return sorted((j for j in jobs if not case_id or j['case_id']==case_id),key=lambda j:j['created_at'],reverse=True)[:100]

    def claim_source(self,job,item):
        """Keep one extraction owner before any database row exists.

        The worker calls this before admission. Persisted ownership survives
        interruptions and prevents an older, late-submitted upload from taking
        over a source already being processed. Existing jobs are migrated by
        preferring a run that has started, then stable submission/creation order.
        Never use the UI's truncated recent-job list for deduplication.
        """
        case=documents.identifier(job['case_id']);checksum=item['sha256']
        if not re.fullmatch('[0-9a-f]{64}',checksum):raise ValueError('invalid source checksum')
        key=hashlib.sha256(json.dumps([case,checksum],separators=(',',':')).encode()).hexdigest()
        folder=self.root/'source_claims';folder.mkdir(exist_ok=True)
        record=folder/(key+'.json')
        with (folder/(key+'.lock')).open('a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            if record.exists():
                owner=json.loads(record.read_text())
                prior=self.get(owner['job_id']);entry=prior['files'][owner['index']]
                if owner.get('case_id')!=case or owner.get('source_sha256')!=checksum or prior['case_id']!=case or entry.get('sha256')!=checksum or entry['index']!=owner['index']:
                    raise ValueError('source ownership no longer matches its original upload')
                return owner
            choices=[]
            for path in self.root.iterdir():
                if not path.is_dir() or path.is_symlink() or not re.fullmatch('[0-9a-f]{32}',path.name):continue
                if not (path/'job.json').is_file():continue  # create() publishes its metadata last
                candidate=self.get(path.name)
                if candidate['case_id']!=case or candidate['status']=='uploading':continue
                for entry in candidate['files']:
                    if entry.get('sha256')!=checksum or entry.get('status')=='duplicate':continue
                    started=(path/'documents'/f"{entry['index']:03d}"/'receipts/a1_intake.json').exists()
                    choices.append((not started,candidate.get('submitted_at',candidate['created_at']),candidate['id'],entry['index']))
            if not choices:raise ValueError('no submitted upload owns this source')
            _,_,job_id,index=min(choices)
            owner={'job_id':job_id,'index':index,'case_id':case,'source_sha256':checksum}
            write_json(record,owner)
            return owner

    def launch(self,job_id):
        # Upload requests cannot set budgets, model commands, filesystem paths or credentials.
        env=offline_environment(database=True)
        with self.execution(job_id) as fd:
            with (self.folder(job_id)/'worker.log').open('ab') as log:
                return subprocess.Popen([sys.executable,str(Path(__file__).with_name('upload_worker.py')),'--root',str(self.root),'--job',job_id,'--lease-fd',str(fd)],
                                 env=env,stdin=subprocess.DEVNULL,stdout=log,stderr=log,start_new_session=True,pass_fds=(fd,))


def public_job(job):
    """Return status, never server paths, raw logs, environment values or document text."""
    return {k:job[k] for k in ('id','case_id','case_name','status','created_at','updated_at','api_budget_usd','files','worker_active','recoverable') if k in job}
