"""Real PostgreSQL + HTTP isolation tests; synthetic documents, no API clients.

Uses the existing disposable cluster harness, never the selected development DB.
"""
import hashlib
import importlib
import io
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import test_postgres_correctness as pgtests
from test_correctness import P, invoke, write, function
import documents


class DocumentIsolationTests(unittest.TestCase):
    setUpClass = classmethod(pgtests.PostgresTests.setUpClass.__func__)
    tearDownClass = classmethod(pgtests.PostgresTests.tearDownClass.__func__)
    stage = pgtests.PostgresTests.stage

    def setUp(self):
        from psycopg import sql
        os.environ.pop('PIPELINE_CASE_ID', None); os.environ.pop('PIPELINE_DOCUMENT_ID', None)
        self.conn.execute('SET search_path TO public, pg_catalog')
        if hasattr(self.conn, '_pipeline_document'): del self.conn._pipeline_document
        for (schema,) in self.conn.execute("SELECT nspname FROM pg_namespace WHERE nspname LIKE 'doc_%'").fetchall():
            self.conn.execute(sql.SQL('DROP SCHEMA {} CASCADE').format(sql.Identifier(schema)))
        self.conn.execute('DROP SCHEMA IF EXISTS pipeline_catalog CASCADE')
        pgtests.PostgresTests.setUp(self)
        # All new tests remain at a zero budget, including fake chat integration.
        os.environ['ANSWER_BUDGET_USD'] = '0'
        self.image(self.run, 'red')
        import fingerprint
        self.initial = fingerprint.compute(self.conn)
        self.adopted = documents.adopt(self.conn, 'case-a', 'report', 'Report A.pdf', self.run, 'Case A')
        self.doc_a = documents.resolve(self.conn, 'case-a', 'report')
        self.select(self.doc_a)

    def image(self, run, color):
        from PIL import Image
        image = Image.new('RGB', (100, 100), color)
        digest = hashlib.sha256(b'100x100:' + image.tobytes()).hexdigest()
        (run/'pages').mkdir(exist_ok=True)
        image.save(run/'pages/p001.png')
        (run/'manifest/pages.csv').write_text('page,status,rotation_applied,orientation_flag,px,upright_pixel_sha256\n'
                                             f'1,ok,0,clear,100x100,{digest}\n')

    def select(self, doc):
        documents.bind(self.conn, doc)
        documents.bind(self.tools.conn, doc)
        self.tools.CAST = '::public.vector'
        self.tools.CALCS.clear()
        os.environ['PIPELINE_RUN'] = doc['run_path']
        chat = sys.modules.get('chat')
        if chat: chat.conn = self.tools.conn

    def add(self, case_id='case-a', document_id='other', value='910'):
        run = self.root / (case_id + '-' + document_id + '-' + self.run.name)
        shutil.copytree(self.run, run)
        data = b'Synthetic attachment ' + value.encode()
        (run/'admitted/test.pdf').write_bytes(data)
        write(run/'receipts/a2_admission.json', {'admitted':[{'file':'test.pdf', 'sha256':hashlib.sha256(data).hexdigest()}]})
        thread = json.loads((run/'manifest/email_thread.json').read_text())
        thread[0]['body'] = 'Email only for ' + document_id
        write(run/'manifest/email_thread.json', thread)
        cells = [json.loads(l) for l in (run/'stageC/cells_labeled.jsonl').read_text().splitlines()]
        for cell in cells:
            for k in ('value','r1','r2','r3'):
                if cell.get(k) == '10': cell[k] = value
        (run/'stageC/cells_labeled.jsonl').write_text(''.join(json.dumps(c)+'\n' for c in cells))
        chunks = [json.loads(l) for l in (run/'stageC/chunks.jsonl').read_text().splitlines()]
        for chunk in chunks:
            chunk['text'] = chunk['text'].replace('10', value)
            if chunk['kind'] == 'email': chunk['text'] = thread[0]['body']
        (run/'stageC/chunks.jsonl').write_text(''.join(json.dumps(c)+'\n' for c in chunks))
        self.image(run, 'blue')
        self.stage('c2_store.py', '--run', run, '--chunks', run/'stageC', '--case-id', case_id,
                   '--document-id', document_id, '--document-name', f'{document_id}.pdf')
        return documents.resolve(self.conn, case_id, document_id)

    def test_plain_public_http_refused_before_listening(self):
        env=dict(os.environ,PIPELINE_DSN=self.dsn,DAILY_CAP_USD='1',ANSWER_BUDGET_USD='0',
                 UI_TOKEN='synthetic-test-placeholder')
        for name in ('UI_TLS_CERT','UI_TLS_KEY','ANTHROPIC_API_KEY','RUNPOD_API_KEY'):
            env.pop(name,None)
        result=subprocess.run([sys.executable,str(P/'ui_server.py'),'--run',str(self.run),
                               '--host','0.0.0.0','--port','0'],env=env,capture_output=True,text=True,timeout=20)
        self.assertNotEqual(result.returncode,0)
        self.assertIn('requires TLS',result.stderr)
        self.assertNotIn(env['UI_TOKEN'],result.stdout+result.stderr)

    def test_query_string_never_authenticates(self):
        with self.server() as request:
            for value in ('synthetic-test-token','%C3%A9'):
                for body in (None,{'question':'No paid question'}):
                    path=('/api/meta' if body is None else '/api/ask')+'?token='+value
                    self.assertEqual(request(path,body=body,token='')[0],403)
            self.assertEqual(request('/api/meta',token='é')[0],403)
            self.assertEqual(request('/api/meta',self.doc_a)[1]['questions'],[])

    def test_search_fusion_omits_unrelated_vectors_and_ranks_content(self):
        from answer_graph.retrieval import Corpus,Encoder
        from types import SimpleNamespace
        from unittest.mock import Mock
        from psycopg import sql
        c=Corpus.__new__(Corpus)
        c.conn=self.conn
        c.docs={'report':self.doc_a}
        c.rows={};c.stores={'report':Mock()};c.blocked=set()
        table=sql.Identifier(self.doc_a['schema_name'])
        # Use the production tsv definition in a private synthetic schema.
        with self.conn.transaction(force_rollback=True):
            self.conn.execute(sql.SQL('DELETE FROM {}.chunks').format(table))
            hits=[]
            for i in range(51):
                k='test'+str(i)
                text='Revenue 2024' if i==50 else 'What was the in the what the'
                self.conn.execute(sql.SQL('''INSERT INTO {}.chunks (chunk_id,text,kind) VALUES (%s,%s,'text_section')''').format(table),(k,text))
                sid='case-a/report::'+k
                c.rows[sid]=dict(source_id=sid,document_id='report',text=text,kind='text_section')
                hits.append((SimpleNamespace(id=k),.9))
            c.stores['report'].similarity_search_with_score_by_vector.return_value=hits
            with patch.object(Encoder,'embed_query',return_value=[0.0]*384):
                result=c.search('What was the revenue in 2024?')
                self.assertEqual([r['text'] for r in result],['Revenue 2024'])

    def test_adoption_preserves_every_corpus_row_and_local_id(self):
        import fingerprint
        self.assertTrue(self.adopted['unchanged'])
        self.assertEqual(self.initial, fingerprint.compute(self.conn))
        self.assertIsNone(self.conn.execute("SELECT to_regclass('public.chunks')").fetchone()[0])
        self.assertEqual(self.tools.lookup_cells('Alpha', column_contains='2025')['cells'][0]['document']['document_id'], 'report')
        with self.assertRaisesRegex(ValueError, 'one-time'):
            documents.adopt(self.conn, 'case-a', 'report', 'Report A.pdf', self.run)
        self.select(self.doc_a)
        self.assertEqual(self.initial, fingerprint.compute(self.conn))

    def test_ambiguous_or_invalid_selection_never_defaults_to_another_document(self):
        self.add()
        for case, doc in [(None,None), ('case-a',None), ('wrong','report'), ('case-a','missing'), (None,'report')]:
            with self.subTest(case=case,doc=doc), self.assertRaises(documents.SelectionRequired):
                documents.resolve(self.conn, case, doc)
        with self.assertRaises(ValueError): documents.resolve(self.conn, "x'; DROP TABLE chunks; --", 'report')
        self.assertEqual(documents.resolve(self.conn,'case-a','report'), self.doc_a)

    def test_colliding_page_cell_chunk_and_email_ids_remain_document_local(self):
        other = self.add()
        import fingerprint
        self.assertEqual(self.initial, fingerprint.compute(self.conn))
        original = self.tools.lookup_cells('Alpha', column_contains='2025')['cells'][0]
        self.assertEqual(original['value'], '10')
        self.select(other)
        second = self.tools.lookup_cells('Alpha', column_contains='2025')['cells'][0]
        self.assertEqual(second['cell_id'], original['cell_id'])
        self.assertEqual(second['page'], original['page'])
        self.assertEqual(second['value'], '910')
        self.assertEqual(self.tools.get_email_thread()['messages'][0]['body'], 'Email only for other')
        for result in (self.tools.read(page=1), self.tools.search('Alpha')):
            self.assertEqual(result['document']['document_id'], 'other')
            rows = result.get('chunks', result.get('results'))
            self.assertTrue(rows)
            self.assertTrue(all(r['document']['document_id'] == 'other' for r in rows))
            self.assertTrue(any('910' in r['text'] for r in rows))
        self.select(self.doc_a)
        self.assertEqual(self.tools.lookup_cells('Alpha', column_contains='2025')['cells'][0]['value'], '10')
        self.assertEqual(self.tools.get_email_thread()['messages'][0]['body'], 'Synthetic email')
        self.assertNotIn('910', json.dumps(self.tools.read(page=1)))

    def test_same_document_id_in_different_cases_is_separate(self):
        other = self.add('case-b','report')
        self.assertNotEqual(other['schema_name'], self.doc_a['schema_name'])
        self.select(other)
        self.assertEqual(self.tools.lookup_cells('Alpha', column_contains='2025')['cells'][0]['value'], '910')
        self.assertEqual(self.tools.read(page=1)['document']['case_id'], 'case-b')

    def test_changed_document_rejected_atomically_and_other_document_unchanged(self):
        import fingerprint
        other = self.add()
        before = fingerprint.compute(self.conn)
        path = Path(other['run_path'])/'stageC/cells_labeled.jsonl'
        path.write_text(path.read_text().replace('910','911'))
        result = self.stage('c2_store.py', '--run', other['run_path'], '--chunks', path.parent,
                            '--case-id','case-a','--document-id','other','--document-name','other.pdf',success=False)
        self.assertIn('different input or extraction', result.stderr)
        self.assertEqual(before, fingerprint.compute(self.conn))
        self.select(other)
        self.assertEqual(self.tools.lookup_cells('Alpha', column_contains='2025')['cells'][0]['value'],'910')

    def test_scoped_storage_verification_and_repeat(self):
        other = self.add()
        for doc in (self.doc_a, other):
            with patch.dict(os.environ, PIPELINE_CASE_ID=doc['case_id'], PIPELINE_DOCUMENT_ID=doc['document_id']):
                self.stage('c2_verify.py','--run',doc['run_path'],'--chunks',Path(doc['run_path'])/'stageC')
                receipt=json.loads((Path(doc['run_path'])/'receipts/c2_verify.json').read_text())
                self.assertEqual(receipt['status'],'ok')
                self.assertEqual(receipt['document']['document_id'],doc['document_id'])
                self.stage('c2_store.py','--run',doc['run_path'],'--chunks',Path(doc['run_path'])/'stageC')

    def test_verifier_and_calculator_cannot_validate_other_document_value(self):
        other = self.add()
        self.conn.execute("UPDATE cells SET unit='GBP million' WHERE cell_id=%s",(self.cell,))
        statement='Alpha was 910.'
        answer={'answer':statement,'claims':[{'statement':statement,'value':'910','kind':'reported','sources':[self.cell]}]}
        self.assertFalse(self.ask.verify(answer)[0])
        self.assertEqual(self.tools.calculate('a',{'a':self.cell})['result'],'10')
        self.select(other)
        self.assertTrue(self.ask.verify(answer)[0])
        self.conn.execute("UPDATE cells SET unit='GBP million' WHERE cell_id=%s",(self.cell,))
        self.assertEqual(self.tools.calculate('a',{'a':self.cell})['result'],'910')

    def test_missing_table_cannot_fall_back_to_public_data(self):
        self.conn.execute('CREATE TABLE public.cells (cell_id text, value text)')
        self.conn.execute("INSERT INTO public.cells VALUES ('secret','OTHER DOCUMENT')")
        self.conn.execute('DROP TABLE cells')
        with self.assertRaisesRegex(ValueError,'incomplete'): documents.bind(self.conn,self.doc_a)
        with self.assertRaises(Exception): self.tools.lookup_cells('')

    def test_overlapping_case_requests_and_one_use_clarification(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        from case_session import selected_request
        chat=importlib.import_module('chat')
        other=self.add('case-b','report')
        self.select(self.doc_a)
        before=os.environ['PIPELINE_RUN']
        started=Barrier(2,timeout=10)
        checkpoints=[]
        def fake(question,connection,ledger_path,continuation=None,**opts):
            case=documents.current(connection)['case_id']
            if continuation is None:
                started.wait()
                return dict(status='CLARIFY',question=question,checkpoint_id='pending-'+case,
                            answer=dict(clarify='Which year?',claims=[]),ledger=str(ledger_path))
            checkpoints.append(continuation['checkpoint'])
            return dict(status='VERIFIED',question=question,answer=dict(answer=case,claims=[]))
        def ask(case,rid='initial'):
            with selected_request(dict(case_id=[case],document_id=['report']),self.run,None) as (active,ledger):
                return chat.ask_turn('same','Revenue?' if rid=='initial' else '2026',rid,
                    resume_request_id=None if rid=='initial' else 'initial',connection=active,ledger_path=ledger)
        with patch.object(self.ask,'answer',side_effect=fake),ThreadPoolExecutor(2) as pool:
            a,b=pool.map(ask,['case-a','case-b'])
            self.assertNotEqual(a['ledger'],b['ledger'])
            self.assertNotEqual(a['checkpoint_id'],b['checkpoint_id'])
            results=[pool.submit(ask,'case-a',rid) for rid in ('first','second')]
            self.assertEqual(sum(f.exception() is None for f in results),1)
            self.assertIsInstance(next(f.exception() for f in results if f.exception()),ValueError)
            self.assertEqual(ask('case-b','first')['answer']['answer'],'case-b')
            self.assertCountEqual(checkpoints,['pending-case-a','pending-case-b'])
        self.assertEqual(before,os.environ['PIPELINE_RUN'])
        self.assertEqual(documents.current(chat.conn),self.doc_a)

    def test_chat_context_and_replay_are_isolated_at_zero_api_budget(self):
        other=self.add();chat=importlib.import_module('chat')
        def fake_answer(question, **kwargs):
            doc=documents.current(chat.conn)
            return {'question':question,'status':'HELD','answer':{'answer':doc['document_name'],'claims':[]},
                    'document':documents.public_info(doc)}
        with patch.object(self.ask,'answer',side_effect=fake_answer) as fake:
            a=chat.ask_turn('same-session','same question','same-request')
            self.assertEqual(a['context_turns'],0)
            self.select(other)
            self.assertEqual(chat.history('same-session'),[])
            b=chat.ask_turn('same-session','same question','same-request')
            self.assertFalse(b.get('replayed',False));self.assertEqual(b['context_turns'],0)
            self.assertNotEqual(a['document'],b['document'])
            self.select(self.doc_a)
            replay=chat.ask_turn('same-session','same question','same-request')
            self.assertTrue(replay['replayed']);self.assertEqual(replay['document'],a['document'])
            self.assertEqual(fake.call_count,2)
            follow=chat.ask_turn('same-session','follow up','next-request')
            self.assertEqual(follow['context_turns'],1)
            self.assertEqual(fake.call_args.kwargs['context'][0]['answer'],'Report A.pdf')
            self.select(other)
            follow=chat.ask_turn('same-session','follow up','next-request')
            self.assertEqual(follow['context_turns'],1)
            self.assertEqual(fake.call_args.kwargs['context'][0]['answer'],'other.pdf')
        self.assertEqual(os.environ['ANSWER_BUDGET_USD'],'0')

    def test_first_document_can_be_registered_in_an_empty_database(self):
        from psycopg import sql
        name='empty_document_test'
        self.conn.execute(sql.SQL('CREATE DATABASE {}').format(sql.Identifier(name)))
        try:
            run=self.root/('empty-'+self.run.name);shutil.copytree(self.run,run)
            result=invoke('c2_store.py','--run',run,'--chunks',run/'stageC',
                          '--case-id','new-case','--document-id','first','--document-name','First report',
                          env={'PIPELINE_DSN':self.dsn.replace('dbname=postgres','dbname='+name),'EMBED_BACKEND':'hash'})
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertEqual(json.loads((run/'stageC/store_receipt.json').read_text())['document']['document_id'],'first')
        finally: self.conn.execute(sql.SQL('DROP DATABASE {}').format(sql.Identifier(name)))

    def test_failed_adoption_rolls_back_tables_catalog_and_connection_identity(self):
        import fingerprint
        import psycopg
        from psycopg import sql
        name='rollback_document_test'
        self.conn.execute(sql.SQL('CREATE DATABASE {}').format(sql.Identifier(name)))
        dsn=self.dsn.replace('dbname=postgres','dbname='+name)
        try:
            result=invoke('c2_store.py','--run',self.run,'--chunks',self.run/'stageC',
                          env={'PIPELINE_DSN':dsn,'EMBED_BACKEND':'hash'})
            self.assertEqual(result.returncode,0,result.stderr)
            with psycopg.connect(dsn,autocommit=True) as conn:
                before=fingerprint.compute(conn)
                with patch.object(fingerprint,'compute',side_effect=[before,{}]):
                    with self.assertRaisesRegex(ValueError,'transaction rolled back'):
                        documents.adopt(conn,'case-a','report','Report',self.run)
                self.assertFalse(documents.exists(conn))
                self.assertIsNone(documents.current(conn))
                self.assertEqual(fingerprint.compute(conn),before)
        finally: self.conn.execute(sql.SQL('DROP DATABASE {}').format(sql.Identifier(name)))

    def test_daily_cap_counts_all_documents(self):
        other=self.add()
        for doc,tokens in ((self.doc_a,100),(other,200)):
            self.select(doc)
            self.conn.execute('INSERT INTO chat_turns (request_id,session_id,turn_no,question,record) VALUES (%s,%s,1,%s,%s)',
                              ('same','same','synthetic',json.dumps({'usage':{'in':tokens,'out':tokens}})))
        spent=function('spent_today','ui_server.py',{'conn':self.conn,'documents':documents})
        self.assertAlmostEqual(spent(),300*24/1e6)

    def test_zero_budget_blocks_before_client_or_token_discovery(self):
        with patch.dict(sys.modules, {'anthropic': None}):
            with self.assertRaisesRegex(RuntimeError,'approved ANSWER_BUDGET_USD'):
                self.ask.answer('What was revenue?')
        self.assertFalse((self.run/'logs/answer_budget.jsonl').exists())

    @contextmanager
    def server(self):
        with socket.socket() as sock:
            sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
        env={**os.environ,'PIPELINE_DSN':self.dsn,'ANSWER_BUDGET_USD':'0','UI_TOKEN':'synthetic-test-token','HIDE_TOKEN':'1',
             'PIPELINE_UPLOAD_ROOT':str(self.root/'uploads')}
        env.pop('ANTHROPIC_API_KEY',None)
        process=subprocess.Popen([sys.executable,str(P/'ui_server.py'),'--run',str(self.run),'--port',str(port)],env=env,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
        base=f'http://127.0.0.1:{port}'
        try:
            for _ in range(100):
                if process.poll() is not None: self.fail(process.communicate()[1].decode())
                try:
                    with urlopen(base+'/healthz',timeout=.2): break
                except OSError: time.sleep(.05)
            else: self.fail('synthetic UI did not start')
            def request(path, doc=None, body=None, token='synthetic-test-token'):
                if doc: path += ('&' if '?' in path else '?')+'case_id='+doc['case_id']+'&document_id='+doc['document_id']
                req=Request(base+path, data=json.dumps(body).encode() if body is not None else None,
                            headers={'X-Token':token,'Content-Type':'application/json'})
                try: response=urlopen(req,timeout=10)
                except HTTPError as error: response=error
                with response:
                    data=response.read()
                    return response.status, data if response.headers.get_content_type()=='image/jpeg' else json.loads(data)
            yield request
        finally:
            process.terminate()
            try: process.communicate(timeout=10)
            except subprocess.TimeoutExpired: process.kill();process.communicate()

    def test_http_sources_images_ambiguity_and_zero_budget(self):
        from PIL import Image
        other=self.add()
        with self.server() as request:
            code,body=request('/api/documents');self.assertEqual(code,200);self.assertEqual(len(body['documents']),2)
            self.assertNotIn('run_path',json.dumps(body))
            for path in ('/api/source?id='+self.cell,'/page/1.jpg','/api/history?session=s'):
                self.assertEqual(request(path)[0],409)
            self.assertEqual(request('/api/ask',body={'question':'revenue?'})[0],409)
            self.assertEqual(request('/api/source?id='+self.cell,{'case_id':'case-b','document_id':'other'})[0],409)
            for doc,value,color in ((self.doc_a,'10',0),(other,'910',2),(self.doc_a,'10',0)):
                status,source=request('/api/source?id='+self.cell,doc)
                self.assertEqual(status,200);self.assertEqual(source['value'],value)
                self.assertEqual(source['document']['document_id'],doc['document_id'])
                status,jpeg=request('/page/1.jpg',doc);self.assertEqual(status,200)
                pixel=Image.open(io.BytesIO(jpeg)).getpixel((5,5));self.assertGreater(pixel[color],240)
            status,answer=request('/api/ask',self.doc_a,{'question':'revenue?'})
            self.assertEqual(status,500);self.assertIn('approved ANSWER_BUDGET_USD',answer['error'])
            # Opposite selections in concurrent requests must not swap source values.
            with ThreadPoolExecutor(max_workers=4) as pool:
                docs=[self.doc_a,other]*8
                results=list(pool.map(lambda d:request('/api/source?id='+self.cell,d),docs))
            for doc,(status,result) in zip(docs,results):
                self.assertEqual(status,200)
                self.assertEqual(result['value'],'10' if doc==self.doc_a else '910')


if __name__ == '__main__': unittest.main()
