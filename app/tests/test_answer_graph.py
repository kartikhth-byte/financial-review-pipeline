"""Offline graph exercises. No remote clients or existing databases."""
import os,sys,json,unittest,tempfile,hashlib
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'pipeline'))
from PIL import Image
from langgraph.checkpoint.memory import InMemorySaver
from answer_graph.retrieval import build_tools,window
from answer_graph.graph import run_graph
from answer_graph.checks import page_check,calculate,release,fact
from answer_graph.models import Models,schema
from budget import SliceLedger,BudgetStop

class Fake:
    def __init__(self,root):
        self.conn=None
        self.docs={'a':dict(case_id='example',run_path=root)}
        self.pages={('a',1):['a1','a2']}
        self.rows={k:dict(kind='cell',document_id='a',page=1,source_id=k,file='doc',
            table='t',bbox=[10,20,30,32],row='Sales',column='Current',period='',value=str(i),
            unit='GBP',text='Sales '+str(i)) for i,k in enumerate(('a1','a2'),1)}
        self.rows['email']=dict(kind='message',document_id='a',page=None,source_id='email',file='mail',
            text='The resolution was accepted.',chrono=1)
        self.calls=[]
        self.proposal=dict(facts=[dict(source_id=k,quote='',interpretation='') for k in ['a1','a2']],
            calculations=[dict(expression='a+b',a='F1',b='F2')],clarify='')
        self.values=iter(['1','2'])
        self.entails='supported'
    def search(self,*args):return list(self.rows.values())
    def request(self,role,*args,**kwargs):
        self.calls.append(dict(model=role,usd=0))
        if role=='ANSWER_MODEL':
            sources=args[1]['sources']
            aliases={x['content']:x['source_id'] for x in sources}
            return dict(self.proposal,facts=[dict(x,source_id=aliases[self.rows[x['source_id']]['text']])
                                             for x in self.proposal['facts']])
        if role=='CHECK_MODEL':return dict(verdict=self.entails)
        return dict(value=next(self.values),row='Sales',column='Current',period='',unit='GBP',usable=True)


