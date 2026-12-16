"""Independent second-pass controls for the integrated slice, fully synthetic. No PG, network or secrets."""

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))
from collections import Counter
from email.message import EmailMessage
from pathlib import Path
import errno, json, os, runpy, sys, tempfile, types, unittest
from unittest.mock import patch, Mock
from test_slice_mail import model_table, warning, et, layer, predict, word, page, dcell
from test_slice_encoding import file_entry, office
from test_review_findings import ocr_at
import portable_lock
from admin import proof, inventory
import storage_contract
from answer_graph import retrieval


def related_message(divergent):
    m = EmailMessage()
    m["From"] = "Jane <jane@sample.invalid>"
    m["To"] = "Peter <peter@sample.invalid>"
    m["Date"] = "Mon, 06 Apr 2026 12:00:00 +0000"
    m["Subject"] = "March costs"
    old = "Reversal authorised by GL-338."
    quoted = "On Mon, 6 Apr 2026 at 09:40 +0000, Pat <pat@sample.invalid> wrote:"
    m.set_content("Use Payroll.xlsx.\n\n" + quoted + "\n> " + old)
    m.add_alternative(
        "<p>"
        + ("Ignore" if divergent else "Use")
        + " Payroll.xlsx.</p><p>"
        + quoted.replace("<", "&lt;").replace(">", "&gt;")
        + "</p><blockquote>"
        + old
        + "</blockquote>",
        subtype="html",
    )
    m.get_payload()[-1].add_related(
        b"image", maintype="image", subtype="png", cid="<logo>"
    )
    m.add_attachment(
        b"example",
        maintype="application",
        subtype="octet-stream",
        filename="Payroll.xlsx",
    )
    return et.parse_email(m.as_bytes())


class Related(unittest.TestCase):
    def test_related_equivalent(self):
        p = related_message(False)
        top = next(x for x in p["messages"] if x["position_in_file"] == 0)
        self.assertFalse(top["file_policy_hold"])
        self.assertEqual(top["body"], "Use Payroll.xlsx.")
        self.assertEqual(sum(r["body"].count("GL-338") for r in p["messages"]), 1)

    def test_related_divergent(self):
        p = related_message(True)
        top = next(x for x in p["messages"] if x["position_in_file"] == 0)
        self.assertTrue(top["file_policy_hold"])
        self.assertIn("Ignore Payroll.xlsx.", top["body"])
        self.assertNotIn("GL-338", top["body"])

    def test_independent_body_remains(self):
        m = EmailMessage()
        m["From"] = "Jane <jane@sample.invalid>"
        m["Subject"] = "March costs"
        m.set_content("Use Payroll.xlsx.")
        m.add_alternative("<p>Use Payroll.xlsx.</p>", subtype="html")
        m.get_payload()[-1].add_related(
            b"image", maintype="image", subtype="png", cid="<logo>"
        )
        m.make_mixed()
        other = EmailMessage()
        other.set_content("Please print single-sided.")
        m.attach(other)
        top = et.parse_email(m.as_bytes())["messages"][0]["body"]
        self.assertIn("Please print single-sided.", top)


class Arithmetic(unittest.TestCase):
    def test_no_false_certification_on_gap(self):
        for gap in ("", "–"):
            with self.subTest(gap=gap):
                _, cells, _, _ = model_table(
                    [
                        ("West", "110"),
                        ("East", gap),
                        ("North", "250"),
                        ("South", "500"),
                        ("Total", "750"),
                    ]
                )
                self.assertNotEqual(
                    cells[-1]["structure_source"], "model_table_arithmetic"
                )

    def test_unknown_gap_does_not_create_wrong_discrepancy(self):
        _, cells, _, _ = model_table(
            [
                ("West", "110"),
                ("East", "–"),
                ("North", "250"),
                ("South", "500"),
                ("Total", "860"),
            ]
        )
        self.assertFalse(warning(cells[-1]))

    def test_visible_cent_difference_is_not_float_noise(self):
        _, cells, _, _ = model_table(
            [
                ("West", "1,000,000,000,000,000.00"),
                ("East", "1.03"),
                ("Total", "1,000,000,000,000,001.00"),
            ]
        )
        self.assertNotEqual(cells[-1]["structure_source"], "model_table_arithmetic")
        self.assertTrue(warning(cells[-1]))

    def test_decimal_places_mixed_rounding(self):
        _, cells, _, _ = model_table(
            [("West", "25.85"), ("East", "42.10"), ("Total", "67.95")]
        )
        self.assertFalse(warning(cells[-1]))
        self.assertEqual(cells[-1]["structure_source"], "model_table_arithmetic")


def table_with_blank():
    raw = [word("2025", 320, 80)]
    grid = [dcell("2025 £000", 0, 1, [319, 79, 385, 91], ch=True)]
    for row, (label, value) in enumerate(
        [("Coin", "186"), ("Timber", ""), ("Steel", "419")], 1
    ):
        y = 80 + row * 20
        raw.append(word(label, 50, y))
        if value:
            raw.append(word(value, 320, y))
        grid += [
            dcell(label, row, 0, [49, y - 1, 105, y + 11], rh=True),
            dcell(value, row, 1, [319, y - 1, 368, y + 11] if value else None),
        ]
    model = {
        "id": "TX",
        "bbox": [40, 70, 410, 150],
        "rows": 4,
        "cols": 2,
        "cells": grid,
    }
    layout = {"pages": {"1": {"tables": [model], "pictures": []}}}
    with patch.object(layer, "find_tables", return_value=[]):
        result = layer.build_chunks(
            {
                1: page(
                    raw,
                    [
                        ocr_at("186", word("186", 320, 100)),
                        ocr_at("419", word("419", 320, 140)),
                    ],
                )
            },
            "Example",
            layout,
        )
    return result, layout


