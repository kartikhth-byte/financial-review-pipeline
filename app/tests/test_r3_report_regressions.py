"""Generalized reproductions from the offline PDF navigation review. No API access."""
import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))
import t1_text_layer as reader
from answer_graph import references as refs
from answer_graph.graph import (
    restore_evidence_request, selection_receipt, selection_source, span_dependencies, run_graph,
)
from answer_graph.retrieval import prioritize_pointers, Corpus, Candidates, window
from langgraph.checkpoint.memory import InMemorySaver
import test_slice_navigation


def item(text, page, kind="text_section", **extra):
    return dict(source_id=f"s{page}", document_id="doc", text=text, page=page,
                kind=kind, file="report", **extra)


def document(*items):
    return SimpleNamespace(rows={x["source_id"]: x for x in items}, blocked=set(),
                           pages={("doc", x["page"]): [x["source_id"]] for x in items})


def follow(start, *targets, limit=120):
    corpus=document(item(start, 1), *targets)
    pointer=next(refs.indexed_refs(corpus.rows["s1"]))
    branches, pending, _=refs.schedule(refs.Resolver(corpus), [pointer], {}, limit, 4)
    return refs.close(branches, {f"{doc}:{p}": {"ids": corpus.pages[doc,p]}
                                 for doc,p in pending})[0]


