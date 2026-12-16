"""Independent encoding controls for the ingestion and classification boundary."""

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))
import unittest
from email.message import EmailMessage
import email_thread as et
import o1_office as office


def file_entry(data, filename, content_type):
    msg = EmailMessage()
    msg["From"] = "Operations <operations@example.invalid>"
    msg["To"] = "Bookkeeping <books@example.invalid>"
    msg["Subject"] = "September claim"
    msg.set_content("Attached as discussed.")
    main, sub = content_type.split("/")
    msg.add_attachment(data, maintype=main, subtype=sub, filename=filename)
    (entry,) = et.parse_email(msg.as_bytes())["attachments"]
    return entry


class Encoding(unittest.TestCase):
    def test_utf8_multibyte_sample_boundary(self):
        for pad in (4093, 4094, 4095, 4096):
            with self.subTest(pad=pad):
                data = b"x" * pad + "€ 320 paid".encode()
                entry = file_entry(data, "Claim.txt", "text/plain")
                self.assertEqual(entry["detected_type"], "text")
                self.assertIn("€ 320 paid", office.decode(entry["data"])[0])

    def test_utf16_bom_both_orders(self):
        for order, mark in (("le", b"\xff\xfe"), ("be", b"\xfe\xff")):
            with self.subTest(order=order):
                text = "合计,567.00\n供应商,567.00"
                data = mark + text.encode("utf-16-" + order)
                entry = file_entry(data, "Claim.csv", "text/csv")
                self.assertEqual(entry["detected_type"], "text")
                self.assertEqual(office.decode(entry["data"])[0], text)

    def test_declared_windows_text(self):
        raw = "Honoraires € 350".encode("cp1252")
        entry = file_entry(raw, "fees.txt", "text/plain")
        self.assertEqual(entry["detected_type"], "text")
        self.assertEqual(office.decode(entry["data"])[0], "Honoraires € 350")

    def test_binary_cannot_become_postgres_text(self):
        for name in ("unknown.dat", "wrongly_named.txt"):
            with self.subTest(name=name):
                entry = file_entry(
                    b"\x00\x07\x12\x02\x00" * 20, name, "application/octet-stream"
                )
                self.assertEqual(entry["detected_type"], "unknown_binary")

    def test_no_false_reclassification_of_unicode_text(self):
        for name in ("invoice.remittance", "invoice.csv"):
            text = "购买金额,108.90\nПлата,18.00\n"
            with self.subTest(name=name):
                entry = file_entry(text.encode(), name, "application/octet-stream")
                self.assertEqual(entry["detected_type"], "text")
                self.assertEqual(office.decode(entry["data"])[0], text)


class MailBodyEncoding(unittest.TestCase):
    def test_original_bytes_before_replacement(self):
        body = "Frais pour société €89.51"
        for charset, codec, held in [
            ("", "utf-8", False),
            ("; charset=utf-8", "cp1252", True),
            ("; charset=bad-charset", "utf-8", True),
        ]:
            envelope = (
                "From: Fin <a@example.org>\r\nContent-Transfer-Encoding: 8bit\r\n"
                "Content-Type: text/plain" + charset + "\r\n\r\n"
            )
            parsed = et.parse_email(envelope.encode() + body.encode(codec))
            self.assertEqual(parsed["messages"][0]["body"], body)
            self.assertEqual(parsed["messages"][0]["file_policy_hold"], held)
            self.assertEqual(
                any(x["kind"] == "uncertain_encoding" for x in parsed["problems"]), held
            )


if __name__ == "__main__":
    unittest.main(verbosity=2)
