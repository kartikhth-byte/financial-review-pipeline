"""Check ingest indices, graph inputs and accounting using only synthetic records."""

import csv, json, sys, unittest, tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))
import test_reference_graph as reference
import test_answer_graph as fixture
from answer_graph.references import index_chunk, indexed_refs
from answer_graph.retrieval import build_tools
from answer_graph.models import digest


class BoundIndex(unittest.TestCase):
    def test_source_bound_reference_and_range(self):
        g = reference.ReferenceChecks()
        g.setUp()
        self.addCleanup(g.doCleanups)
        c = g.c
        source = c.rows["body1"]
        source["reference_index"] = index_chunk(dict(source, chunk_id="body1"))[
            "reference_index"
        ]
        pointer = list(indexed_refs(source))[0]
        tools = build_tools(c, None, None)
        args = dict(source_id="body1", ref_id=pointer["ref_id"])
        self.assertEqual(
            tools["follow_reference"].invoke(args)["results"][0]["pages"],
            list(range(2, 72)),
        )
        c.blocked = {"body4"}
        c.rows["body3"]["text"] = "z" * 333
        data = dict(document_id="a", page_from=2, page_to=71)
        first = tools["read_range"].invoke(data)
        last = tools["read_range"].invoke(dict(data, cursor=first["next_cursor"]))
        self.assertEqual(first["total"], 70)
        self.assertEqual(last["returned"], 20)
        self.assertEqual(first["results"][1]["sources"][0]["omitted_characters"], 113)
        self.assertEqual(first["results"][2]["sources"], [])
        c.blocked.add("body1")
        with self.assertRaises(ValueError):
            tools["follow_reference"].invoke(args)
        c.blocked.clear()
        source["text"] = "See pages 15–18."
        with self.assertRaises(ValueError):
            tools["follow_reference"].invoke(args)

    def test_selection_payload_matches_request(self):
        g = fixture.AnswerGraph()
        g.setUp()
        self.addCleanup(g.doCleanups)
        seen = []
        real = g.c.request

        def capture(role, prompt, data, *args, **kw):
            if role == "ANSWER_MODEL":
                seen.append(json.loads(json.dumps(data)))
            return real(role, prompt, data, *args, **kw)

        g.c.request = capture
        record = g.graph()
        requests = [
            r
            for step in record["steps_log"]
            for r in step.get("inputs", {}).get("evidence_requests", [])
        ]
        self.assertTrue(requests)
        from answer_graph.graph import restore_evidence_request
        restored = [restore_evidence_request(r, g.c) for r in requests]
        self.assertEqual(restored, seen)
        for r, payload in zip(requests, restored):
            self.assertNotIn("sources", r["data"])
            self.assertEqual(r["sha256"], digest(payload))
            self.assertEqual(set(r["source_map"]), {s["source_id"] for s in payload["sources"]})
            for item in payload["sources"]:
                self.assertEqual(
                    item["content"],
                    g.c.rows[r["source_map"][item["source_id"]]]["text"],
                )

    def test_visual_omission_and_disagreement_metadata(self):
        from test_correctness import fixture, invoke, write

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            first, second = fixture(root)
            first["parsing_res_list"].append(
                dict(
                    block_id=13,
                    block_label="image",
                    block_content="",
                    block_bbox=[0, 200, 100, 300],
                )
            )
            write(root / "raw/reader1_paddle/p001.json", first)
            for stage, extra in [
                ("b1_reconcile.py", ["--out", root / "stageB"]),
                (
                    "c1_label_chunk.py",
                    ["--out", root / "stageC", "--recon", root / "stageB"],
                ),
            ]:
                r = invoke(stage, "--run", root, *extra)
                self.assertEqual(r.returncode, 0, r.stderr)
            receipt = json.loads((root / "receipts/b1_reconcile.json").read_text())
            self.assertTrue(receipt["review_required"])
            self.assertEqual(
                receipt["review_counts"]["visual_without_transcription"], 1
            )
            with (root / "stageB/reports/disagreements.csv").open() as fh:
                skipped = [
                    r
                    for r in csv.DictReader(fh)
                    if r["status"] == "visual_without_transcription"
                ]
            self.assertEqual(
                [("1", "13")], [(r["page"], r["block_id"]) for r in skipped]
            )
            from storage_contract import load

            cols, rows = load(root, root / "stageC")["chunks"]
            readings = [
                item
                for row in rows
                for item in row[cols.index("metadata")].get("reader_differences", [])
            ]
            self.assertTrue(
                any(
                    "500" in x["reader_one"] and "900" in x["reader_two_page"]
                    for x in readings
                )
            )
