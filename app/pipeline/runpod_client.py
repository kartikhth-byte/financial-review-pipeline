"""Existing Jupyter file-API transport, adapted from rerun_v2/jupyter_io.py.

Credentials remain in environment-backed request headers. This client neither
creates pods nor starts them; a separately authorized pod worker consumes jobs.
"""
import base64
import csv
import hashlib
import json
import os
from pathlib import Path,PurePosixPath
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from upload_jobs import digest,write_json

CODE=('a4_reader1_paddle.sh','a4_run_paddle.py','reader_validation.py','common.py')
HERE=Path(__file__).resolve().parent


class TransientError(RuntimeError):
    """A proxy or transport failure while the pod may still be starting."""


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):raise RuntimeError('Jupyter redirects are refused to protect credentials')


class Jupyter:
    def __init__(self):
        self.base=os.environ.get('JUPYTER_BASE',os.environ.get('PADDLE_JUPYTER_URL','')).rstrip('/')
        self.token=os.environ.get('JUPYTER_TOKEN',os.environ.get('PADDLE_JUPYTER_TOKEN',''))
        url=urllib.parse.urlsplit(self.base)
        if url.scheme!='https' or not url.netloc or url.username or url.password or url.query or url.fragment:
            raise ValueError('Set a clean HTTPS JUPYTER_BASE without credentials or query parameters')
        if not self.token:raise ValueError('JUPYTER_TOKEN is missing from the process environment')
        self.opener=urllib.request.build_opener(NoRedirect())

    def request(self,path,body=None,*,files=False):
        remote=PurePosixPath(path)
        if remote.is_absolute() or '..' in remote.parts:raise ValueError('invalid Jupyter path')
        url=self.base+('/files/' if files else '/api/contents/')+urllib.parse.quote(str(remote),safe='/')
        request=urllib.request.Request(url,data=json.dumps(body).encode() if body is not None else None,
                  headers={'Authorization':'token '+self.token,'Content-Type':'application/json'},method='PUT' if body is not None else 'GET')
        try:
            remaining=getattr(self,'deadline',float('inf'))-time.monotonic()
            if remaining<=0:raise TimeoutError('OCR lease expired')
            with self.opener.open(request,timeout=min(remaining,120)) as response:
                data=response.read(64*1024*1024+1)
                if len(data)>64*1024*1024:raise ValueError('Jupyter response exceeds transfer limit')
                return data if files else json.loads(data)
        except urllib.error.HTTPError as error:
            if error.code in (408,425,429,500,502,503,504):raise TransientError('Jupyter temporarily unavailable') from None
            if error.code==404:raise FileNotFoundError('remote artifact is not available') from None
            raise RuntimeError(f'Jupyter request failed with HTTP {error.code}') from None
        except urllib.error.URLError:raise TransientError('Jupyter connection failed') from None

    def mkdir(self,path):
        try:
            existing=self.request(path)
            if existing.get('type')!='directory':raise ValueError('remote directory path conflicts with a file')
        except FileNotFoundError:self.request(path,{'type':'directory'})

    def put(self,path,data):
        self.request(path,{'type':'file','format':'base64','content':base64.b64encode(data).decode()})

    def get(self,path):return self.request(path,files=True)


def run_paddle(run,*,authorized=False,client=None,timeout=7200):
    if not authorized:raise PermissionError('RunPod execution has not been authorized for this job')
    client=client or Jupyter();run=Path(run)
    deadline=time.monotonic()+timeout
    if isinstance(client,Jupyter):client.deadline=min(getattr(client,'deadline',deadline),deadline)
    source=json.loads((run/'receipts/a1_intake.json').read_text())['input']['sha256']
    with (run/'manifest/pages.csv').open() as stream:rows=list(csv.DictReader(stream))
    paths=['manifest/pages.csv','receipts/a3_render.json']+[f"pages/p{int(r['page']):03d}.png" for r in rows]
    record=run/'receipts/runpod_submission.json'
    payload={'source_sha256':source,'files':{p:digest(run/p) for p in paths},
             'code_sha256':{p:digest(HERE/p) for p in CODE},'pages':[int(r['page']) for r in rows]}
    if record.exists():
        request=json.loads(record.read_text())
        if any(request[k]!=v for k,v in payload.items()):raise ValueError('RunPod submission is bound to different inputs or runner code')
    else:
        request={'id':uuid.uuid4().hex,**payload};write_json(record,request)
    root='workspace/pipeline_upload_queue';remote=root+'/'+request['id']
    try:
        old=json.loads(client.get(remote+'/request.json'))
        if old!=request:raise ValueError('remote request does not match this document')
    except FileNotFoundError:
        client.mkdir(root);client.mkdir(remote);client.mkdir(remote+'/run')
        for folder in ('manifest','receipts','pages'):client.mkdir(remote+'/run/'+folder)
        for path in paths:client.put(remote+'/run/'+path,(run/path).read_bytes())
        # Publish last: the pod worker never sees partially uploaded page sets.
        client.put(remote+'/request.json',json.dumps(request).encode())
    while True:
        if time.monotonic()>=deadline:raise TimeoutError('The remote job may still be running. This client does not terminate the pod or stop billing.')
        try:status=json.loads(client.get(remote+'/status.json'))
        except FileNotFoundError:status={'status':'queued'}
        if status.get('status')=='failed':raise RuntimeError('RunPod Paddle worker failed; inspect its stage log on the pod. This client does not terminate the pod or stop billing.')
        if status.get('status')=='interrupted':
            raise RuntimeError('RunPod Paddle worker was interrupted. Completed outputs are retained; restart the authorized worker before resuming this upload. This client does not terminate the pod or stop billing.')
        if status.get('status')=='ready':break
        if time.monotonic()>=deadline:raise TimeoutError('RunPod result is not ready; the job can resume without resubmitting. The remote job may still be running; this client does not terminate the pod or stop billing.')
        time.sleep(min(5,max(0,deadline-time.monotonic())))
    if status.get('request')!=request:raise ValueError('RunPod results belong to another input or runner')
    expected={f'p{p:03d}.json' for p in request['pages']}
    if set(status.get('outputs',{}))!=expected:raise ValueError('RunPod output page coverage is incomplete')
    from reader_validation import paddle_page
    data={}
    for name,checksum in status['outputs'].items():
        if time.monotonic()>=deadline:raise TimeoutError('OCR lease expired during download')
        raw=client.get(remote+'/run/raw/reader1_paddle/'+name)
        if time.monotonic()>=deadline:raise TimeoutError('OCR lease expired during download')
        if hashlib.sha256(raw).hexdigest()!=checksum or not paddle_page(json.loads(raw),run,int(name[1:-5])):raise ValueError('RunPod reader output integrity/schema check failed')
        target=run/'raw/reader1_paddle'/name
        if target.exists() and target.read_bytes()!=raw:raise ValueError('RunPod result differs from a preserved reader output')
        data[name]=raw
    target=run/'raw/reader1_paddle';target.mkdir(parents=True,exist_ok=True)
    for name,raw in data.items():
        path=target/name
        if not path.exists():
            temporary=target/(name+'.tmp');temporary.write_bytes(raw);temporary.replace(path)
    write_json(run/'receipts/runpod_reader1_import.json',{'status':'ok','request':request,'outputs':status['outputs']})
