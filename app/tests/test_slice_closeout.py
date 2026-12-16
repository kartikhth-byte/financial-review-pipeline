from unittest.mock import Mock, patch
import json, tempfile, unittest
from pathlib import Path
import managed_ocr as o
from reader_validation import valid_claude
from upload_worker import Blocked, require_reconciled


def field(label, value, text, uncertain=False):
    return valid_claude(
        dict(
            blocks=[
                dict(
                    type="field",
                    id="f1",
                    field_label=label,
                    field_value=value,
                    text=text,
                )
            ],
            tables=[],
            figures=[],
            uncertain=(
                [dict(where="f1", reason="mark not readable")] if uncertain else []
            ),
        )
    )


class Closeout(unittest.TestCase):
    def test_no_lease_without_budget(self):
        ledger = Mock(spec=o.SliceLedger)
        ledger.preflight.return_value = (0, 0)
        ledger.cap = 0.0
        ledger.limits = {"ocr": ("OCR_BUDGET_USD", 0.0)}
        models = Mock(spec=o.Models)
        models.name.return_value = "claude-sonnet-5-5"
        api = Mock(hourly=1.0)
        with tempfile.TemporaryDirectory() as d, patch.object(
            o, "subset_for"
        ) as subset, patch.object(o, "lease") as lease:
            p = Path(d)
            (p / "receipts").mkdir()
            result = o.escalate(
                p,
                {7: {"info": {"class": "needs_ocr"}}},
                "selftest",
                api=api,
                ledger=ledger,
                models=models,
            )
            self.assertEqual(result[0]["pages"], [7])
            subset.assert_not_called()
            lease.assert_not_called()
            rec = json.loads((p / "receipts/ocr_plan.json").read_text())
            self.assertEqual(rec["planned"], [])
            self.assertEqual(rec["held"], [7])
            self.assertEqual(api.method_calls, [])
            models.request.assert_not_called()

    def test_unresolved_form_is_held(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)
            (p / "receipts").mkdir()
            (p / "stageC").mkdir()
            (p / "receipts/b1_reconcile.json").write_text(
                json.dumps(dict(status="ok", summary={"unresolved_form_fields": 1}))
            )
            (p / "stageC/cells_labeled.jsonl").write_text("")
            with self.assertRaises(Blocked):
                require_reconciled(p)
            self.assertEqual(
                json.loads((p / "receipts/publication_gate.json").read_text())[
                    "status"
                ],
                "held",
            )

    def test_invalid_form_value(self):
        for label, value, text in [
            ("Consent", "", "Consent"),
            ("Consent", " ", "Consent  "),
            ("Amount", "Amount", "Amount"),
            ("Grant", "50", "Grant — 150"),
            ("Pay", "50", "Pay: -50"),
            ("Tax", "1", "Tax 1.9"),
            ("Code", "Yes", "Code: Yesterday"),
            ("Total", "50", "Total 50 million"),
        ]:
            with self.subTest(label=label, value=value):
                self.assertFalse(field(label, value, text))

    def test_valid_form_and_explicit_uncertainty(self):
        self.assertTrue(field("Consent", "✓", "✓ Consent"))
        self.assertTrue(field("Amount", "150", "Amount — 150"))
        self.assertTrue(field("Consent", None, "Consent", True))
        self.assertFalse(field("Consent", None, "Consent"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
