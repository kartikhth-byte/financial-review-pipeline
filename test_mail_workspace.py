"""Offline UI boundary tests using disposable PostgreSQL, synthetic mail and simulated models."""
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
from email.message import Message
from types import SimpleNamespace as S

import mail_workspace as ws
import test_conversation_cli as prior


class Boundaries(unittest.TestCase):
    def setUp(self):
        self.box=ws.Inbox()
        self.spec=dict(action='analysis',case_id='email-'+'b'*24)
        self.token='once'
        self.box.quotes[self.token]=(time.monotonic()+300,self.spec,dict(revision='original',cents=0))
        self.payload=dict(token=self.token,approved=True,cents=25,key='simulated-credential')

    def test_permissions_and_host_checks(self):
        for allowed,origin in [(False,None),(True,'https://other.invalid')]:
            headers=Message()
            headers['Host']='127.0.0.1:8765'
            if origin:headers['Origin']=origin
            h=S(headers=headers,can_confirm=lambda:allowed,send=lambda status,body:status)
            self.assertEqual(self.box.handle(h,'/api/mail/confirm'),403)

    def test_budget_validation(self):
        for value in (-1,0,True,2.5,201,'25',float('nan')):
            with self.assertRaises(ws.Refused):self.box.confirm(dict(self.payload,cents=value))
        for bad in (dict(approved=1),dict(approved=False),dict(key=''),dict(extra=1),dict(key='a\nbbbbbbbbb')):
            with self.assertRaises(ws.Refused):self.box.confirm(dict(self.payload,**bad))

    def test_racing_confirmations_get_one_winner(self):
        from concurrent.futures import ThreadPoolExecutor
        def submit(_):
            try:return self.box.confirm(self.payload)
            except ws.Refused:return None
        with patch.object(ws,'model_job',return_value={'outcome':'ok'}),ThreadPoolExecutor(4) as pool:
            results=list(pool.map(submit,range(4)))
        self.assertEqual(sum(bool(r) for r in results),1)
        self.assertNotIn(self.payload['key'],json.dumps(self.box.jobs))

    def test_expired_token_and_raised_ceiling_rejected(self):
        self.box.quotes['expired']=(0,self.spec,{})
        with self.assertRaises(ws.Refused):self.box.confirm(dict(self.payload,token='expired'))
        self.box.quotes['question']=(time.monotonic()+300,dict(self.spec,action='question'),dict(cents=5))
        with self.assertRaises(ws.Refused):self.box.confirm(dict(self.payload,token='question'))

    def test_bad_file_and_size_rejected(self):
        for ext,size in [('zip',1),('eml',0),('msg',ws.MAX_MAIL+1),('../eml',3)]:
            with self.assertRaises(ws.Refused):self.box.upload(io.BytesIO(b''),size,ext)
        with tempfile.TemporaryDirectory() as d,patch.object(ws,'ROOT',Path(d)):
            with self.assertRaises(ws.Refused):self.box.upload(io.BytesIO(b'bad'),20,'eml')
            self.assertEqual(list((Path(d)/'cases').iterdir()),[])

    def test_worker_environment_is_zero_and_credential_free(self):
        with patch.dict(os.environ,dict(ANTHROPIC_API_KEY='sentinel',RUNPOD_API_KEY='sentinel',
                 RUN_BUDGET_USD='99',ANTHROPIC_BASE_URL='https://test.invalid',LANGSMITH_TRACING='true')):
            env=ws.environment()
        self.assertFalse(any(k.startswith(('ANTHROPIC','RUNPOD')) for k in env))
        self.assertEqual(env['LANGSMITH_TRACING'],'false')
        for name in ('SLICE','ANSWER','OCR','RUN'):self.assertEqual(env[name+'_BUDGET_USD'],'0')


