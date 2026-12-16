"""Independent checks of report isolation, conservation, retrieval and budget boundaries."""
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch, Mock

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'pipeline'))
from answer_graph.references import Resolver, detect, schedule
from answer_graph.retrieval import build_tools, Corpus, Encoder, window
from budget import Budget, BudgetCorruption, BudgetStop, SliceLedger
from admin.proof import examine
import test_admin_proof


class Integrity(unittest.TestCase):
    setUp=test_admin_proof.Proof.setUp

    def red(self):
        return {x['item_kind'] for x in examine(self.case,self.fetch) if x['red']}

    def test_original_hash_bound_to_receipt_and_admitted_bytes(self):
        self.assertFalse(self.red())
        path=self.case/'receipts/a1_intake.json'
        receipt=json.loads(path.read_text())
        receipt['attachments'][0]['sha256']='e'*64
        path.write_text(json.dumps(receipt))
        self.assertIn('attachment outcomes',self.red())
        path=self.case/'documents/01/admitted/source.pdf'
        path.write_bytes(path.read_bytes()+b'\n')
        self.assertIn('PDF attachment bytes',self.red())

    def test_layout_only_amount_loss_visible(self):
        doc=self.case/'documents/01'
        cell=dict(row=2,col=1,text='1.234,56',column_header=False,row_header=False,
                  row_section=False,bbox=[200,315,245,330])
        layout=dict(pages={'1':dict(tables=[dict(id=2,cells=[cell])],pictures=[])})
        path=doc/'raw/layout/layout.json'
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_text(json.dumps(layout))
        self.assertIn('reader table cells',self.red())
        self.assertIn('recovered layout values',self.red())

    def test_numeric_context_substitution(self):
        doc=self.case/'documents/01'
        src=doc/'receipts/t1_text_layer.json'
        receipt=json.loads(src.read_text())
        contexts={c['table']:c['numeric_context'] for c in self.cells}
        src.write_text(json.dumps(dict(receipt,value_inventory_version=3,numeric_contexts=contexts)))
        self.assertNotIn('numeric contexts',self.red())
        self.cells[0]['numeric_context']={'currency':'different'}
        (doc/'stageC/cells_labeled.jsonl').write_text(''.join(json.dumps(c)+'\n' for c in self.cells))
        self.assertIn('numeric contexts',self.red())

    def test_refused_mail_gets_local_proof_without_database(self):
        import process_email
        with patch.dict(os.environ,PIPELINE_DSN=''),patch('db.connect',side_effect=AssertionError), \
             patch('admin.screen.screen',return_value={'rows':[],'red':0}) as screen:
            self.assertEqual(process_email.finish(self.case,'example',{}, {}, [],'refused','unsafe'),1)
            screen.assert_called_once_with(None,self.case)
        self.assertEqual(json.loads((self.case/'receipts/stage_counts.json').read_text())['red'],0)


