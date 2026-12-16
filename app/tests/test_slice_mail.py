"""Independent synthetic probes for the integrated slice. No service keys or DB required."""

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))
from email.message import EmailMessage
from pathlib import Path
import unittest
from unittest.mock import patch
import email_thread as et
from conversation import shadow
from test_review_findings import page, word, dcell
import t1_text_layer as layer


def mail(plain, rich=None, extra=None):
    m = EmailMessage()
    m["From"] = "Jane <jane@sample.invalid>"
    m["To"] = "Peter <peter@sample.invalid>"
    m["Date"] = "Mon, 06 Apr 2026 12:00:00 +0000"
    m["Subject"] = "March costs"
    m.set_content(plain)
    if extra:
        m.add_alternative(extra, subtype="plain")
    if rich:
        m.add_alternative(rich, subtype="html")
    m.add_attachment(
        b"example",
        maintype="application",
        subtype="octet-stream",
        filename="Payroll.xlsx",
    )
    return et.parse_email(m.as_bytes())


def predict(p):
    f = p["attachments"][0]
    row = dict(name=f["filename"], document_id="x", part=f["part"], sha256=f["sha256"])
    return shadow.predict(p["messages"], [row])["files"][0]["decision"]


class Mail(unittest.TestCase):
    def test_html_stub_with_prohibition(self):
        for prefix in ("View in browser.", "Read HTML version."):
            with self.subTest(prefix=prefix):
                p = mail(
                    prefix + " Do not open Payroll.xlsx.", "<p>Reports attached.</p>"
                )
                self.assertIn("Do not open Payroll.xlsx.", str(p["messages"]))
                self.assertIn(predict(p), ("ignore", "uncertain"))

    def test_genuine_stub_falls_back(self):
        p = mail(
            "View this message in your browser.", "<p>Allowance raised to 13%.</p>"
        )
        self.assertIn("Allowance raised to 13%.", p["messages"][0]["body"])
        self.assertFalse(p["messages"][0]["file_policy_hold"])

    def test_second_same_type_alternative_not_dropped(self):
        p = mail(
            "Documents attached.", "<p>Documents attached.</p>", "Ignore Payroll.xlsx."
        )
        self.assertTrue(p["messages"][0]["file_policy_hold"])
        self.assertIn(predict(p), ("ignore", "uncertain"))

    def test_signed_number_and_numeric_variants_are_preserved(self):
        for plain, rich in (
            ("- 2800", "2800"),
            ("- £650", "£650"),
            ("- € 850", "€ 850"),
            ("-19.5%", "19.5%"),
        ):
            with self.subTest(plain=plain):
                p = mail(
                    "Correction to margin.\n" + plain,
                    "<p>Correction to margin.</p><p>" + rich + "</p>",
                )
                self.assertTrue(p["messages"][0]["file_policy_hold"])
                self.assertIn(plain, p["messages"][0]["body"])

    def test_genuine_ordered_list_number_difference(self):
        p = mail(
            "Steps\n1. Gather figures.\n2. Sign.",
            '<p>Steps</p><ol start="7"><li>Gather figures.</li><li>Sign.</li></ol>',
        )
        self.assertTrue(p["messages"][0]["file_policy_hold"])

    def test_real_html_denial_is_not_normalized_away(self):
        p = mail("- Use Payroll.xlsx.", "<ul><li>Do not use Payroll.xlsx.</li></ul>")
        self.assertTrue(p["messages"][0]["file_policy_hold"])
        self.assertIn(predict(p), ("ignore", "uncertain"))

    def test_hyphen_bullets_match_lists(self):
        p = mail(
            "Schedule\n- Budget closes next week.\n- Vendor invoices are due Monday.",
            "<p>Schedule</p><ul><li>Budget closes next week.</li><li>Vendor invoices are due Monday.</li></ul>",
        )
        self.assertFalse(p["messages"][0]["file_policy_hold"])
        self.assertEqual(1, p["messages"][0]["body"].count("Vendor invoices"))

    def test_earlier_speaker_not_reattributed_on_conflict(self):
        quoted = "On Mon, 6 Apr 2026 at 09:40 +0000, Pat <pat@sample.invalid> wrote:"
        old = "Reversal authorised by GL-338."
        p = mail(
            "Use Payroll.xlsx.\n\n" + quoted + "\n> " + old,
            "<p>Ignore Payroll.xlsx.</p><p>"
            + quoted.replace("<", "&lt;").replace(">", "&gt;")
            + "</p><blockquote>"
            + old
            + "</blockquote>",
        )
        top = next(m for m in p["messages"] if m["position_in_file"] == 0)
        self.assertTrue(top["file_policy_hold"])
        self.assertNotIn(old, top["body"])
        self.assertIn(
            old, "\n".join(m["body"] for m in p["messages"] if m["position_in_file"])
        )
        self.assertIn(predict(p), ("ignore", "uncertain"))


