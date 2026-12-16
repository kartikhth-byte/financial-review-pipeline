"""Synthetic long-range navigation and provenance exercises with an in-memory checkpointer."""

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))
import json, unittest
from pathlib import Path
from langgraph.checkpoint.memory import InMemorySaver
from answer_graph.graph import run_graph
import test_answer_graph as fixture
from test_slice_graph import Script


class LongTests(unittest.TestCase):
    def setUp(self):
        t = fixture.AnswerGraph()
        t.setUp()
        self.addCleanup(t.doCleanups)
        self.c = c = t.c
        c.rows = {}
        c.pages = {}
        c.labels = {"a": {}}
        for p in range(1, 77):
            k = "s" + str(p)
            terms = (
                "The engineering team discussed the next review in the ordinary course of business. "
                * 35
            )
            c.rows[k] = dict(
                source_id=k,
                document_id="a",
                file="Technical report",
                page=p,
                kind="text_section",
                text=terms,
            )
            c.labels["a"][p] = str(p)
            c.pages["a", p] = [k]
        c.rows["s1"]["text"] = "See pages 2–73."
        c.rows["s73"]["text"] += "See page 76."
        self.answer = "The chosen contractor was Blue Sky."
        c.rows["s76"]["text"] += self.answer
        c.search = lambda *a: [c.rows["s1"]]
        self.seen = []
        s = self

        class Fake(Script):
            def request(self, role, prompt, data, schema, **kw):
                if role == "CHECK_MODEL":
                    return dict(pointers=[], verdict="supported")
                if role == "ANSWER_MODEL":
                    s.seen.append(
                        [(r["page"], len(r["content"])) for r in data["sources"]]
                    )
                    choices = [
                        dict(
                            source_id=r["source_id"], quote=s.answer, interpretation=""
                        )
                        for r in data["sources"]
                        if s.answer in r["content"]
                    ]
                    return dict(facts=choices, calculations=[], clarify="")
                raise ValueError("unexpected request role")

        self.models = Fake()

    def test_long_range(self):
        rec = run_graph(
            self.c, self.models, InMemorySaver(), "Who won the tender?", "long-range"
        )

        self.assertEqual(len(rec["pages_used"]), 74)
        self.assertTrue(
            any(f["text"] == self.answer for f in rec["final"]), rec["held_back"][:1]
        )
        self.assertTrue(all(b["status"] == "resolved" for b in rec["branches"]))

    def test_context_exhaustion_never_certifies(self):
        self.c.rows["s76"]["text"] = "Irrelevant words. " * 10000 + self.answer
        rec = run_graph(
            self.c, self.models, InMemorySaver(), "Who won the tender?", "max"
        )
        if self.answer not in str(rec["final"]):
            self.assertNotEqual(rec["status"], "VERIFIED")
            self.assertTrue(
                any(
                    b["status"] == "unresolved" and b.get("reason")
                    for b in rec["branches"]
                )
            )

    def test_missing_steps_have_readable_reason(self):
        self.c.rows["s1"]["text"] = "See page 12."
        rec = run_graph(
            self.c, self.models, InMemorySaver(), "Who won the tender?", "small"
        )
        nodes = [
            s
            for s in rec["steps_log"]
            if s.get("node") in ("collect", "follow_refs", "read_batches")
        ]
        bad = [
            s["node"]
            for s in nodes
            if s.get("decision") in (None, "completed") and not s.get("outputs")
        ]
        self.assertFalse(bad)


if __name__ == "__main__":
    unittest.main(verbosity=2)
