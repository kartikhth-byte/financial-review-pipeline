"""Regression cases for the independent review of cross-reference navigation."""

import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch, Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))
import storage_contract
import t1_text_layer as reader
import test_answer_graph
from test_r3_report_regressions import item, document, follow
from answer_graph import references as refs
from answer_graph.graph import run_graph
from answer_graph.retrieval import (
    Candidates,
    Corpus,
    check_chunk_inventory,
    prioritize_pointers,
    window,
)

BODY = "\nA lease is recognised at the commencement of the agreement."


def navigate(corpus, origin, target, limit=120):
    pointer = next(r for r in refs.indexed_refs(corpus.rows[origin]) if r["target"] == target)
    branches, pending, _ = refs.schedule(refs.Resolver(corpus), [pointer], {}, limit, 4)
    return refs.close(branches, {f"{d}:{p}": {"ids": corpus.pages[d, p]} for d, p in pending})[0]


class Context(unittest.TestCase):
    def test_external_page_and_notes_with_identical_local_numbers(self):
        for text in (
            "Consider Practice Note 5 issued by the regulator.",
            "Apply guidance note 5.",
            "See note 5 of the Accounting Code.",
            "As defined on page 5 – Part II of the Valuation Handbook.",
        ):
            with self.subTest(text=text):
                c = document(item(text, 1), item("5 Deposits" + BODY, 9))
                c.labels = {"doc": {9: "5"}}
                result = navigate(c, "s1", "5")
                self.assertEqual((result["status"], result["evidence_ids"]), ("unresolved", []))
                self.assertIn("outside-document", result["reason"])

    def test_legend_definition_and_ownership_row(self):
        for text in (
            "Finland 85% Note 6",
            "Summary of activities. Note 6: Banking.",
            "Property Note 6\nNote 6: Lettings.",
        ):
            with self.subTest(text=text):
                result = follow(text, item("6 Share capital" + BODY, 3))
                self.assertEqual((result["pages"], result["reason"]), ([], "local table legend"))

    def test_addresses_and_internal_section_on_a_different_sentence(self):
        for text in (
            "Unit A, Section 18, West Haven, 21054 MA.",
            "Section 18, North Town 30505, USA.",
            "Our registered office is Lot 32, Section 18, Sunny Bay.",
        ):
            self.assertEqual(follow(text, item("Section 18 Fees" + BODY, 4))["pages"], [])
        r = follow(
            "The office is on Mill Road. See section 18 of this report.",
            item("Section 18 Fees" + BODY, 4),
        )
        self.assertEqual(r["status"], "resolved")

    def test_typed_note_family_cannot_lend_its_number_to_a_risk_row(self):
        row = item("Assets | Note | | | 11,12", 1, kind="cell", column="Note", value="11,12")
        c = document(
            row, item("11 Clinical compliance" + BODY, 3), item("# Note 11.2 Buildings" + BODY, 5)
        )
        self.assertEqual(navigate(c, "s1", "11")["pages"], [])

    def test_marginal_and_narrative_candidates(self):
        r = follow(
            "See note 16.",
            item("16 Annual Report and Accounts 2026/27\nSales grew.", 2),
            item("16 December 2024" + BODY, 3),
            item("16 Debt" + BODY, 4),
        )
        self.assertEqual((r["pages"], r["status"]), ([4], "resolved"))

    def test_heading_markers_table_titles_and_real_citations(self):
        for text in (
            "# Note 12.2 Buildings",
            "Note 20 Statement of Funds At 1 April 2025 " + "Net " * 35,
            "Note 4.1 Trade creditors 2024/25 " + "Balances " * 24,
            "Notes\n2024 €’000\n2023 €’000",
        ):
            self.assertFalse(list(refs.indexed_refs(item(text, 1))), text)
        row = item("Note 3 explains the trading results.\nSee note 8(b)(iii).", 1)
        self.assertEqual([r["target"] for r in refs.indexed_refs(row)], ["3", "8(b)(iii)"])

    def test_month_prefix_is_not_a_calendar_date(self):
        for title in ("Market risk", "Marching orders", "December"):
            line = f"5 {title}"
            r = follow("See note 5.", item(line + BODY, 2))
            if title == "December":
                self.assertEqual(r["pages"], [])
            else:
                self.assertEqual(r["status"], "resolved")
                self.assertFalse(list(refs.indexed_refs(item("Note " + line, 2))))

    def test_financial_year_is_not_a_folio(self):
        for year in ("2026/27", "1998 / 1999", "2024 / 25"):
            self.assertIsNone(reader.label_from_furniture([dict(text=year)]))
            for valid, expected in (("33", "33"), ("Page 3 of 20", "3"), ("7/90", "7")):
                self.assertEqual(
                    reader.label_from_furniture([dict(text=year), dict(text=valid)]), expected
                )
        lines = [dict(text="Annual report 2025/26 Page 16 of 21", y0=793, y1=804)]
        self.assertEqual(reader.printed_label(lines, [600, 820]), "16")