class Operator(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env=patch.dict(os.environ,DAILY_CAP_USD='.5',SLICE_BUDGET_USD='3',ANSWER_BUDGET_USD='2',
                       PIPELINE_OPERATOR_STATE=str(Path(tmp.name)/'operator'))
        env.start()
        self.addCleanup(env.stop)
        self.a,self.b=(SliceLedger(Path(tmp.name)/k) for k in ('a','b'))

    def test_cap_shared_then_unused_reservation_returned(self):
        t=self.a.reserve('answer','q',.4,'mock','question')
        with self.assertRaises(BudgetStop):self.b.reserve('answer','q',.2,'mock','question')
        self.a.settle(t,.2)
        self.b.reserve('answer','q',.3,'mock','question')
        with self.assertRaises(BudgetStop):self.a.preflight('answer','q2')

    def test_overrun_publish_failure_blocks_second_case(self):
        t=self.a.reserve('answer','q',.1,'mock','question')
        write=Budget._publish
        def broken(ledger,data):
            if ledger.path.suffix=='.jsonl':raise OSError('daily write interrupted')
            return write(ledger,data)
        with patch.object(Budget,'_publish',broken),self.assertRaises(OSError):self.a.settle(t,.45)
        self.assertEqual(self.a._read()[1][-1]['usd'],.45)
        with self.assertRaises(BudgetCorruption):self.b.reserve('answer','q',.2,'mock','question')


class References(unittest.TestCase):
    def row(self,text,key='r',page=1,kind='text_section'):
        return dict(source_id=key,page=page,text=text,document_id='d',kind=kind)

    def test_explicit_spans_no_phantom_heading(self):
        refs=list(detect(self.row('See also Note 3 and 4, 6–8 and page 12.')))
        self.assertEqual([(r['kind'],r['target']) for r in refs],
                         [('note',n) for n in '34678']+[('page','12')])
        self.assertFalse(list(detect(self.row('On this page I show what the page did.'))))
        cell=self.row('Fees | Note |  |  | 7, 9–11',kind='cell')
        self.assertEqual([r['target'] for r in detect(cell)],['7','9','10','11'])

    def test_no_self_or_contents_destination(self):
        source=self.row('5 Revenue\nSee note 5.')
        ref=next(detect(source))
        rows={'r':source}
        for i,text in enumerate(('Contents\n5 Revenue\n112','5 Revenue ........ 112\nAnnual report',
                                 '5 Revenue 112\nAccounting policies','5 Revenue (continued)\nDetails.'),2):
            rows[str(i)]=self.row(text,str(i),i)
        corpus=SimpleNamespace(rows=rows)
        self.assertEqual(Resolver(corpus).pages(ref)[0],[])
        rows['body']=self.row('5\nRevenue\nIncome by region.','body',6)
        self.assertEqual(Resolver(corpus).pages(ref),([6],''))

    def test_heading_on_its_own_cannot_close_note_branch(self):
        rows={'other':self.row('5 Revenue','other',2)}
        corpus=SimpleNamespace(rows=rows,pages={('d',2):['other']})
        branch=list(detect(self.row('See note 5.')))
        def scheduled():
            return schedule(Resolver(corpus),branch,{},2,3)[0][0]
        self.assertEqual(scheduled()['status'],'unresolved')
        rows['other']['text']+='\nNet revenue increased.'
        self.assertEqual(scheduled()['status'],'open')

    def test_budget_omission_and_missing_on_same_pointer(self):
        corpus=SimpleNamespace(rows={},pages={('d',i):[] for i in (1,2,4)},labels={'d':{i:str(i) for i in range(1,5)}})
        branches,_,_=schedule(Resolver(corpus),list(detect(self.row('See pages 2–4.'))),{},1,3)
        self.assertEqual(branches[0]['budget_omitted'],[4])
        self.assertEqual(branches[0]['unavailable'],[3])

    def test_hidden_records_do_not_escape_through_tools(self):
        rows={'r':dict(self.row('excluded',kind='message'),chrono=0)}
        c=SimpleNamespace(rows=rows,pages={('d',1):['r']},blocked={'r'})
        tools=build_tools(c,None,None)
        self.assertEqual(tools['read_page'].invoke(dict(document_id='d',page=1))['total'],0)
        self.assertEqual(tools['get_email_thread'].invoke({})['total'],0)

    def test_shortlist_counts_only_eligible_sources_and_retains_lexical_hits(self):
        c=Corpus.__new__(Corpus)
        keys=list(map(str,range(12)))
        c.docs={'d':dict(case_id='case',document_id='d',schema_name='doc')}
        c.rows={'case/d::'+k:self.row(k,'case/d::'+k) for k in keys}
        c.blocked={'case/d::0'}
        c.stores={'d':Mock()}
        c.stores['d'].similarity_search_with_score_by_vector.return_value=[
            (SimpleNamespace(id=k),float(k)/40) for k in keys]
        c.conn=Mock()
        c.conn.execute.return_value.fetchall.return_value=[(k,int(k=='11')) for k in keys]
        with patch.object(Encoder,'embed_query',return_value=[0.]*384):
            out=window(c.search('sales'))
            self.assertEqual((out['total'],out['excluded']),(9,2))
            self.assertIn('11',[r['text'] for r in out['results']])
            self.assertEqual(window(c.search('sales',kind='cell'))['excluded'],0)
