"""Batch admission, local preview and mocked RunPod/Claude tests: no cloud calls."""
import csv
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch, Mock
from test_correctness import P, write, invoke, fixture
import upload_jobs as J
import upload_worker as W
import runpod_client as R


def pdf_bytes():
    stream=b'BT /F1 22 Tf 25 140 Td (REVENUE 100) Tj ET'
    objects=[b'<< /Type /Catalog /Pages 2 0 R >>',
             b'<< /Type /Pages /Kids [3 0 R] /Count 1 >>',
             b'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 220 180] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>',
             b'<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>',
             b'<< /Length '+str(len(stream)).encode()+b' >>\nstream\n'+stream+b'\nendstream']
    data=b'%PDF-1.4\n';offsets=[0]
    for i,obj in enumerate(objects,1):
        offsets.append(len(data));data+=str(i).encode()+b' 0 obj\n'+obj+b'\nendobj\n'
    xref=len(data);data+=b'xref\n0 6\n0000000000 65535 f \n'
    data+=b''.join(f'{n:010d} 00000 n \n'.encode() for n in offsets[1:])
    return data+f'trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n'.encode()


def create_job(jobs, bodies=None):
    bodies=bodies or [pdf_bytes()]
    job=jobs.create('case-a',[{'name':f'Report {i}.pdf','size':len(b)} for i,b in enumerate(bodies)],'Case A')
    for i,b in enumerate(bodies):jobs.receive(job['id'],i,io.BytesIO(b),len(b))
    return jobs.submit(job['id'])


def admit_fixture(source,run,**kwargs):
    """Explicit scanner stub for tests that exercise later processing stages."""
    shutil.copyfile(source,run/'admitted'/source.name)
    write(run/'receipts/a2_admission.json',{'status':'ok','admitted':[{'file':source.name,'sha256':J.digest(source)}]})


def fake_clamav(root,mode='clean'):
    """Executable fixtures exercise the real shared stage without network access."""
    folder=Path(root)/'fake-clamav';folder.mkdir(exist_ok=True)
    (folder/'clamscan').write_text('#!'+sys.executable+'\n'+r'''import os,sys
from pathlib import Path
if '--version' in sys.argv:
    print('Synthetic ClamAV fixture');sys.exit(0)
if os.environ.get('TEST_CLAM_ARGS'):Path(os.environ['TEST_CLAM_ARGS']).write_text('\n'.join(sys.argv[1:]))
mode=os.environ.get('TEST_CLAM_MODE','clean')
files=[p for p in sys.argv[1:] if not p.startswith('--')]
if mode=='missing_result':print('Summary only');sys.exit(0)
if mode=='stale':print('ERROR: signatures older than seven days');sys.exit(2)
if mode=='error':print('ERROR: scanner unavailable');sys.exit(2)
infected=os.environ.get('TEST_CLAM_INFECTED')
hit=False
for path in files:
    if mode=='changed':Path(path).write_bytes(b'changed while scanning')
    marks=[x.encode() for x in os.environ.get('TEST_CLAM_CONTENT','').split(',') if x]
    bad=(mode in ('malware','limit') or any(x and x in Path(path).name for x in (infected or '').split(','))
         or (marks and any(m in Path(path).read_bytes() for m in marks)))
    hit=hit or bad
    print(path+(': Test.Signature FOUND' if bad else ': OK'))
sys.exit(1 if hit else 0)
''')
    (folder/'freshclam').write_text('#!'+sys.executable+'\nimport os,sys\nprint("Synthetic signature update")\nsys.exit(int(os.environ.get("TEST_FRESHCLAM_EXIT","0")))\n')
    for path in folder.iterdir():path.chmod(0o700)
    return {'PATH':str(folder)+os.pathsep+os.environ.get('PATH',''),'TEST_CLAM_MODE':mode}


