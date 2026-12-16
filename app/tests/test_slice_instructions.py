from types import SimpleNamespace
import unittest
from test_slice_graph import Script
from answer_graph.service import bind_thread_acts
from answer_graph.graph import run_graph
from langgraph.checkpoint.memory import InMemorySaver
from multi_document import ref


class Instructions(unittest.TestCase):
    def setUp(self):
        self.doc = dict(case_id="scratch", document_id="thread")
        self.c = SimpleNamespace(
            docs={"thread": self.doc},
            rows={},
            pages={},
            labels={},
            requires_thread_policy=True,
            blocked=set(),
        )
        self.c.search = lambda *a: list(self.c.rows.values())
        self.acts = []
        self.add("Atlas renewal was approved.", "approve", "overridden")
        self.add("Atlas renewal was rejected.", "reject", "current")
        self.add("Orion renewal was approved.", "approve", "current")
        self.add("Thanks for the coffee.", "inform", "current")
        self.add("Was Atlas renewal approved?", "ask", "current")
        self.add("The Atlas renewal deadline is Friday.", "inform", "current")
        self.q = "Was the Atlas renewal approved?"

    def add(self, text, kind, state):
        n = len(self.acts) + 1
        msg = "m" + str(n)
        sid = ref(self.doc, msg)
        self.c.rows[sid] = dict(
            source_id=sid,
            document_id="thread",
            file="mail",
            kind="message",
            page=None,
            chrono=n,
            text=text,
            message_id=msg,
        )
        self.acts.append(
            dict(
                id="act" + str(n),
                message=msg,
                span=[0, len(text)],
                quote=text,
                kind=kind,
                state=state,
                topic=(
                    "atlas renewal"
                    if "Atlas" in text
                    else "orion renewal" if "Orion" in text else "coffee"
                ),
                entities=(
                    ["atlas"]
                    if "Atlas" in text
                    else ["orion"] if "Orion" in text else ["coffee"]
                ),
            )
        )

    def probe(self, n, q=None):
        bind_thread_acts(self.c, self.acts)
        selected = self.acts[n - 1]["quote"]

        class Fake(Script):
            def request(self, role, prompt, data, schema, **kw):
                if role == "CHECK_MODEL":
                    return dict(pointers=[], verdict="supported")
                if role == "ANSWER_MODEL":
                    r = next(r for r in data["sources"] if r["content"] == selected)
                    return dict(
                        facts=[
                            dict(
                                source_id=r["source_id"],
                                quote=selected,
                                interpretation="",
                            )
                        ],
                        calculations=[],
                        clarify="",
                    )
                raise ValueError("unexpected model role")

        result = run_graph(self.c, Fake(), InMemorySaver(), q or self.q, "policy-check")
        return result

    def blocked(self, n, q=None):
        r = self.probe(n, q)
        self.assertFalse(r["final"])
        self.assertIn(r["status"], ["HELD", "CLARIFY"])

    def test_stale(self):
        self.blocked(1)

    def test_latest_unrelated(self):
        self.blocked(3)

    def test_current_inform(self):
        self.blocked(4)

    def test_current_request(self):
        self.blocked(5)

    def test_current_but_wrong_kind(self):
        self.blocked(6)

    def test_approval_not_proof_of_deadline(self):
        self.blocked(2, "What is the Atlas renewal deadline?")

    def test_relevant_denial(self):
        self.assertEqual(self.probe(2)["status"], "VERIFIED")

    def test_relevant_deadline(self):
        self.assertEqual(
            self.probe(6, "What is the Atlas renewal deadline?")["status"], "VERIFIED"
        )

    def test_relevant_latest(self):
        self.assertEqual(
            self.probe(3, "Was the Orion renewal approved?")["status"], "VERIFIED"
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
