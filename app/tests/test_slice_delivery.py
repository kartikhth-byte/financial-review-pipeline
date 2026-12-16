"""Product audit repros. Only temporary synthetic artifacts are used."""

from pathlib import Path
import json
import os
import subprocess
import sys
import tempfile
import unittest
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pipeline"))
import mail_batch
from b2_arithmetic import inspect
from answer_graph.graph import instruction_evidence
from t1_text_layer import ocr_page, pick_period
from conversation.understanding import record
from test_conversation_graph import act, thread


class Delivery(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.tmp = Path(d.name)

    def test_batch_preserves_quoted_from_and_counts_duplicate(self):
        src = self.tmp / "inbox.mbox"
        first = b"From: a@example.org\nSubject: Billing\n\n>From the client\n"
        second = b"From: b@example.org\nSubject: Request\n\nPlease respond\n"
        delimiter = b"From envelope@example.org Mon Mar  2 09:30:00 2026\n"
        src.write_bytes(delimiter + first + delimiter + second + delimiter + first)
        with patch.object(mail_batch, "deliver", return_value=dict(exit=0)) as submit:
            path, receipt = mail_batch.batch([src], self.tmp / "new")
        self.assertEqual(receipt, json.loads(path.read_text()))
        self.assertEqual(submit.call_count, 2)
        self.assertEqual(
            submit.call_args_list[0].args[0], first.replace(b">From", b"From")
        )
        self.assertEqual(receipt["messages"][-1]["original"], [1, 1])
        self.assertEqual(receipt["status"], "ok")

    def test_batch_refuses_ambiguous_mail_and_trial_roots(self):
        path = self.tmp / "inbox.mbox"
        path.write_bytes(b"From in the middle of a sentence\n")
        with patch.object(mail_batch, "deliver") as child:
            _, result = mail_batch.batch(
                [path, self.tmp / "legacy.msg"], self.tmp / "new"
            )
            self.assertEqual(
                [m["status"] for m in result["messages"]], ["held", "held"]
            )
            (self.tmp / ".supervised").touch()
            with self.assertRaises(ValueError):
                mail_batch.batch([path], self.tmp / "nested")
            child.assert_not_called()

    def test_batch_submits_only_to_zero_budget_regular_path(self):
        with patch.object(
            mail_batch.subprocess, "run", return_value=SimpleNamespace(returncode=1)
        ) as run:
            result = mail_batch.deliver(b"From: a@b\n\nText", self.tmp)
        self.assertEqual(result["exit"], 1)
        args = run.call_args
        self.assertEqual(Path(args.args[0][1]), ROOT / "pipeline/process_email.py")
        for key in ("SLICE", "RUN", "OCR", "ANSWER"):
            self.assertEqual(args.kwargs["env"][key + "_BUDGET_USD"], "0")

    def test_generic_demo_copies_first_pdf_by_content(self):
        msg = EmailMessage()
        msg["From"] = "sender@example.org"
        msg.set_content("Demonstration")
        msg.add_attachment(
            b"Data",
            maintype="application",
            subtype="octet-stream",
            filename="Financial.pdf",
        )
        raw = b"%PDF-1.7\n" + b"example" * 100
        msg.add_attachment(
            raw,
            maintype="application",
            subtype="octet-stream",
            filename="Quarter 4.bin",
        )
        src = self.tmp / "demo.eml"
        src.write_bytes(msg.as_bytes())
        out = self.tmp / "derived.eml"
        subprocess.run(
            [sys.executable, ROOT / "demos/make_email.py", src, "corrupt_pdf", out],
            check=True,
            capture_output=True,
        )
        parts = list(
            BytesParser(policy=policy.default)
            .parsebytes(out.read_bytes())
            .iter_attachments()
        )
        self.assertEqual(parts[0].get_payload(decode=True), b"Data")
        self.assertEqual(parts[1].get_payload(decode=True), raw[: len(raw) // 2])
        self.assertEqual(parts[1].get_filename(), "Quarter 4.bin")
        shell = (ROOT / "demos/run_demos.sh").read_text()
        for fixture in ("OFFSET 500", "36.6 MB", "p100.json", "10M"):
            self.assertNotIn(fixture, shell)

    def test_disputed_and_missing_operands_cannot_confirm_a_sum(self):
        cells = [
            dict(
                table="q",
                row_index=i,
                col_index=1,
                row_label=label,
                value=value,
                status="agreed",
            )
            for i, (label, value) in enumerate(
                [("North", "100"), ("West", "250"), ("المجموع", "350")]
            )
        ]
        self.assertTrue(all(r["arith_confirmed"] for r in inspect(cells)[0]))
        for value in (None, "", "–", "-"):
            cells[0]["value"] = value
            self.assertEqual(inspect(cells)[1][0]["result"], "no_numeric")
        cells[0].update(value="100", status="disagree_unresolved", r2="100")
        self.assertEqual(inspect(cells)[1][0]["result"], "no_numeric")
        cells[0].update(status="agreed", value="112")
        self.assertEqual(inspect(cells)[0][-1]["arithmetic_status"], "discrepancy")
        (self.tmp / "canonical").mkdir()
        path = self.tmp / "canonical/cells.jsonl"
        original = "".join(json.dumps(x) + "\n" for x in cells)
        path.write_text(original)
        subprocess.run(
            [sys.executable, ROOT / "pipeline/b2_arithmetic.py", "--out", self.tmp],
            check=True,
            capture_output=True,
        )
        self.assertEqual(path.read_text(), original)
        self.assertEqual(
            json.loads((self.tmp / "reports/arithmetic_cells.json").read_text())[
                "outcomes"
            ][-1]["arithmetic_status"],
            "discrepancy",
        )

    def test_quarter_and_fiscal_year_stay_together(self):
        self.assertEqual(pick_period("Net sales", "Q3 2025")[0].lower(), "q3 2025")

    def test_installed_language_selection_is_an_argument(self):
        with patch.dict(os.environ, PIPELINE_OCR_LANGUAGES="eng+deu"), patch(
            "t1_text_layer.subprocess.run"
        ) as run:
            run.return_value = SimpleNamespace(returncode=0, stdout="")
            ocr_page("demo.png", "tesseract")
            self.assertIn("eng+deu", run.call_args.args[0])
            os.environ["PIPELINE_OCR_LANGUAGES"] = "--other-option"
            with self.assertRaises(ValueError):
                ocr_page("demo.png", "tesseract")
            self.assertEqual(run.call_count, 1)

    def test_parser_environment_retains_only_nonsecret_ocr_settings(self):
        from upload_jobs import offline_environment

        config = dict(
            PIPELINE_OCR_LANGUAGES="eng+deu",
            PIPELINE_OSD_CONFIDENCE="3",
            PIPELINE_RENDER_WORKERS="2",
        )
        with patch.dict(os.environ, **config, ANTHROPIC_API_KEY="synthetic"):
            result = offline_environment()
            self.assertEqual({k: result[k] for k in config}, config)
            self.assertNotIn("ANTHROPIC_API_KEY", result)

    def test_approval_requires_current_nonquestion_citation(self):
        corpus = SimpleNamespace(
            requires_thread_policy=True,
            rows={"m": dict(kind="message", text="approved.", acts=[])},
        )
        facts = {
            "F1": dict(source=dict(source_id="m", document_id="thread", span=[2, 9]))
        }
        q = "Was this approved?"
        for state, kind in [
            ("current", "ask"),
            ("overridden", "approve"),
            ("uncertain", "approve"),
        ]:
            corpus.rows["m"]["acts"] = [dict(span=[0, 10], state=state, kind=kind)]
            self.assertTrue(instruction_evidence(q, corpus, facts))
        corpus.rows["m"]["acts"][0].update(state="current")
        self.assertIsNone(instruction_evidence(q, corpus, facts))
        self.assertTrue(instruction_evidence(q, corpus, {}))
        self.assertIsNone(instruction_evidence("Total sales?", corpus, {}))

    def test_wrapped_negative_decision_remains_uncertain(self):
        message = thread("The request is not\napproved.")[0]
        self.assertEqual(
            record(message, act("approve", "approved."))["state"], "uncertain"
        )

    def test_live_renderer_contract(self):
        import shutil

        if not shutil.which("node"):
            self.skipTest("Node is required to exercise UI rendering")
        import test_answer_graph

        fixture = test_answer_graph.AnswerGraph()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        result = subprocess.run(
            ["node", ROOT / "tests/slice_ui.js"],
            cwd=ROOT,
            env={"PATH": os.environ["PATH"]},
            text=True,
            input=json.dumps(fixture.graph()),
            capture_output=True,
            timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Clickable trace citations 14/14", result.stdout)
