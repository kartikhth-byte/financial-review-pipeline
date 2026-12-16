"""Cross-module regressions for production entry points, graph output, and provider failures."""
from pathlib import Path
from types import SimpleNamespace as Obj
from unittest.mock import patch,Mock
import unittest,tempfile,os,json,sys
ROOT=Path(__file__).resolve().parents[1]
P=ROOT/'pipeline'
sys.path.insert(0,str(P))
from answer_graph.models import Models,schema
from answer_graph.checks import fact
from budget import SliceLedger


class Contract(unittest.TestCase):
    def test_product_prompt_and_entrypoint(self):
        shell=(ROOT/'run.sh').read_text()
        self.assertIn('process_email.py',shell)
        product=shell+(P/'process_email.py').read_text()
        for value in ('ink_reviewed.json','questions.json','b3_ink_coverage','score.py',
                      'pg_ctl','pg.sh','negative_controls','run_round1'):
            self.assertNotIn(value,product)
        import ast
        modules=[P/'ask.py',P/'process_email.py',P/'text_chunking.py',P/'t1_text_layer.py',P/'upload_worker.py',P/'ui_server.py',
                 *sorted((P/'answer_graph').glob('*.py')),*sorted((P/'conversation').glob('*.py'))]
        from contract_literals import literal as fold
        def string(node):
            value=fold(node,constants)
            return value if isinstance(value,str) else None
        visited=set()
        while modules:
            path=modules.pop()
            if path in visited:continue
            visited.add(path)
            tree=ast.parse(path.read_text())
            # Do not execute command-line entry points while following library imports.
            if path.name=='lib_read.py':
                tree.body=[n for n in tree.body if not (isinstance(n,ast.If)
                           and ast.unparse(n.test)=="__name__ == '__main__'")]
            constants={}
            for stmt in tree.body:
                if isinstance(stmt,ast.Assign) and isinstance(stmt.targets[0],ast.Name):
                    constants[stmt.targets[0].id]=fold(stmt.value,constants)
            for node in ast.walk(tree):
                literal=string(node)
                if literal and literal.endswith('.py') and Path(literal).name==literal and (P/literal).is_file():
                    modules.append(P/literal)
                if isinstance(node,ast.Call) and ast.unparse(node.func).split('.')[-1] in ('import_module','__import__') and node.args:
                    names=[string(node.args[0]) or '']
                elif isinstance(node,ast.Import):
                    names=[a.name for a in node.names]
                elif isinstance(node,ast.ImportFrom):
                    anchor=path.parents[node.level-1] if node.level else P
                    prefix=(node.module or '').replace('.','/')
                    names=[(anchor/prefix).relative_to(P).as_posix()]
                    names.extend((anchor/prefix/a.name).relative_to(P).as_posix() for a in node.names)
                else:continue
                for name in names:
                    if name in ('','.'):continue
                    file=P/(name.replace('.','/')+'.py')
                    if file.exists():modules.append(file)
            self.assertNotIn(path.name,('legacy_bakeoff.py','c3_receipt.py','run_cases.py'))
            for node in ast.walk(tree):
                value=string(node)
                if not value:continue
                for word in ('hm treasury','departmental group','2024-25','audit opinion','approval workflow',
                             'questions.json','ink_reviewed.json'):
                    self.assertNotIn(word,value.casefold(),f'{path.name} line {node.lineno}')

        self.assertTrue({P/'b3_ink_coverage.py',P/'c1_label_chunk.py'} <= visited)
        self.assertIn(P/'lib_read.py',visited)
        self.assertIn(P/'answer_graph/checks.py',visited)

    def test_ui_contract(self):
        ui=(P/'ui.html').read_text()
        audited=ui[ui.index('function auditedAnswer'):ui.index('function turnHTML')]
        self.assertIn('of facts)',audited)
        self.assertIn('verification_scope',audited)
        self.assertIn('src.verification',audited)
        self.assertIn('held_back',audited)
        self.assertIn('data-export',audited)
        self.assertNotIn('2024-25',ui[ui.index('const EXAMPLES'):ui.index('const UNIT')])
        self.assertNotIn('%-d',(P/'ui_server.py').read_text())

    def setUp(self):
        daily=patch.dict(os.environ,DAILY_CAP_USD="0")
        daily.start()
        self.addCleanup(daily.stop)
        simulated=patch.dict(os.environ,SLICE_BUDGET_USD='3',ANSWER_BUDGET_USD='.5')
        simulated.start()
        self.addCleanup(simulated.stop)
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.api=Mock()
        self.api.messages.count_tokens.return_value=Obj(input_tokens=240)
        self.ledger=SliceLedger(Path(tmp.name)/'cost')
        self.models=Models(self.ledger,'answer','q',self.api)
        e=patch.dict(os.environ,ANSWER_BUDGET_USD='.5')
        e.start()
        self.addCleanup(e.stop)

    def reply(self,stop):
        return Obj(usage=Obj(input_tokens=240,output_tokens=90),stop_reason=stop,
                   content=[Obj(type='tool_use',name='record',input={'accepted':True})])

    def test_truncation_rejected_and_costed(self):
        self.api.messages.create.return_value=self.reply('max_tokens')
        with self.assertRaisesRegex(ValueError,'truncated twice'):
            self.models.request('ANSWER_MODEL','return',{},schema(accepted='boolean'),limit=100)
        self.assertEqual(len(self.models.calls),2)
        self.assertEqual([c['max_output'] for c in self.models.calls],[100,200])
        self.assertTrue(all(c['usd']>0 for c in self.models.calls))

    def test_custom_model_and_pricing(self):
        self.api.messages.create.return_value=self.reply('tool_use')
        with patch.dict(os.environ,CHECK_MODEL='example',MODEL_PRICES_JSON='{"example":[1,3]}'):
            self.models.request('CHECK_MODEL','verify',{},schema(accepted='boolean'))
        self.assertEqual(self.models.calls[0]['model'],'example')
        self.assertAlmostEqual(self.models.calls[0]['usd'],.00051)

    def test_superseded_quote_rejected(self):
        with self.assertRaisesRegex(ValueError,'superseded'):
            fact(dict(kind='message',text='Old decision',acts=[dict(span=[0,12],state='overridden')]),
                 dict(quote='decision'),self.models)

    def test_register_has_every_id_once(self):
        import re
        ids=re.findall(r'^\| ([HLR]\d+) \| (?:Fixed|Partial|Open) \|', (ROOT/'docs/ROUND2_PHASE2_4.md').read_text(),re.M)
        self.assertCountEqual(ids,[k+str(i+1) for k,n in [('H',54),('L',57),('R',35)] for i in range(n)])
