"""Independent review reproductions (area: refs). Scripted models, synthetic long documents, no network."""

import os, unittest
from unittest.mock import patch
import test_answer_graph as fixture
from answer_graph.references import detect, Resolver, schedule, close
from answer_graph.retrieval import build_tools


class Base(unittest.TestCase):
    PAGES = 80
    OFFSET = 2  # printed label = physical page + OFFSET (cover and contents unnumbered)
    MARKERS = (
        True  # reader-path chunk format (c1_label_chunk.py:227) vs text-layer format (t1_text_layer.py:1412)
    )

    def setUp(self):
        self.base = fixture.AnswerGraph()
        self.base.setUp()
        self.addCleanup(self.base.doCleanups)
        self.c = self.base.c
        self.c.labels = {"a": {p: str(p + self.OFFSET) for p in range(1, self.PAGES + 1)}}
        for p in range(1, self.PAGES + 1):
            k = "body" + str(p)
            self.c.pages.setdefault(("a", p), []).append(k)
            self.c.rows[k] = dict(
                kind="text_section",
                document_id="a",
                page=p,
                file="doc",
                source_id=k,
                text=(
                    f"[Report | PDF page {p} | pipeline check: two_readers]\n[PDF page {p}] Narrative text."
                    if self.MARKERS
                    else f"[Report | PDF page {p} | section: x | text layer]\nNarrative text."
                ),
            )
        self.c.search = lambda *a: [self.c.rows["body1"]]
        old = self.c.request
        self.c.request = lambda role, *a, **k: (
            dict(pointers=[]) if role == "CHECK_MODEL" and "pointers" in str(a[-1]) else old(role, *a, **k)
        )

    def run_graph(self):
        return self.base.graph()


class SpuriousPdfPageMarkers(Base):
    """REFS-1: Reader-path (c1_label_chunk.py:227) body lines start with '[PDF page N] '; detect() treats them as references."""

    def test_plural_marker_and_continued_heading(self):
        row = self.c.rows["body3"]
        row.update(pages=[3,4],text="[Results | PDF pages 3, 4 | pipeline check: two_readers]\n"
                   "[PDF page 3] Overview.\n[PDF page 4] Intro.\n5 Revenue\nSee page 12.")
        self.assertEqual([ref["target"] for ref in detect(row)], ["12"])
        other = dict(self.c.rows["body1"], text="See note 5.")
        self.assertEqual(Resolver(self.c).pages(next(detect(other))), ([4],""))

    def test_marker_detected_as_reference(self):
        refs = list(detect(self.c.rows["body1"]))
        self.assertEqual(refs, [], "a generated page marker must not be a cross-reference")

    def test_marker_downgrades_or_reads_wrong_pages(self):
        rec = self.run_graph()
        self.assertEqual(rec["branches"], [], "no real reference exists in this document")
        self.assertEqual(rec["status"], "VERIFIED")


class SpuriousMarkerChain(Base):
    """REFS-1b: with printed label = physical+2, the marker on PDF page 40 is followed to printed '40' = PDF page 38,
    whose marker leads to PDF page 36, and so on until the depth limit: irrelevant pages read, 'resolved' branches shown.
    """

    def test_chain(self):
        self.c.search = lambda *a: [self.c.rows["body40"]]
        rec = self.run_graph()
        self.assertEqual(
            sorted(p["page"] for p in rec["pages_used"]), [40], "only the search-hit page should be read"
        )


class SeeAlsoSwallowsExplicit(Base):
    """REFS-10: 'see also' consumes the rest of the clause, hiding explicit note/page references inside it."""

    MARKERS = False

    def test_see_also(self):
        self.c.rows["body1"]["text"] = "[Report | PDF page 1 | text layer]\nSee also note 5 and page 12."
        refs = list(detect(self.c.rows["body1"]))
        self.assertIn("note", [r["kind"] for r in refs])


class NoteHeadingsHiddenAndMisresolved(Base):
    """REFS-2: Resolver ignores every line starting with '[' (all reader-path body lines), and accepts any line that
    merely begins with the note number, so 'note 5' resolves to an unrelated '5 April ...' line."""

    def test_note_resolves_to_wrong_page(self):
        self.c.rows["body1"][
            "text"
        ] = "[Report | PDF page 1 | pipeline check: two_readers]\n[PDF page 1] Revenue is analysed in note 5."
        # Real note heading on physical page 40 (reader path, prefixed with marker)
        self.c.rows["body40"][
            "text"
        ] = "[Notes | PDF page 40 | pipeline check: two_readers]\n[PDF page 40] 5 Revenue\n[PDF page 40] Revenue by segment was 408,137."
        # Unrelated numbered line on page 12 (e.g. a date in the directors report, rendered by the text layer)
        self.c.rows["body12"][
            "text"
        ] = "[Report | PDF page 12 (printed 14) | section: Directors | text layer]\n5 April 2024 the board met."
        note = [r for r in detect(self.c.rows["body1"]) if r["kind"] == "note"][0]
        pages, reason = Resolver(self.c).pages(note)
        self.assertEqual(pages, [40], "note 5 heading is on physical page 40")

    def test_note_self_resolution(self):
        # The referencing sentence itself starts with "Note 5" (t1 path, no marker); actual heading in a reader chunk
        self.c.rows["body1"][
            "text"
        ] = "[Report | PDF page 1 | text layer]\nNote 5 sets out the revenue analysis."
        self.c.rows["body40"][
            "text"
        ] = "[Notes | PDF page 40 | pipeline check: two_readers]\n[PDF page 40] 5 Revenue"
        note = [r for r in detect(self.c.rows["body1"]) if r["kind"] == "note"][0]
        pages, reason = Resolver(self.c).pages(note)
        self.assertNotEqual(pages, [1], "a reference must not resolve to its own sentence")