def rendered(root):
    jobs=J.Jobs(root/'uploads');job=create_job(jobs);item=job['files'][0]
    run,source=W.prepare(job,item,jobs.folder(job['id']))
    shutil.copyfile(source,run/'admitted/source.pdf')
    write(run/'receipts/a2_admission.json',{'status':'ok','admitted':[{'file':'source.pdf','sha256':item['sha256']}]})
    r=invoke('a3_render.py',run=run)
    if r.returncode:raise AssertionError(r.stdout+r.stderr)
    return jobs,job,run


class UploadTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name);self.jobs=J.Jobs(self.root/'uploads')
    def tearDown(self):self.tmp.cleanup()

    def test_reject_invalid_metadata_and_paths(self):
        for name,size in [('../a.pdf',1),('a\\b.pdf',1),('a.eml',1),('a.pdf',0),('a.pdf',True),('a.pdf',J.MAX_FILE_BYTES+1),('a\n.pdf',1)]:
            with self.subTest(name=name,size=size),self.assertRaises(ValueError):self.jobs.create('case',[{'name':name,'size':size}])
        for files in ([],[{'name':'a.pdf','size':1}]*21,[{'name':'a.pdf','size':J.MAX_FILE_BYTES}]*5):
            with self.assertRaises(ValueError):self.jobs.create('case',files)
        with self.assertRaises(ValueError):self.jobs.create('../case',[{'name':'a.pdf','size':1}])
        with self.assertRaises(ValueError):self.jobs.folder('../out')

    def test_atomic_upload_resume_and_source_immutability(self):
        data=pdf_bytes();job=self.jobs.create('case',[{'name':'a.pdf','size':len(data)}]);jid=job['id']
        with self.assertRaises(ValueError):self.jobs.receive(jid,0,io.BytesIO(data[:10]),len(data))
        self.assertEqual(list((self.jobs.folder(jid)/'incoming').iterdir()),[])
        with self.assertRaises(J.Conflict):self.jobs.submit(jid)
        self.jobs.receive(jid,0,io.BytesIO(data),len(data))
        self.jobs.receive(jid,0,io.BytesIO(data),len(data))
        changed=data.replace(b'100',b'999')
        with self.assertRaises(J.Conflict):self.jobs.receive(jid,0,io.BytesIO(changed),len(changed))
        self.assertEqual((self.jobs.folder(jid)/'incoming/000.pdf').read_bytes(),data)
        (self.jobs.folder(jid)/'incoming/000.pdf').write_bytes(changed)
        with self.assertRaisesRegex(ValueError,'changed'):self.jobs.submit(jid)

    def test_short_stream_reads_and_bad_header(self):
        data=pdf_bytes();job=self.jobs.create('case',[{'name':'a.pdf','size':len(data)}])
        class Tiny(io.BytesIO):
            def read(self,n=-1):return super().read(min(n,2))
        self.jobs.receive(job['id'],0,Tiny(data),len(data))
        other=self.jobs.create('case',[{'name':'a.pdf','size':7}])
        with self.assertRaisesRegex(ValueError,'header'):self.jobs.receive(other['id'],0,io.BytesIO(b'not pdf'),7)

    def test_lock_and_launch_enforce_zero_without_secrets(self):
        job=create_job(self.jobs)
        with self.jobs.lock(job['id']),self.assertRaises(J.Conflict):self.jobs.submit(job['id'])
        with patch.dict(os.environ,ANTHROPIC_API_KEY='synthetic',RUNPOD_API_KEY='fixture',JUPYTER_TOKEN='synthetic',READER2_BUDGET_USD='99'),patch.object(J.subprocess,'Popen') as popen:
            self.jobs.launch(job['id'])
        env=popen.call_args.kwargs['env']
        self.assertEqual(env['READER2_BUDGET_USD'],'0');self.assertEqual(env['ANSWER_BUDGET_USD'],'0')
        self.assertNotIn('ANTHROPIC_API_KEY',env);self.assertNotIn('JUPYTER_TOKEN',env);self.assertNotIn('RUNPOD_API_KEY',env)
        self.assertNotIn('synthetic',(self.jobs.folder(job['id'])/'job.json').read_text())

    def test_scanner_missing_malware_and_nonexplicit_success_hold_before_parsing(self):
        job=create_job(self.jobs);run,src=W.prepare(job,job['files'][0],self.jobs.folder(job['id']))
        for mode,want in [('malware','quarantined'),('error','blocked_scanner'),('stale','blocked_scanner'),('missing_result','held_integrity'),('clean',None)]:
            with self.subTest(mode=mode),patch.dict(os.environ,fake_clamav(self.root,mode)):
                if want:
                    with self.assertRaises(W.Blocked) as e:W.scan(src,run)
                    self.assertEqual(e.exception.status,want)
                    self.assertFalse((run/'admitted/source.pdf').exists())
                else:W.scan(src,run)
        self.assertEqual(json.loads((run/'receipts/a2_admission.json').read_text())['scanner'],'Synthetic ClamAV fixture')

    def test_batch_isolation_duplicates_and_failed_scan_never_parse(self):
        bodies=[pdf_bytes(),pdf_bytes().replace(b'100',b'200'),pdf_bytes()];job=create_job(self.jobs,bodies)
        def scanner(source,run,**kwargs):
            if run.name=='000':
                shutil.copyfile(source,run/'quarantine/source.pdf')
                raise W.Blocked('quarantined','test malware')
            admit_fixture(source,run)
        with patch.object(W,'existing',return_value=False),patch.object(W,'scan',side_effect=scanner),patch.object(W,'preflight_pdf',return_value=1) as preflight,patch.object(W,'pipeline') as pipeline:
            result=W.work(self.jobs,job['id'])
        self.assertEqual([i['status'] for i in result['files']],['quarantined','ready','duplicate'])
        self.assertEqual(result['status'],'partial');self.assertEqual(preflight.call_count,1);self.assertEqual(pipeline.call_count,1)
        bad=self.jobs.folder(job['id'])/'documents/000'
        self.assertFalse((bad/'admitted/source.pdf').exists());self.assertEqual((bad/'quarantine/source.pdf').read_bytes(),bodies[0])

    def test_actual_local_render_and_ocr_zero_budget_no_remote_calls(self):
        job=create_job(self.jobs)
        # Simulate an unconfigured database. Real PDFium and Tesseract still complete.
        env=patch.dict(os.environ, PIPELINE_DSN='')
        env.start();self.addCleanup(env.stop)
        with patch.object(W,'existing',return_value=False),patch.object(W,'scan',side_effect=admit_fixture),patch.object(R,'Jupyter',side_effect=AssertionError('network forbidden')):
            result=W.work(self.jobs,job['id'])
        self.assertEqual(result['status'],'held');item=result['files'][0]
        self.assertEqual(item['status'],'storage_unavailable');self.assertTrue(item['preview_available'])
        run=self.jobs.folder(job['id'])/'documents/000'
        preview=json.loads((run/'raw/local_text/p001.json').read_text())
        self.assertIn('REVENUE 100',preview['native_text']);self.assertIn('REVENUE 100',preview['ocr_text'])
        self.assertEqual(preview['verification'],'UNRECONCILED_PREVIEW')
        receipt=json.loads((run/'receipts/t1_text_layer.json').read_text())
        self.assertEqual((receipt['status'],receipt['paid_ocr_pages']),('ok',[]))
        self.assertIn('REVENUE 100',(run/'stageC/chunks.jsonl').read_text())
        self.assertFalse((run/'raw/reader1_paddle').exists());self.assertFalse((run/'receipts/c2_verify.json').exists())
        self.assertEqual((run/'admitted/source.pdf').read_bytes(),pdf_bytes())
        old=J.digest(run/'raw/local_text/p001.json')
        self.jobs.submit(job['id'])
        with patch.object(W,'existing',return_value=False),patch.object(W,'scan',side_effect=admit_fixture):
            resumed=W.work(self.jobs,job['id'])
        self.assertEqual(resumed['files'][0]['status'],'storage_unavailable');self.assertEqual(J.digest(run/'raw/local_text/p001.json'),old)
        (run/'pages/p001.png').write_bytes(b'changed')
        self.jobs.submit(job['id'])
        with patch.object(W,'existing',return_value=False),patch.object(W,'scan',side_effect=admit_fixture):
            bad=W.work(self.jobs,job['id'])
        self.assertEqual(bad['files'][0]['status'],'failed')

    def test_zero_claude_budget_does_not_construct_client_even_with_key(self):
        _,_,run=rendered(self.root)
        fake=self.root/'modules';fake.mkdir();(fake/'anthropic.py').write_text('def Anthropic(*a,**k): raise AssertionError("client forbidden")\n')
        result=invoke('a5_reader2_claude.py',run=run,env={'READER2_BUDGET_USD':'0','READER2_PAGES':'','ANTHROPIC_API_KEY':'synthetic',
                      'PYTHONPATH':str(fake),'READER2_STAGE':'a5_reader2_sonnet','READER2_LEDGER':str(self.root/'ledger.jsonl')})
        self.assertNotEqual(result.returncode,0,result.stdout)
        receipt=json.loads((run/'receipts/a5_reader2_sonnet.json').read_text())
        self.assertEqual(receipt['problem_pages'],{'p001':'blocked_budget'});self.assertEqual(receipt['spent_this_run_usd'],0)
        self.assertNotIn('client forbidden',result.stderr)
        # A read-only zero-budget check need not create an empty ledger.
        ledger=self.root/'ledger.jsonl'
        self.assertTrue(not ledger.exists() or ledger.read_text()=='')

    def test_mac_cached_only_paddle_never_imports_ocr_for_missing_page(self):
        _,_,run=rendered(self.root)
        fake=self.root/'modules';fake.mkdir();(fake/'paddleocr.py').write_text('raise AssertionError("Paddle import forbidden on Mac")\n')
        result=invoke('a4_run_paddle.py','--cached-only',run=run,env={'PYTHONPATH':str(fake)})
        self.assertNotEqual(result.returncode,0)
        receipt=json.loads((run/'receipts/a4_reader1.json').read_text())
        self.assertIn('cached-only',receipt['reason']);self.assertNotIn('Paddle import forbidden',result.stderr)


