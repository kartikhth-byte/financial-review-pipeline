"""Synthetic Docling grid. No source files, rendering, OCR or database needed."""

from unittest.mock import patch
import unittest
from test_review_findings import dcell, page, word
from admin import inventory, proof
import t1_text_layer as t


def extract(value):
    words = [word("Change", 300, 80), word("North", 40, 110), word(value, 300, 110)]
    grid = [
        dcell("Change", 0, 1, [299, 79, 375, 95], ch=True),
        dcell("North", 1, 0, [39, 109, 110, 125], rh=True),
        dcell(value, 1, 1, [299, 109, 385, 125]),
    ]
    layout = {
        "pages": {
            "1": {
                "pictures": [],
                "tables": [
                    dict(id="L1", bbox=[35, 65, 420, 135], rows=2, cols=2, cells=grid)
                ],
            }
        }
    }
    with patch.object(t, "find_tables", return_value=[]):
        chunks, cells, _, summary = t.build_chunks(
            {1: page(words)}, "Synthetic", layout
        )
    assert t.conservation_ok(summary)
    return layout, chunks, cells


def audit(layout, cells):
    checks = {}

    def add(*args):
        check = proof.compare(*args)
        checks[check["item_kind"]] = check

    inventory.layout_cells(add, layout, cells, set(), None, True)
    return checks


class Audit(unittest.TestCase):
    def test_percent_recovered_exactly_once(self):
        for value in ("+19%", "(13.75%)", "(0,39%)"):
            with self.subTest(value=value):
                layout, chunks, cells = extract(value)
                self.assertEqual([c["value"] for c in cells], [value])
                self.assertEqual(cells[0]["unit"], "percent")
                self.assertEqual(
                    sum(cells[0]["cell_id"] in ch["source_units"] for ch in chunks), 1
                )
                self.assertFalse(any(x["red"] for x in audit(layout, cells).values()))
                red = audit(layout, [])
                self.assertTrue(red["recovered layout values"]["red"])
                self.assertTrue(red["reader table cells"]["red"])

    def test_hold_ambiguous_grid_text_with_original(self):
        for value in ("20.04.29", "9,468 2", "FTE 972"):
            with self.subTest(value=value):
                layout, chunks, cells = extract(value)
                self.assertTrue(any(value in ch["text"] for ch in chunks))
                self.assertFalse(any(c["value"] == value for c in cells))
                checks = audit(layout, cells)
                self.assertFalse(any(x["red"] for x in checks.values()))
                items = [
                    x
                    for x in checks["reader table cells"]["items"]
                    if "r1c1@" in x["item_id"]
                ]
                self.assertEqual(len(items), 1)
                self.assertEqual(items[0]["outcome"], "held")
                self.assertIn(value, items[0]["reason"])

    def test_scale_written_on_value_is_more_specific_than_heading(self):
        self.assertEqual(
            t.cell_unit("USD 24 million", "USD thousands", "", "")[0], "USD million"
        )
        self.assertEqual(
            t.cell_unit("24,000", "USD thousands", "", "")[0], "USD thousand"
        )

    def test_native_dotted_dates_are_not_a_number_column(self):
        words = [
            ("Issued", (5, 10, 30, 20)),
            ("01.01.24", (90, 10, 120, 20)),
            ("Revised", (5, 25, 37, 35)),
            ("02.03.25", (90, 25, 120, 35)),
        ]
        self.assertEqual(inventory._grid_rows(words, False, True), [])
        words[1] = ("+18%", words[1][1])
        words[3] = ("+22%", words[3][1])
        with patch.object(
            t, "find_tables", side_effect=AssertionError("circular proof")
        ):
            groups = inventory._grid_rows(words, False, True)
            self.assertEqual([row[1][0][0] for row in groups[0]], ["+18%", "+22%"])

    def test_numeric_margins_and_page_labels(self):
        import tempfile
        from pathlib import Path
        from test_process_email import text_pdf
        import pypdfium2

        def line(y, title, left, right):
            return [(50, y, title, 11), (300, y, left, 11), (440, y, right, 11)]

        pages = [
            line(796, "Gross", str(3210 + i), str(6400 + i))
            + line(817, "Cost", str(1450 + i), str(2340 + i))
            for i in range(3)
        ]
        pages += [
            line(758, "Gross", "4,252", "4,000")
            + line(779, "Cost", "3,200", "3,240")
            + [(350, 808, "Annual statements " + str(i), 11)]
            for i in range(4, 7)
        ]
        data = text_pdf(pages)
        doc = pypdfium2.PdfDocument(data)
        raw = {}
        try:
            for p in range(1, 7):
                page = doc[p - 1]
                try:
                    raw[p] = t.classify(
                        p, dict(ink_fraction=0.05), *t.page_words(page), []
                    )
                finally:
                    page.close()
        finally:
            doc.close()
        chunks, cells, _, _ = t.build_chunks(raw, "Margin fixture")
        self.assertEqual(len(cells), 24)
        for p in range(1, 4):
            self.assertEqual(
                [x["row_label"] for x in cells if x["page"] == p],
                ["Gross", "Gross", "Cost", "Cost"],
            )
            self.assertFalse(
                any(x.get("printed_page") for x in chunks if x.get("page") == p)
            )
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / "admitted").mkdir()
            (folder / "admitted/source.pdf").write_bytes(data)
            with patch.object(
                t, "find_tables", side_effect=AssertionError("circular proof")
            ):
                expected = inventory.pdf_tokens(
                    folder, list(raw.values()), lambda *args: None, False, True
                )
            self.assertEqual(len(expected), 24)
            actual = [
                (
                    c["cell_id"],
                    inventory.fingerprint([c["page"], c["bbox_pt"], c["value"]]),
                )
                for c in cells
            ]
            self.assertCountEqual(actual, expected)
            for n in range(len(actual)):
                self.assertTrue(
                    proof.compare(
                        "reconcile",
                        "values",
                        "source",
                        expected,
                        actual[:n] + actual[n + 1 :],
                    )["red"]
                )

    def test_amount_removal_still_red(self):
        layout, chunks, cells = extract("56.30")
        self.assertFalse(any(x["red"] for x in audit(layout, cells).values()))
        self.assertTrue(audit(layout, [])["recovered layout values"]["red"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
