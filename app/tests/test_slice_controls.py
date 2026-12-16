"""Offline controls independent of any recorded customer material."""

import json, os, sys, tempfile, unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))


class Controls(unittest.TestCase):
    def test_script_and_orientation_disagreement_is_visible(self):
        from admin.screen import reader_warnings

        with tempfile.TemporaryDirectory() as d:
            run = Path(d)
            reader = run / "raw/reader2_sonnet"
            reader.mkdir(parents=True)
            for i, seen in [(1, "upright"), (2, "rotated_90")]:
                (reader / f"p{i:03d}.json").write_text(
                    json.dumps(dict(page_orientation_seen=seen))
                )
            data = dict(
                orientation_uncertain_pages=[1, 2, 3],
                script_observations=[dict(page=1, osd_script="Cyrillic")],
            )
            rows = list(reader_warnings(run, "doc", data))
            self.assertEqual(rows[0]["script"]["osd_script"], "Cyrillic")
            self.assertIn("upright", rows[0]["reason"])
            self.assertIn("conflict", rows[1]["reason"])
            self.assertIn("unavailable", rows[2]["reason"])

    def test_embedding_dimension_comes_from_selected_model(self):
        import embed

        model = Mock()
        model.get_sentence_embedding_dimension.return_value = 768
        with patch.dict(os.environ, EMBED_DIM="auto"), patch.object(
            embed, "_model", model
        ):
            with patch.object(embed, "BACKEND", "st:local"):
                self.assertEqual(embed.dimension(), 768)
            with patch.object(embed, "BACKEND", "hash"):
                with self.assertRaises(ValueError):
                    embed.dimension()

    def test_row_code_configuration_and_numeric_guard(self):
        from lib_read import grid_to_table

        grid = [
            ["Code", "Name", "Amount"],
            ["ABC", "Labels", "10"],
            ["520", "Invoices", "45"],
        ]
        with patch.dict(os.environ, PIPELINE_ROW_LABELS="second"):
            t = grid_to_table(grid, [True, False, False])
            self.assertEqual([r["label"] for r in t["rows"]], ["Labels", "Invoices"])
            self.assertEqual(t["layout"]["confidence"], "configured")
            with self.assertRaises(ValueError):
                grid_to_table([["A", "20"], ["B", "30"]])
        with patch.dict(os.environ, PIPELINE_ROW_LABELS="first"):
            self.assertEqual(
                grid_to_table(grid, [True, False, False])["rows"][0]["label"], "ABC"
            )

    def test_planted_table_and_paragraph_losses_reach_admin(self):
        from test_correctness import fixture, write, invoke
        from PIL import Image, ImageDraw
        from admin.screen import reader_warnings

        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            fixture(root)
            (root / "pages").mkdir()
            (root / "bin").mkdir()
            image = Image.new("RGB", (800, 500), "white")
            draw = ImageDraw.Draw(image)
            draw.rectangle((210, 80, 315, 210), fill="black")
            draw.rectangle((500, 310, 595, 410), fill="black")
            draw.rectangle((55, 70, 58, 73), fill="black")
            image.save(root / "pages/p001.png")
            write(
                root / "raw/reader1_paddle/p001.json",
                dict(
                    parsing_res_list=[
                        dict(
                            block_id=0,
                            block_label="image",
                            block_bbox=[0, 0, 800, 500],
                            block_content="",
                        ),
                        dict(
                            block_id=1,
                            block_label="text",
                            block_bbox=[0, 0, 800, 500],
                            block_content="",
                        ),
                    ]
                ),
            )
            (root / "stageB/canonical").mkdir(parents=True)
            (root / "stageB/canonical/blocks.jsonl").write_text(
                '{"page":1,"text":"Retained record"}\n'
            )
            ocr = root / "bin/tesseract"
            ocr.write_text(
                '#!/bin/sh\necho "Missing paragraph 9053 and omitted row 8362"\n'
            )
            ocr.chmod(0o700)
            r = invoke(
                "b3_ink_coverage.py",
                "--run",
                root,
                "--pages",
                root / "pages",
                "--out",
                root / "stageB/ink",
                env={"PATH": str(ocr.parent) + os.pathsep + os.environ["PATH"]},
            )
            self.assertNotEqual(r.returncode, 0)
            receipt = json.loads((root / "receipts/b3_ink_coverage.json").read_text())
            self.assertEqual(receipt["status"], "needs_review")
            rows = list(reader_warnings(root, "report", {}))
            self.assertGreaterEqual(
                len([r for r in rows if r["reason"] == "POSSIBLE_UNREAD_TEXT"]), 2
            )
            self.assertTrue(any(r["reason"] == "below area threshold" for r in rows))
            self.assertIn("9053", json.dumps(rows))
            self.assertIn("8362", json.dumps(rows))

    def test_unknown_source_is_shown_and_single_reader_is_disclosed(self):
        import test_answer_graph as fixture

        g = fixture.AnswerGraph()
        g.setUp()
        self.addCleanup(g.doCleanups)
        g.c.rows["a1"]["verification"] = "single_reader"
        r = g.graph()
        self.assertTrue(
            any("F1 has only one extraction reading" in x for x in r["unchecked"])
        )
        t = fixture.AnswerGraph()
        t.setUp()
        self.addCleanup(t.doCleanups)
        t.c.proposal = dict(
            facts=[dict(source_id="S9992", quote="", interpretation="")],
            calculations=[],
            clarify="",
        )
        original = t.c.request
        t.c.request = lambda role, *a, **kw: (
            t.c.proposal if role == "ANSWER_MODEL" else original(role, *a, **kw)
        )
        r = t.graph()
        self.assertEqual(r["status"], "HELD")
        self.assertIn("S9992", str(r["held_back"]))

    def test_unresolved_cell_cannot_publish(self):
        from upload_worker import Blocked, require_reconciled

        with tempfile.TemporaryDirectory() as d:
            run = Path(d)
            (run / "receipts").mkdir()
            (run / "stageC").mkdir()
            for counts, state in [
                ({}, "agreed"),
                ({}, "UNRESOLVED: discrepancy"),
                ({"cell_disagree_unresolved": 1}, "agreed"),
                ({"datapoint_r3_missing": 1}, "agreed"),
            ]:
                (run / "receipts/b1_reconcile.json").write_text(
                    json.dumps(dict(status="ok", summary=counts))
                )
                (run / "stageC/cells_labeled.jsonl").write_text(
                    json.dumps(dict(verification=state, cell_id="disputed"))
                )
                if counts or state.startswith("UNRESOLVED"):
                    with self.assertRaises(Blocked):
                        require_reconciled(run)
                    self.assertEqual(
                        json.loads(
                            (run / "receipts/publication_gate.json").read_text()
                        )["status"],
                        "held",
                    )
                else:
                    require_reconciled(run)

    def test_cost_plan_cannot_increase_a_limit(self):
        from managed_ocr import plan_pages

        pages = list(range(1, 101))
        for cap in (0, 0.2, 0.32, 1, 2):
            plan = plan_pages(pages, 1.0, (1, 5), cap)
            self.assertEqual(plan["planned"] + plan["held"], pages)
            self.assertEqual(plan["remaining_usd"], cap)
            if plan["planned"]:
                self.assertLessEqual(
                    plan["lease_usd"]
                    + len(plan["planned"]) * plan["vision_estimate_per_page"],
                    cap,
                )
            self.assertTrue(plan["held"])
        self.assertEqual(plan_pages(pages, 1, (1, 5), 0)["planned"], [])

    def test_field_must_match_source_text(self):
        import reader_validation as v
        from lib_read import claude_adapter

        block = dict(
            type="field",
            id="field-1",
            field_label="Region",
            field_value="South",
            text="Region — South",
        )
        record = dict(blocks=[block], tables=[], figures=[])
        self.assertTrue(v.valid_claude(record))
        self.assertIn("Region — South", claude_adapter(record)["text"])
        block["field_value"] = "North"
        self.assertFalse(v.valid_claude(record))

    def test_reconciliation_and_layout_share_number_grammar(self):
        from t1_text_layer import _amount
        from lib_read import is_num
        from financial_numbers import numeric_value

        for token in (
            "€1.234,50",
            "1,200.05",
            "₹1,23,456.78",
            "(12.50)",
            "−46",
            "45%",
            "42k",
            "3bn",
        ):
            with self.subTest(token=token):
                self.assertTrue(is_num(token))
                self.assertEqual(_amount(token)[0], numeric_value(token))
        for invalid in ("2025/26", "bad", ""):
            self.assertFalse(is_num(invalid))
            self.assertIsNone(_amount(invalid))