class Blanks(unittest.TestCase):
    def test_unboxed_intersection_and_ocr(self):
        (chunks, cells, _, summary), layout = table_with_blank()
        self.assertEqual([x["value"] for x in cells], ["186", "", "419"])
        self.assertEqual([x.get("r2") for x in cells], ["186", None, "419"])
        self.assertEqual(cells[1]["status"], "blank")
        self.assertTrue(layer.conservation_ok(summary))

        def rows(selected):
            output = []
            inventory.layout_cells(
                lambda *a: output.append(proof.compare(*a)),
                layout,
                selected,
                set(),
                layer.NUM,
                blanks=True,
            )
            return output

        self.assertFalse(any(r["red"] for r in rows(cells)))
        self.assertTrue(any(r["red"] for r in rows(cells[:1] + cells[2:])))

    def test_stored_blank_record_is_ineligible(self):
        (chunks, cells, _, summary), layout = table_with_blank()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest = root / "manifest"
            manifest.mkdir()
            ch = root / "stageC"
            ch.mkdir()
            (manifest / "pages.csv").write_text(
                "page,rotation_applied,orientation_flag\n1,0,\n"
            )
            (manifest / "email_thread.json").write_text("[]")
            (ch / "cells_labeled.jsonl").write_text(
                "".join(json.dumps(c) + "\n" for c in cells)
            )
            (ch / "chunks.jsonl").write_text(
                "".join(json.dumps(c) + "\n" for c in chunks)
            )
            rows = storage_contract.load(root, ch)
            mapped = [dict(zip(rows["cells"][0], row)) for row in rows["cells"][1]]
            self.assertEqual((mapped[1]["value"], mapped[1]["status"]), ("", "blank"))
            results = [
                [(1, "1")],
                [
                    (
                        c["chunk_id"],
                        c["kind"],
                        c["page"],
                        c["text"],
                        {},
                        retrieval.embed.name(),
                        c["source_units"],
                        None,
                    )
                    for c in chunks
                ],
                [],
                [
                    tuple(
                        m[field]
                        for field in (
                            "cell_id",
                            "page",
                            "value",
                            "row_label",
                            "col_header",
                            "period",
                            "unit",
                            "verification",
                            "table_id",
                        )
                    )
                    for m in mapped
                ],
            ]
            conn = Mock()
            conn.execute.return_value.fetchall.side_effect = results
            doc = dict(
                case_id="one",
                document_id="two",
                document_name="Sample",
                run_path=tmp,
                schema_name="offline",
            )
            with patch.object(retrieval.documents, "resolve", return_value=doc):
                c = retrieval.Corpus(conn, [doc])
            with self.assertRaises(ValueError):
                c.authorize(retrieval.ref(doc, mapped[1]["cell_id"]), "two")
            self.assertEqual(
                c.authorize(retrieval.ref(doc, mapped[0]["cell_id"]), "two")["value"],
                "186",
            )


class Encoding(unittest.TestCase):
    def test_utf16_malformed_held(self):
        e = file_entry(b"\xff\xfeX\x00Y", "claim.txt", "text/plain")
        self.assertEqual(e["detected_type"], "unknown_binary")

    def test_deep_nul_held(self):
        e = file_entry(b"x" * 7000 + b"\x00", "claim.txt", "text/plain")
        self.assertEqual(e["detected_type"], "unknown_binary")

    def test_utf8_emoji_payee(self):
        original = "x" * 4095 + "🌍 € 311"
        e = file_entry(original.encode(), "pay.tsv", "text/tab-separated-values")
        self.assertEqual(e["detected_type"], "text")
        self.assertEqual(office.decode(e["data"])[0], original)


class Portable(unittest.TestCase):
    def test_mac_exclusive_released_on_close(self):
        lock = portable_lock.fcntl
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / "lease"
            with f.open("a") as second:
                with f.open("a") as first:
                    lock.flock(first, lock.LOCK_EX)
                    with self.assertRaises(BlockingIOError):
                        lock.flock(second, lock.LOCK_EX | lock.LOCK_NB)
                lock.flock(second, lock.LOCK_EX | lock.LOCK_NB)

    def test_windows_simulated_cleanup_contention_and_noncontention(self):
        with tempfile.TemporaryFile() as f:
            f.write(b"abc")
            f.flush()
            windows = types.SimpleNamespace(LK_NBLCK=2, locking=Mock())
            with patch.dict(sys.modules, {"fcntl": None, "msvcrt": windows}), patch(
                "time.sleep"
            ) as delay:
                lock = runpy.run_path(portable_lock.__file__)["fcntl"]
                windows.locking.side_effect = [
                    OSError(errno.EACCES, "busy"),
                    OSError(errno.EAGAIN, "busy"),
                    None,
                    OSError(errno.EBADF, "closed"),
                ]
                with self.assertRaises(BlockingIOError):
                    lock.flock(f, lock.LOCK_EX | lock.LOCK_NB)
                self.assertEqual(f.tell(), 3)
                delay.assert_not_called()
                lock.flock(f, lock.LOCK_EX)
                delay.assert_called_once()
                self.assertEqual(f.tell(), 3)
                with self.assertRaises(OSError) as err:
                    lock.flock(f, lock.LOCK_EX)
                self.assertEqual(err.exception.errno, errno.EBADF)
                self.assertEqual(f.tell(), 3)
                for c in windows.locking.call_args_list:
                    self.assertEqual(c.args, (f.fileno(), 2, 1))


if __name__ == "__main__":
    unittest.main(verbosity=2)
