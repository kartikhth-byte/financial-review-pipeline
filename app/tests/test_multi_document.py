"""Multi-report comparison against disposable PostgreSQL; no paid API calls."""
import importlib
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
import test_document_isolation as isolation
import multi_document as multi
import documents
from test_correctness import function, invoke


class MultiDocumentTests(unittest.TestCase):
    base=isolation.DocumentIsolationTests
    setUpClass=classmethod(base.setUpClass.__func__)
    tearDownClass=classmethod(base.tearDownClass.__func__)
    stage=base.stage
    image=base.image
    select=base.select
    add=base.add
    server=base.server

    def setUp(self):
        self.base.setUp(self)
        self.other=self.add()
        self.docs=(self.other,self.doc_a)  # canonical ordering is intentional
        self.enable()

    def enable(self, docs=None):
        multi.bind(self.tools.conn,docs or self.docs)
        self.tools.CAST='::public.vector';self.tools.CALCS.clear()
        chat=sys.modules.get('chat')
        if chat: chat.conn=self.tools.conn

    def test_qualified_reads_search_and_lookup_keep_colliding_ids(self):
        rows=self.tools.lookup_cells('Alpha',column_contains='2025')['cells']
        self.assertEqual({r['value'] for r in rows},{'10','910'})
        self.assertEqual(len({r['cell_id'] for r in rows}),2)
        self.assertEqual({r['document']['document_id'] for r in rows},{'report','other'})
        for doc,value in ((self.doc_a,'10'),(self.other,'910')):
            result=self.tools.read(page=1,document_id=doc['document_id'])
            self.assertEqual(result['total_physical_pages'],1)
            self.assertTrue(all(r['chunk_id'].startswith(multi.ref(doc,'')) for r in result['chunks']))
            found=self.tools.search('Alpha',document_id=doc['document_id'])['results']
            self.assertTrue(found);self.assertTrue(all(r['document']['document_id']==doc['document_id'] for r in found))
            self.assertIn(value,json.dumps(found))
            cid=found[0]['chunk_id']
            self.assertEqual(self.tools.read(chunk_id=cid)['chunks'][0]['chunk_id'],cid)
        with self.assertRaises(documents.SelectionRequired):self.tools.read(page=1)
        with self.assertRaises(documents.SelectionRequired):self.tools.get_email_thread()
        self.assertEqual(self.tools.get_email_thread(document_id='other')['messages'][0]['body'],'Email only for other')
        self.assertEqual(self.tools.read(chunk_id=self.cell),{'error':'no such chunk','documents':[documents.public_info(d) for d in multi.selected(self.tools.conn)]})

    def claims(self):
        return [dict(statement=f'Alpha was {value}.',value=value,kind='reported',sources=[multi.ref(doc,self.cell)],document_ids=[doc['document_id']])
                for doc,value in ((self.doc_a,'10'),(self.other,'910'))]

    def test_conflicting_figures_are_verified_separately_and_wrong_attribution_held(self):
        claims=self.claims();answer={'answer':' '.join(c['statement'] for c in claims),'claims':claims}
        self.assertTrue(self.ask.verify(answer)[0])
        claims[0]['document_ids']=['other']
        self.assertFalse(self.ask.verify(answer)[0])
        claims[0]['document_ids']=['report'];claims[0]['sources']=[multi.ref(self.other,self.cell)]
        self.assertFalse(self.ask.verify(answer)[0])
        claims[0]['sources']=[multi.ref(self.doc_a,self.cell),multi.ref(self.other,self.cell)]
        claims[0]['document_ids']=['report','other']
        self.assertFalse(self.ask.verify(answer)[0])

    def test_cross_document_calculation_and_unit_mismatch(self):
        for doc in self.docs:
            self.select(doc);self.conn.execute("UPDATE cells SET unit='GBP million' WHERE cell_id=%s",(self.cell,))
        self.enable()
        result=self.tools.calculate('b-a',{'a':multi.ref(self.doc_a,self.cell),'b':multi.ref(self.other,self.cell)})
        self.assertEqual(result['result'],'900');self.assertEqual(result['unit'],'GBP million')
        claim=dict(statement='The difference was GBP 900 million.',kind='calculated',value='900',unit='GBP million',sources=[result['calc_id']],document_ids=['report','other'])
        self.assertTrue(self.ask.verify({'answer':claim['statement'],'claims':[claim]})[0])
        self.select(self.other);self.conn.execute("UPDATE cells SET unit='GBP thousand' WHERE cell_id=%s",(self.cell,))
        self.enable()
        with self.assertRaisesRegex(ValueError,'different units'):
            self.tools.calculate('b-a',{'a':multi.ref(self.doc_a,self.cell),'b':multi.ref(self.other,self.cell)})

    def test_page_inventory_and_source_units_are_document_specific(self):
        claim=self.claims()[0];claim['statement']='Alpha was 10 on physical PDF page 1 (of 1).'
        self.assertTrue(self.ask.verify({'answer':claim['statement'],'claims':[claim]})[0])
        claim['statement']='Alpha was 10 on physical PDF page 1 (of 2).'
        self.assertFalse(self.ask.verify({'answer':claim['statement'],'claims':[claim]})[0])
        rows=self.tools.conn.execute('SELECT chunk_id,source_units,metadata FROM chunks').fetchall()
        for cid,units,metadata in rows:
            doc=multi.source_document(self.tools.conn,cid)
            self.assertTrue(all(u.startswith(multi.ref(doc,'')) for u in units))
            self.assertEqual(metadata['document']['document_id'],doc['document_id'])

    def test_cross_case_and_unselected_documents_are_rejected(self):
        foreign=self.add('case-b','foreign')
        with self.assertRaisesRegex(ValueError,'cross-case'):multi.bind(self.tools.conn,[self.doc_a,foreign])
        self.assertEqual({d['document_id'] for d in multi.selected(self.tools.conn)},{'report','other'})
        with self.assertRaises(ValueError):self.tools.lookup_cells('',document_id='foreign')
        with self.assertRaises(ValueError):self.tools.calculate('a',{'a':multi.ref(foreign,self.cell)})
        claim=self.claims()[0];claim['sources']=[multi.ref(foreign,self.cell)];claim['document_ids']=['foreign']
        self.assertFalse(self.ask.verify({'answer':claim['statement'],'claims':[claim]})[0])
        with self.assertRaises(ValueError):multi.resolve(self.tools.conn,'case-a',['report','report'])

    def test_switch_back_to_single_document_removes_union_views(self):
        self.select(self.doc_a)
        self.assertFalse(multi.many(self.tools.conn))
        self.assertEqual(self.tools.lookup_cells('Alpha',column_contains='2025')['cells'][0]['value'],'10')
        self.assertEqual(self.tools.lookup_cells('Alpha',column_contains='2025')['cells'][0]['cell_id'],self.cell)
        self.assertIsNone(self.tools.conn.execute("SELECT to_regclass('pg_temp.cells')").fetchone()[0])

    def test_federated_views_cannot_update_stored_documents(self):
        with self.assertRaises(Exception):self.tools.conn.execute("UPDATE cells SET value='changed'")
        values={r['value'] for r in self.tools.lookup_cells('Alpha',column_contains='2025')['cells']}
        self.assertEqual(values,{'10','910'})

    def test_multi_selection_history_and_replay_do_not_cross_sets(self):
        chat=importlib.import_module('chat')
        def fake(question,**kwargs):
            return {'question':question,'status':'HELD','answer':{'answer':'comparison','claims':[]},'documents':[documents.public_info(d) for d in multi.selected(chat.conn)]}
        with patch.object(self.ask,'answer',side_effect=fake) as call:
            first=chat.ask_turn('session','compare','same')
            self.assertEqual(first['context_turns'],0)
            self.enable(tuple(reversed(self.docs)))
            self.assertTrue(chat.ask_turn('session','compare','same')['replayed'])
            follow=chat.ask_turn('session','difference?','next')
            self.assertEqual(follow['context_turns'],1)
            self.assertEqual(call.call_count,2)
            self.select(self.doc_a)
            self.assertEqual(chat.history('session'),[])
            third=self.add(document_id='third',value='710')
            self.enable([self.doc_a,third])
            self.assertEqual(chat.history('session'),[])
            self.assertFalse(chat.ask_turn('session','compare','same').get('replayed',False))

    def test_scope_connect_and_zero_budget_guard(self):
        import db
        with patch.dict(os.environ,PIPELINE_CASE_ID='case-a',PIPELINE_DOCUMENT_IDS='["report","other"]'):
            with db.connect() as conn:
                self.assertTrue(multi.many(conn));self.assertEqual(conn.execute('SELECT count(*) FROM pages').fetchone()[0],2)
        with patch.dict(sys.modules,{'anthropic':None}):
            with self.assertRaisesRegex(RuntimeError,'approved ANSWER_BUDGET_USD'):self.ask.answer('Compare revenue')

    def test_scripted_answer_loop_reads_both_reports_and_preserves_attribution(self):
        import types
        import test_postgres_correctness as pg
        outer=self
        class Comparing(pg.Scripted):
            def create(self,**kwargs):
                self.calls+=1
                if self.calls==1:
                    self.asserted_prompt='Selected reports' in kwargs['system']
                    block=types.SimpleNamespace(type='tool_use',id='lookup',name='lookup_cells',input={'row_contains':'Alpha','column_contains':'2025'})
                else:
                    result=json.loads(kwargs['messages'][-1]['content'][0]['content'])
                    outer.assertEqual({r['value'] for r in result['cells']},{'10','910'})
                    claims=outer.claims()
                    block=types.SimpleNamespace(type='tool_use',id='answer',name='submit_answer',input={'answer':' '.join(c['statement'] for c in claims),'claims':claims,'abstained':False})
                return pg.Response([block])
        client=Comparing({})
        # A virtual cap for the scripted client only; no SDK/client discovery.
        with patch.dict(os.environ,ANSWER_BUDGET_USD='1'):
            rec=self.ask.answer('Compare Alpha in the two reports',client=client)
        self.assertEqual(rec['status'],'VERIFIED',rec)
        self.assertEqual(client.calls,2);self.assertTrue(client.asserted_prompt)
        self.assertEqual({d['document_id'] for d in rec['documents']},{'report','other'})
        self.assertEqual(os.environ['ANSWER_BUDGET_USD'],'0')

    def test_http_comparison_history_and_qualified_source_links(self):
        with self.server() as request:
            scope='?case_id=case-a&document_id=report&document_id=other'
            status,history=request('/api/history'+scope+'&session=s')
            self.assertEqual(status,200);self.assertEqual(history['turns'],[])
            status,error=request('/api/ask'+scope,body={'question':'Compare the values'})
            self.assertEqual(status,500);self.assertIn('approved ANSWER_BUDGET_USD',error['error'])
            self.assertEqual(request('/page/1.jpg'+scope)[0],409)
            self.assertEqual(request('/api/assessment'+scope)[0],409)
            for doc,value in ((self.doc_a,'10'),(self.other,'910')):
                code,source=request('/api/source?id='+multi.ref(doc,self.cell),doc)
                self.assertEqual(code,200);self.assertEqual(source['value'],value)
            self.assertEqual(request('/api/source?id='+multi.ref(self.other,self.cell),self.doc_a)[0],409)


if __name__=='__main__':unittest.main()