def model_table(entries):
    raw = [word("2025", 320, 80)]
    grid = [dcell("2025 £000", 0, 1, [319, 79, 385, 91], ch=True)]
    for row, (label, value) in enumerate(entries, 1):
        y = 80 + row * 20
        raw.append(word(label, 50, y))
        if value:
            raw.append(word(value, 320, y))
        grid += [
            dcell(label, row, 0, [49, y - 1, 105, y + 11], rh=True),
            dcell(value, row, 1, [319, y - 1, 368, y + 11]),
        ]
    model = {
        "id": "TX",
        "bbox": [40, 70, 410, 90 + len(entries) * 20],
        "rows": len(entries) + 1,
        "cols": 2,
        "cells": grid,
    }
    with patch.object(layer, "find_tables", return_value=[]):
        return layer.build_chunks(
            {1: page(raw)},
            "Example",
            {"pages": {"1": {"tables": [model], "pictures": []}}},
        )


def warning(c):
    fields = " ".join(
        str(c.get(k, ""))
        for k in ("verification", "arithmetic", "arithmetic_status", "association")
    ).lower()
    return any(
        x in fields
        for x in ("conflict", "mismatch", "discrepan", "failed", "inconsistent")
    )


class Tables(unittest.TestCase):
    def test_blank_is_preserved_and_not_zero(self):
        chunks, cells, units, summary = model_table(
            [("Domestic", "186"), ("Foreign", ""), ("Total", "186")]
        )
        blank = [
            x
            for x in cells
            if x.get("row_label") == "Foreign" and x.get("col_index") == 1
        ]
        self.assertEqual(len(blank), 1)
        self.assertIn(blank[0]["value"], ("", None))
        self.assertTrue(
            any(
                blank[0]["cell_id"] in chunk.get("source_units", []) for chunk in chunks
            )
        )
        self.assertTrue(layer.conservation_ok(summary))
        self.assertNotIn(
            "model_table_arithmetic", [c["structure_source"] for c in cells]
        )

    def test_inconsistent_sum_has_cell_warning(self):
        _, cells, _, _ = model_table(
            [("Domestic", "186"), ("Foreign", "315"), ("Total", "810")]
        )
        total = next(c for c in cells if c["value"] == "810")
        self.assertTrue(warning(total))

    def test_valid_same_group_sum_is_not_a_discrepancy(self):
        _, cells, _, _ = model_table(
            [("Domestic", "186"), ("Foreign", "315"), ("Total", "501")]
        )
        total = next(c for c in cells if c["value"] == "501")
        self.assertFalse(warning(total))
        self.assertEqual(total["structure_source"], "model_table_arithmetic")

    def test_matching_suffix_does_not_certify_false_total(self):
        _, cells, _, _ = model_table(
            [("West", "100"), ("East", "250"), ("North", "500"), ("Total", "750")]
        )
        total = next(c for c in cells if c["value"] == "750")
        self.assertTrue(warning(total))
        self.assertNotIn("model_table_arithmetic", [total["structure_source"]])

    def test_nonlatin_total_is_detected(self):
        self.assertTrue(layer.is_total_label("المجموع"))
        self.assertFalse(layer.is_total_label("Total per employee"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
