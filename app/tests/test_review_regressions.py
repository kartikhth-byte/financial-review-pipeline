"""Regression counterexamples from the independent review. No paid calls."""
import ast
import copy
import hashlib
import json
import operator
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile
import unittest
from decimal import Decimal, ROUND_HALF_UP
from email.message import EmailMessage
from test_correctness import P, ROOT, FakeDB, fixture, function, invoke, write
import verification as V
import lib_read as L
from answer_precision import two_decimal_places
from ink_tokens import unread_tokens
from mail_body import body_text


def claim(statement, value, kind='reported', unit=None, sources=None):
    return {'answer': statement, 'claims': [{'statement': statement, 'value': value, 'kind': kind, 'unit': unit, 'sources': sources or ['M1']}]}


def calculator(db):
    ns = dict(ast=ast, operator=operator, Decimal=Decimal, ROUND_HALF_UP=ROUND_HALF_UP,
              conn=db, CALCS={}, unresolved=V.unresolved, two_decimal_places=two_decimal_places)
    tree = ast.parse((P/'tools.py').read_text())
    nodes = [n for n in tree.body if (isinstance(n, ast.FunctionDef) and n.name in ('_num', 'calculate')) or
             (isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == '_OPS' for t in n.targets))]
    exec(compile(ast.Module(body=nodes, type_ignores=[]), 'tools.py', 'exec'), ns)
    return ns['calculate']


class AnswerReviewTests(unittest.TestCase):
    def test_r01_literal_must_be_displayed_as_complete_literal(self):
        db = FakeDB(); db.messages['M1'] = 'Contact finance@source.example for enquiries.'
        for statement, expected in [('Contact wrong@different.example.', False),
                                    ('Contact finance@source.example.evil.', False),
                                    ('Contact finance@source.example.', True)]:
            with self.subTest(statement=statement):
                self.assertEqual(V.verify(claim(statement, 'finance@source.example'), db, {}, None)[0], expected)

    def test_r01_calculation_operand_cannot_replace_displayed_result(self):
        db = FakeDB(); db.cells.update(a=('100','GBP million','two_readers'), b=('90','GBP million','two_readers'))
        c = calculator(db)('a-b', {'a':'a','b':'b'})
        for statement, expected in [('The increase is 90 GBP million.', False),
                                    ('100 minus 90 gives an increase of 10 GBP million.', True)]:
            with self.subTest(statement=statement):
                self.assertEqual(V.verify(claim(statement,'10','calculated','GBP million',[c['calc_id']]), db, {c['calc_id']:c}, None)[0], expected)

    def test_r02_mixed_scales_require_explicit_conversion(self):
        db = FakeDB(); db.cells.update(a=('100','GBP million','two_readers'), b=('100','GBP thousand','two_readers'))
        calc = calculator(db)
        with self.assertRaisesRegex(ValueError, 'matching units'): calc('a/b', {'a':'a','b':'b'})
        c = calc('(a*1000)/b', {'a':'a','b':'b'})
        self.assertEqual((c['result'], c['unit']), ('1000', 'ratio'))
        db.cells['b'] = ('100','USD million','two_readers')
        for expression in ('a/b', 'a*b', '100/a'):
            with self.subTest(expression=expression), self.assertRaises(ValueError):
                calc(expression, {'a':'a', **({'b':'b'} if 'b' in expression else {})})

    def test_r02_equal_scales_and_percentage_still_work(self):
        db = FakeDB(); db.cells.update(a=('110','GBP million','two_readers'), b=('100','GBP million','two_readers'))
        calc = calculator(db)
        self.assertEqual(calc('a/b', {'a':'a','b':'b'})['unit'], 'ratio')
        c = calc('(a-b)/b*100', {'a':'a','b':'b'})
        self.assertEqual((c['result_2dp'],c['unit']), ('10.00','percent'))