class MailFlow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixture=prior.fixtures.ProcessEmail
        fixture.setUpClass()
        cls.addClassCleanup(fixture.tearDownClass)
        cls.harness=fixture()

    def setUp(self):
        stack=contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.root=Path(stack.enter_context(tempfile.TemporaryDirectory(dir=self.harness.root))).resolve()
        (self.root/'app').mkdir()
        for f in ('pipeline','run.sh'):
            (self.root/'app'/f).symlink_to(ws.ROOT/'app'/f)
        shutil.copyfile(ws.ROOT/'verify_case.py',self.root/'verify_case.py')
        stack.enter_context(patch.object(ws,'ROOT',self.root))
        stack.enter_context(patch.object(ws.cli,'ROOT',self.root))
        stack.enter_context(patch.object(ws.db,'DSN',self.harness.env['PIPELINE_DSN']))
        stack.enter_context(patch.dict(os.environ,dict(self.harness.env,PY=sys.executable,TOOLS_PY=sys.executable)))
        self.network=stack.enter_context(patch('httpx.Client.send',side_effect=AssertionError('no external calls')))
        self.box=ws.Inbox()

    def tearDown(self):
        self.network.assert_not_called()

    def imported(self,name,body,files=None):
        src=prior.fixtures.mail(name,body,files or [])
        job=self.box.upload(io.BytesIO(src),len(src),'eml')
        until=time.monotonic()+120
        while self.box.jobs[job['job']]['state']=='running' and time.monotonic()<until:time.sleep(.1)
        self.assertEqual(self.box.jobs[job['job']]['state'],'done',self.box.jobs[job['job']])
        self.assertEqual(job['case_id'],'email-'+hashlib.sha256(src).hexdigest()[:24])
        self.assertTrue(self.box.upload(io.BytesIO(src),len(src),'eml')['duplicate'])
        return job['case_id']

    def task(self,spec,cents=25):
        q=self.box.quote(spec)
        with patch.object(self.box,'schedule',side_effect=lambda cid,kind,fn,t:t):
            return self.box.confirm(dict(token=q['token'],cents=cents,approved=True,key='synthetic-only'))

    def test_upload_analysis_citations_and_followup(self):
        text='When is delivery due?'
        cid=self.imported('Invoice',text)
        spec=dict(case_id=cid,action='analysis')
        task=self.task(spec)
        stub=prior.Stub(text,'ask')
        with patch.object(ws,'client_for',return_value=stub):
            result=ws.perform(task)
        self.assertEqual(result['outcome'],'ok')
        self.assertEqual(stub.sent,2)
        with ws.db.connect(raw=True) as conn:
            c=ws.service.current(conn,cid)
        self.assertEqual(c['acts'][0]['quote'],text)
        self.assertEqual(len(c['open_questions']),1)
        self.assertNotIn('synthetic-only',json.dumps(c))
        with self.assertRaises((ws.Refused,ws.cli.Stop)):self.box.quote(spec)
        follow=dict(case_id=cid,action='question',session='ui-test',documents=['thread'],
                    resume=None,question='Who asked about delivery?')
        task=self.task(follow)
        with patch.object(ws,'client_for',return_value=stub),patch('chat.ask_turn',return_value={'status':'HELD'}) as turn:
            out=ws.perform(task)
        # The legacy chat module opens a process-global connection on first import.
        import chat
        if chat.conn.info.dbname=='postgres' and chat.conn.info.host==str(self.harness.sock):
            chat.conn.close()
        self.assertEqual(out['outcome'],'HELD')
        self.assertEqual(turn.call_args.args[1],follow['question'])
        self.assertEqual(turn.call_args.kwargs['ledger_path'].name,load_source(self.root,cid)+'.jsonl')

    def test_bad_key_does_not_publish_or_discard_the_original(self):
        text='What changed yesterday?'
        cid=self.imported('Bad access',text)
        spec=dict(action='analysis',case_id=cid)
        task=self.task(spec)
        stub=prior.Stub(text,'ask')
        receipt=self.root/'cases'/cid/'receipts/conversation.json'
        original=receipt.read_bytes()
        with patch.object(stub,'count_tokens',side_effect=ValueError('no access')),patch.object(ws,'client_for',return_value=stub):
            with self.assertRaisesRegex(ws.Refused,'No model reading'):
                ws.perform(task)
        self.assertEqual(stub.sent,0)
        self.assertEqual(original,receipt.read_bytes())
        self.assertFalse((receipt.parent/'ui_allowance.json').exists())
        self.assertIn('token',self.box.quote(spec))

    def test_modified_receipts_block_paid_action(self):
        cid=self.imported('Amended','Did you accept the new date?')
        task=self.task(dict(case_id=cid,action='analysis'))
        p=self.root/'cases'/cid/'receipts/process_email.json'
        value=json.loads(p.read_text());value['proof_mismatches']=1
        p.write_text(json.dumps(value))
        with patch.object(ws,'client_for') as client,self.assertRaises((ws.Refused,ws.cli.Stop)):
            ws.perform(task)
        client.assert_not_called()

    def test_restricted_file_needs_confirmation(self):
        text='Do not read the attached plan until approval.'
        cid=self.imported('Access',text,[('plan.txt',b'Local file for review.','text/plain')])
        task=self.task(dict(case_id=cid,action='analysis'))
        with patch.object(ws,'client_for',return_value=prior.Stub(text,'inform')):
            self.assertEqual(ws.perform(task)['outcome'],'partial')
        with ws.db.connect(raw=True) as conn:
            c=ws.service.current(conn,cid)
        self.assertEqual(c['review']['status'],'pending')
        self.assertEqual(c['implied'],[])
        with self.assertRaises(ValueError):
            self.box.quote(dict(case_id=cid,action='question',session='ui-test',documents=['thread'],
                                resume=None,question='What is in the plan?'))