class LocatorTests(unittest.TestCase):
    def labels(self, *values):
        return reader.label_from_furniture([dict(text=v) for v in values])

    def test_folio_beats_year_in_both_orders(self):
        for p in range(107, 201):
            lines=["Interim accounts 2025", str(p)]
            if p % 2:
                lines.reverse()
            self.assertEqual(self.labels(*lines), str(p))

    def test_mixed_year_alone_is_not_a_folio(self):
        self.assertIsNone(self.labels("Financial report 2025"))
        self.assertEqual(self.labels("2023", "Annual figures 2026/27 72"), "72")
        self.assertEqual(self.labels("Page 2023"), "2023")
        self.assertEqual(self.labels("2025 Financial report 88"), "88")

    def test_ambiguous_vs_explicit(self):
        self.assertIsNone(self.labels("88", "89"))
        self.assertEqual(self.labels("Year 2024", "88", "Page 7 of 86"), "7")
        self.assertIsNone(self.labels("Page 5 of 8", "Page 6 of 8"))

    def test_disagreeing_standalone_numbers_do_not_reenter_via_fallback(self):
        margin=[dict(text=text, y0=4, y1=14) for text in ("57", "58")]
        self.assertIsNone(reader.printed_label(margin, [600,800]))

    def test_signature_date_is_not_the_page_number(self):
        self.assertIsNone(self.labels("24 August 2024"))
        self.assertEqual(self.labels("37 Annual financial statements", "24 August 2024"), "37")

    def test_margin_ocr_requires_direct_observation_and_template_agreement(self):
        pages={n:dict(size=(600,820),ocr_only=[]) for n in range(1,9)}
        furniture={n:[dict(text=f"{n+5} Sample financial report")] if n<=3 else []
                   for n in pages}
        for n,number,score in [(4,9,94),(5,10,54),(6,93,96)]:
            pages[n]["ocr_only"]=[dict(text=f"{number} Sample financial report",
                                       bbox_px=[200,3300,550,3330],min_conf=score)]
        pages[7]["ocr_only"]=[dict(text="12 Sample financial report",
                                   bbox_px=[200,1500,550,1550],min_conf=98)]
        result=reader.running_labels(pages,furniture)
        self.assertEqual(result,{1:"6",2:"7",3:"8",4:"9"})
        # Never extrapolate an unseen number or promote a weak or misplaced OCR reading.

    def test_non_reference_tokens_are_filtered_after_integrity_check(self):
        for s in ("Address C.P. 93510 Harbour Bay", "C.P.66104", "Notes 2025/26 £000",
                  "Note 2026 2025 Revenue"):
            row=item(s,1)
            row["reference_index"]=refs.index_chunk(dict(row,chunk_id="q"))["reference_index"]
            self.assertEqual(list(refs.indexed_refs(row)),[])
            row["text"]+="!"
            with self.assertRaises(ValueError):
                list(refs.indexed_refs(row))
        for s in ("See p. 21", "See note 2026", "See note 13."):
            self.assertEqual(len(list(refs.indexed_refs(item(s,1)))),1)

    def test_section_never_borrows_note_number_or_footnote(self):
        for title in ("13 Retirement assets", "13 https://example.invalid/resource"):
            r=follow("See section 13.", item(title+"\nAsset values were restated.", 2))
            self.assertEqual((r["status"],r["pages"]), ("unresolved",[]))

    def test_non_document_section_even_with_identical_local_heading(self):
        for text in ("Obligations under section 13 of the Conservation Act.",
                     "Pursuant to section 13 of the Islands Companies Law.",
                     "West Park, Section 13, 90500 Merchant City."):
            with self.subTest(text=text):
                r=follow(text,item("Section 13 Risks\nRisks were identified.", 2))
                self.assertEqual((r["status"],r["pages"]),("unresolved",[]))

    def test_valid_section_is_preserved(self):
        r=follow("See section 13 of this report.",item("Section 13 Risks\nRisks were identified.", 2))
        self.assertEqual((r["status"],r["pages"]),("resolved",[2]))

    def test_multipage_note_and_subheadings(self):
        rows=[item("12 Pension liabilities\nCurrent obligations increased.", 2)]
        rows.extend(item("12 Pension liabilities (continued)\na) Contributions (continued)\nPaid in full.", p)
                    for p in range(3, 10))
        rows.append(item("13 Tax\nCurrent tax decreased.", 10))
        r=follow("See note 12.",*rows)
        self.assertEqual(r["status"],"resolved")
        self.assertEqual(r["pages"],list(range(2,10)))
        self.assertEqual(r["evidence_ids"],[f"s{i}" for i in range(2,10)])
        r=follow("See note 12.",*rows,limit=3)
        self.assertEqual(r["reason"],"page budget")
        self.assertEqual(r["budget_omitted"],list(range(5,10)))

    def test_missing_or_mismatched_continuation_must_not_certify(self):
        for pg,title in [(3,"Rent"),(4,"Provision")]:
            r=follow("See note 5.",item("5 Provision\nFirst quarter reserve.", 2),
                     item(f"5 {title} (continued)\nAdditional details.", pg))
            self.assertEqual(r["status"],"unresolved")
            self.assertIn("continuation",r["reason"])

    def test_title_and_subtitle_alone_are_not_the_body(self):
        r=follow("See note 42.",item("42. USE OF FUNDS a) Allocations",2))
        self.assertEqual(r["status"],"unresolved")
        self.assertIn("without readable body",r["reason"])

    def test_collapsed_financial_heading_and_table(self):
        r=follow("Included in note 22.",item(
            "22. CASH EQUIVALENTS a) Net funds "+"At 31 December 2020 2021 2022 "*7+"\nClosing balances rose.",2))
        self.assertEqual((r["status"],r["pages"]),("resolved",[2]))

    def test_subnote_links_do_not_spill_into_siblings(self):
        r=follow("Refer to Note 18(b).",
                 item("18 Equity and reserves (a) Shares\nIssued in the year.", 2),
                 item("18 Equity and reserves (continued) (b) Distributions (i) Ordinary shares\nPaid during the year.", 3),
                 item("18 Equity and reserves (continued) (b) Distributions (Continued) (ii) Preferred shares\nFinal amount paid.", 4),
                 item("18 Equity and reserves (continued) (c) Restrictions\nSee bank agreement.", 5))
        self.assertEqual((r["status"],r["pages"]),("resolved",[3,4]))

    def test_indirect_quoted_heading_bound_to_legacy_index(self):
        title="Management Responsibilities for the Assurance Review"
        row=item(f'Described in the “{title}” section of the report.',1)
        row["reference_index"]=refs.index_chunk(dict(row,chunk_id="a"))["reference_index"]
        pointer,=refs.indexed_refs(row)
        self.assertEqual(row["text"][slice(*pointer["span"])],title)
        target=item(title+" Our objective is to provide a clear explanation. "*5,2)
        r=refs.Resolver(document(row,target))
        self.assertEqual(r.pages(pointer),([2],""))
        row["text"]+=" changed"
        with self.assertRaises(ValueError):
            list(refs.indexed_refs(row))

    def test_table_and_see_also_targets_remain_typed(self):
        target=item("Table 5 Portfolio performance\nGrowth was positive.",2)
        self.assertEqual(follow("See table 5.",target)["pages"],[2])
        heading=item("Funding policy\nAll conditions were met.",3)
        self.assertEqual(follow("See also Funding policy.",heading)["pages"],[3])

    def test_question_can_reach_pointer_without_adding_hidden_rows(self):
        rows=[item("General climate discussion.", p) for p in range(1,28)]
        rows.append(item("A separate section on climate resilience is on page 9.",28))
        ordered=prioritize_pointers("Where is the separate section on climate resilience?",rows)
        self.assertEqual(ordered[:4],rows[:4])
        self.assertIn(rows[-1],ordered[:6])
        self.assertCountEqual(ordered,rows)
        self.assertEqual(prioritize_pointers("climate",rows),rows)

    def test_unrelated_and_generated_metadata_do_not_promote(self):
        rows=[item("A range of activities.", p) for p in range(1,10)]
        rows.append(item("[Climate resilience | PDF page 17]\nSee page 12.",10))
        self.assertEqual(prioritize_pointers("climate resilience",rows),rows)


