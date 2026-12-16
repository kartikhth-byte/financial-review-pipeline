"""No network, even if a developer has provisioned credentials."""
from pathlib import Path
import json,os,sys,tempfile,unittest
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'pipeline'))
from budget import SliceLedger,BudgetStop
from managed_ocr import lease,escalate,StopUnconfirmed


class Provider:
    hourly=1
    def __init__(self):self.active=[];self.calls=[]
    def list(self):self.calls.append('list');return self.active
    def start(self,name,deadline):
        self.active=[('mine',name)]
        self.calls.append('start')
        return dict(id='mine',cost=1,stopAt=deadline)
    def work(self,pod,subset,deadline):
        self.calls.append('work')
        raise TimeoutError
    def terminate(self,identifier):
        assert identifier=='mine'
        self.calls.append('terminate')
        self.active=[]


class Managed(unittest.TestCase):
    def setUp(self):
        simulated=patch.dict(os.environ,SLICE_BUDGET_USD='3',ANSWER_BUDGET_USD='.5')
        simulated.start()
        self.addCleanup(simulated.stop)
        t=tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root=Path(t.name)
        self.api=Provider()
        self.ledger=SliceLedger(self.root/'ledger')
        env=patch.dict(os.environ,OCR_BUDGET_USD='2')
        env.start()
        self.addCleanup(env.stop)
    def run_job(self):lease(self.api,self.ledger,'case',[6,7],self.root)
    def test_timeout_always_terminates_and_verifies(self):
        with self.assertRaises(TimeoutError):self.run_job()
        self.assertEqual(self.api.calls,['list','start','work','terminate','list'])
        a,b=map(json.loads,self.ledger.path.read_text().splitlines())
        self.assertEqual(a['pages'],[6,7])
        self.assertIn('planned_usd',a)
        self.assertTrue(b['termination_confirmed'])
    def test_refuse_unfunded_job_before_provisioning(self):
        with patch.dict(os.environ,OCR_BUDGET_USD='.01'),self.assertRaises(BudgetStop):self.run_job()
        self.assertNotIn('start',self.api.calls)
    def test_unconfirmed_stop_is_fatal(self):
        with patch.object(self.api,'terminate',side_effect=TimeoutError),patch('managed_ocr.time.sleep'):
            with self.assertRaises(StopUnconfirmed):self.run_job()
        self.assertFalse(json.loads(self.ledger.path.read_text().splitlines()[-1])['termination_confirmed'])
    def test_local_success_or_no_access_never_provisions(self):
        pages={1:dict(info={'class':'local_ocr'})}
        self.assertEqual(escalate(self.root,pages,'test',self.api,self.ledger),[])
        pages[2]=dict(info={'class':'needs_ocr'})
        with patch.dict(os.environ,ANTHROPIC_API_KEY=''):
            self.assertEqual(escalate(self.root,pages,'test',self.api,self.ledger)[0]['pages'],[2])
        self.assertEqual(self.api.calls,[])


    def test_paid_disagreement_never_publishes(self):
        from unittest.mock import Mock
        case=self.root
        for sub in ('manifest','receipts','pages'):(case/sub).mkdir()
        (case/'manifest/pages.csv').write_text('page,status\n8,ok\n')
        (case/'receipts/a3_render.json').write_text('{"pdf_sha256":"example"}')
        (case/'pages/p008.png').write_bytes(b'fake image')
        def work(pod,subset,deadline):
            raw=subset/'raw/reader1_paddle'
            raw.mkdir(parents=True)
            (raw/'p001.json').write_text(json.dumps(dict(parsing_res_list=[dict(block_content='75',block_bbox=[1,2,3,4])])))
        self.api.work=work
        models=Mock()
        models.request.return_value=dict(lines=['74'])
        pages={8:dict(info={'class':'needs_ocr'})}
        issues=escalate(case,pages,'case',self.api,self.ledger,models)
        self.assertIn('disagreement',issues[0]['reason'])
        self.assertEqual(pages[8]['info']['class'],'needs_ocr')
        self.assertEqual(self.api.active,[])

    def test_ambiguous_creation_cannot_count_as_termination(self):
        with patch.object(self.api,'start',side_effect=TimeoutError),patch('managed_ocr.time.sleep'):
            with self.assertRaises(StopUnconfirmed):self.run_job()
        with self.assertRaises(BudgetStop):self.ledger.preflight('answer','other')

    def test_late_deadline_is_refused_and_terminated(self):
        future=dict(id='mine',cost=.5,stopAt='2999-01-01T00:00:00+00:00')
        with patch.object(self.api,'start',return_value=future):
            with self.assertRaises(BudgetStop):self.run_job()
        self.assertNotIn('work',self.api.calls)
        self.assertIn('terminate',self.api.calls)

    def test_interrupted_lease_blocks_restart_until_confirmed(self):
        ticket=self.ledger.reserve('ocr','case',.1,'RunPod','Paddle OCR',pod_name='pending')
        other=SliceLedger(self.ledger.path)
        with self.assertRaises(BudgetStop):
            other.reserve('ocr','another',.1,'RunPod','Paddle OCR')
        with self.assertRaises(BudgetStop):
            other.preflight('answer','question')
        self.ledger.settle(ticket,.02,termination_confirmed=True)
        self.assertEqual(other.preflight('ocr','case'),(.02,.02))
