import unittest, json, copy
import test_slice_navigation as test_navigation
from answer_graph.graph import run_graph
from answer_graph.models import digest
from answer_graph.references import index_chunk, indexed_refs
from answer_graph.retrieval import build_tools
from langgraph.checkpoint.memory import InMemorySaver


class Delta(unittest.TestCase):
    def setUp(self):
        t = test_navigation.LongTests()
        t.setUp()
        self.addCleanup(t.doCleanups)
        self.t = t
        self.c = t.c
        self.saver = InMemorySaver()
        for k, r in self.c.rows.items():
            r.update(
                reference_index=index_chunk(dict(r, chunk_id=k))["reference_index"]
            )
        self.tools = build_tools(self.c, None, None)

    def test_multibatch(self):
        data = []
        old = self.t.models.request

        def capturing(role, prompt, payload, *a, **kw):
            if role == "ANSWER_MODEL":
                data.append(copy.deepcopy(payload))
            return old(role, prompt, payload, *a, **kw)

        self.t.models.request = capturing
        args = self.c, self.t.models, self.saver, "Who won the tender?", "ref-delta"
        out = run_graph(*args)
        self.assertEqual(len(out["pages_used"]), 74)
        req = [
            r
            for step in out["steps_log"]
            for r in step.get("inputs", {}).get("evidence_requests", [])
        ]
        self.assertEqual(len(req), 4)
        from answer_graph.graph import restore_evidence_request
        restored = [restore_evidence_request(r, self.c) for r in req]
        self.assertEqual(restored, data)
        for r, payload in zip(req, restored):
            self.assertNotIn("sources", r["data"])
            self.assertEqual(r["sha256"], digest(payload))
            self.assertEqual(set(r["source_map"]), {s["source_id"] for s in payload["sources"]})
            for item in payload["sources"]:
                self.assertEqual(
                    item["content"],
                    self.c.rows[r["source_map"][item["source_id"]]]["text"],
                )
        self.assertEqual(run_graph(*args, replay=True), out)
        self.assertEqual(len(data), 4)

    def test_range_tools(self):
        pointer = next(indexed_refs(self.c.rows["s1"]))
        follow = self.tools["follow_reference"]
        read = self.tools["read_range"]
        got = follow.invoke(dict(source_id="s1", ref_id=pointer["ref_id"]))["results"][
            0
        ]
        self.assertEqual(got["pages"], list(range(2, 74)))
        with self.assertRaises(ValueError):
            follow.invoke(dict(source_id="s73", ref_id=pointer["ref_id"]))
        self.c.blocked = {"s71"}
        data = dict(document_id="a", page_from=2, page_to=73)
        pages = (
            read.invoke(data)["results"] + read.invoke(dict(data, cursor=50))["results"]
        )
        self.assertEqual([p["page"] for p in pages], got["pages"])
        self.assertEqual(pages[69]["sources"], [])

    def test_index_target_drift(self):
        r = self.c.rows["s1"]
        r["reference_index"]["refs"][0]["target"] = "76"
        try:
            ref = next(indexed_refs(r))
            item = self.tools["follow_reference"].invoke(
                dict(source_id="s1", ref_id=ref["ref_id"])
            )["results"][0]
        except ValueError:
            return
        self.assertEqual(
            item["pages"],
            list(range(2, 74)),
            (item["printed"], item["target"], item["pages"]),
        )

    def test_index_missing_ref(self):
        r = self.c.rows["s1"]
        r["reference_index"]["refs"].clear()
        try:
            items = list(indexed_refs(r))
        except ValueError:
            return
        self.assertTrue(items)


if __name__ == "__main__":
    unittest.main(verbosity=2)
