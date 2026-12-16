"""Offline R4 activation tests. No external credentials or remote model calls."""
import contextlib
import io
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace as S
import unittest
from unittest.mock import patch

import conversation_cli as cli
sys.path.insert(0, str(cli.ROOT / "app/tests"))
import test_process_email as fixtures


class PromptTests(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        stack.enter_context(patch.object(sys.stdout, "isatty", return_value=True))
        stack.enter_context(patch.object(sys.stdin, "isatty", return_value=True))
        self.prompt = stack.enter_context(patch.object(cli.getpass, "getpass", return_value=""))

    def test_no_implicit_approval(self):
        for values in ([""], ["0.25", "yes"], ["1", ""]):
            with patch("builtins.input", side_effect=values):
                self.assertIsNone(cli.authorization())
        self.prompt.assert_not_called()

    def test_noninteractive_refused(self):
        with patch.object(sys.stdin, "isatty", return_value=False), self.assertRaises(cli.Stop):
            cli.authorization()
        self.prompt.assert_not_called()

    def test_nonfinite_or_out_of_range(self):
        for amount in ("-1", "0", "0.00", "NaN", "inf", "2.01", "1e2", "0.005"):
            with patch("builtins.input", return_value=amount), self.assertRaises(cli.Stop):
                cli.authorization()
        self.prompt.assert_not_called()

    def test_empty_key_cancels(self):
        with patch("builtins.input", side_effect=["0.10", "ANALYZE"]):
            self.assertIsNone(cli.authorization())
        self.prompt.assert_called_once()

    def test_only_local_cases(self):
        with TemporaryDirectory() as d, patch.object(cli, "ROOT", Path(d).resolve()):
            root = cli.ROOT / "cases"
            root.mkdir()
            case = root / ("email-" + "0"*24)
            case.mkdir()
            self.assertEqual(cli.case_path(case), case)
            alias = root / ("email-" + "1"*24)
            alias.symlink_to(case)
            for path in (alias, root.parent / case.name, "relative", root / "shadow-test"):
                with self.assertRaises(cli.Stop):
                    cli.case_path(path)


class Stub:
    """Exercise the application's model client and actual budget reservation code."""
    def __init__(self, quote, kind):
        self.quote, self.kind = quote, kind
        self.messages = self
        self.sent = 0

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def count_tokens(self, **kwargs):
        return S(input_tokens=200)

    def create(self, **kwargs):
        self.sent += 1
        data = json.loads(kwargs['messages'][0]['content'][0]['text'])
        if isinstance(data, list):
            output = dict(roles=[],permissions=[dict(message=m['message'],decision='ordinary',
                          quote='',english=True) for m in data])
        else:
            output = dict(acts=[dict(kind=self.kind, quote=self.quote, topic='delivery',
                          entities=[], amounts=[], owner='', file='', implied='What was agreed?',
                          scope_restriction='', polarity='none', restriction_present=False, applies_to='self')])
        return S(usage=S(input_tokens=200, output_tokens=50), stop_reason='tool_use',
                 content=[S(type='tool_use',name='record',input=output)])


class ActivationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.helper = fixtures.ProcessEmail()
        fixtures.ProcessEmail.setUpClass()
        cls.addClassCleanup(fixtures.ProcessEmail.tearDownClass)

    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.dict(os.environ, self.helper.env))
        stack.enter_context(patch.object(cli.db, 'DSN', self.helper.env['PIPELINE_DSN']))
        self.conn = stack.enter_context(self.helper.connect())
        self.console = stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        self.authorize = stack.enter_context(patch.object(cli, 'authorization', return_value=('0.10','synthetic-only')))
        self.factory = stack.enter_context(patch('anthropic.Anthropic'))
        self.request = stack.enter_context(patch('httpx.Client.send', side_effect=AssertionError('network refused')))

    def tearDown(self):
        self.request.assert_not_called()
        self.assertNotIn('synthetic-only', self.console.getvalue())

    def import_mail(self, name, text, kind='ask', files=()):
        stub = Stub(text, kind)
        self.factory.return_value = stub
        process, receipt = self.helper.process(fixtures.mail(name,text,files), name,
                      env={'PIPELINE_CASE_PROOF':'1', 'RUN_BUDGET_USD':'0', 'OCR_BUDGET_USD':'0'})
        self.assertEqual(process.returncode, 0, process.stdout + process.stderr)
        case = self.helper.root / 'runs' / receipt['case_id']
        return case, stub

    def test_check_cancellation_and_persisted_result(self):
        case, client = self.import_mail('Approval', 'When is the delivery?')
        receipt = case / 'receipts/conversation.json'
        original = receipt.read_bytes()
        self.assertEqual(cli.activate(self.conn,case,False),0)
        self.authorize.assert_not_called()
        with patch.object(cli,'authorization',return_value=None):
            self.assertEqual(cli.activate(self.conn,case,True),0)
        self.factory.assert_not_called()
        self.assertEqual(receipt.read_bytes(),original)
        self.assertEqual(cli.activate(self.conn,case,True),0)
        self.assertEqual(client.sent,2)
        stored = cli.service.current(self.conn,case.name)
        self.assertEqual(stored['status'],'ok')
        self.assertEqual(len(stored['open_questions']),1)
        self.assertEqual(stored['case_id'],case.name)
        self.assertEqual(stored,json.loads(receipt.read_text()))
        self.assertNotIn('synthetic-only',receipt.read_text())
        self.assertEqual(os.environ['OCR_BUDGET_USD'],'0')
        self.assertAlmostEqual(cli.SliceLedger().cap,.08)
        self.assertGreater(cli.SliceLedger().preflight('intake',case.name)[0],0)
        with self.assertRaises(cli.Stop):
            cli.activate(self.conn,case,True)
        self.assertEqual(client.sent,2)
        self.authorize.assert_called_once()

    def test_changed_thread_blocks_before_authorization(self):
        case, client = self.import_mail('Mismatch', 'When is the collection?')
        ledger = cli.check(self.conn,case)
        ledger.parent.mkdir(exist_ok=True)
        ledger.write_text('interrupted')
        with self.assertRaisesRegex(cli.Stop,'budget entries'):
            cli.activate(self.conn,case,True)
        ledger.unlink()
        path = case / 'manifest/email_thread.json'
        messages = json.loads(path.read_text())
        messages[0]['body']='Changed after verification'
        path.write_text(json.dumps(messages))
        with self.assertRaisesRegex(cli.Stop,'stage checks'):
            cli.activate(self.conn,case,True)
        self.authorize.assert_not_called()
        self.assertEqual(client.sent,0)

    def test_concurrent_launch_rejected(self):
        case, client = self.import_mail('Lock', 'When does the ship arrive?')
        with (case / 'receipts/process_email.json').open('rb') as lock:
            cli.fcntl.flock(lock,cli.fcntl.LOCK_EX)
            with self.assertRaisesRegex(cli.Stop,'Another operator'):
                cli.activate(self.conn,case,True)
        self.authorize.assert_not_called()
        self.assertEqual(client.sent,0)

    def test_implied_question_passes_through_budgeted_answer_path(self):
        case, client = self.import_mail('Decision', 'We approve the delivery.', 'approve')
        def answer(conn,question,**kw):
            self.assertEqual(kw['models'].category,'intake')
            self.assertEqual(kw['models'].scope,case.name)
            with self.assertRaises(cli.service.BudgetStop):
                kw['models'].ledger.reserve('intake',case.name,0.11,'stub','answer')
            return dict(status='VERIFIED')
        with patch('answer_graph.service.answer',side_effect=answer) as ask:
            self.assertEqual(cli.activate(self.conn,case,True),0)
        ask.assert_called_once()
        stored = cli.service.current(self.conn,case.name)
        self.assertEqual(len(stored['implied']),1)
        self.assertEqual(len(stored['decisions']),1)

    def test_pending_permissions_block_implied_answers(self):
        case, client = self.import_mail('Restrictions', 'Do not read the attached plan until approval.', 'inform',
                           [('plan.txt',b'This schedule is under review.','text/plain')])
        with patch('answer_graph.service.answer',side_effect=AssertionError('No answer before review')) as ask:
            self.assertEqual(cli.activate(self.conn,case,True),3)
        ask.assert_not_called()
        stored = cli.service.current(self.conn,case.name)
        self.assertEqual(stored['review']['status'],'pending')
        self.assertFalse(stored['implied'])
        self.assertEqual(client.sent,2)

    def test_shell_preflight_and_noninteractive_run(self):
        # Install the same entry points around the fixture's real temporary PostgreSQL.
        import shutil
        import subprocess
        with TemporaryDirectory(dir=self.helper.root) as d:
            root = Path(d).resolve()
            for name in ('analyze-conversation.sh', 'conversation_cli.py', 'verify_case.py'):
                shutil.copyfile(cli.ROOT / name,root / name)
            (root / 'app/.pgdata').mkdir(parents=True)
            (root / 'app/.pgdata/pgdata').symlink_to(self.helper.root / 'pg')
            (root / 'app/pipeline').symlink_to(fixtures.PIPE)
            (root / 'bge').mkdir()
            (root / 'bge/model.safetensors').touch()
            (root / 'app/local.env').write_text(
                f'export PG_LOCAL=1 PG_BIN="{self.helper.bin}" PGDATA_ROOT="{root}/app/.pgdata"\n'
                f'export PY="{sys.executable}" PIPELINE_DSN="{self.helper.env["PIPELINE_DSN"]}"\n')
            mail = root / 'check.eml'
            mail.write_bytes(fixtures.mail('Shell', 'Is the checklist ready?', []))
            subprocess.run([sys.executable,str(fixtures.PIPE/'process_email.py'),'--eml',str(mail),
                            '--root',str(root/'cases'),'--workers','1'], check=True,
                           env={**self.helper.env,'PIPELINE_CASE_PROOF':'1','RUN_BUDGET_USD':'0'},
                           capture_output=True,timeout=90)
            case, = (root/'cases').glob('email-*')
            receipt = case/'receipts/conversation.json'
            original = receipt.read_bytes()
            for flag,code,message in [('--check',0,'Local checks passed'),
                                      ('--run',2,'interactive terminal')]:
                p = subprocess.run(['bash','analyze-conversation.sh',flag,str(case)],cwd=root,
                        stdin=subprocess.DEVNULL,capture_output=True,text=True,timeout=60,
                        env={'HOME':os.environ['HOME'],'PATH':os.environ['PATH'],
                             'RUN_BUDGET_USD':'0','HF_HUB_OFFLINE':'1'})
                self.assertEqual(p.returncode,code,p.stderr+p.stdout)
                self.assertIn(message,p.stderr+p.stdout)
                self.assertEqual(receipt.read_bytes(),original)
                self.assertFalse((case.parent/'.budgets').exists())

    def test_state_change_during_prompt_blocks_model(self):
        case, client = self.import_mail('Late drift', 'Is this the latest draft?')
        def change():
            # State changes after the preflight and before a model client can be made.
            receipt = case / 'receipts/conversation.json'
            receipt.write_text(json.dumps({'status':'ok'}))
            return ('0.25','synthetic-only')
        self.authorize.side_effect = change
        with self.assertRaisesRegex(cli.Stop,'already exists'):
            cli.activate(self.conn,case,True)
        self.factory.assert_not_called()
        self.assertEqual(client.sent,0)
