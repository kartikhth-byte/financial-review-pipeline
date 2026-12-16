"""Integration tests against a disposable local PostgreSQL cluster, never PIPELINE_DSN.
PG_TEST_BIN may name the PostgreSQL 16 bin directory. pgvector must be installed.
No model service is called; the only client is scripted below.
"""
import importlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import patch
import uuid
from decimal import Decimal

from test_correctness import P, fixture, invoke, write


class Response:
    def __init__(self, blocks, stop_reason='tool_use'):
        self.content=blocks;self.stop_reason=stop_reason
        self.usage=types.SimpleNamespace(input_tokens=10, output_tokens=10)
    def model_dump_json(self):return json.dumps({'scripted':True,'stop_reason':self.stop_reason})


class Scripted:
    def __init__(self, submit, stop_reason='tool_use'):self.submit=submit;self.stop_reason=stop_reason;self.calls=0;self.seen=[]
    @property
    def messages(self):return self
    def count_tokens(self,**kwargs):return types.SimpleNamespace(input_tokens=10)
    def create(self,**kwargs):
        self.calls+=1;self.seen.append(kwargs['messages'][0]['content'])
        return Response([types.SimpleNamespace(type='tool_use',id='t',name='submit_answer',input=self.submit)],self.stop_reason)


class PostgresTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bin=Path(os.environ.get('PG_TEST_BIN','/opt/homebrew/opt/postgresql@16/bin'))
        if not (cls.bin/'initdb').exists(): raise unittest.SkipTest('Set PG_TEST_BIN to installed PostgreSQL with pgvector')
        cls.tmp=tempfile.TemporaryDirectory(prefix='pipeline_regression_',dir='/tmp');cls.root=Path(cls.tmp.name)
        cls.data=cls.root/'pg';cls.sock=cls.root/'sock';cls.sock.mkdir()
        def command(*args):
            r=subprocess.run(list(map(str,args)),capture_output=True,text=True,timeout=40,env={**os.environ,'LC_ALL':'C'})
            if r.returncode:raise RuntimeError(r.stdout+r.stderr)
        cls.command=staticmethod(command)
        port=49152+(cls.root.stat().st_ino%16000)
        command(cls.bin/'initdb','-D',cls.data,'-A','trust','-U','postgres','-E','UTF8','--no-locale')
        command(cls.bin/'pg_ctl','-D',cls.data,'-l',cls.root/'pg.log','-o',f"-k {cls.sock} -p {port} -c listen_addresses=''",'-w','start')
        import psycopg
        cls.dsn=f'host={cls.sock} port={port} user=postgres dbname=postgres'
        cls.conn=psycopg.connect(cls.dsn,autocommit=True,prepare_threshold=None)
        # Modules may have been imported before the disposable cluster existed.
        # A new fixture must not retain the previous cluster's connection string.
        for module in ('db','embed','fingerprint'):
            sys.modules.pop(module,None)
        cls.oldenv=dict(os.environ)
        os.environ.update(PIPELINE_DSN=cls.dsn,EMBED_BACKEND='hash',EMBED_DIM='384',ANSWER_BUDGET_USD='1')
        os.environ.pop('ANTHROPIC_API_KEY',None)
        # Never inherit an operator's selected case or ledger. All scripted
        # usage and records belong only to the disposable synthetic runs.
        for key in ('PIPELINE_CASE_ID','PIPELINE_DOCUMENT_ID','PIPELINE_DOCUMENT_IDS','ANSWER_LEDGER'):
            os.environ.pop(key,None)

    @classmethod
    def tearDownClass(cls):
        for module in ('tools','chat'):
            m=sys.modules.pop(module,None)
            if m:
                try:m.conn.close()
                except Exception:pass
        for module in ('db','ask','embed','fingerprint'):sys.modules.pop(module,None)
        cls.conn.close();cls.command(cls.bin/'pg_ctl','-D',cls.data,'-m','fast','-w','stop')
        os.environ.clear();os.environ.update(cls.oldenv);cls.tmp.cleanup()

    def setUp(self):
        self.conn.execute('DROP SCHEMA public CASCADE');self.conn.execute('CREATE SCHEMA public')
        self.run=self.root/uuid.uuid4().hex;fixture(self.run)
        (self.run/'input').mkdir();(self.run/'admitted').mkdir();(self.run/'logs').mkdir()
        (self.run/'input/test.eml').write_bytes(b'Synthetic email');(self.run/'admitted/test.pdf').write_bytes(b'Synthetic attachment')
        import hashlib
        write(self.run/'receipts/a1_intake.json',{'input':{'file':'test.eml','sha256':hashlib.sha256(b'Synthetic email').hexdigest()}})
        write(self.run/'receipts/a2_admission.json',{'admitted':[{'file':'test.pdf','sha256':hashlib.sha256(b'Synthetic attachment').hexdigest()}]})
        write(self.run/'manifest/email_thread.json',[{'msg_key':'M1','message_id':'<synthetic>','sent':'2026-12-14T12:00:00+05:30','from':'a@example.invalid','to':'b@example.invalid','subject':'Test','body':'Synthetic email','is_latest':True,'chronological_order':1}])
        self.stage('b1_reconcile.py','--run',self.run,'--out',self.run/'stageB')
        self.stage('c1_label_chunk.py','--run',self.run,'--recon',self.run/'stageB','--out',self.run/'stageC')
        self.stage('c2_store.py','--run',self.run,'--chunks',self.run/'stageC')
        os.environ['PIPELINE_RUN']=str(self.run)
        for name in ('tools','ask','chat'):
            m=sys.modules.pop(name,None)
            if m and name=='tools':m.conn.close()
        self.tools=importlib.import_module('tools');self.ask=importlib.import_module('ask')
        self.cell=self.conn.execute("SELECT cell_id FROM cells WHERE value='10'").fetchone()[0]

    def stage(self, script,*args,success=True):
        r=invoke(script,*args,env={'PIPELINE_DSN':self.dsn,'EMBED_BACKEND':'hash'})
        if success:self.assertEqual(r.returncode,0,r.stdout+r.stderr)
        else:self.assertNotEqual(r.returncode,0,r.stdout+r.stderr)
        return r

    def submission(self,value='10'):
        statement=f'The balance is {value}.'
        return {'answer':statement,'claims':[{'statement':statement,'kind':'reported','value':value,'sources':[self.cell]}],'abstained':False}

    def test_store_verify_and_repeat_are_identical(self):
        import fingerprint
        before=fingerprint.compute(self.conn)
        self.stage('c2_store.py','--run',self.run,'--chunks',self.run/'stageC')
        self.assertEqual(before,fingerprint.compute(self.conn))
        self.stage('c2_verify.py','--run',self.run,'--chunks',self.run/'stageC')
        rc=json.loads((self.run/'receipts/c2_verify.json').read_text());self.assertEqual(rc['status'],'ok')
        self.assertEqual(set(rc['record_checks']),{'chunks','cells','messages','pages'})

    def test_different_input_rejected_without_mutation(self):
        import fingerprint
        before=fingerprint.compute(self.conn)
        path=self.run/'manifest/email_thread.json';data=json.loads(path.read_text());data[0]['subject']='Different case';write(path,data)
        r=self.stage('c2_store.py','--run',self.run,'--chunks',self.run/'stageC',success=False)
        self.assertIn('different input or extraction',r.stderr);self.assertEqual(before,fingerprint.compute(self.conn))

    def test_verify_detects_deleted_rows_and_modified_cells(self):
        mutations=['DELETE FROM cells','DELETE FROM messages','DELETE FROM pages',"UPDATE cells SET value='999'", "UPDATE chunks SET metadata='{}'::jsonb",'UPDATE sources SET content=decode(\'ff\',\'hex\')']
        for sql in mutations:
            with self.subTest(sql=sql):
                self.conn.execute(sql)
                self.stage('c2_verify.py','--run',self.run,'--chunks',self.run/'stageC',success=False)
                # Restore only this disposable database from synthetic fixture, not a recorded run.
                self.conn.execute('DROP SCHEMA public CASCADE');self.conn.execute('CREATE SCHEMA public')
                self.stage('c2_store.py','--run',self.run,'--chunks',self.run/'stageC')

    def test_calculator_rejects_unresolved_literals_and_additive_constants(self):
        with self.assertRaisesRegex(ValueError,'unsupported unit conversion'):self.tools.calculate('a*1000',{'a':self.cell})
        self.conn.execute("UPDATE cells SET unit='GBP million' WHERE cell_id=%s",(self.cell,))
        result=self.tools.calculate('a*1000',{'a':self.cell});self.assertTrue(result['source_checked']);self.assertEqual(result['result'],'10000');self.assertEqual(result['unit'],'GBP thousand')
        with self.assertRaisesRegex(ValueError,'unsupported unit conversion'):self.tools.calculate('a*100',{'a':self.cell})
        for expression,inputs in [('a',{'a':'999'}),('a+100',{'a':self.cell}),('100',{'a':self.cell}),('a+b',{'a':self.cell})]:
            with self.assertRaises(ValueError):self.tools.calculate(expression,inputs)
        self.conn.execute("UPDATE cells SET verification='UNRESOLVED+arithmetic' WHERE cell_id=%s",(self.cell,))
        with self.assertRaisesRegex(ValueError,'unresolved'):self.tools.calculate('a*100',{'a':self.cell})

    def test_pagination_and_search_model_guard(self):
        first=self.tools.lookup_cells('',limit=1);self.assertTrue(first['has_more']);self.assertEqual(first['next_offset'],1)
        second=self.tools.lookup_cells('',limit=1,offset=1);self.assertNotEqual(first['cells'][0]['cell_id'],second['cells'][0]['cell_id'])
        page=self.tools.read(page=1,max_chunks=1);self.assertTrue(page['has_more'])
        chunk=self.tools.read(chunk_id=page['chunks'][0]['chunk_id'],text_limit=10);self.assertTrue(chunk['chunks'][0]['text_truncated'])
        self.conn.execute("UPDATE chunks SET embed_model='different'")
        with self.assertRaisesRegex(ValueError,'embedding model'):self.tools.search('balance')

    def test_cross_page_chunk_is_retrievable_from_second_page(self):
        cid=self.conn.execute('SELECT chunk_id FROM chunks LIMIT 1').fetchone()[0]
        self.conn.execute("UPDATE chunks SET metadata=jsonb_set(metadata,'{pages}','[1,2]'::jsonb) WHERE chunk_id=%s",(cid,))
        result=self.tools.read(page=2)
        self.assertIn(cid,[r['chunk_id'] for r in result['chunks']])

    def test_answer_truncation_and_abstention(self):
        r=self.ask.answer('balance?',client=Scripted(self.submission(),stop_reason='max_tokens'));self.assertEqual(r['status'],'HELD');self.assertIn('truncated',r['reason'])
        r=self.ask.answer('unknown?',client=Scripted({'answer':'Unknown','claims':[],'abstained':True}));self.assertEqual(r['status'],'ABSTAINED')
        r=self.ask.answer('balance?',client=Scripted(self.submission()));self.assertEqual(r['status'],'VERIFIED',r)

    def test_failed_submission_gets_one_source_checked_correction(self):
        bad=self.submission('999');good=self.submission();outer=self
        class Correcting(Scripted):
            def create(self,**kwargs):
                self.submit=bad if not self.calls else good
                if self.calls:
                    feedback=json.loads(kwargs['messages'][-1]['content'][0]['content'])
                    outer.assertEqual(feedback['error'],'answer_verification_failed')
                    outer.assertTrue(feedback['checks'])
                return super().create(**kwargs)
        client=Correcting(bad);r=self.ask.answer('balance?',client=client)
        self.assertEqual(r['status'],'VERIFIED',r);self.assertEqual(client.calls,2)
        self.assertEqual(r['rejected_submissions'][0]['submission'],bad)
        self.assertEqual(bad['claims'][0]['value'],'999')
        self.assertEqual(len(r['attempt_paths']),2)

    def test_submission_repair_is_bounded_and_optional(self):
        client=Scripted(self.submission('999'));r=self.ask.answer('wrong?',client=client)
        self.assertEqual(r['status'],'HELD');self.assertEqual(client.calls,2)
        with patch.dict(os.environ,{'ANSWER_MAX_REPAIRS':'0'}):
            client=Scripted(self.submission('999'));r=self.ask.answer('no repair?',client=client)
            self.assertEqual(r['status'],'HELD');self.assertEqual(client.calls,1)
        with patch.object(self.ask,'MAX_STEPS',1):
            client=Scripted(self.submission('999'));r=self.ask.answer('one step?',client=client)
            self.assertEqual(r['status'],'HELD');self.assertEqual(client.calls,1)

    def test_submission_repair_cannot_exceed_budget(self):
        with patch.dict(os.environ,{'ANSWER_BUDGET_USD':'0.0803'}):
            client=Scripted(self.submission('999'));r=self.ask.answer('limited?',client=client)
        self.assertEqual(client.calls,1);self.assertEqual(r['reason'],'budget_stop')
        self.assertEqual(len(r['rejected_submissions']),1)

    def test_rounding_is_decimal_source_bound_and_keeps_units(self):
        self.conn.execute("UPDATE cells SET value='28873', unit='GBP million' WHERE cell_id=%s",(self.cell,))
        display=self.tools.calculate('round(a/1000,1)',{'a':self.cell})
        self.assertEqual(display['result'],'28.9');self.assertEqual(display['unit'],'GBP billion')
        delta=self.tools.calculate('round(a/1000,1)*1000-a',{'a':self.cell})
        self.assertEqual(Decimal(delta['result']),Decimal(27));self.assertEqual(delta['unit'],'GBP million')
        self.conn.execute("UPDATE cells SET value='1.25' WHERE cell_id=%s",(self.cell,))
        self.assertEqual(self.tools.calculate('round(a,1)',{'a':self.cell})['result'],'1.3')
        for expression in ['round(999,1)+a','round(a,7)','round(a,True)','round(a+1,1)','abs(a)','round(a,1,2)']:
            with self.subTest(expression=expression),self.assertRaises(ValueError):self.tools.calculate(expression,{'a':self.cell})

    def test_chat_context_replay_and_real_corpus_change(self):
        chat=importlib.import_module('chat');session=uuid.uuid4().hex
        first=chat.ask_turn(session,'balance?','one',client=Scripted(self.submission()));self.assertEqual(first['status'],'VERIFIED')
        second_client=Scripted(self.submission());second=chat.ask_turn(session,'again?','two',client=second_client)
        self.assertEqual(second['context_turns'],1);self.assertIn('Turn 1 question',second_client.seen[0])
        replay_client=Scripted({});replay=chat.ask_turn(session,'again?','two',client=replay_client)
        self.assertTrue(replay['replayed']);self.assertEqual(replay_client.calls,0)
        self.conn.execute("UPDATE cells SET verification='single_reader' WHERE cell_id=%s",(self.cell,))
        third=chat.ask_turn(session,'after change?','three',client=Scripted(self.submission()))
        self.assertEqual(third['context_turns'],0);self.assertEqual(third['context_dropped_changed_data'],2)
        with self.assertRaises(ValueError):chat.ask_turn(session,'different question','one',client=Scripted({}))

    def test_fingerprint_covers_vectors_status_and_source_bytes(self):
        import fingerprint
        initial=fingerprint.compute(self.conn)
        self.conn.execute("UPDATE cells SET verification='single_reader'")
        self.assertNotEqual(initial['cells'],fingerprint.compute(self.conn)['cells'])
        self.conn.execute('UPDATE chunks SET embedding=%s::vector', ([1.0]+[0.0]*383,))
        self.assertNotEqual(initial['chunks'],fingerprint.compute(self.conn)['chunks'])
        self.conn.execute("UPDATE sources SET content=decode('ff','hex')")
        self.assertNotEqual(initial['sources'],fingerprint.compute(self.conn)['sources'])


    def test_calculated_units_and_mixed_units(self):
        self.conn.execute("UPDATE cells SET unit='GBP million' WHERE cell_id=%s",(self.cell,))
        other=self.conn.execute('SELECT cell_id FROM cells WHERE cell_id<>%s LIMIT 1',(self.cell,)).fetchone()[0]
        self.conn.execute("UPDATE cells SET unit='GBP million', verification='two_readers', value='20' WHERE cell_id=%s",(other,))
        calc=self.tools.calculate('a/b*100',{'a':self.cell,'b':other});self.assertEqual(calc['unit'],'percent')
        self.assertEqual(calc['result_2dp'],'50.00');self.assertEqual(calc['display_decimal_places'],2)
        for expression in ('round(a/b*100,1)','round(a/b,1)*100'):
            with self.assertRaisesRegex(ValueError,'full precision'):self.tools.calculate(expression,{'a':self.cell,'b':other})
        converted=self.tools.calculate('a/1000',{'a':self.cell});self.assertEqual(converted['unit'],'GBP billion')
        self.conn.execute("UPDATE cells SET unit='GBP thousand' WHERE cell_id=%s",(other,))
        with self.assertRaisesRegex(ValueError,'different units'):self.tools.calculate('a+b',{'a':self.cell,'b':other})

    def test_percentage_precision_feedback_uses_actual_calculator_result(self):
        other=self.conn.execute('SELECT cell_id FROM cells WHERE cell_id<>%s LIMIT 1',(self.cell,)).fetchone()[0]
        for cid,value in [(self.cell,'7015'),(other,'3483')]:
            self.conn.execute("UPDATE cells SET value=%s, unit='GBP million', verification='two_readers' WHERE cell_id=%s",(value,cid))
        outer=self
        class Correcting(Scripted):
            def create(self,**kwargs):
                self.calls+=1
                if self.calls==1:
                    block=types.SimpleNamespace(type='tool_use',id='calculate',name='calculate',input={'expression':'(a-b)/b*100','inputs':{'a':outer.cell,'b':other}})
                else:
                    if self.calls==3:
                        feedback=json.loads(kwargs['messages'][-1]['content'][0]['content'])
                        outer.assertIn('101.41%',json.dumps(feedback))
                    value='101.4' if self.calls==2 else '101.41'
                    statement=f'Cash increased by {value}%.'
                    submission={'answer':statement,'claims':[{'statement':statement,'value':value,'kind':'calculated','unit':'percent','sources':['calc1']}],'abstained':False}
                    block=types.SimpleNamespace(type='tool_use',id='submit'+str(self.calls),name='submit_answer',input=submission)
                return Response([block])
        client=Correcting({});result=self.ask.answer('Percentage cash change?',client=client)
        self.assertEqual(result['status'],'VERIFIED',result);self.assertEqual(client.calls,3)
        self.assertEqual(len(result['rejected_submissions']),1)
        self.assertEqual(result['answer']['claims'][0]['value'],'101.41')
        self.assertEqual(result['calculations'][0]['result_2dp'],'101.41')

    def test_verify_rejects_wrong_embedding_model(self):
        self.conn.execute("UPDATE chunks SET embed_model='wrong'")
        self.stage('c2_verify.py','--run',self.run,'--chunks',self.run/'stageC',success=False)
        self.assertTrue(json.loads((self.run/'receipts/c2_verify.json').read_text())['invalid_embeddings'])

    def test_contact_answer_uses_read_page_inventory_and_literal_value(self):
        self.conn.execute('INSERT INTO pages (page) VALUES (2), (3)')
        cid=self.conn.execute("SELECT chunk_id FROM chunks WHERE kind='text_section' LIMIT 1").fetchone()[0]
        self.conn.execute("UPDATE chunks SET page=3, text='Contact finance@example.com.', metadata=%s::jsonb WHERE chunk_id=%s",
                          (json.dumps({'verification':'two_readers','pages':[3]}),cid))
        outer=self
        class ContactReader(Scripted):
            def create(self,**kwargs):
                self.calls+=1
                if self.calls==1:
                    block=types.SimpleNamespace(type='tool_use',id='read_contact',name='read',input={'page':'last'})
                else:
                    result=json.loads(kwargs['messages'][-1]['content'][0]['content'])
                    outer.assertEqual(result['total_physical_pages'],3)
                    outer.assertEqual(result['physical_page'],3)
                    source=next(c for c in result['chunks'] if c['chunk_id']==cid)
                    outer.assertIn('finance@example.com',source['text'])
                    statement='Contact on physical PDF page 3 (of 3): finance@example.com.'
                    submission={'answer':statement,'claims':[{'statement':statement,'kind':'reported','value':'finance@example.com','unit':None,'sources':[cid]}],'abstained':False}
                    block=types.SimpleNamespace(type='tool_use',id='submit_contact',name='submit_answer',input=submission)
                return Response([block])
        client=ContactReader({});result=self.ask.answer('What is the contact email on the last page?',client=client)
        self.assertEqual(result['status'],'VERIFIED',result)
        self.assertEqual(client.calls,2)
        self.assertFalse(result['rejected_submissions'])
        # Deleting an interior page must fail closed even though max(page) is unchanged.
        self.conn.execute('DELETE FROM pages WHERE page=2')
        self.assertFalse(self.ask.verify(result['answer'])[0])

if __name__=='__main__':unittest.main()