class MemoryJupyter:
    def __init__(self):self.files={};self.puts=[];self.corrupt=False
    def mkdir(self,path):pass
    def put(self,path,data):
        self.files[path]=data;self.puts.append(path)
        if path.endswith('/request.json'):
            req=json.loads(data);root=path.removesuffix('/request.json')
            out=json.dumps({'parsing_res_list':[{'block_label':'text','block_bbox':[0,0,100,100],'block_content':'REVENUE 100'}]}).encode()
            self.files[root+'/run/raw/reader1_paddle/p001.json']=out
            self.files[root+'/status.json']=json.dumps({'status':'ready','request':req,'outputs':{'p001.json':hashlib.sha256(out).hexdigest()}}).encode()
    def get(self,path):
        if path not in self.files:raise FileNotFoundError()
        if self.corrupt and '/raw/' in path:return b'{}'
        return self.files[path]


class RunPodTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
        _,_,self.run=rendered(self.root);self.client=MemoryJupyter()
    def tearDown(self):self.tmp.cleanup()

    def test_authorization_guard_runs_before_connection(self):
        with patch.object(R,'Jupyter',side_effect=AssertionError('network forbidden')),self.assertRaises(PermissionError):R.run_paddle(self.run)

    def test_verified_transfer_publishes_last_and_resumes_without_resending(self):
        R.run_paddle(self.run,authorized=True,client=self.client)
        self.assertTrue(self.client.puts[-1].endswith('/request.json'))
        self.assertFalse(any(p.endswith('.pdf') for p in self.client.puts))
        before=list(self.client.puts);R.run_paddle(self.run,authorized=True,client=self.client)
        self.assertEqual(before,self.client.puts)
        receipt=json.loads((self.run/'receipts/runpod_reader1_import.json').read_text());self.assertEqual(receipt['status'],'ok')
        (self.run/'pages/p001.png').write_bytes(b'changed')
        with self.assertRaisesRegex(ValueError,'different inputs'):R.run_paddle(self.run,authorized=True,client=self.client)

    def test_corrupt_or_incomplete_results_are_not_imported(self):
        self.client.corrupt=True
        with self.assertRaisesRegex(ValueError,'integrity'):R.run_paddle(self.run,authorized=True,client=self.client)
        self.assertFalse((self.run/'raw/reader1_paddle/p001.json').exists())
        status=next(p for p in self.client.files if p.endswith('/status.json'))
        value=json.loads(self.client.files[status]);value['outputs']={};self.client.files[status]=json.dumps(value).encode()
        with self.assertRaisesRegex(ValueError,'coverage'):R.run_paddle(self.run,authorized=True,client=self.client)

    def test_remote_worker_rejects_code_mismatch_and_malformed_request_without_launch(self):
        import runpod_batch_worker as remote
        folder=self.root/('a'*32);folder.mkdir();(folder/'request.json').write_text('{bad')
        with patch.object(remote.subprocess,'Popen') as popen:remote.process(folder)
        popen.assert_not_called();self.assertEqual(json.loads((folder/'status.json').read_text())['status'],'failed')
        (folder/'status.json').unlink()
        write(folder/'request.json',{'id':folder.name,'pages':[1],'files':{'manifest/pages.csv':'x','receipts/a3_render.json':'x','pages/p001.png':'x'},'code_sha256':{}})
        with patch.object(remote.subprocess,'Popen') as popen:remote.process(folder)
        popen.assert_not_called();self.assertEqual(json.loads((folder/'status.json').read_text())['status'],'failed')

    def test_jupyter_refuses_credential_urls(self):
        for url in ('http://pod','https://pod/?token=synthetic','https://user:synthetic@pod'):
            with patch.dict(os.environ,JUPYTER_BASE=url,JUPYTER_TOKEN='synthetic'),self.assertRaises(ValueError):R.Jupyter()

    def test_remote_worker_uses_existing_runner_and_validates_returned_pages(self):
        import runpod_batch_worker as remote
        R.run_paddle(self.run,authorized=True,client=self.client)
        request=json.loads((self.run/'receipts/runpod_submission.json').read_text())
        folder=self.root/request['id'];folder.mkdir()
        prefix='workspace/pipeline_upload_queue/'+request['id']+'/'
        for path,data in self.client.files.items():
            relative=path.removeprefix(prefix)
            if relative=='status.json':continue
            target=folder/relative;target.parent.mkdir(parents=True,exist_ok=True);target.write_bytes(data)
        write(folder/'run/receipts/a4_reader1.json',{'status':'ok','pages_done':1})
        process=Mock();process.wait.return_value=0
        with patch.dict(os.environ,ANTHROPIC_API_KEY='synthetic'),patch.object(remote.subprocess,'Popen',return_value=process) as popen,patch.object(remote,'stop_child'):remote.process(folder)
        status=json.loads((folder/'status.json').read_text());self.assertEqual(status['status'],'ready')
        self.assertEqual(status['request'],request);self.assertEqual(list(status['outputs']),['p001.json'])
        self.assertEqual(popen.call_args.args[0],['bash',str(P/'a4_reader1_paddle.sh')])
        self.assertNotIn('ANTHROPIC_API_KEY',popen.call_args.kwargs['env'])
        (folder/'status.json').unlink();(folder/'run/pages/p001.png').write_bytes(b'changed')
        with patch.object(remote.subprocess,'Popen') as popen:remote.process(folder)
        popen.assert_not_called();self.assertEqual(json.loads((folder/'status.json').read_text())['status'],'failed')