class Extent(unittest.TestCase):
    def test_implicit_continuation_and_midpage_boundary(self):
        rows = (
            item("2 Lease commitments" + BODY, 3),
            item("Balances increased in the year.", 4),
            item("Rental income was 9.\n3 Financial assets" + BODY, 5),
        )
        r = follow("See note 2.", *rows)
        self.assertEqual((r["pages"], r["status"]), ([3, 4, 5], "resolved"))
        r = follow("See note 2.", *rows, limit=2)
        self.assertEqual((r["status"], r["budget_omitted"]), ("unresolved", [5]))

    def test_next_note_starts_at_top_and_a_missing_page_cannot_pass(self):
        r = follow(
            "See note 3.",
            item("3 Payables" + BODY, 5),
            item("Closing payables totalled 42.", 6),
            item("4 Capital" + BODY, 7),
        )
        self.assertEqual((r["status"], r["pages"]), ("resolved", [5, 6]))
        r = follow("See note 3.", item("3 Payables" + BODY, 5), item("4 Capital" + BODY, 7))
        self.assertEqual((r["status"], r["unavailable"]), ("unresolved", [6]))

    def test_unbounded_end_cannot_be_certified(self):
        r = follow(
            "See note 13.", item("13 Deferred tax" + BODY, 4), item("Further detail follows.", 5)
        )
        self.assertEqual((r["status"], r["reason"]), ("unresolved", "note extent not established"))

    def test_declared_notes_range_bounds_last_note_only_with_observed_folios(self):
        c = document(
            item("See note 8. The notes on pages 5 to 7 form part of these accounts.", 1),
            item("8 Debtors" + BODY, 6),
            item("Cash was collected.", 7),
            item("Amounts aged over 90 days.", 8),
            item("Contact addresses.", 9),
        )
        c.labels = {"doc": {6: "5", 7: "6", 8: "7", 9: "8"}}
        self.assertEqual(navigate(c, "s1", "8")["pages"], [6, 7, 8])
        for value in (None, "7"):
            c.labels["doc"][7] = value
            self.assertEqual(navigate(c, "s1", "8")["status"], "unresolved")

    def test_printed_range_has_priority_over_inferred_extent_at_page_cap(self):
        c = document(
            item("See pages 2–4 and note 6.", 1),
            item("Details.", 2),
            item("Balances.", 3),
            item("Contract.", 4),
            item("6 Trading" + BODY, 5),
        )
        c.labels = {"doc": {p: str(p) for p in range(1, 6)}}
        branches, queue, _ = refs.schedule(
            refs.Resolver(c), list(refs.indexed_refs(c.rows["s1"])), {}, 2, 4
        )
        self.assertEqual(queue, [("doc", 2), ("doc", 3)])
        self.assertEqual(
            [(b["reason"], b["budget_omitted"]) for b in branches],
            [("page budget", [4]), ("page budget", [5])],
        )

    def test_ocr_supplement_cannot_create_a_heading(self):
        c = document(
            item("See note 4.", 1),
            item("4 Tax checks" + BODY, 3),
            item(
                "[Example | PDF page 3 | text seen only by OCR (for example inside an image); one reader only]\n4 Finan",
                4,
                kind="ocr_only_text",
            ),
            item("5 Other expenses" + BODY, 5),
        )
        r = navigate(c, "s1", "4")
        self.assertEqual(r["pages"], [3, 4])
        self.assertEqual(r["status"], "unresolved")
        self.assertIn("without readable body", r["reason"])

    def test_overlapping_decimal_subnotes_are_not_parent_boundaries(self):
        r = follow(
            "See note 17.",
            item("Note 17 Leases" + BODY, 4),
            item("# Note 17.1 Leased properties" + BODY, 5),
            item("Note 17.2 Other properties" + BODY, 6),
            item("Note 18 Receivables" + BODY, 7),
        )
        self.assertEqual((r["pages"], r["status"]), ([4, 5, 6], "resolved"))

    def test_letter_i_distinguished_from_a_roman_child_by_layout(self):
        lines = [
            "3 Policies",
            "(h) Receivables",
            "(i) Credit risk",
            "Losses increased.",
            "(ii) Provisions",
            "More detail.",
            "(i) Inventory",
            "Inventory decreased.",
        ]
        text = "\n".join(lines)
        layout = []
        pos = 0
        for idx, (line, height) in enumerate(zip(lines, [14, 12, 11, 10, 11, 10, 12, 10])):
            layout.append([2, idx * 20, height, pos, pos + len(line)])
            pos += len(line) + 1
        c = document(
            item("See note 3(h)(i) and 3(i).", 1), item(text, 2), item("4 Revenues" + BODY, 3)
        )
        c.navigation_layout = {"s2": layout}
        index = refs.Resolver(c).notes
        for target, title in [
            ("3(h)(i)", "credit risk"),
            ("3(h)(ii)", "provisions"),
            ("3(i)", "inventory"),
        ]:
            self.assertEqual([x.title for x in index.anchors["doc", target]], [title])
            if target != "3(h)(ii)":
                self.assertEqual(navigate(c, "s1", target)["status"], "resolved")

    def test_nested_parts_do_not_include_other_siblings(self):
        dest = [
            item("7 Financial risk\n(a) Credit risk" + BODY, 2),
            item("7 Financial risk (continued)\n(b) Cash flows\n(i) Near term" + BODY, 3),
            item("(ii) Longer term" + BODY, 4),
            item("(c) Market risk" + BODY, 5),
            item("8 Remuneration" + BODY, 6),
        ]
        for target, expected in (
            ("7(b)(i)", [3]),
            ("7(b)(ii)", [4]),
            ("7(b)", [3, 4]),
            ("7(a)", [2]),
        ):
            r = follow(f"See note {target}.", *dest)
            self.assertEqual((r["status"], r["pages"]), ("resolved", expected), target)

    def test_continuation_containing_a_reference_to_its_parent(self):
        c = document(
            item("3 Assets" + BODY, 4),
            item("3 Assets (continued)\nMore detail in note 3.", 5),
            item("4 Debt" + BODY, 6),
        )
        self.assertEqual(navigate(c, "s5", "3")["pages"], [4, 5])

    def test_verified_layout_recovers_merged_table_heading(self):
        title = "15 PLANT AND EQUIPMENT"
        line = "Group " + "Leasehold improvements " * 8 + "2026 2025"
        c = document(
            item("See note 15.", 1),
            item(title + " " + line, 3, kind="table_row"),
            item("16 Capital" + BODY, 4),
        )
        c.navigation_layout = {
            "s3": [
                [3, 80, 14, 0, len(title)],
                [3, 113, 10, len(title) + 1, len(title) + 1 + len(line)],
            ]
        }
        self.assertEqual(navigate(c, "s1", "15")["status"], "resolved")
        c.blocked.add("s3")
        self.assertEqual(navigate(c, "s1", "15")["pages"], [])
        c.blocked.clear()
        c.navigation_layout["s3"][0][0] = 2
        with self.assertRaisesRegex(ValueError, "layout"):
            refs.Resolver(c)

    def test_legacy_nested_span_is_validated_before_reinterpretation(self):
        row = item("See note 3(d)(ii).", 1)
        row["reference_index"] = dict(
            sha256=refs.digest(row["text"]),
            refs=[dict(span=[4, 13], kind="note", target="3(d)", printed="note 3(d)")],
        )
        self.assertEqual(next(refs.indexed_refs(row))["target"], "3(d)(ii)")
        row["reference_index"]["refs"][0]["span"][1] -= 1
        with self.assertRaisesRegex(ValueError, "Stored pointers"):
            list(refs.indexed_refs(row))


