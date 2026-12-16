"""Exercise source-bound navigation with real, same-number local destinations."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))
from answer_graph import references as refs
from answer_graph.retrieval import build_tools
from test_r3_report_regressions import document, item


def fixture(sentence, indexed=True):
    source = item(sentence, 1)
    if indexed:
        source["reference_index"] = refs.index_chunk(dict(source, chunk_id="s1"))["reference_index"]
    rows = [item(f"Note {n} {title}\nThere are additional disclosures in this note.", n + 10)
            for n, title in enumerate(("Policies", "Revenue", "Debt", "Tax", "Leases", "Cash",
                                       "Equity", "Reserves", "Investments"), 1)]
    c = document(source, *rows, item("Section 7 Liquidity\nDebt is due next year.", 22),
                 item("Table 4 Expenses\nExpenses were 42.", 23))
    c.labels = {"doc": {p: str(p) for _, p in c.pages}}
    return c, list(refs.indexed_refs(source))


def follow(sentence, indexed=True):
    c, pointers = fixture(sentence, indexed)
    branches, pending, _ = refs.schedule(refs.Resolver(c), pointers, {}, 100, 4)
    observed = {f"{d}:{p}": {"ids": c.pages[d, p]} for d, p in pending}
    return refs.close(branches, observed), pending


class ReferenceOwnership(unittest.TestCase):
    def assert_external(self, text, count=1, indexed=True):
        branches, pending = follow(text, indexed)
        self.assertEqual(len(branches), count, text)
        self.assertFalse(pending, text)
        for branch in branches:
            self.assertEqual(branch["status"], "unresolved", text)
            self.assertIn("outside-document", branch["reason"], text)
            self.assertEqual((branch["pages"], branch["evidence_ids"]), ([], []), text)

    def test_review_examples_with_and_without_stored_index(self):
        for text in (
            "Further detail is given in note 3 to the accounts of our associate, Delta GmbH.",
            "Note 5 of our subsidiary's statutory accounts explains the tax position.",
            "Like its peer Aldgate plc (see note 6 to Aldgate's 2025 accounts), the Group hedges debt.",
        ):
            for indexed in (True, False):
                with self.subTest(text=text, indexed=indexed):
                    self.assert_external(text, indexed=indexed)

    def test_external_reports_on_either_side_even_if_local_heading_exists(self):
        for text in (
            "Our parent’s annual report, section 7, describes liquidity.",
            "See note 3 to Beacon Holdings’ separate financial statements.",
            "See note 3 to the consolidated financial statements of our joint venture.",
            "Northwind Ltd discloses liabilities in note 8 to its own financial statements.",
            "Further terms appear in our subsidiary’s accounts, note 3.",
            "In the accounts of our associate, see note 4.",
            "For details see page 13 of the statutory accounts of our parent company.",
            "See table 4 in our affiliate’s annual report.",
            "In Elmtree Ltd annual accounts, see note 4.",
            "See section 7 in the annual report of the Group’s joint venture.",
            "The rules follow the EBA Guidelines on outsourcing, section 7.",
            "Read note 3 to Maple and Avery’s financial statements.",
            "See note 5 to the financial\nstatements of another company.",
            "See note 5 to Élan SA’s audited accounts.",
            "Please read note 6 to the 2024/25 accounts of an investee.",
        ):
            with self.subTest(text=text):
                self.assert_external(text)

    def test_external_qualifier_applies_to_whole_list_and_range(self):
        for text, count in [
            ("See notes 3 and 4 to the accounts of our associate.", 2),
            ("See notes 3–5 to Finch’s accounts.", 3),
            ("See notes 3, 4 and 5 of our subsidiary's accounts.", 3),
            ("Our parent’s accounts, notes 3 and 4, show the exposures.", 2),
        ]:
            with self.subTest(text=text):
                self.assert_external(text, count)

    def test_self_ownership_and_purpose_clauses_stay_navigable(self):
        for phrase in (
            "See note 7 to our accounts.", "See note 7 to these financial statements.",
            "See note 7 of the Group's consolidated accounts.",
            "See note 7 to the Company's financial statements.",
            "See note 7 to the financial statements of the Group.",
            "See note 7 of the accounts of the Company.",
            "See note 7 to our own audited financial statements.",
            "See note 7 to understand how the subsidiary accounts for revenue.",
            "Our associate's liabilities are disclosed in note 7.",
            "In our annual report, see note 7.",
            "See note 7 to our annual accounts.",
            "See note 7 to our accounts for information about our subsidiary.",
        ):
            with self.subTest(phrase=phrase):
                rows, _ = follow(phrase)
                self.assertEqual([(r["status"], r["pages"]) for r in rows], [("resolved", [17])])

    def test_mixed_owners_do_not_taint_adjacent_local_references(self):
        for text in (
            "Compare note 3 to Birch’s accounts with note 7 to our accounts.",
            "See note 3 to our subsidiary’s accounts and note 7 of this report.",
            "See note 3 to their accounts. Our own position is set out in note 7.",
        ):
            with self.subTest(text=text):
                rows, pending = follow(text)
                self.assertEqual(pending, [("doc", 17)])
                self.assertEqual({r["target"]: r["status"] for r in rows},
                                 {"3": "unresolved", "7": "resolved"})

    def test_local_report_titles_and_nested_headings_do_not_imply_a_foreign_owner(self):
        for text in ("Refer to the Remuneration Report on page 14.",
                     "See the Governance Report on page 14.",
                     "See the financial statements on page 14."):
            with self.subTest(text=text):
                rows, _ = follow(text)
                self.assertEqual([(r["status"], r["pages"]) for r in rows], [("resolved", [14])])
        for text in ("See the “Audit scope” section of our auditor’s report.",
                     "See the “Audit scope” section of the Financial Review on page 14."):
            c, pointers = fixture(text)
            ref = next(p for p in pointers if p["kind"] == "heading")
            self.assertFalse(refs.outside_reason(c.rows["s1"], ref, set()))
        self.assert_external("See the “Tax” section of our subsidiary’s annual report.")

    def test_foreign_owner_remains_unresolved_when_local_page_was_already_read(self):
        c, pointers = fixture("Details in note 4 to Birch’s financial statements.")
        visited = {"doc:14": {"ids": ["s14"]}}
        branches, pending, _ = refs.schedule(refs.Resolver(c), pointers, visited, 100, 4)
        result, = refs.close(branches, visited)
        self.assertEqual((pending, result["pages"], result["evidence_ids"]), ([], [], []))
        self.assertEqual(result["status"], "unresolved")
        self.assertIn("outside-document", result["reason"])

    def test_follow_reference_tool_returns_no_local_pages(self):
        c, (pointer,) = fixture("See note 4 to Oak’s accounts.")
        tool = build_tools(c, None, None)["follow_reference"]
        result = tool.invoke(dict(source_id="s1", ref_id=pointer["ref_id"]))["results"][0]
        self.assertEqual(result["pages"], [])
        self.assertIn("outside-document", result["reason"])
