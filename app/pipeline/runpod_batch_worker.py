#!/usr/bin/env python3
"""Run on an already-authorized RunPod GPU with the pinned Paddle environments.
No pod provisioning, tokens, Claude calls or Mac database connection are used.
"""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import time

HERE=Path(__file__).resolve().parent
CODE=('a4_reader1_paddle.sh','a4_run_paddle.py','reader_validation.py','common.py')
def sha(path):
    h=hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda:stream.read(1024*1024),b''):h.update(block)
    return h.hexdigest()
def save(path,data):
    temp=path.with_suffix('.tmp');temp.write_text(json.dumps(data));temp.replace(path)

class WorkerInterrupted(BaseException):pass


class CleanupUncertain(RuntimeError):pass


def live_members(pgid):
    """Processes still running in the group (zombies excluded), from the process table, not from the signal answer."""
    try:result=subprocess.run(['ps','-A','-o','pid=','-o','pgid=','-o','stat='],capture_output=True,text=True,timeout=10)
    except (OSError,subprocess.TimeoutExpired):return None  # cannot tell
    if result.returncode!=0:return None
    rows=[line.split() for line in result.stdout.splitlines() if line.strip()]
    # every line must be 'pid pgid state' with numbers; any other shape (BusyBox ps prints only PIDs) is unknown
    if not rows or any(len(r)!=3 or not r[0].isdigit() or not r[1].isdigit() for r in rows):return None
    if not any(int(r[0])==os.getpid() for r in rows):return None  # the table must at least show this worker
    return [int(r[0]) for r in rows if r[1]==str(pgid) and not r[2].startswith('Z')]


def _signal_group(pid,sig):
    # ESRCH: the group is gone. EPERM: macOS gives it for a group whose processes have exited but are not yet
    # reaped, and anywhere for a process we may not signal; it proves nothing, so the process table is checked.
    try:os.killpg(pid,sig);return True
    except ProcessLookupError:return False
    except PermissionError:return None


def stop_child(child):
    """Stop the owned session, including vLLM/grandchildren, before releasing locks. Raises CleanupUncertain if
    any process of the group is still running afterwards (or that cannot be established): the caller must not
    report success, and the inherited execution lease stays with the surviving processes."""
    _signal_group(child.pid,signal.SIGTERM)
    try:child.wait(timeout=10)
    except subprocess.TimeoutExpired:pass
    finally:
        _signal_group(child.pid,signal.SIGKILL)
        child.wait()
    for _ in range(20):
        live=live_members(child.pid)
        if live==[]:return
        time.sleep(0.1)
    raise CleanupUncertain(f'process group {child.pid} still has running processes after stop: {live}' if live is not None
                           else f'could not establish that process group {child.pid} stopped')