class ExtractionReviewTests(unittest.TestCase):
    def reconcile(self, run):
        for script, args in [('b1_reconcile.py', ['--run',run,'--out',run/'stageB']),
                             ('c1_label_chunk.py', ['--run',run,'--recon',run/'stageB','--out',run/'stageC'])]:
            result = invoke(script,*args)
            self.assertEqual(result.returncode,0,result.stdout+result.stderr)

    def test_r03_uncertain_third_reader_never_casts_deciding_vote(self):
        def reader(v, uncertain):
            return {'blocks':[], 'figures':[], 'tables':[{'title':'Budget (£m)',
                'columns':[{'col_id':'c','header_path':['2024-25']}], 'rows':[{'row_id':'r','label':'Budget'}],
                'cells':[{'row_id':'r','col_id':'c','raw':v,'uncertain':uncertain}]}]}
        for only_r2 in (False, True):
            for uncertain in (False, True):
                with self.subTest(only_r2=only_r2, uncertain=uncertain), tempfile.TemporaryDirectory() as t:
                    run=Path(t);fixture(run)
                    block={'block_id':0,'block_label':'text' if only_r2 else 'table','block_bbox':[0,0,100,100],
                           'block_content':'Budget' if only_r2 else '<table><tr><th>Item</th><th>2024-25</th></tr><tr><td>Budget</td><td>10</td></tr></table>'}
                    write(run/'raw/reader1_paddle/p001.json',{'parsing_res_list':[block]})
                    write(run/'raw/reader2_sonnet/p001.json',reader('20',False))
                    third=reader('20' if only_r2 else '10',uncertain)
                    third['tables'][0]['block_id']='third-reader-local-table'
                    write(run/'raw/reader2_claude/p001.json',third)
                    self.reconcile(run)
                    cell=json.loads((run/'stageC/cells_labeled.jsonl').read_text().splitlines()[0])
                    self.assertEqual(cell['r3_uncertain'],uncertain)
                    expected='only_r2' if only_r2 else 'disagree_unresolved'
                    if not uncertain: expected='only_r2_confirmed_r3' if only_r2 else 'resolved_2of3'
                    self.assertEqual(cell['status'],expected)
                    if uncertain: self.assertNotIn(cell['verification'],('two_readers','majority_2of3'))

    def test_r04_figure_alignment_precedes_value_agreement(self):
        for case in ('different_title','matching_title','ambiguous_title','missing_title'):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as t:
                run=Path(t);fixture(run)
                for folder, title, block in [('reader2_sonnet','Group assets (£bn)','b1'),
                    ('reader2_claude','Group liabilities (£bn)' if case=='different_title' else 'Group assets (£bn)','b99')]:
                    f={'block_id':block,'title':'' if case=='missing_title' else title,
                       'datapoints':[{'label':'Total','series':'2025','raw_value':'12'}]}
                    figures=[f,copy.deepcopy(f)] if case=='ambiguous_title' else [f]
                    write(run/f'raw/{folder}/p001.json',{'blocks':[],'tables':[],'figures':figures})
                self.reconcile(run)
                points=[json.loads(l) for l in (run/'stageB/canonical/datapoints.jsonl').read_text().splitlines()]
                self.assertEqual(all(p['status']=='agreed_r2_r3' for p in points),case=='matching_title')
                chunks=[json.loads(l) for l in (run/'stageC/chunks.jsonl').read_text().splitlines()]
                self.assertEqual(any(c['verification']=='two_readers' for c in chunks if c['kind']=='figure'),case=='matching_title')

    def test_r05_html_boundaries_preserve_cells_lists_and_inline_digits(self):
        msg=EmailMessage();msg.set_content('<style>hidden</style><table><tr><th>Budget</th><td>100</td><td>200</td></tr></table><ul><li>First</li><li>Second</li></ul><p><span>1</span><b>23</b></p><script>secret</script>',subtype='html')
        text=body_text(msg)
        self.assertEqual(text.split(),['Budget','100','200','First','Second','123'])

    def test_r06_numeric_matching_is_complete_and_not_fuzzy(self):
        for word, text in [('12','2012'),('451.89','451.88'),('451.89','451.8p'),('100','1000')]:
            with self.subTest(word=word,text=text): self.assertEqual(unread_tokens([word],text),[word])
        self.assertEqual(unread_tokens(['1,234','12.5'],'£1234 and 12.5%'),[])
        self.assertEqual(unread_tokens(['12']+['already']*20,'already 2012'),['12'])

    def test_r06_actual_ink_stage_stops_for_missing_number(self):
        from PIL import Image, ImageDraw
        with tempfile.TemporaryDirectory() as t:
            run=Path(t);fixture(run);(run/'pages').mkdir();(run/'bin').mkdir()
            im=Image.new('RGB',(800,500),'white');ImageDraw.Draw(im).rectangle((200,150,300,300),fill='black');im.save(run/'pages/p001.png')
            write(run/'raw/reader1_paddle/p001.json',{'parsing_res_list':[{'block_id':0,'block_label':'text','block_bbox':[0,0,20,20],'block_content':'2012'}]})
            (run/'stageB/canonical').mkdir(parents=True);(run/'stageB/canonical/blocks.jsonl').write_text(json.dumps({'page':1,'text':'2012'})+'\n')
            write(run/'reviews.json',{'regions':[]})
            stub=run/'bin/tesseract';stub.write_text('#!/bin/sh\nprintf "12\\n"\n');stub.chmod(0o755)
            result=invoke('b3_ink_coverage.py','--run',run,'--pages',run/'pages','--out',run/'ink','--reviews',run/'reviews.json',env={'PATH':str(run/'bin')+':'+os.environ['PATH']})
            self.assertNotEqual(result.returncode,0,result.stdout+result.stderr)
            receipt=json.loads((run/'receipts/b3_ink_coverage.json').read_text())
            self.assertEqual(receipt['status'],'needs_review')
            summary=json.loads((run/'ink/ink_summary.json').read_text())
            self.assertTrue(any('12' in r['words'] for r in summary['possible_unread_text']))