class UploadGateTests(unittest.TestCase):
    def test_reconciliation_hold_stops_before_chunking_or_storage(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);jobs,job,run=rendered(root);item=job['files'][0]
            paths=['manifest/pages.csv','receipts/a3_render.json','pages/p001.png']
            write(run/'receipts/upload_render_binding.json',{'source_sha256':item['sha256'],'files':{p:J.digest(run/p) for p in paths}})
            runner=W.Runner(jobs.root,0);called=[]
            def stage(run,stage,args,extra=None):
                called.append(stage)
                if stage=='b3_ink_coverage':raise W.Blocked('needs_review','unread text')
            with patch.object(runner,'run',side_effect=stage),patch.object(W,'paddle_cached',return_value=True),patch.object(W,'cached_readers',return_value=True),self.assertRaises(W.Blocked):
                W.pipeline(run,job,item,runner)
            self.assertEqual(called,['local_extraction','a4_reader1','a5_reader2_sonnet','b1_reconcile','b2_arithmetic','b3_ink_coverage'])

    def test_stage_environment_uses_one_shared_cap_and_no_parent_scope(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);run=root/'doc';(run/'logs').mkdir(parents=True)
            runner=W.Runner(root,0)
            process=Mock();process.wait.return_value=0
            with patch.dict(os.environ,ANTHROPIC_API_KEY='synthetic',RUNPOD_API_KEY='fixture',JUPYTER_TOKEN='synthetic',PIPELINE_CASE_ID='old',READER2_PAGES='7'),patch.object(W.subprocess,'Popen',return_value=process) as popen:
                runner.run(run,'a5_reader2_sonnet',['python','reader.py'])
            env=popen.call_args.kwargs['env']
            self.assertEqual(env['READER2_LEDGER'],str(root/'reader_budget.jsonl'));self.assertEqual(env['READER2_BUDGET_USD'],'0')
            for key in ('ANTHROPIC_API_KEY','RUNPOD_API_KEY','JUPYTER_TOKEN','PIPELINE_CASE_ID','READER2_PAGES'):self.assertNotIn(key,env)

    def test_browser_upload_script_parses_and_sends_each_pdf_at_zero(self):
        import subprocess
        if not shutil.which('node'):self.skipTest('Node required')
        html=(P/'ui.html').read_text();whole=html.split('<script>')[1].split('</script>')[0]
        syntax=subprocess.run(['node','--check'],input=whole,text=True,capture_output=True)
        self.assertEqual(syntax.returncode,0,syntax.stderr)
        js=whole[whole.index('let UPLOAD_JOB='):whole.index('\n(async () => {',whole.index('let UPLOAD_JOB='))]
        script='''const assert=require('assert');const nodes={};const $=id=>nodes[id] ||= {value:'',textContent:'',innerHTML:'',open:false};
const TOKEN='synthetic';let ACTIVE_DOCUMENT=null;const P=new URLSearchParams();const esc=s=>String(s).replaceAll('<','&lt;');
const location={reload(){}};const calls=[];
const api=async(path,opts={})=>{calls.push([path,opts]);if(path==='/api/uploads')return {id:'a'.repeat(32),case_id:'case-a'};if(path.includes('case_id='))return {jobs:[]};return {};};
const fetch=async(path,opts)=>{calls.push([path,opts]);return {ok:true,json:async()=>({})};};
'''+js+'''
(async()=>{
$('#upload-case').value='case-a';$('#upload-files').files=[{name:'a.pdf',size:10},{name:'b.pdf',size:20}];
await $('#upload-form').onsubmit({preventDefault(){}});
assert.strictEqual(calls.filter(([p])=>p.includes('/files/')).length,2);
assert(calls.some(([p])=>p.endsWith('/start')));assert.strictEqual($('#upload-submit').disabled,false);
const metadata=JSON.parse(calls[0][1].body);assert.deepStrictEqual(Object.keys(metadata).sort(),['case_id','files']);
assert(calls.filter(([p])=>p.includes('/files/')).every(([,o])=>o.headers['X-Token']==='synthetic'));
})().catch(e=>{console.error(e);process.exitCode=1});
'''
        result=subprocess.run(['node','-e',script],text=True,capture_output=True,timeout=10)
        self.assertEqual(result.returncode,0,result.stderr)
