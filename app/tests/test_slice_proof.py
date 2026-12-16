"""Independent offline review with synthetic mail, temporary copies and a real scripted answer graph."""

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))
import os, sys, json, unittest, collections, hashlib
from pathlib import Path
from copy import deepcopy
from unittest.mock import Mock
from admin.proof import examine, answer_rows
from admin.screen import ensure_case_proof
import test_admin_proof as existing
import test_answer_graph as scripted


class Case(unittest.TestCase):
    def setUp(self):
        self.fx = existing.Proof()
        self.fx.setUp()
        self.addCleanup(self.fx.doCleanups)
        self.case = self.fx.case
        self.assertFalse(self.red(), "intact control fails")

    def red(self):
        return [
            r for r in examine(self.case, self.fx.fetch, self.fx.answers) if r["red"]
        ]

    def require_stage(self, stage):
        rows = self.red()
        self.assertIn(stage, [r["stage"] for r in rows], rows)

    def update(self, file, fn):
        f = self.case / file
        x = json.loads(f.read_text())
        fn(x)
        f.write_text(json.dumps(x))

    def test_receipt_intake_deleted(self):
        (self.case / "receipts/a1_intake.json").unlink()
        self.require_stage("intake")

    def test_receipt_admission_deleted(self):
        (self.case / "receipts/a2_admission.json").unlink()
        self.require_stage("admission")

    def test_receipt_processor_deleted(self):
        (self.case / "receipts/process_email.json").unlink()
        self.require_stage("processing")

    def test_deleted_page_manifest(self):
        (self.case / "documents/01/manifest/pages.csv").unlink()
        self.require_stage("rendering")

    def test_omitted_document_run(self):
        self.update(
            "receipts/process_email.json", lambda x: x["documents"][1].pop("run")
        )
        self.require_stage("processing")

    def test_changed_mime_outcome(self):
        def mutate(rows):
            for x in rows:
                if x.get("role") == "body_plain":
                    x.pop("outcome")
                    x.pop("reason", None)

        self.update("manifest/mime_parts.json", mutate)
        self.require_stage("intake")

    def test_removed_reader_receipt(self):
        (self.case / "documents/01/receipts/t1_text_layer.json").unlink()
        self.require_stage("reader")

    def test_proof_required_but_empty(self):
        self.update(
            "receipts/process_email.json",
            lambda x: x.update(
                proof_required=True, proof_pending=False, proof_mismatches=0
            ),
        )
        (self.case / "receipts/stage_counts.json").write_text(
            json.dumps(dict(case_id="example", red=0, rows=[]))
        )
        conn = Mock()
        conn.execute.return_value.fetchone.return_value = (None,)
        with self.assertRaises(ValueError):
            ensure_case_proof(
                conn,
                [dict(case_id="example", run_path=str(self.case / "documents/01"))],
            )


class Answer(unittest.TestCase):
    def setUp(self):
        g = scripted.AnswerGraph()
        g.setUp()
        self.addCleanup(g.doCleanups)
        self.rec = g.graph()
        self.assertEqual(self.rec["status"], "VERIFIED")
        self.assertFalse(self.red(), "intact control fails")
        self.steps = self.rec["steps_log"]

    def red(self):
        return [r for r in answer_rows("example", [self.rec]) if r["red"]]

    def test_deleted_search_output(self):
        x = next(s for s in self.steps if s.get("tool") == "search")
        x.pop("output")
        self.assertTrue(self.red())

    def test_deleted_whole_search(self):
        self.steps.remove(next(s for s in self.steps if s.get("tool") == "search"))
        self.assertTrue(self.red())

    def test_deleted_all_page_checks(self):
        self.steps.remove(next(s for s in self.steps if s.get("node") == "page_check"))
        self.assertTrue(self.red())

    def test_repeated_step_number(self):
        self.steps[-1]["number"] = self.steps[-2]["number"]
        self.assertTrue(self.red())

    def test_deleted_read_page_attested_by_visited(self):
        self.steps.remove(next(s for s in self.steps if s.get("tool") == "read_page"))
        self.rec["steps"] = len(self.steps)
        for n, s in enumerate(self.steps, 1):
            s["number"] = n
        self.assertTrue(self.rec["pages_used"])
        self.assertTrue(self.red())

    def test_page_check_missing_claim_input(self):
        x = next(s for s in self.steps if s.get("node") == "page_check")
        x["outputs"].pop("checks")
        self.assertTrue(self.red())

    def test_incorrect_result_id(self):
        x = next(s for s in self.steps if s.get("tool") == "search")
        x["output"]["results"][0]["source_id"] = "other"
        self.assertTrue(self.red())


if __name__ == "__main__":
    unittest.main(verbosity=2)
