import unittest
from test_slice_graph import Script
from langgraph.checkpoint.memory import InMemorySaver
from answer_graph.graph import run_graph
import test_answer_graph as fixture


class EndToEnd(unittest.TestCase):
    def run_case(self, body, quote, interpretation=""):
        t = fixture.AnswerGraph()
        t.setUp()
        self.addCleanup(t.doCleanups)
        c = t.c
        c.rows = {
            "only": dict(
                source_id="only",
                document_id="a",
                file="memo",
                kind="text_section",
                page=1,
                pages=[1, 2],
                printed_page="iv",
                text="[memo | PDF page 1 (printed iv) | section: Updates | text layer]\n"
                + body,
            )
        }
        c.labels = {"a": {1: "iv", 2: "v"}}
        c.pages = {("a", 1): ["only"], ("a", 2): ["only"]}
        c.search = lambda *a: [c.rows["only"]]

        class Fake(Script):
            def request(self, role, prompt, data, schema, **kw):
                if role == "CHECK_MODEL":
                    return dict(pointers=[], verdict="supported")
                if role == "ANSWER_MODEL":
                    return dict(
                        facts=[
                            dict(
                                source_id="S1",
                                quote=quote,
                                interpretation=interpretation,
                            )
                        ],
                        calculations=[],
                        clarify="",
                    )
                raise ValueError("unexpected role")

        rec = run_graph(c, Fake(), InMemorySaver(), "What happened?", "continue")
        return rec

    def test_no_inverted_status(self):
        r = self.run_case(
            "The motion was not\n[continues on PDF page 2]\napproved.", "approved."
        )
        self.assertFalse(any("not" not in f["text"] for f in r["final"]))

    def test_no_lost_condition(self):
        r = self.run_case(
            "The contract is binding\n[continues on PDF page 2]\nonly after countersignature.",
            "The contract is binding",
            "The contract is binding",
        )
        self.assertFalse(any("only after" not in f["text"] for f in r["final"]))

    def test_no_lost_condition_inline(self):
        r = self.run_case(
            "[PDF page 1] The contract is binding\n[PDF page 2] only after countersignature.",
            "The contract is binding",
            "The contract is binding",
        )
        self.assertFalse(any("only after" not in f["text"] for f in r["final"]))

    def test_real_sentence(self):
        r = self.run_case(
            "The bill was lost.\n[continues on PDF page 2]\nThe motion passed.",
            "The motion passed.",
        )
        self.assertEqual(r["final"][0]["text"], "The motion passed.")


if __name__ == "__main__":
    unittest.main(verbosity=2)
