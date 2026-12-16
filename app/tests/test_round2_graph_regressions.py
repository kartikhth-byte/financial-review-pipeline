"""Round 2 answer graph and source verification regressions. All clients are scripted."""
import hashlib
import io
import json
import os
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import pypdfium2 as pdfium
from reportlab.pdfgen.canvas import Canvas
import test_answer_graph as fixture
import test_reference_graph as refs
from answer_graph import graph
from answer_graph.checks import calculate, check_use, fact, verify_fact, page_check
from answer_graph.export import render_pdf
from budget import BudgetStop
from claim_context import numeric_value
from verification import numbers, displayed_numbers
from t1_text_layer import numeric


class CheckedValues(unittest.TestCase):
    def setUp(self):
        self.base=fixture.AnswerGraph()
        self.base.setUp()
        self.addCleanup(self.base.doCleanups)
        self.c=self.base.c

    def test_dropped_scales_cannot_feed_calculator(self):
        self.c.rows['a1']['unit']='GBP million'
        self.c.rows['a2']['unit']='GBP thousand'
        self.c.values=iter(['1','2']*3)
        result=self.base.graph()
        self.assertEqual(result['status'],'HELD')
        self.assertEqual(result['derived'],{})
        self.assertEqual([r['outcome'] for r in result['page_checks']],['page_mismatch']*2)

    def test_currency_swap_and_equivalent_spelling(self):
        row=self.c.rows['a1']
        row['unit']='USD'
        self.c.values=iter(['1']*2)
        self.assertEqual(page_check(self.c,self.c,row)['outcome'],'page_mismatch')
        row['unit']='GBP thousand'
        with patch.object(self.c,'request',return_value=dict(value='1',unit='£000',row='Sales',column='Current',period='',usable=True)):
            seen=page_check(self.c,self.c,row)
        self.assertEqual(seen['outcome'],'page_checked')
        verified=fact(row,{},None,seen)
        self.assertTrue(verify_fact(verified))
        verified['unit']='USD'
        self.assertFalse(verify_fact(verified))
        with self.assertRaises(ValueError):
            calculate({'F1':verified},'a',{'a':'F1'})
        changed=dict(seen,reading=dict(seen['reading'],unit='GBP'))
        self.assertEqual(check_use(row,changed,'Sales?')['outcome'],'page_mismatch')

    def test_units_attached_to_amount_must_also_match(self):
        row=dict(self.c.rows['a1'],value='£1')
        for swapped in ('$1','₹1','1%', '1m'):
            with self.subTest(swapped=swapped),self.assertRaises(ValueError):
                fact(row,{},None,dict(outcome='page_checked',reading=dict(row,value=swapped)))

    def test_compact_currency_scale_and_fraction_never_disappear(self):
        for stored,seen,unit,reading in [('USD123','123','GBP','GBP'), ('123EUR','123','GBP','GBP'),
                                         ('1','1','GBP 00','GBP'), ('100','100','₹00','INR'),
                                         ('0,125%','125%','percent','percent'),
                                         ('12,345%','12345%','percent','percent'),
                                         ('0,125','0,125','EUR','EUR')]:
            with self.subTest(stored=stored,unit=unit):
                row=dict(self.c.rows['a1'],value=stored,unit=unit)
                changed=dict(row,value=seen,unit=reading)
                with self.assertRaises(ValueError):
                    fact(row,{},None,dict(outcome='page_checked',reading=changed))

    def test_no_unchecked_operands_or_ambiguous_commas(self):
        for value in ('12,5%','(12,5)','1,5m','1.234'):
            f=dict(kind='reported',check='page_checked',value=value,unit='EUR')
            with self.subTest(value=value),self.assertRaisesRegex(ValueError,'notation'):
                calculate({'F1':f},'a',{'a':'F1'})
        for mark in ('single_reader','unresolved','disagree'):
            f=dict(kind='reported',check=mark,value='2',unit='USD')
            with self.subTest(mark=mark),self.assertRaisesRegex(ValueError,'unchecked'):
                calculate({'F1':f},'a',{'a':'F1'})

    def test_complete_number_tokens_round_trip(self):
        for raw,unit,want in [('1,23,456','INR lakh','123456'),('12,34,56,789','INR crore','123456789'),
                              ('1.234,56','EUR','1234.56'),('CHF 1\'234','CHF','1234'),('1.234.567','EUR','1234567'),
                              ('¥1,234','¥','1234'),('JPY1,234','JPY','1234'),('₹1,23,456','INR','123456'),('12 500','CHF','12500'),
                              ('1,23,456 INR','INR','123456'),('R$1.230,45','BRL','1230.45')]:
            with self.subTest(raw=raw):
                if not raw.endswith(' INR'):self.assertTrue(numeric(dict(text=raw)))
                self.assertEqual(numeric_value(raw),Decimal(want))
                self.assertEqual(numbers(raw),{want})
                self.assertEqual(displayed_numbers(raw),{want})
                row=dict(self.c.rows['a1'],value=raw,unit=unit)
                if raw in ('¥1,234','JPY1,234'):
                    # A single separator and three digits cannot determine the table locale.
                    unbound=fact(row,{},None,dict(outcome='page_checked',reading=row))
                    with self.assertRaisesRegex(ValueError,'notation'):
                        calculate({'F1':unbound},'a',{'a':'F1'})
                    row['numeric_context']=dict(decimal='.',currency=unit)
                f=fact(row,{},None,dict(outcome='page_checked',reading=row))
                self.assertTrue(verify_fact(f))
                self.assertEqual(Decimal(calculate({'F1':f},'a',{'a':'F1'})['result']),Decimal(want))

    def test_indian_formatted_value_verifies_in_graph(self):
        for k in ('a1','a2'):self.c.rows[k].update(value='1,23,456',unit='INR')
        self.c.values=iter(['1,23,456']*6)
        orig=self.c.request
        def request(role,*args,**kwargs):
            out=orig(role,*args,**kwargs)
            if role=='VISION_MODEL':out['unit']='INR'
            return out
        self.c.request=request
        r=self.base.graph()
        self.assertEqual(r['status'],'VERIFIED')
        self.assertEqual(r['derived']['D1']['value'],'246912')

    def test_draft_failure_retries_and_stale_holds_do_not_leak(self):
        original=self.c.request
        attempts=[]
        def request(role,*args,**kwargs):
            if role=='ANSWER_MODEL' and not attempts:
                attempts.append(role)
                raise ValueError('model request failed: transient')
            return original(role,*args,**kwargs)
        self.c.request=request
        self.c.values=iter(['999','2','1','2'])
        r=self.base.graph()
        self.assertEqual(r['status'],'VERIFIED')
        self.assertEqual(r['held_back'],[])
        self.assertEqual(sum(s.get('node')=='retry' for s in r['steps_log']),2)
        self.assertTrue(any(s.get('outputs',{}).get('held') for s in r['steps_log']))

    def test_page_render_retries_but_no_budget_retry(self):
        real=graph.page_check
        calls=[]
        def read(*args):
            if not calls:
                calls.append(True)
                raise OSError('render failure')
            return real(*args)
        with patch.object(graph,'page_check',read):
            r=self.base.graph()
        self.assertEqual(r['status'],'VERIFIED')
        self.assertEqual(sum(s.get('node')=='retry' for s in r['steps_log']),1)
        with patch.object(self.c,'request',side_effect=BudgetStop('budget limit')):
            r=graph.run_graph(self.c,self.c,self.base.saver,'Sales?','new')
        self.assertEqual(r['status'],'HELD')
        self.assertFalse(any(s.get('node')=='retry' for s in r['steps_log']))
        self.assertIsNone(r['answer']['clarify'])

    def test_original_identity_preserved_after_resume(self):
        original=self.c.proposal
        self.c.proposal=dict(facts=[],calculations=[],clarify='Which year?')
        self.assertEqual(self.base.graph()['status'],'CLARIFY')
        self.c.proposal=original
        result=self.base.graph(resume='Current')
        self.assertEqual(result['question'],'Sales?')
        self.assertIn('Current',result['effective_question'])
        self.assertEqual(self.base.graph(),result)
        self.assertEqual(self.base.graph(replay=True),result)
        with self.assertRaisesRegex(ValueError,'identity'):
            graph.run_graph(self.c,self.c,self.base.saver,'Expenses?','unique',replay=True)

    def test_interpretations_cannot_invent_quantities_or_be_verified(self):
        row=self.c.rows['email']
        for text in ['Revenue doubled to twelve million','half','thirty','doubled','zweI','7%']:
            with self.subTest(text=text),self.assertRaises(ValueError):
                fact(row,dict(quote=row['text'],interpretation=text),self.c)
        self.c.proposal=dict(facts=[dict(source_id='email',quote=row['text'],interpretation='Resolution was accepted.')],
                             calculations=[],clarify='')
        result=self.base.graph()
        self.assertEqual(result['status'],'PARTIAL')
        self.assertEqual(result['facts']['F1']['kind'],'interpreted')

    def test_uncertain_decisions_and_overlapping_repeats(self):
        row=dict(kind='message',text='Approve payment now.',acts=[dict(state='uncertain',span=[0,7])])
        for text in ['Approve','now.']:
            with self.subTest(text=text),self.assertRaises(ValueError):
                fact(row,dict(quote=text),None)
        with self.assertRaises(ValueError):
            fact(dict(kind='message',text='No. No. No.'),dict(quote='No. No.'),None)

    def test_pdf_round_trip(self):
        data=render_pdf(dict(question='Loss −1,234 ₹ crore',status='VERIFIED',usage={'in':9},
                             answer={'claims':['Alpha']},page_checks=['Beta'],searches=['Gamma'],file_decisions=['Delta']))
        self.assertNotIn(b'/ZapfDingbats',data)
        with pdfium.PdfDocument(data) as doc:
            text=' '.join(p.get_textpage().get_text_bounded() for p in doc)
        for token in ['−1,234 ₹','Alpha','Beta','Gamma','Delta','"in": 9']:
            self.assertIn(token,text)

    def test_rerender_targets_selected_schema_and_checks_hash(self):
        # Missing raster forces the real PDF renderer and SQL path under a federated connection.
        run=Path(self.c.docs['a']['run_path'])
        (run/'pages/p001.png').unlink()
        pdf=io.BytesIO()
        canvas=Canvas(pdf,pagesize=(24,24))
        canvas.showPage()
        canvas.save()
        raw=pdf.getvalue()
        digest=hashlib.sha256(raw).hexdigest()
        (run/'receipts').mkdir()
        (run/'receipts/a2_admission.json').write_text(json.dumps({'admitted':[dict(file='f.pdf',sha256=digest)]}))
        self.c.docs['a']['schema_name']='document_a'
        self.c.docs['b']=dict(case_id='example',schema_name='document_b')
        class Connection:
            def execute(conn,query,params):
                self.assertIn('"document_a".sources',query if isinstance(query,str) else query.as_string())
                self.assertEqual(params,(digest,))
                return conn
            def fetchone(conn):return (raw,)
        self.c.conn=Connection()
        self.assertEqual(page_check(self.c,self.c,self.c.rows['a1'])['outcome'],'page_checked')


