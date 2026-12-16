from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))
from unittest import TestCase, main
import test_answer_graph as fixture
from answer_graph.graph import run_graph
from answer_graph.export import render_pdf
from langgraph.checkpoint.memory import InMemorySaver


class IndependentlyReplayedTrace(TestCase):
    def setUp(self):
        t = fixture.AnswerGraph()
        t.setUp()
        self.addCleanup(t.doCleanups)
        self.base = t
        self.rec = t.graph()

    def test_valid_formula_control(self):
        self.assertEqual(self.rec["status"], "VERIFIED")
        self.assertEqual(self.rec["derived"]["D1"]["formula"], "a+b")
        self.assertEqual(self.rec["derived"]["D1"]["inputs"], {"a": "F1", "b": "F2"})
        self.assertEqual(self.rec["derived"]["D1"]["value"], "3")
        self.assertEqual(self.rec, self.base.graph(replay=True))

    def test_numbered(self):
        self.assertEqual(
            [s["number"] for s in self.rec["steps_log"]],
            list(range(1, self.rec["steps"] + 1)),
        )
        self.assertTrue(all(step["decision"].strip() for step in self.rec["steps_log"]))

    def test_page_check_tool_provenance(self):
        for step in self.rec["steps_log"]:
            if step.get("tool") == "page_check":
                self.assertIn(step["input"]["source_id"], step["source_ids"])

    def test_calculation_tool_provenance(self):
        step = next(s for s in self.rec["steps_log"] if s.get("tool") == "calculate")
        self.assertEqual(set(step["source_ids"]), {"a1", "a2"})

    def test_final_line_kinds(self):
        self.assertEqual(
            [line.get("kind") for line in self.rec["final"]],
            ["reported", "reported", "calculated"],
        )

    def test_export(self):
        self.assertTrue(render_pdf(self.rec).startswith(b"%PDF"))


if __name__ == "__main__":
    main(verbosity=2)
