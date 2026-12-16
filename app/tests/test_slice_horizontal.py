import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))
"""Independent coverage for horizontal checks during native PDF text extraction."""
from test_slice_mail import layer, word, page, dcell, patch
import unittest


def row(headers):
    raw = [word("Revenue", 50, 100)]
    grid = [dcell("Revenue", 1, 0, [49, 99, 105, 111], rh=True)]
    for i, (h, s) in enumerate(zip(headers, ["100", "20", "120"]), 1):
        x = 80 + 100 * i
        raw.extend([word(h, x, 80), word(s, x, 100)])
        grid += [
            dcell(h, 0, i, [x - 1, 79, x + 75, 91], ch=True),
            dcell(s, 1, i, [x - 1, 99, x + 55, 111]),
        ]
    model = {
        "id": "TX",
        "bbox": [40, 70, 500, 115],
        "rows": 2,
        "cols": 4,
        "cells": grid,
    }
    with patch.object(layer, "find_tables", return_value=[]):
        chunks, cells, _, summary = layer.build_chunks(
            {1: page(raw)},
            "Example",
            {"pages": {"1": {"tables": [model], "pictures": []}}},
        )
    return cells


class Units(unittest.TestCase):
    def test_t1_incompatible_unit_sum(self):
        for columns in [
            ("West £m", "East %", "Total £m"),
            ("West USD", "East EUR", "Total USD"),
        ]:
            with self.subTest(columns=columns):
                cells = row(columns)
                self.assertEqual(len(cells), 3)
                self.assertNotEqual(cells[0]["unit"], cells[1]["unit"])
                self.assertFalse(
                    any("arithmetic" in c["structure_source"] for c in cells)
                )
                self.assertFalse(
                    any(c.get("arithmetic_status") == "discrepancy" for c in cells)
                )

    def test_t1_valid_horizontal_sum(self):
        cells = row(["West £m", "East £m", "Total £m"])
        self.assertEqual(len(cells), 3)
        self.assertTrue(
            all(c["structure_source"] == "model_table_arithmetic" for c in cells)
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