class ReferenceTracking(unittest.TestCase):
    def setUp(self):
        self.h=refs.ReferenceChecks()
        self.h.setUp()
        self.addCleanup(self.h.doCleanups)
        self.c=self.h.c

    def test_reference_cut_includes_omitted_pages(self):
        self.c.rows['body1']['text']='See pages 20–80.'
        with patch.dict(os.environ,ANSWER_PAGE_BUDGET='8'):
            r=self.h.base.graph()
        cuts=[x for x in r['truncations'] if x['tool']=='follow_refs']
        self.assertEqual(len(cuts),1)
        cut=cuts[0]
        self.assertEqual(cut['reason'],'page budget')
        self.assertEqual(cut['omitted'],54)
        self.assertEqual(cut['pages'],list(range(17,71)))

    def test_read_error_is_consumed_once_and_siblings_survive(self):
        self.c.rows['body1']['text']='See pages 20–25.'
        self.c.rows['body10']['text']='See page 50.'
        self.c.rows['body40']['text']='See page 60.'
        orig=graph.build_tools
        def broken(*args):
            tools=orig(*args)
            actual=tools['read_page']
            class Tool:
                def invoke(self,params,config=None):
                    if params['page']==12:raise ValueError('read failure')
                    return actual.invoke(params,config=config)
            tools['read_page']=Tool()
            return tools
        with patch.object(graph,'build_tools',broken):
            r=self.h.base.graph()
        self.assertEqual(sum(x.get('node')=='read_batches' for x in r['held_back']),1)
        self.assertEqual({p['page'] for p in r['pages_used']},{1,10,11,13,14,15,40,50})
        self.assertEqual(r['status'],'PARTIAL')

    def test_depth_limit_is_visible(self):
        with patch.dict(os.environ,REFERENCE_DEPTH='0'):
            r=self.h.base.graph()
        self.assertTrue(any(x.get('reason')=='depth limit' and x['omitted']==70 for x in r['truncations']))
