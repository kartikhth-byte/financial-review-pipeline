"""Offline RunPod process/transport regressions; no GPU, network or API calls.

The shell test uses GNU timeout when installed. On macOS its local shim asserts
--foreground and execs the reader; the separate Linux invocation with
REQUIRE_GNU_TIMEOUT=1 exercises the actual GNU implementation and process tree.
"""
import fcntl
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

P=Path(__file__).resolve().parents[1]/'pipeline'
sys.path.insert(0,str(P))
import runpod_batch_worker as worker


def executable(path,body):
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text('#!'+sys.executable+'\n'+body);path.chmod(0o700)


def can_inspect_workers():
    try:return subprocess.run(['ps','-o','stat=','-p',str(os.getpid())],capture_output=True).returncode==0
    except OSError:return False


@unittest.skipUnless(can_inspect_workers(), 'process status unavailable in this sandbox')
class RunPodRealShellTests(unittest.TestCase):
    def test_production_shell_cleanup_owns_timeout_and_reader(self):
        timeout=shutil.which('timeout') or shutil.which('gtimeout')
        if os.environ.get('REQUIRE_GNU_TIMEOUT')=='1':
            self.assertIsNotNone(timeout,'Linux regression requires actual GNU timeout')
            self.assertIn('GNU coreutils',subprocess.check_output([timeout,'--version'],text=True))
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);code=root/'code';code.mkdir();run=root/'run';(run/'logs').mkdir(parents=True)
            bins=root/'bin';bins.mkdir();(bins/'python3').symlink_to(sys.executable)
            shell=code/'a4_reader1_paddle.sh';shutil.copyfile(P/shell.name,shell)
            (code/'common.py').write_text('def require(stage): pass\n')
            env={**os.environ,'PIPELINE_RUN':str(run),'VENVS':str(root/'venvs'),'PATH':str(bins)+os.pathsep+os.environ['PATH']}
            env.pop('ANTHROPIC_API_KEY',None)
            executable(bins/'curl',"import os,sys\nfrom pathlib import Path\np=Path(os.environ['PIPELINE_RUN'])/'curl.once'\nfirst=not p.exists();p.touch();sys.exit(1 if first else 0)\n")
            sleeper="import time\nwhile True:time.sleep(.05)\n"
            executable(bins/'nvidia-smi',sleeper)
            executable(root/'venvs/vllm_0111/bin/vllm',sleeper)
            executable(root/'venvs/paddle/bin/python',"""import os,sys,time,json
from pathlib import Path
if '--count-todo' in sys.argv:print(1);sys.exit(0)
run=Path(os.environ['PIPELINE_RUN'])
(run/'reader.pid').write_text(json.dumps({'pid':os.getpid(),'parent':os.getppid(),'pgid':os.getpgrp()}))
while True:
 with (run/'heartbeat').open('a') as stream:stream.write('tick\\n')
 time.sleep(.02)
""")
            if timeout:(bins/'timeout').symlink_to(timeout)
            else:
                executable(bins/'timeout',"import os,sys\nassert sys.argv[1:4]==['--foreground','--kill-after=30s','7200s'],sys.argv\nos.execv(sys.argv[4],sys.argv[4:])\n")
            child=None;pids=[]
            try:
                with (root/'execution.lock').open('a') as lease:
                    fcntl.flock(lease,fcntl.LOCK_EX)
                    child=subprocess.Popen(['bash',str(shell)],env=env,stdout=subprocess.PIPE,stderr=subprocess.PIPE,start_new_session=True,pass_fds=(lease.fileno(),))
                for _ in range(100):
                    if (run/'reader.pid').exists() and (run/'heartbeat').exists():break
                    if child.poll() is not None:
                        out,err=child.communicate();self.fail('production shell exited early: '+(out+err).decode())
                    time.sleep(.05)
                else:self.fail('production shell did not reach reader')
                reader=json.loads((run/'reader.pid').read_text());pids=[reader['pid'],reader['parent']]
                self.assertEqual(reader['pgid'],child.pid,'timeout detached the reader from worker-owned process group')
                worker.stop_child(child);child.communicate(timeout=5)
                before=(run/'heartbeat').read_bytes();time.sleep(.1)
                self.assertEqual(before,(run/'heartbeat').read_bytes())
                with (root/'execution.lock').open('a') as lease:fcntl.flock(lease,fcntl.LOCK_EX|fcntl.LOCK_NB)
                for pid in pids:
                    result=subprocess.run(['ps','-o','stat=','-p',str(pid)],capture_output=True,text=True)
                    self.assertTrue(not result.stdout.strip() or result.stdout.strip().startswith('Z'),f'process {pid} survived cleanup: {result.stdout}')
            finally:
                if child is not None:
                    try:os.killpg(child.pid,signal.SIGKILL)
                    except ProcessLookupError:pass
                    child.communicate(timeout=5)
                for pid in pids:
                    try:os.kill(pid,signal.SIGKILL)
                    except ProcessLookupError:pass


class RunPodInterruptedClientTests(unittest.TestCase):
    def test_interrupted_status_exits_without_polling_or_resubmitting(self):
        import runpod_client as client
        from test_uploads import MemoryJupyter
        class Interrupted(MemoryJupyter):
            def put(self,path,data):
                super().put(path,data)
                if path.endswith('/request.json'):
                    self.files[path.removesuffix('/request.json')+'/status.json']=json.dumps({'status':'interrupted'}).encode()
        with tempfile.TemporaryDirectory() as temporary:
            run=Path(temporary)
            for folder in ('receipts','manifest','pages'):(run/folder).mkdir()
            (run/'receipts/a1_intake.json').write_text(json.dumps({'input':{'sha256':'a'*64}}))
            (run/'manifest/pages.csv').write_text('page\n1\n')
            (run/'receipts/a3_render.json').write_text('{}');(run/'pages/p001.png').write_bytes(b'synthetic')
            remote=Interrupted()
            for attempt in range(2):
                before=list(remote.puts)
                with patch.object(client.time,'sleep') as sleep,self.assertRaisesRegex(RuntimeError,'interrupted.*does not terminate the pod or stop billing'):
                    client.run_paddle(run,authorized=True,client=remote)
                sleep.assert_not_called()
                if attempt:self.assertEqual(remote.puts,before)
            self.assertFalse((run/'receipts/runpod_reader1_import.json').exists())

    def test_timeout_reports_remote_work_and_billing_may_continue(self):
        import runpod_client as client
        from test_uploads import MemoryJupyter
        class Queued(MemoryJupyter):
            def get(self,path):
                if path.endswith('/status.json'):return b'{"status":"queued"}'
                return super().get(path)
        with tempfile.TemporaryDirectory() as temporary:
            run=Path(temporary)
            for folder in ('receipts','manifest','pages'):(run/folder).mkdir()
            (run/'receipts/a1_intake.json').write_text(json.dumps({'input':{'sha256':'a'*64}}))
            (run/'manifest/pages.csv').write_text('page\n1\n');(run/'receipts/a3_render.json').write_text('{}')
            (run/'pages/p001.png').write_bytes(b'synthetic')
            with patch.object(client.time,'sleep') as sleep,self.assertRaisesRegex(TimeoutError,'remote job may still be running.*stop billing'):
                client.run_paddle(run,authorized=True,client=Queued(),timeout=0)
            sleep.assert_not_called()
