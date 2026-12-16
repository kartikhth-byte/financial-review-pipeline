"""Integration checks for runtime choices and continuation boundaries."""

from pathlib import Path
import os, subprocess, sys, unittest, json
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pipeline"))
from answer_graph.continuation import resolve
from o1_office import Builder
from b2_arithmetic import inspect
from ink_tokens import ocr_tokens, unread_tokens
from lib_read import is_num
import test_answer_graph as fixture


class Boundaries(unittest.TestCase):
    def test_clarification_is_scoped_and_one_use(self):
        record = dict(
            question="Which units?", status="CLARIFY", checkpoint_id="trusted"
        )
        pending = dict(
            request_id="turn1", status="CLARIFY", corpus_fp="policy", record=record
        )
        for history, fp, rid in (
            ([], "policy", "turn1"),
            ([pending], "other", "turn1"),
            ([pending], "policy", "trusted"),
            ([pending, dict(pending, status="VERIFIED")], "policy", "turn1"),
        ):
            with self.assertRaises(ValueError):
                resolve(history, fp, rid, "Euros")
        self.assertEqual(
            resolve([pending], "policy", "turn1", "Euros"),
            ("Which units?", dict(checkpoint="trusted", reply="Euros")),
        )

    def test_interrupted_checkpoint_is_consumed(self):
        g = fixture.AnswerGraph()
        g.setUp()
        self.addCleanup(g.doCleanups)
        original = g.c.proposal
        g.c.proposal = dict(facts=[], calculations=[], clarify="Which period?")
        asked = g.graph()
        prior = [
            dict(
                request_id="turn",
                record=asked,
                status=asked["status"],
                corpus_fp="scope",
            )
        ]
        question, reply = resolve(prior, "scope", "turn", "Current")
        self.assertEqual(question, asked["question"])
        self.assertEqual(reply["checkpoint"], asked["checkpoint_id"])
        g.c.proposal = original
        self.assertEqual(g.graph(resume=reply["reply"])["status"], "VERIFIED")
        with self.assertRaises(ValueError):
            g.graph(resume="Another")

    def test_long_native_units_reassemble(self):
        for body in ["à  £5\n" * 750, "請審核新合約。" * 690, "s" * 9000]:
            b = Builder("native", "text")
            b.text_chunks(4, "text", [(b.unit("original"), body, False)])
            self.assertGreater(len(b.chunks), 1)
            self.assertEqual([k for c in b.chunks for k in c["source_units"]], b.units)
            self.assertEqual(len(b.units), len(set(b.units)))
            offset = 0
            for chunk in b.chunks:
                self.assertEqual(chunk["page"], 4)
                self.assertEqual(chunk["parent_unit"], "original")
                lo, hi = chunk["source_span"]
                self.assertEqual(lo, offset)
                self.assertLessEqual(hi - lo, 2400)
                self.assertEqual(chunk["text"].split("\n", 1)[1], body[lo:hi])
                offset = hi
            self.assertEqual(offset, len(body))

    def test_tesseract_unicode_omission(self):
        text = "سرمایہ ۵۷۶ 修正申告 بيان"
        self.assertEqual(ocr_tokens(text), text.split())
        self.assertEqual(unread_tokens(ocr_tokens(text), text), [])
        self.assertIn("修正申告", unread_tokens(ocr_tokens(text), "سرمایہ ۵۷۶ بيان"))

    def test_foreign_number_conventions(self):
        for values, expected in [
            (["€1.234,50", "€1.000,50", "€2.235,00"], True),
            (["1.234,50", "1,000.50", "2.235,00"], False),
            (["1,200", "2,300", "3,500"], False),
            (["-45", "45", "0"], True),
        ]:
            for value in values:
                self.assertTrue(is_num(value))
            cells = [
                dict(
                    table="x",
                    row_index=i,
                    col_index=0,
                    row_label=h,
                    col_header="EUR",
                    unit="EUR",
                    status="agreed",
                    value=v,
                )
                for i, (v, h) in enumerate(zip(values, ["East", "West", "Total"]))
            ]
            self.assertEqual(inspect(cells)[0][-1]["arith_confirmed"], expected)

    def test_local_reader_limits_and_config(self):
        for variable, value in [
            ("PADDLE_VLLM_PORT", "65536"),
            ("PADDLE_TIMEOUT_SECONDS", "7201"),
            ("PADDLE_VLLM_PORT", "8000/a"),
        ]:
            r = subprocess.run(
                ["bash", ROOT / "pipeline/a4_reader1_paddle.sh"],
                env={"PATH": os.environ["PATH"], variable: value},
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("STOP: invalid", r.stdout)
        r = subprocess.check_output(
            [
                "bash",
                "-c",
                'source "$1"; echo "$EMBED_DIM"',
                "env",
                ROOT / "pipeline/env.sh",
            ],
            env={"PATH": os.environ["PATH"], "EMBED_DIM": "1024"},
            text=True,
        )
        self.assertEqual(r.strip(), "1024")

    def test_held_causes_counted_separately(self):
        from admin import screen
        import tempfile

        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "receipts").mkdir()
            (root / "receipts/process_email.json").write_text('{"case_id":"demo"}')
            with patch.object(screen, "examine", return_value=[]):
                a = [dict(status="HELD", reason="too many tokens")] * 2 + [
                    dict(status="HELD", reason="missing source"),
                    dict(status="VERIFIED"),
                ]
                self.assertEqual(
                    screen.screen(None, root, answers=a)["held_by_reason"],
                    {"too many tokens": 2, "missing source": 1},
                )


class Attribution(unittest.TestCase):
    def test_nesting_carriers_are_not_quoted_senders(self):
        from email.message import EmailMessage
        from email_thread import parse_email

        child = None
        for i in reversed(range(3)):
            m = EmailMessage()
            m["From"] = f"sender{i}@example.org"
            m.set_content(f"Envelope {i}")
            m.add_attachment(
                f"report{i}".encode(),
                maintype="application",
                subtype="octet-stream",
                filename=f"file{i}.bin",
            )
            if child:
                m.add_attachment(child)
            child = m
        parsed = parse_email(child.as_bytes())
        messages = {m["msg_key"]: m["body"] for m in parsed["messages"]}
        self.assertEqual(len(parsed["attachments"]), 3)
        for i, file in enumerate(parsed["attachments"]):
            self.assertEqual(messages[file["carrier_message"]].strip(), f"Envelope {i}")

    def test_document_tool_keeps_carrier_and_approval_separate(self):
        from types import SimpleNamespace
        from answer_graph.retrieval import build_tools
        from answer_graph.service import bind_attachments
        from multi_document import ref

        docs = {
            k: dict(document_id=k, case_id="case", document_name=k)
            for k in ["thread", "a"]
        }
        rows = {
            ref(docs["thread"], k): dict(
                kind="message", chrono=i, source_id=ref(docs["thread"], k)
            )
            for i, k in enumerate(["M1", "M2"])
        }
        corpus = SimpleNamespace(docs=docs, rows=rows, pages={("a", 3): []})
        f = dict(
            document_id="a", decision="consider", carrier_message="M1", message="M2"
        )
        bind_attachments(
            corpus, [f, dict(f, document_id="excluded", decision="ignore")]
        )
        tools = build_tools(corpus, None, None)
        inventory = tools["list_documents"].invoke({})
        self.assertEqual(
            inventory["results"][1]["messages"],
            [
                dict(source_id="case/thread::M1", role="attached"),
                dict(source_id="case/thread::M2", role="instruction"),
            ],
        )
        self.assertNotIn("excluded", json.dumps(tools["get_email_thread"].invoke({})))