class ReceiptReviewTests(unittest.TestCase):
    def make_run(self, run):
        (run/'receipts').mkdir();(run/'logs').mkdir()
        result=invoke('c3_receipt.py',run,'--record',P/'questions.json','--policy',ROOT/'scripts/round1_outcomes.json')
        self.assertEqual(result.returncode,0,result.stderr)
        for q in json.loads((P/'questions.json').read_text()):
            abstain=q['id']=='X3_unsupported'
            write(run/'answers'/f"{q['id']}.json",{'question':q['question'],'status':'ABSTAINED' if abstain else 'VERIFIED','answer':{'abstained':abstain,'claims':[]}})

    def test_r07_expected_abstention_is_accepted_but_bad_batches_are_not(self):
        for case in ('valid','unexpected_abstention','missing','extra','question_mismatch','held','unsupported_answered','false_abstention'):
            with self.subTest(case=case),tempfile.TemporaryDirectory() as t:
                run=Path(t);self.make_run(run);f=run/'answers/Q6.json';r=json.loads(f.read_text())
                if case=='missing': f.unlink()
                elif case=='extra': write(run/'answers/extra.json',r)
                elif case=='question_mismatch': r['question']='Different question';write(f,r)
                elif case in ('held','unexpected_abstention'): r['status']='HELD' if case=='held' else 'ABSTAINED';write(f,r)
                elif case in ('unsupported_answered','false_abstention'):
                    f=run/'answers/X3_unsupported.json';r=json.loads(f.read_text())
                    if case=='unsupported_answered':r['status']='VERIFIED'
                    else:r['answer']['claims']=[{'value':'100'}]
                    write(f,r)
                result=invoke('c3_receipt.py',run)
                self.assertEqual(result.returncode==0,case=='valid',result.stdout+result.stderr)

    def test_r08_real_runner_stops_when_receipt_rejects_batch(self):
        source=(ROOT/'scripts/run_round1_single_report.sh').read_text();step=source[source.index('step() {'):source.index('\nadvisory()')]
        tail=source.split('# ---- answers (Opus)',1)[1];tail=tail[tail.index('\n')+1:]
        with tempfile.TemporaryDirectory() as t:
            run=Path(t);self.make_run(run)
            # Stub only ask.py: the real step function and real receipt still execute.
            wrapper=run/'python';wrapper.write_text('#!/bin/bash\nif [[ "$1" == ask.py ]]; then exit 0; fi\nexec '+shlex.quote(sys.executable)+' "$@"\n');wrapper.chmod(0o755)
            prefix='set -uo pipefail\nANSWERS=1\nRUN='+shlex.quote(str(run))+'\nPY='+shlex.quote(str(wrapper))+'\nANTHROPIC_API_KEY=synthetic-test-only\nfinish(){ echo evidence-written; }\n'
            for held in (False,True):
                if held:
                    f=run/'answers/Q6.json';r=json.loads(f.read_text());r['status']='HELD';write(f,r)
                result=subprocess.run(['bash','-c',prefix+step+'\n'+tail],cwd=P,capture_output=True,text=True,timeout=10)
                self.assertEqual(result.returncode,1 if held else 0,result.stdout+result.stderr)
                self.assertEqual('run complete' in result.stdout,not held)
                self.assertIn('evidence-written',result.stdout)