def load_source(root,cid):
    return json.loads((root/'cases'/cid/'receipts/process_email.json').read_text())['email']['sha256']


class Loopback(unittest.TestCase):
    """Run the real HTTP server and posted raw upload. No live provider is installed in this test."""
    def test_empty_catalog_import_and_confirmation_boundary(self):
        import http.client
        import secrets
        import socket
        import subprocess
        fixture=prior.fixtures.ProcessEmail
        fixture.setUpClass()
        self.addCleanup(fixture.tearDownClass)
        with tempfile.TemporaryDirectory(dir=fixture.root) as td:
            root=Path(td)
            for file in ('verify_case.py','conversation_cli.py','mail_workspace.py','app/run.sh'):
                (root/file).parent.mkdir(parents=True,exist_ok=True)
                shutil.copyfile(ws.ROOT/file,root/file)
            shutil.copytree(ws.ROOT/'app/pipeline',root/'app/pipeline',ignore=shutil.ignore_patterns('__pycache__'))
            # Importable only by workers in this temporary checkout. No SDK or network.
            (root/'anthropic.py').write_text('''from types import SimpleNamespace as S
import json
class Anthropic:
    def __init__(self,api_key,**kwargs):
        assert api_key=='synthetic-test-input'
        self.messages=self
    def __enter__(self):return self
    def __exit__(self,*args):pass
    def count_tokens(self,**kwargs):return S(input_tokens=120)
    def create(self,**kwargs):
        data=json.loads(kwargs['messages'][0]['content'][0]['text'])
        fields=kwargs['tools'][0]['input_schema'].get('properties',{})
        if 'roles' in fields:output=dict(roles=[])
        elif 'acts' in fields:
            output=dict(acts=[dict(kind='ask',quote='Where is the new file?',topic='file',
                entities=[],amounts=[],owner='',file='',implied='',scope_restriction='',
                polarity='none',restriction_present=False,applies_to='self')])
        else:
            # Unknown synthetic plan. The real graph must hold or clarify without fabricating an answer.
            output={}
        return S(usage=S(input_tokens=120,output_tokens=12),stop_reason='tool_use',
                 content=[S(type='tool_use',name='record',input=output)])
''')
            code=secrets.token_hex(24)
            with socket.socket() as sock:
                sock.bind(('127.0.0.1',0))
                port=sock.getsockname()[1]
            server=subprocess.Popen([sys.executable,'-B','app/pipeline/ui_server.py','--inbox',
                 '--run',str(root/'cases'),'--port',str(port)],cwd=root,
                 env={**fixture.env,'UI_TOKEN':code,'PY':sys.executable,'TOOLS_PY':sys.executable,
                      'PYTHONPATH':str(root/'app/pipeline')}, stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
            def request(path,body=None,headers=None,authenticated=True):
                c=http.client.HTTPConnection('127.0.0.1',port,timeout=30)
                auth={'X-Token':code} if authenticated else {}
                if isinstance(body,dict):
                    body=json.dumps(body).encode()
                    auth.update({'Content-Type':'application/json'})
                try:
                    c.request('POST' if body is not None else 'GET',path,body,headers={**auth,**(headers or {})})
                    r=c.getresponse()
                    data=r.read()
                    return r.status,(data.decode() if path=='/' else json.loads(data))
                finally:c.close()
            try:
                for attempt in range(120):
                    if server.poll() is not None:
                        self.fail(server.stderr.read().decode()[-650:])
                    try:
                        if request('/healthz')[0]==200:break
                    except OSError:pass
                    time.sleep(.2)
                code_,page=request('/')
                self.assertEqual(code_,200)
                self.assertIn('id="mail-approval"',page)
                self.assertIn('function inboxBoot()',page)
                self.assertNotIn('fonts.googleapis.com',page)
                self.assertEqual(request('/api/documents'),(200,{'documents':[]}))
                src=prior.fixtures.mail('Desktop rehearsal','Where is the new file?',[])
                headers={'Content-Type':'application/octet-stream','X-Mail-Format':'eml'}
                route='/api/mail/import'
                self.assertEqual(request(route,src,headers,False)[0],403)
                self.assertEqual(request(route,src,dict(headers,Origin='https://invalid.example'))[0],403)
                self.assertEqual(request(route,src,{**headers,'X-Forwarded-For':'127.0.0.1'})[0],403)
                status,job=request(route,src,headers)
                self.assertEqual(status,202,job)
                for _ in range(160):
                    _,info=request('/api/mail/jobs/'+job['job'])
                    if info['state']!='running':break
                    time.sleep(.25)
                self.assertEqual(info['state'],'done',info)
                cid=info['case_id']
                self.assertEqual(request('/api/documents')[1]['documents'][0]['case_id'],cid)
                selected='?case_id='+cid+'&document_id=thread'
                self.assertEqual(request('/api/conversation'+selected)[1]['status'],'held')
                self.assertEqual(request('/api/ask'+selected,{'question':'Bypass'})[0],403)
                status,quote=request('/api/mail/quote',dict(action='analysis',case_id=cid))
                self.assertEqual(status,200,quote)
                self.assertGreater(quote['estimate'],0)
                self.assertEqual(request('/api/mail/confirm',dict(approved=False,token=quote['token'],cents=25,key=''))[0],409)
                self.assertFalse((root/'cases'/cid/'receipts/ui_allowance.json').exists())
                def approve(q):
                    payload=dict(approved=True,token=q['token'],cents=25,key='synthetic-test-input')
                    status,accepted=request('/api/mail/confirm',payload)
                    self.assertEqual(status,202,accepted)
                    self.assertEqual(request('/api/mail/confirm',payload)[0],409)
                    for _ in range(240):
                        _,done=request('/api/mail/jobs/'+accepted['job'])
                        if done['state']!='running':break
                        time.sleep(.2)
                    self.assertEqual(done['state'],'done',done)
                    return done
                done=approve(quote)
                self.assertEqual(done['outcome'],'ok')
                status,record=request('/api/conversation'+selected)
                self.assertEqual(status,200)
                self.assertEqual(len(record['open_questions']),1)
                key=record['acts'][0]['message']
                status,source=request('/api/source'+selected+'&id='+key)
                self.assertEqual(status,200)
                self.assertIn('Where is the new file?',source['body'])
                follow=dict(action='question',case_id=cid,question='What is missing?',session='ui-verification',
                            documents=['thread'],resume=None)
                status,q=request('/api/mail/quote',follow)
                self.assertEqual(status,200,q)
                self.assertLess(q['remaining'],.20)
                done=approve(q)
                self.assertIn(done['outcome'],('HELD','CLARIFY','ABSTAINED','PARTIAL'))
                status,history=request('/api/history'+selected+'&session=ui-verification')
                self.assertEqual(status,200,history)
                self.assertEqual(history['turns'][0]['question'],follow['question'])
                for f in (root/'cases').rglob('*'):
                    if f.is_file():self.assertNotIn(b'synthetic-test-input',f.read_bytes(),str(f.relative_to(root)))
                from recon_msg import native_message
                status,job=request(route,native_message(),dict(headers,**{'X-Mail-Format':'msg'}))
                self.assertEqual(status,202,job)
                for _ in range(400):
                    _,info=request('/api/mail/jobs/'+job['job'])
                    if info['state']!='running':break
                    time.sleep(.25)
                self.assertEqual(info['state'],'done',info)
                self.assertNotEqual(info['case_id'],cid)
                self.assertEqual(request('/api/conversation'+selected)[1]['case_id'],cid)
            finally:
                server.terminate()
                server.wait(timeout=12)
                server.stderr.close()
