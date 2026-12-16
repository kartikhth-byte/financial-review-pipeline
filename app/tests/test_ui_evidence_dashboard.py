"""Browser-side checks use Node's built-in VM and a local synthetic transport."""
from pathlib import Path
import shutil
import subprocess
import unittest


class EvidenceDashboard(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "Node required to exercise the UI")
    def test_offline_evidence_and_dashboard(self):
        root = Path(__file__).resolve().parents[1]
        run = subprocess.run(
            ["node", "--test", "tests/ui_evidence_dashboard.js", "tests/r3_evidence_ui.js"],
            cwd=root, text=True, capture_output=True, timeout=30,
        )
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