class PageListPartiallyFollowed(Base):
    MARKERS = False
    """REFS-3: 'pages 12, 14 and 16' only captures '12'; 14 and 16 are dropped yet the branch is 'resolved'."""
    OFFSET = 0

    def test_list(self):
        self.c.rows["body1"][
            "text"
        ] = "[Report | PDF page 1 | text layer]\nRisks are described on pages 12, 14 and 16."
        refs = list(detect(self.c.rows["body1"]))
        rec = self.run_graph()
        used = sorted(p["page"] for p in rec["pages_used"])
        self.assertTrue(
            {14, 16} <= set(used) or rec["status"] != "VERIFIED",
            "pages 14 and 16 silently not followed while VERIFIED",
        )

    def test_chained_and(self):
        self.c.rows["body1"]["text"] = "[Report | PDF page 1 | text layer]\nSee pages 12 and 14 and 16."
        refs = list(detect(self.c.rows["body1"]))
        self.assertTrue(any("16" in r["target"] for r in refs))


class RomanAndPrefixedLabels(Base):
    MARKERS = False
    """REFS-4: page_labels.select_label accepts 'iv' and 'A-3', but detect() only accepts digits; no branch is recorded."""

    def test_roman(self):
        self.c.labels["a"][3] = "iv"
        self.c.labels["a"][70] = "A-3"
        self.c.rows["body1"][
            "text"
        ] = "[Report | PDF page 1 | text layer]\nThe strategy is on page iv; definitions are on page A-3."
        refs = list(detect(self.c.rows["body1"]))
        rec = self.run_graph()
        self.assertEqual(
            len(refs), 2, "both printed-label references should become branches (resolved or unresolved)"
        )


class NoteColumnNotDetected(Base):
    """REFS-5: note-reference columns ('Note' header, t1_text_layer.py:875ff) are the main statement->note links,
    but neither the table-row chunk nor the cell text matches EXPLICIT."""

    def test_note_column(self):
        row = dict(
            kind="table_row",
            document_id="a",
            page=2,
            file="doc",
            source_id="tr",
            text="[doc | PDF page 2 (printed 4) | table: Income statement | unit: GBP]\nRevenue | Note: 5; 2024: 408,137; 2023: 390,001",
        )
        cell = dict(
            kind="cell", document_id="a", page=2, file="doc", source_id="c1", text="Revenue | Note |  |  | 5"
        )
        found = list(detect(row)) + list(detect(cell))
        self.assertTrue(found, "note column reference to note 5 not detected")


class ReferenceCutsNotTruncations(Base):
    MARKERS = False
    """REFS-6: page-budget and depth-limit cuts inside reference traversal are only on branches, never in truncations,
    so the admin screen (admin/screen.py:31-32) and pipeline_catalog.truncations do not show them."""
    OFFSET = 0

    def test_budget(self):
        self.c.rows["body1"]["text"] = "[Report | PDF page 1 | text layer]\nSee pages 10-70."
        with patch.dict(os.environ, ANSWER_PAGE_BUDGET="8"):
            rec = self.run_graph()
        self.assertTrue(
            any(t.get("reason") == "page budget" for t in rec["truncations"]),
            "reference page-budget cut absent from truncations/admin screen",
        )


class HeldDuplicates(Base):
    MARKERS = False
    """REFS-7: read_errors (operator.add) are re-appended to held at every collect, duplicating hold rows."""
    OFFSET = 0

    def test_duplicate(self):
        self.c.rows["body1"]["text"] = "[Report | PDF page 1 | text layer]\nSee page 10."
        self.c.rows["body10"]["text"] = "[Report | PDF page 10 | text layer]\nSee page 20."
        orig = build_tools
        import answer_graph.graph as g

        def broken(corpus, check, math):
            ts = orig(corpus, check, math)
            real = ts["read_page"]

            class T:
                name = "read_page"

                def invoke(self, args, config=None):
                    if args["page"] == 15:
                        raise ValueError("simulated read failure")
                    return real.invoke(args, config=config)

            ts["read_page"] = T()
            return ts

        self.c.rows["body1"]["text"] = "[Report | PDF page 1 | text layer]\nSee pages 10-15."
        self.c.rows["body10"]["text"] = "[Report | PDF page 10 | text layer]\nSee page 40."
        self.c.rows["body40"]["text"] = "[Report | PDF page 40 | text layer]\nSee page 50."
        with patch.object(g, "build_tools", broken):
            rec = self.run_graph()
        errs = [h for h in rec["held_back"] if h.get("node") == "read_batches"]
        self.assertLessEqual(len(errs), 1, "one failed read reported more than once")


if __name__ == "__main__":
    unittest.main()


class AdditionalReferenceChecks(Base):
    def test_notes_list_and_non_heading_prose(self):
        row = self.c.rows["body1"]
        for body, values in [("Note 5 gives details", ["5"]), ("See notes 12 and 18", ["12", "18"])]:
            row["text"] = body
            self.assertEqual([r["target"] for r in detect(row)], values)

    def test_read_note_uses_heading_index(self):
        self.c.rows["body5"]["text"] = "5 April 2024 the board met."
        self.c.rows["body40"]["text"] = "[PDF page 40] 5 Revenue"
        result = build_tools(self.c, None, None)["read_note"].invoke(dict(document_id="a", target="5"))
        self.assertEqual([r["page"] for r in result["results"]], [40])