class ScoreReviewTests(unittest.TestCase):
    def test_r09_only_current_hash_bound_scores_are_shown(self):
        with tempfile.TemporaryDirectory() as t:
            root=Path(t);run=root/'run';f=run/'answers/Q6.json';write(f,{'status':'VERIFIED','answer':{'answer':'100'}})
            fields=[{'question':'Q6','result':'PASS'}]
            old=root/'evaluation/results/final_code_answers/answer_score_reviewed.json';write(old,{'fields':fields})
            assessment=function('assessment','ui_server.py',dict(RUN=run,REPO=root,recorded_questions=lambda:[{'id':'Q6','question':'Q'}],json=json,enrich=lambda r:r))
            self.assertEqual(assessment()['questions'][0]['fields'],[])
            sf=run/'accuracy/answer_score.json';write(sf,{'fields':fields})
            self.assertEqual(assessment()['questions'][0]['fields'],[])
            write(sf,{'fields':fields,'answer_sha256':{'Q6':hashlib.sha256(f.read_bytes()).hexdigest()}})
            self.assertEqual(assessment()['questions'][0]['fields'],fields)
            write(f,{'status':'HELD','answer':{'answer':'999'}})
            self.assertEqual(assessment()['questions'][0]['fields'],[])
            final=run/'answers_final_code/Q6.json';write(final,{'status':'VERIFIED','answer':{'answer':'100'}})
            write(sf,{'fields':fields,'summary':{'answers_dir':'/previous-machine/answers_final_code'},'answer_sha256':{'Q6':hashlib.sha256(final.read_bytes()).hexdigest()}})
            self.assertEqual(assessment()['questions'][0]['fields'],fields)
            self.assertEqual(assessment()['questions'][0]['record']['status'],'VERIFIED')
            sf.unlink()
            self.assertEqual(assessment()['questions'][0]['fields'],[])
            self.assertEqual(assessment()['questions'][0]['record']['status'],'VERIFIED')

    def test_r09_scorer_emits_hash_of_exact_answer_bytes(self):
        with tempfile.TemporaryDirectory() as t:
            root=Path(t);f=root/'answers/Q6.json';write(f,{'status':'HELD','answer':{'answer':'999','claims':[]}})
            key=ROOT/'evaluation/answer_key_v1.json'
            if not key.exists(): key=next((ROOT/'evaluation').rglob('answer_key_v1.json'))
            result=subprocess.run([sys.executable,str(ROOT/'evaluation/scorers/score_answers.py'),'--key',str(key),'--answers',str(f.parent),'--out',str(root/'score')],capture_output=True,text=True,timeout=20)
            self.assertEqual(result.returncode,0,result.stderr)
            score=json.loads((root/'score/answer_score.json').read_text())
            self.assertEqual(score['answer_sha256'],{'Q6':hashlib.sha256(f.read_bytes()).hexdigest()})

    def test_r10_backend_table_row_and_multipage_highlights(self):
        class Cursor:
            def __init__(self,row):self.row=row
            def fetchone(self):return self.row
        class Conn:
            def execute(self,sql,args):
                return Cursor(('row','table_row',109,'PDF page 109','Total: 100',['p109_t1_r1_c1'],'Accounts','HMT',{}) if 'FROM chunks' in sql else None)
        source=function('source','ui_server.py',dict(conn=Conn(),BLOCK_BOX={},TABLE_BOX={'p109_t1':[10,20,30,40]},page_size=lambda p:(500,700),re=re))('row')
        self.assertEqual(source['locations'],[]);self.assertTrue(source['boxes'])
        html=(P/'ui.html').read_text();start=html.index('async function openSource(');end=html.index('\ndocument.addEventListener',start)
        js="""const assert=require('assert');const pane={innerHTML:'',classList:{add(){}},querySelectorAll:()=>[]};
const document={querySelectorAll:()=>[]};const $=()=>pane;const esc=x=>String(x??'');const UNIT=x=>x;const TOKEN='synthetic';let s=JSON.parse(process.argv[1]);const api=async(path,opt)=>opt.binary?new Blob(['fixture']):s;
"""+html[start:end]+"""
(async()=>{const b={dataset:{ids:'row',rid:'r'},setAttribute(){}};
await openSource(b);assert.equal((pane.innerHTML.match(/class="hl"/g)||[]).length,1);
s={page:1,pages:[1,2],locations:[],boxes:[[1,2,3,4]]};await openSource(b);assert.equal((pane.innerHTML.match(/class="hl"/g)||[]).length,1);
s.locations=[{page:1,bbox:[10,20,30,40]},{page:2,bbox:[20,30,40,50]}];await openSource(b);assert.equal((pane.innerHTML.match(/class="hl"/g)||[]).length,2);
})().catch(e=>{console.error(e);process.exitCode=1});"""
        result=subprocess.run(['node','-e',js,json.dumps(source)],capture_output=True,text=True,timeout=10)
        self.assertEqual(result.returncode,0,result.stderr)


if __name__=='__main__':unittest.main()
