from pathlib import Path
from email.message import EmailMessage
import sys, unittest, tempfile, json

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))
from test_slice_reconciliation import row, stage, c1
from email_thread import parse_email
import test_review_findings as originals
import t1_text_layer as layer
import lib_read


class Focus(unittest.TestCase):
    def test_currencies_or_scale_cannot_disappear(self):
        for headers, vals in [
            (["West USD", "East EUR", "Total USD"], ["100", "20", "120"]),
            (["West", "East", "Total"], ["USD 100", "EUR 20", "USD 120"]),
            (["West", "East", "Total"], ["1 million", "1 billion", "2 billion"]),
        ]:
            with self.subTest(
                headers=headers, vals=vals
            ), tempfile.TemporaryDirectory() as tmp:
                p = Path(tmp)
                side = stage(p, row(headers, vals))
                records = c1(p)
                self.assertIsInstance(records, list)
                self.assertFalse(any(r.get("arith_confirmed") for r in records))
                self.assertFalse(
                    any(
                        r.get("arith_confirmed")
                        for r in json.loads(side.read_text())["outcomes"]
                    )
                )

    def test_positive_localized_control(self):
        values = ["€1.234,50", "€1.000,50", "€2.235,00"]
        self.assertTrue(all(lib_read.is_num(x) for x in values))
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            side = stage(p, row(["West EUR", "East EUR", "Total EUR"], values))
            self.assertTrue(all(r.get("arith_confirmed") for r in c1(p)))

    def test_quoted_sibling_owners(self):
        def make(label):
            m = EmailMessage()
            m["From"] = label + "@example.org"
            m["Date"] = "Tue, 14 Apr 2026 12:00:00 +0000"
            m.set_content(
                "Body "
                + label
                + "\n\nOn Mon, 6 Apr 2026 at 09:40 +0000, Pat <pat@sample.invalid> wrote:\n> Quoted by "
                + label
            )
            m.add_attachment(
                label.encode(),
                maintype="application",
                subtype="octet-stream",
                filename=label + ".bin",
            )
            return m

        top = make("outer")
        s1 = make("first")
        s2 = make("second")
        s2.add_attachment(make("grandchild"))
        top.add_attachment(s1)
        top.add_attachment(s2)
        rec = parse_email(top.as_bytes())
        mapping = {m["msg_key"]: m for m in rec["messages"]}
        self.assertEqual(len(rec["attachments"]), 4)
        for a in rec["attachments"]:
            self.assertEqual(
                mapping[a["carrier_message"]]["body"].strip(),
                "Body " + a["filename"][:-4],
            )

    def test_snapshot_layout_before_model(self):
        helper = originals.ArithmeticCheck()
        rows = [
            ("Gas", "100", 100),
            ("Oil", "250", 120),
            ("Fleet", "50", 140),
            ("Total", "400", 160),
        ]
        cells = [
            helper.ours("c" + str(i), v, y, i, 0, label)
            for i, (label, v, y) in enumerate(rows)
        ]
        for i, c in enumerate(cells):
            c["unit"] = "USD" if i != 1 else "EUR"
        layer.merge_layout([{"cells": cells}], helper.model(rows, "2024/25 £000"))
        self.assertTrue(all(c["arithmetic"]["layout_reading"] == [] for c in cells))
        self.assertTrue(
            all(c["arithmetic"]["table_model"] == ["column"] for c in cells)
        )

    def test_one_word_paragraph_keeps_one_copy_and_its_coordinate(self):
        from docx import Document
        from admin import inventory, proof
        import subprocess, o1_office

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for part in ("admitted", "manifest", "receipts"):
                (root / part).mkdir()
            doc = Document()
            body = " ".join("Guarantor-" + str(i) for i in range(750))
            doc.add_paragraph(body)
            doc.save(root / "admitted/source.docx")
            result = subprocess.run(
                [
                    sys.executable,
                    Path(o1_office.__file__).resolve(),
                    "--run",
                    root,
                    "--kind",
                    "docx",
                    "--document-name",
                    "Carrier",
                    "--filename",
                    "carrier.docx",
                ],
                capture_output=True,
                text=True,
                cwd=root,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            receipt = json.loads((root / "receipts/o1_office.json").read_text())
            self.assertFalse(receipt["swept_unplaced"])
            chunks = [
                json.loads(x)
                for x in (root / "stageC/chunks.jsonl").read_text().splitlines()
            ]
            units = [k for c in chunks for k in c["source_units"]]
            self.assertGreater(len(chunks), 2)
            self.assertEqual(sum(c["text"].count("Guarantor-749") for c in chunks), 1)

            def audit(rows):
                checks = []
                inventory.office_content(
                    lambda *a: checks.append(proof.compare(*a)),
                    root,
                    receipt,
                    units,
                    rows,
                    [],
                )
                return any(c["red"] for c in checks)

            self.assertFalse(audit(chunks))
            for broken in [
                chunks[1:],
                chunks[:-1],
                [chunks[1], chunks[0]] + chunks[2:],
                [dict(chunks[0], text=chunks[0]["text"][:-1] + "!")] + chunks[1:],
            ]:
                self.assertTrue(audit(broken))