class Retrieval(unittest.TestCase):
    def test_manifest_rejects_removal_replacement_duplicate_and_wrong_scope(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "receipts").mkdir()
            receipt = root / "receipts/c2_verify.json"
            doc = dict(case_id="c", document_id="d")
            rc = dict(
                document=doc,
                status="ok",
                chunks_expected=2,
                indexed=2,
                stored=2,
                chunk_ids_sha256=storage_contract.chunk_id_digest(["one", "two"]),
            )
            receipt.write_text(json.dumps(rc))
            check_chunk_inventory(root, ["two", "one"], doc)
            for keys in (["one"], ["one", "extra"], ["one", "one"], ["one", "two", "three"]):
                with self.assertRaisesRegex(ValueError, "inventory"):
                    check_chunk_inventory(root, keys, doc)
            with self.assertRaisesRegex(ValueError, "Foreign"):
                check_chunk_inventory(root, ["one", "two"], dict(doc, case_id="other"))
            del rc["chunk_ids_sha256"]
            receipt.write_text(json.dumps(rc))
            (root / "stageC").mkdir()
            (root / "stageC/chunks.jsonl").write_text('{"chunk_id":"one"}\n{"chunk_id":"two"}\n')
            check_chunk_inventory(root, ["two", "one"], doc)
            with self.assertRaisesRegex(ValueError, "inventory"):
                check_chunk_inventory(root, ["one", "fake"], doc)

    def test_query_rejects_deleted_rows_even_when_table_becomes_empty(self):
        c = Corpus.__new__(Corpus)
        c.docs = {"d": dict(document_id="d", schema_name="scope")}
        c.chunk_ids = {"d": {"first"}}
        c.conn = Mock()
        c.conn.execute.return_value.fetchall.return_value = []
        c.stores = {"d": Mock()}
        with patch("answer_graph.retrieval.Encoder.embed_query", return_value=[1]):
            with self.assertRaisesRegex(ValueError, "inventory changed"):
                c.search("financial statements")

    def test_promotion_threshold_and_window_receipt(self):
        rows = [item("Trading results were stable.", i) for i in range(1, 7)]
        rows.append(item("The dividend rose. See note 9.", 7))
        q = "Which dividend policy applies to ordinary shares?"
        slots = []
        self.assertEqual(prioritize_pointers(q, rows, slots=slots), rows)
        self.assertFalse(slots)
        rows[-1]["text"] = "See note 9 on the dividend policy applicable to ordinary shares."
        ranked = Candidates(prioritize_pointers(q, rows, slots=slots), 0, pointer_slots=slots)
        self.assertEqual(slots, [dict(rank=5, original_rank=7, source_id="s7")])
        self.assertEqual(window(ranked, 0, 4)["pointer_slots"], [])
        self.assertEqual(window(ranked, 4, 2)["pointer_slots"], slots)
        self.assertEqual(window(ranked, 6, 1)["pointer_slots"], [])

    def test_graph_reads_span_dependencies_and_keeps_promotion_receipt(self):
        t = test_answer_graph.AnswerGraph()
        t.setUp()
        self.addCleanup(t.doCleanups)
        c = t.c
        c.rows = {
            "root": dict(
                item("Terms are described on page 2.", 1), source_id="root", document_id="a"
            ),
            "span": dict(
                item("Lease payments\n[continues on PDF page 3]\nare due quarterly.", 2),
                source_id="span",
                document_id="a",
                pages=[2, 3],
            ),
        }
        c.pages = {("a", 1): ["root"], ("a", 2): ["span"], ("a", 3): ["span"]}
        c.labels = {"a": {1: "1", 2: "2", 3: "3"}}
        slots = [dict(rank=1, original_rank=7, source_id="root")]
        c.search = lambda *a, **kw: Candidates([c.rows["root"]], 0, pointer_slots=slots)

        def model(role, *args, **kwargs):
            c.calls.append(dict(model=role, usd=0))
            if role == "CHECK_MODEL":
                return dict(pointers=[], verdict="supported")
            return dict(facts=[], calculations=[], clarify="")

        c.request = model
        result = run_graph(c, c, t.saver, "Which terms apply?", "cross-page-test")
        reads = {x["input"]["page"] for x in result["steps_log"] if x.get("tool") == "read_page"}
        self.assertIn(3, reads)
        self.assertEqual(result["searches"][0]["pointer_slots"], slots)
