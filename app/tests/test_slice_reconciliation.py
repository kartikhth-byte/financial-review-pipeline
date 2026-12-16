import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))
from pathlib import Path
import os, sys, json, tempfile, subprocess, unittest
from unittest.mock import patch
from email.message import EmailMessage
import mail_batch, b2_arithmetic, upload_jobs
from test_slice_mail import model_table
import t1_text_layer as layer

ROOT = None
P = Path(mail_batch.__file__).resolve().parent


def stage(root, cells):
    b = root / "stageB"
    c = root / "stageC"
    for folder in (
        b / "canonical",
        root / "manifest",
        root / "raw/reader1_paddle",
        root / "raw/reader2_sonnet",
    ):
        folder.mkdir(parents=True, exist_ok=True)
    (root / "manifest/pages.csv").write_text("page,status\n1,ok\n")
    (root / "manifest/document_context.json").write_text(
        '{"source_type":"email_attachment"}'
    )
    (root / "manifest/email_thread.json").write_text("[]")
    (root / "raw/reader1_paddle/p001.json").write_text('{"parsing_res_list":[]}')
    (root / "raw/reader2_sonnet/p001.json").write_text('{"tables":[{"title":"March"}]}')
    (b / "canonical/cells.jsonl").write_text(
        "".join(json.dumps(x) + "\n" for x in cells)
    )
    (b / "canonical/tables.jsonl").write_text(
        json.dumps(
            {
                "table": "p001_t1",
                "page": 1,
                "title": "March",
                "columns": [x["col_header"] for x in cells],
            }
        )
        + "\n"
    )
    for name in ("blocks", "missing_in_r1", "datapoints"):
        (b / f"canonical/{name}.jsonl").write_text("")
    subprocess.run(
        [sys.executable, P / "b2_arithmetic.py", "--out", b],
        cwd=root,
        capture_output=True,
        check=True,
    )
    return b / "reports/arithmetic_cells.json"


def c1(root):
    result = subprocess.run(
        [
            sys.executable,
            P / "c1_label_chunk.py",
            "--run",
            root,
            "--recon",
            root / "stageB",
            "--out",
            root / "stageC",
        ],
        cwd=root,
        capture_output=True,
        text=True,
    )
    if result.returncode:
        return result.stderr
    out = root / "stageC/cells_labeled.jsonl"
    return [json.loads(r) for r in out.read_text().splitlines()]


def row(headers, nums):
    return [
        dict(
            table="p001_t1",
            page=1,
            row_index=1,
            col_index=i,
            row_label="Revenue",
            col_header=h,
            value=v,
            status="agreed",
            r1=v,
            r2=v,
        )
        for i, (h, v) in enumerate(zip(headers, nums))
    ]


class Delta(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def test_mixed_units(self):
        cells = row(["West £m", "East %", "Total £m"], ["100", "20", "120"])
        side = stage(self.root, cells)
        records = c1(self.root)
        self.assertIsInstance(records, list)
        self.assertEqual(
            [r["unit"] for r in records], ["GBP million", "percent", "GBP million"]
        )
        self.assertFalse(any(r.get("arith_confirmed") for r in records))

    def test_sidecar_missing_never_erases_discrepancy(self):
        side = stage(
            self.root, row(["West £m", "East £m", "Total £m"], ["100", "20", "456"])
        )
        side.unlink()
        result = c1(self.root)
        if isinstance(result, list):
            self.assertIn("discrepancy", result[-1]["verification"])

    def test_sidecar_swapped_never_erases_discrepancy(self):
        side = stage(
            self.root, row(["West £m", "East £m", "Total £m"], ["100", "20", "456"])
        )
        obj = json.loads(side.read_text())
        obj["outcomes"].reverse()
        side.write_text(json.dumps(obj))
        result = c1(self.root)
        if isinstance(result, list):
            self.assertIn("discrepancy", result[-1]["verification"])

    def test_clean_discrepancy(self):
        stage(self.root, row(["West £m", "East £m", "Total £m"], ["100", "20", "456"]))
        result = c1(self.root)
        self.assertIsInstance(result, list)
        self.assertIn("discrepancy", result[-1]["verification"])

    def test_clean_pass(self):
        stage(self.root, row(["West £m", "East £m", "Total £m"], ["100", "20", "120"]))
        result = c1(self.root)
        self.assertIsInstance(result, list)
        self.assertTrue(
            all(r["verification"] == "two_readers+arithmetic" for r in result)
        )

    def test_transferred_settings(self):
        settings = dict(
            PIPELINE_OCR_LANGUAGES="eng+deu",
            PIPELINE_RENDER_WORKERS="2",
            PIPELINE_OSD_CONFIDENCE="5.0",
        )
        with patch.dict(os.environ, settings):
            env = upload_jobs.offline_environment()
        self.assertEqual(settings, {k: env.get(k) for k in settings})

    def test_dashes(self):
        for marker in ("–", "—", "-"):
            with self.subTest(marker=marker):
                chunks, cells, _, summary = model_table(
                    [("North", "350"), ("South", marker), ("Total", "350")]
                )
                self.assertEqual(cells[1]["status"], "blank")
                self.assertEqual(cells[1]["value"], marker)
                self.assertTrue(layer.conservation_ok(summary))
                self.assertNotEqual(
                    cells[-1]["structure_source"], "model_table_arithmetic"
                )

    def test_demo_pdf_text_is_not_a_pdf(self):
        m = EmailMessage()
        m["From"] = "a@example.org"
        m.set_content("PDFs start %PDF-1.7 in the first line.")
        m.add_attachment(
            b"%PDF-1.7\n" + b"x" * 200,
            maintype="application",
            subtype="pdf",
            filename="real.pdf",
        )
        src = self.root / "test.eml"
        src.write_bytes(m.as_bytes())
        out = self.root / "demo.eml"
        subprocess.run(
            [sys.executable, P.parent / "demos/make_email.py", src, "corrupt_pdf", out],
            cwd=self.root,
            check=True,
            capture_output=True,
        )
        from email.parser import BytesParser
        from email import policy

        result = BytesParser(policy=policy.default).parsebytes(out.read_bytes())
        self.assertIsNotNone(result.get_body())
        self.assertEqual(result.get_body().get_content(), m.get_body().get_content())
        self.assertEqual(
            len(next(result.iter_attachments()).get_payload(decode=True)), 209 // 2
        )

    def test_mboxrd_roundtrip(self):
        src = self.root / "inbox.mbox"
        sep = b"From alice@example.org Sun Jun  7 12:34:56 2026\r\n"
        msg = b"From: Bob <bob@example.org>\r\nSubject: Archive\r\n\r\n>From an operator\r\n>>From the spreadsheet\r\n"
        src.write_bytes(sep + msg + sep + msg)
        self.assertEqual(
            list(mail_batch.envelopes(src)), [msg.replace(b">From", b"From")] * 2
        )

    def test_non_date_is_not_a_valid_envelope(self):
        src = self.root / "inbox.mbox"
        sep = b"From alice@example.org Sun Foo 99 29:87:65 invalid\n"
        msg = b"From: Bob <bob@example.org>\nSubject: Archive\n\nFrom an operator\n"
        src.write_bytes(sep + msg.split(b"From an")[0])
        with self.assertRaises(ValueError):
            list(mail_batch.envelopes(src))


if __name__ == "__main__":
    unittest.main(verbosity=2)