class AnswerGraph(unittest.TestCase):
    def setUp(self):
        daily=patch.dict(os.environ,DAILY_CAP_USD="0")
        daily.start()
        self.addCleanup(daily.stop)
        t=tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        p=Path(t.name)
        (p/'manifest').mkdir()
        (p/'pages').mkdir()
        im=Image.new('RGB',(100,100),'white')
        im.save(p/'pages/p001.png')
        h=hashlib.sha256(b'100x100:'+im.tobytes()).hexdigest()
        (p/'manifest/pages.csv').write_text('page,width_pt,upright_pixel_sha256\n1,100,'+h+'\n')
        self.c=Fake(p)
        self.saver=InMemorySaver()
    def graph(self,**kw):
        return run_graph(self.c,self.c,self.saver,'Sales?', 'unique',**kw)
    def test_all_nodes_checked_math_and_replay(self):
        rec=self.graph()
        self.assertEqual(rec['status'],'VERIFIED',rec)
        self.assertEqual(rec['derived']['D1']['value'],'3')
        self.assertEqual(len(rec['page_checks']),2)
        self.assertEqual(rec['pages_used'][0]['page'],1)
        with patch.object(self.c,'request',side_effect=AssertionError):
            self.assertEqual(rec,self.graph(replay=True))
    def test_replay_rejects_changed_policy_on_identical_evidence(self):
        self.c.policy_fingerprint='first-policy'
        self.assertEqual(self.graph()['status'],'VERIFIED')
        self.c.policy_fingerprint='changed-policy'
        with self.assertRaisesRegex(ValueError,'no checkpoint'):
            self.graph(replay=True)

    def test_replay_rejects_changed_source_with_same_ids(self):
        self.assertEqual(self.graph()['status'],'VERIFIED')
        self.c.rows['a1'].update(value='999',text='Sales 999')
        with self.assertRaisesRegex(ValueError,'no checkpoint'):
            self.graph(replay=True)

    def test_page_mismatch_retry_limit_and_hold(self):
        self.c.values=iter(['999']*6)
        rec=self.graph()
        self.assertEqual(rec['status'],'HELD')
        self.assertEqual(rec['final'],[])
        self.assertEqual(sum(x.get('node')=='retry' for x in rec['steps_log']),2)
    def test_interruption_and_resume(self):
        old=self.c.proposal
        self.c.proposal=dict(facts=[],calculations=[],clarify='Which period?')
        self.assertEqual(self.graph()['status'],'CLARIFY')
        self.c.proposal=old
        self.assertEqual(self.graph(resume='Current')['status'],'VERIFIED')
    def test_no_false_abstention(self):
        self.c.proposal=dict(facts=[],calculations=[],clarify='')
        self.assertEqual(self.graph()['status'],'HELD')
        self.saver=InMemorySaver()
        self.c.search=lambda *args:[]
        self.assertEqual(self.graph()['status'],'ABSTAINED')
    def test_typed_tools_and_cursors(self):
        t=build_tools(self.c,None,None)
        self.assertEqual(t['get_email_thread'].invoke({})['total'],1)
        self.assertEqual(t['read_note'].invoke(dict(document_id='a',target='Sales'))['total'],2)
        for tool,args in [('read_page',dict(document_id='a',page=1)),('lookup_cells',dict(row_contains='sales')),('search',dict(query='x'))]:
            x=t[tool].invoke(dict(args,limit=1))
            self.assertEqual(x['next_cursor'],1)
            y=t[tool].invoke(dict(args,cursor=1))
            self.assertEqual(y['returned'],x['total']-1)
        with self.assertRaises(KeyError):t['read_page'].invoke(dict(document_id='other',page=1))
    def test_span_and_unsupported_interpretation(self):
        row=self.c.rows['email']
        self.assertEqual(fact(row,dict(quote='accepted'),self.c)['source']['span'],[19,27])
        with self.assertRaises(ValueError):fact(row,dict(quote='rejected'),self.c)
        self.c.entails='contradicted'
        with self.assertRaises(ValueError):fact(row,dict(quote='accepted',interpretation='Rejected'),self.c)
    def test_heading_correction_and_unchecked_input(self):
        row=self.c.rows['a1']
        row['column']='Prior'
        self.assertEqual(page_check(self.c,self.c,row)['outcome'],'page_corrected')
        with self.assertRaises(ValueError):calculate({},'a',{'a':'123'})
        self.assertEqual(len(release([dict(text='Unsupported 45',ids=['X']),dict(text='ok',ids=[])],
                                  {'X':dict(statement='ok')})[1]),2)
    def test_limits_and_unsettled_reservations(self):
        with patch.dict(os.environ,ANSWER_BUDGET_USD='10',SLICE_BUDGET_USD='1'):
            ledger=SliceLedger(Path(self.c.docs['a']['run_path'])/'cost')
            a=ledger.reserve('answer','x',.49,'fake','check')
            with self.assertRaises(BudgetStop):ledger.reserve('answer','x',.02,'fake','check')
            with self.assertRaises(BudgetStop):ledger.reserve('answer','y',.32,'fake','check')
            ledger.settle(a,.1)
            self.assertEqual(ledger.preflight('answer','x'),(.1,.1))

    @patch.dict(os.environ,SLICE_BUDGET_USD='1')
    def test_provider_contract_and_count_failure(self):
        from types import SimpleNamespace as Obj
        from unittest.mock import Mock
        api=Mock()
        api.messages.count_tokens.return_value=Obj(input_tokens=50)
        api.messages.create.return_value=Obj(usage=Obj(input_tokens=50,output_tokens=5),
            content=[Obj(type='tool_use',name='record',input={'ok':True})],stop_reason='tool_use')
        ledger=SliceLedger(Path(self.c.docs['a']['run_path'])/'cost')
        model=Models(ledger,'answer','question',api)
        with patch.dict(os.environ,ANSWER_BUDGET_USD='.50'):
            self.assertTrue(model.request('ANSWER_MODEL','instruction',{},schema(ok='boolean'))['ok'])
            for f in (api.messages.count_tokens,api.messages.create):
                self.assertEqual(f.call_args.kwargs['tool_choice'],{'type':'auto'})
                self.assertTrue(f.call_args.kwargs['tools'][0]['strict'])
                self.assertNotIn('temperature',f.call_args.kwargs)
            api.messages.count_tokens.side_effect=ValueError('untrusted body')
            with self.assertRaisesRegex(ValueError,'token count request failed: ValueError'):
                model.request('ANSWER_MODEL','different',{},schema(ok='boolean'))
            self.assertEqual(model.calls[-1]['usd'],0)
            self.assertEqual(api.messages.create.call_count,1)