def process(folder,root_lock_fd=None):
    # This lock is inherited by the child session. After SIGKILL, a restarted
    # worker cannot duplicate a still-running Paddle process.
    with (folder/'execution.lock').open('a') as lease:
        try:fcntl.flock(lease,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:return
        _process(folder,lease.fileno(),root_lock_fd)


def _process(folder,lease_fd,root_lock_fd=None):
    status=folder/'status.json'
    run=folder/'run'
    child=None
    try:
        if status.exists() and json.loads(status.read_text()).get('status') in ('ready','failed'):return
        request=json.loads((folder/'request.json').read_text())
        if request['id']!=folder.name or not re.fullmatch('[0-9a-f]{32}',folder.name):raise ValueError('invalid queue identity')
        pages=request['pages']
        if not pages or len(pages)>1000 or pages!=list(range(1,len(pages)+1)):raise ValueError('invalid page inventory')
        expected={'manifest/pages.csv','receipts/a3_render.json'}|{f'pages/p{p:03d}.png' for p in pages}
        if set(request['files'])!=expected:raise ValueError('invalid input paths')
        if request['code_sha256']!={name:sha(HERE/name) for name in CODE}:raise ValueError('Paddle runner version differs from the requesting Mac')
        for path,digest in request['files'].items():
            file=run/path
            if any(p.is_symlink() for p in (run,file.parent,file)) or file.stat().st_size>60*1024*1024 or sha(file)!=digest:raise ValueError('page/input integrity check failed')
        render=json.loads((run/'receipts/a3_render.json').read_text())
        if render.get('pdf_sha256')!=request['source_sha256']:raise ValueError('render receipt belongs to another PDF')
        save(status,{'status':'running','request_id':request['id']})
        env={**os.environ,'PIPELINE_RUN':str(run)}
        volume = Path(env.get('PIPELINE_VOLUME', '/workspace'))
        env.setdefault('VENVS',str(volume/'bakeoff/venvs'))
        env.setdefault('HF_HOME',str(volume/'.huggingface'))
        env['TOOLS_PY']=str(Path(env['VENVS'])/'paddle/bin/python')
        env.pop('ANTHROPIC_API_KEY',None)
        with (folder/'paddle.log').open('ab') as out:
            inherited=(lease_fd,) if root_lock_fd is None else (lease_fd,root_lock_fd)
            child=subprocess.Popen(['bash',str(HERE/'a4_reader1_paddle.sh')],env=env,cwd=HERE,stdout=out,stderr=out,
                                   start_new_session=True,pass_fds=inherited)
            try:code=child.wait(timeout=7200)
            except subprocess.TimeoutExpired:
                stop_child(child);child=None
                raise RuntimeError('Paddle time limit exceeded')
        # A shell can exit before its background children. Own the whole group
        # on success as well, so no vLLM process survives into the next job.
        stop_child(child);child=None
        if code:raise RuntimeError('Paddle stage failed')
        receipt=json.loads((run/'receipts/a4_reader1.json').read_text())
        if receipt['status']!='ok' or receipt['pages_done']!=len(pages):raise ValueError('Paddle did not finish every page')
        from reader_validation import paddle_page
        outputs={}
        for page in pages:
            path=run/f'raw/reader1_paddle/p{page:03d}.json'
            if not paddle_page(json.loads(path.read_text()),run,page):raise ValueError('Paddle page schema failed')
            outputs[path.name]=sha(path)
        save(status,{'status':'ready','request':request,'outputs':outputs})
    except (KeyboardInterrupt,WorkerInterrupted,SystemExit):
        cleanup=_stop_quietly(child)
        save(status,{'status':'interrupted','reason':'Worker stopped; completed page outputs remain available for resume.',**cleanup})
        raise
    except Exception as error:
        cleanup=_stop_quietly(child)
        save(status,{'status':'failed','error_type':type(error).__name__,**({'cleanup':str(error)} if isinstance(error,CleanupUncertain) else {}),**cleanup})


def _stop_quietly(child):
    """Stop a child during error handling without hiding the original error; report if cleanup is uncertain."""
    if child is None:return {}
    try:stop_child(child);return {}
    except CleanupUncertain as error:return {'cleanup_uncertain':str(error)}

def main():
    ap=argparse.ArgumentParser();ap.add_argument('--root',default='/workspace/pipeline_upload_queue');ap.add_argument('--once',action='store_true');args=ap.parse_args()
    root=Path(args.root).resolve();root.mkdir(parents=True,exist_ok=True)
    def interrupted(signum,frame):raise WorkerInterrupted()
    signal.signal(signal.SIGTERM,interrupted)
    signal.signal(signal.SIGINT,interrupted)
    with (root/'worker.lock').open('a') as lock:
        try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:raise SystemExit('A worker or its Paddle child is still active; no duplicate execution was started.')
        while True:
            for folder in sorted(root.iterdir()):
                if folder.is_dir() and not folder.is_symlink() and re.fullmatch('[0-9a-f]{32}',folder.name) and (folder/'request.json').exists():process(folder,lock.fileno())
            if args.once:return
            time.sleep(3)

if __name__=='__main__':
    try:main()
    except WorkerInterrupted:raise SystemExit(130)