class VectorInventoryTests(unittest.TestCase):
    def setUp(self):
        from unittest.mock import Mock
        self.c=Corpus.__new__(Corpus)
        self.c.conn=Mock()
        self.doc={"schema_name":"scratch"}
        self.hits=[(SimpleNamespace(id="a"),0.125)]

    def test_incomplete_approximate_inventory_restored_by_id(self):
        self.c.conn.execute.return_value.fetchall.return_value=[("b",0.3125)]
        distances,n=self.c.complete_distances(self.doc,[1.0],self.hits,{"a","b"})
        self.assertEqual(dict(distances),{"a":0.125,"b":0.3125})
        self.assertEqual(self.c.conn.execute.call_args.args[1],([1.0],["b"]))
        self.assertEqual(window(Candidates([],0,n))["exact_recovered"],1)

    def test_actual_missing_invalid_or_foreign_vectors_do_not_pass(self):
        for returned in ([],[("x",0.4)],[("a",0.4)],[("b",None)],[("b",float("nan"))]):
            self.c.conn.execute.return_value.fetchall.return_value=returned
            with self.subTest(returned=returned), self.assertRaises(ValueError):
                self.c.complete_distances(self.doc,[1.0],self.hits,{"a","b"})
        with self.assertRaises(ValueError):
            self.c.complete_distances(self.doc,[1.0],self.hits*2,{"a","b"})


class DependencyAndAuditTests(unittest.TestCase):
    def test_paragraph_expansion_preserves_explicit_priority_and_budget(self):
        r=item("First part",3,pages=[3,4])
        c=document(r,item("Second",4),item("Separate",5))
        parents={"doc:3":"direct"}
        start=[("doc",3),("doc",5)]
        pages,cuts=span_dependencies(c,start,{},3,parents)
        self.assertEqual(pages,start+[("doc",4)])
        self.assertEqual(parents["doc:4"],"direct")
        self.assertFalse(cuts)
        pages,cuts=span_dependencies(c,start,{},2,{})
        self.assertEqual(pages,start)
        self.assertEqual(cuts[0]["pages"],[("doc",4)])
        c.blocked.add("s3")
        self.assertEqual(span_dependencies(c,start,{},3,{}),(start,[]))

    def test_saved_answer_scope_changes_with_navigation_version(self):
        import hashlib
        from unittest.mock import patch
        from test_correctness import function
        selection=SimpleNamespace(selected=lambda conn:[dict(case_id="example")],
                                  many=lambda conn:True, fingerprint=lambda conn:"corpus",
                                  scope_key=lambda conn:"one")
        scope=function("replay_scope","ask.py",dict(multi=selection,json=json,hashlib=hashlib))
        with patch("admin.screen.ensure_case_proof"), patch("conversation.service.current",return_value={"files":[]}):
            active=scope(None)
            with patch("answer_graph.GRAPH_VERSION","evidence-v2"):
                self.assertNotEqual(scope(None),active)

    def test_compact_receipt_authorization_and_mutation(self):
        row=item("A private source phrase.",2)
        c=document(row)
        original=dict(question="What changed?", sources=[selection_source(row,"S1")])
        receipt=selection_receipt(original,{"S1":"s2"})
        self.assertNotIn(row["text"],json.dumps(receipt))
        self.assertEqual(restore_evidence_request(receipt,c),original)
        c.blocked.add("s2")
        with self.assertRaises(ValueError):
            restore_evidence_request(receipt,c)
        c.blocked.clear()
        row["text"]="Altered source"
        with self.assertRaises(ValueError):
            restore_evidence_request(receipt,c)

    def test_raw_unselected_page_absent_from_checkpoints_and_log(self):
        t=test_slice_navigation.LongTests()
        t.setUp()
        self.addCleanup(t.doCleanups)
        marker="UNSELECTED-PROSE-FROM-THE-MIDDLE-OF-THE-REPORT"
        t.c.rows["s33"]["text"]+=marker
        saver=InMemorySaver()
        rec=run_graph(t.c,t.models,saver,"Who won the tender?","compact")
        self.assertTrue(rec["final"])
        self.assertNotIn(marker,json.dumps(rec))
        for snapshot in saver.list(None):
            self.assertNotIn(marker,str(snapshot.checkpoint))


if __name__=="__main__":
    unittest.main()
