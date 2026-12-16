import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))
import test_slice_instructions as instructions, unittest
from answer_graph.service import bind_thread_acts
from test_slice_graph import Script
from answer_graph.graph import run_graph
from langgraph.checkpoint.memory import InMemorySaver


class MultiAct(unittest.TestCase):
    def test_combined(self):
        t = instructions.Instructions("test_stale")
        t.setUp()
        bind_thread_acts(t.c, t.acts)
        chosen = {a["quote"] for a in t.acts[1:3]}

        class Fake(Script):
            def request(self, role, prompt, data, schema, **kw):
                if role == "CHECK_MODEL":
                    return dict(pointers=[], verdict="supported")
                return dict(
                    facts=[
                        dict(
                            source_id=r["source_id"],
                            quote=r["content"],
                            interpretation="",
                        )
                        for r in data["sources"]
                        if r["content"] in chosen
                    ],
                    calculations=[],
                    clarify="",
                )

        result = run_graph(t.c, Fake(), InMemorySaver(), t.q, "mixed-check")
        self.assertFalse(
            result["status"] == "VERIFIED"
            and any("Orion" in f["text"] for f in result["final"])
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
