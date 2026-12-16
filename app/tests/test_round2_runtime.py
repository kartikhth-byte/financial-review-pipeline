import unittest, os, sys, tempfile, json, time, urllib.error, subprocess
from unittest.mock import Mock, patch
from pathlib import Path

base = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(base / "pipeline"))
from budget import SliceLedger, BudgetStop
from managed_ocr import PodAPI
from upload_jobs import offline_environment
from upload_worker import work

sys.path.insert(0, str(base / "scripts"))
import reconcile_pod


class Independent(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        env = patch.dict(
            os.environ,
            SLICE_LEDGER=str(self.root / "ledger"),
            PIPELINE_OPERATOR_STATE=str(self.root / "operator"),
            ANSWER_BUDGET_USD="1",
            OCR_BUDGET_USD="2",
            SLICE_BUDGET_USD="30",
        )
        env.start()
        for key in ("ANSWER_LEDGER", "DAILY_CAP_USD"):
            os.environ.pop(key, None)
        self.addCleanup(env.stop)
        self.l = SliceLedger()

    def test_cumulative_after_restart(self):
        for k in range(2):
            t = self.l.reserve("answer", str(k), 0.45, "mock", "question")
            self.l.settle(t, 0.45)
        with self.assertRaises(BudgetStop):
            SliceLedger().reserve("answer", "new", 0.11, "mock", "question")

    def test_active_and_crash(self):
        name = "ocr-" + "a" * 32
        t = self.l.reserve("ocr", "case", 0.5, "RunPod", "OCR", pod_name=name)
        with self.assertRaises(BudgetStop):
            self.l.preflight("answer", "other")
        api = Mock()
        with self.assertRaises(BudgetStop):
            reconcile_pod.recover(self.l, api, name, True)
        api.list.assert_not_called()
        self.l.settle(t, 0.5, termination_confirmed=False, pod_id="pid")
        api.list.side_effect = [[("pid", name)], [], []]
        with patch("reconcile_pod.time.sleep"):
            reconcile_pod.recover(self.l, api, name, True)
        self.assertEqual(SliceLedger().preflight("answer", "other"), (0.5, 0))
        api.terminate.assert_called_once_with("pid")

    def test_daily_limit(self):
        os.environ["DAILY_CAP_USD"] = "0.51"
        t = self.l.reserve("answer", "1", 0.42, "fake", "test")
        self.l.settle(t, 0.42)
        with self.assertRaises(BudgetStop):
            self.l.reserve("answer", "2", 0.1, "fake", "test")

    def test_retry_real_http_mapping(self):
        api = PodAPI.__new__(PodAPI)
        api.token = "offline"
        api.opener = Mock()
        api.opener.open.side_effect = [
            urllib.error.URLError("booting"),
            urllib.error.HTTPError("unused", 502, "", None, None),
            AssertionError("third probe"),
        ]
        with patch("managed_ocr.time.sleep"), self.assertRaisesRegex(AssertionError, "third probe"):
            api.work({"id": "pod123"}, self.root, time.monotonic() + 5)
        self.assertEqual(api.opener.open.call_count, 3)

    def test_only_offline_worker(self):
        with patch.dict(
            os.environ,
            RUNPOD_API_KEY="fixture",
            ANTHROPIC_API_KEY="fixture",
            UI_TOKEN="fixture",
            JUPYTER_TOKEN="fixture",
        ):
            for k in ["RUNPOD_API_KEY", "ANTHROPIC_API_KEY", "UI_TOKEN", "JUPYTER_TOKEN"]:
                self.assertNotIn(k, offline_environment(True))
        for keyword in [{"budget": 1}, {"allow_runpod": True}]:
            with self.assertRaises(ValueError):
                work(None, None, **keyword)

    def test_ledger_selection(self):
        run = self.root / "runs/case-x/documents/01"
        (run / "receipts").mkdir(parents=True)
        (run / "receipts/c2_verify.json").write_text('{"status":"ok"}')
        r = run.parent.parent / "receipts"
        r.mkdir()
        sha = "a" * 64
        (r / "process_email.json").write_text(
            json.dumps(
                dict(
                    case_id="case-x",
                    email={"sha256": sha},
                    documents=[dict(document_id="pdf-example", run="documents/01", status="ready")],
                )
            )
        )
        env = dict(os.environ, PIPELINE_RUN=str(run), PY=sys.executable, PIPELINE_CASE_ID="stale")
        env.pop("SLICE_LEDGER", None)
        p = subprocess.run(
            [
                "bash",
                "-c",
                '. ./selected_run.sh; echo "$PIPELINE_CASE_ID $PIPELINE_DOCUMENT_ID $SLICE_LEDGER"',
            ],
            cwd=base / "pipeline",
            env=env,
            text=True,
            capture_output=True,
        )
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(
            p.stdout.strip(), "case-x pdf-example " + str(self.root / "runs/.budgets" / (sha + ".jsonl"))
        )

        # The CLI and intake must honor the same caller-supplied path.
        custom = str(self.root / "shared ledger")
        env["ANSWER_LEDGER"] = custom
        selected = subprocess.run(p.args, cwd=base / "pipeline", env=env,
                                  text=True, capture_output=True, check=True)
        self.assertEqual(selected.stdout.strip(), "case-x pdf-example " + custom)
        import shutil
        shutil.copyfile(base / "run.sh", self.root / "run.sh")
        (self.root / "pipeline").mkdir()
        (self.root / "pipeline/process_email.py").write_text('import os; print(os.environ["SLICE_LEDGER"])')
        (self.root / "sample.eml").write_text("Subject: Test")
        intake = subprocess.run(["bash", "run.sh", "sample.eml"], cwd=self.root, env=env,
                                text=True, capture_output=True, check=True)
        self.assertEqual(intake.stdout.strip(), custom)

    def test_provider_contract_and_inventory(self):
        a = PodAPI.__new__(PodAPI)
        a.template = "worker"
        a.gpu = "device"
        a._call = Mock(
            side_effect=[
                dict(id="abc", cost=0.5, stopAt="deadline"),
                dict(pods=[], pagination=dict(hasNextPage=True, nextCursor="a/b")),
                dict(pods=[dict(id="abc", name="ocr-demo")], pagination=dict(hasNextPage=False)),
            ]
        )
        self.assertEqual(a.start("ocr-demo", "deadline"), dict(id="abc", cost=0.5, stopAt="deadline"))
        a._call.assert_called_once_with(
            "POST",
            body=dict(
                name="ocr-demo", templateId="worker", gpu=dict(id="device", count=1), stopAt="deadline"
            ),
        )
        self.assertEqual(a.list(), [("abc", "ocr-demo")])
        a._call.assert_called_with("GET", "?cursor=a%2Fb")
        a._call = Mock(return_value={"pods": []})
        with self.assertRaisesRegex(RuntimeError, "incomplete"):
            a.list()

    def test_no_second_pod_after_readiness_timeout(self):
        from managed_ocr import escalate
        from test_managed_ocr import Provider

        for sub in ("manifest", "receipts", "pages"):
            (self.root / sub).mkdir()
        (self.root / "manifest/pages.csv").write_text("page,status\n1,ok\n")
        (self.root / "receipts/a3_render.json").write_text('{"pdf_sha256":"example"}')
        (self.root / "pages/p001.png").write_bytes(b"fixture")
        a = Provider()
        self.assertTrue(
            escalate(self.root, {1: dict(info={"class": "needs_ocr"})}, "case", a, self.l, Mock())
        )
        self.assertEqual(a.calls.count("start"), 1)
        self.assertEqual(a.active, [])

    def test_settlement_retains_true_cost_and_reports_excess(self):
        t = self.l.reserve("ocr", "c", 0.5, "RunPod", "ocr")
        event = self.l.settle(t, 1.8, termination_confirmed=True)
        self.assertTrue(event["overrun"])
        self.assertEqual(event["reserved_usd"], 0.5)
        self.assertEqual(self.l.preflight("ocr", "c"), (1.8, 1.8))

    def test_ledger_must_be_explicit_and_shared(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(BudgetStop):
                SliceLedger()
            os.environ.update(SLICE_LEDGER=str(self.root / "slice"), ANSWER_LEDGER=str(self.root / "other"))
            with self.assertRaises(BudgetStop):
                SliceLedger()
            os.environ.pop("SLICE_LEDGER")
            self.assertEqual(SliceLedger().path, self.root / "other")
            with self.assertRaises(BudgetStop):
                SliceLedger().preflight("answer", "q")

    def test_missing_run_exits_before_db_or_credentials(self):
        for name in ("ask.sh", "ui.sh", "test_cases.sh"):
            p = subprocess.run(
                ["bash", name], cwd=base, env={"PATH": os.environ["PATH"]}, text=True, capture_output=True
            )
            self.assertNotEqual(p.returncode, 0)
            self.assertIn("select a case", p.stderr)

    def test_demo_dispatch_with_email_fixture(self):
        import shutil

        # Run the real dispatch with a recording backend. Never execute installation or model calls.
        from email.message import EmailMessage

        message = EmailMessage()
        message.set_content("sample")
        eml = self.root / "test email.eml"
        eml.write_bytes(message.as_bytes())
        launch = (
            (base / "start_demo.sh")
            .read_text()
            .split('say "Step 5', 1)[1]
            .split("\n", 1)[1]
            .split('say "Step 6')[0]
        )
        for folder in ("runs/recorded", "runs/new", "scripts"):
            (self.root / folder).mkdir(parents=True)
        (self.root / "scripts/run_round1_single_report.sh").write_text(
            'set -eu\n[[ "$READER_BUDGET_USD" = 0 && "$1" = "$EML" && "$2" = --cache && "$3" = "$REC" && "$4" = --no-answers ]] || exit 1\nln -s new runs/latest\n'
        )
        (self.root / "scripts/compare_runs.sh").write_text('[[ "$1" = "$PWD/runs/new" && "$2" = "$REC" ]]')
        r = subprocess.run(
            ["bash", "-c", "set -eu\nstop() { exit 1; }\n" + launch],
            cwd=self.root,
            env=dict(PATH=os.environ["PATH"], EML=str(eml), REC=str(self.root / "runs/recorded")),
            capture_output=True,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("PASS", (self.root / ".demo_verified").read_text())

    def test_no_browser_or_launcher_secret_persistence(self):
        ui = (base / "pipeline/ui.html").read_text()
        self.assertNotIn("localStorage.setItem", ui)
        self.assertNotIn("token=", ui)
        self.assertIn('type="password"', ui)
        for name in ("start_demo.sh", "ui.sh", "pipeline/ui_server.py"):
            self.assertNotIn("?token=", (base / name).read_text())

    def test_upload_does_not_consult_baseline_ink(self):
        from test_uploads import rendered
        import upload_worker as u
        from upload_jobs import digest, write_json

        jobs, job, run = rendered(self.root)
        item = job["files"][0]
        paths = ["manifest/pages.csv", "receipts/a3_render.json", "pages/p001.png"]
        write_json(
            run / "receipts/upload_render_binding.json",
            {"source_sha256": item["sha256"], "files": {p: digest(run / p) for p in paths}},
        )
        runner = u.Runner(jobs.root, 0)

        def capture(run, stage, args, extra=None):
            if stage == "b3_ink_coverage":
                reviews = Path(args[args.index("--reviews") + 1])
                self.assertTrue(reviews.is_relative_to(run))
                self.assertEqual(json.loads(reviews.read_text()), {"regions": []})
                raise u.Blocked("needs_review", "hold")

        with patch.object(u, "paddle_cached", return_value=True), patch.object(
            runner, "run", side_effect=capture
        ), self.assertRaises(u.Blocked):
            u.pipeline(run, job, item, runner)

    def test_optional_and_primary_reader_corruption_are_visible(self):
        from test_correctness import fixture, invoke

        for name in ("reader2_sonnet", "reader2_claude"):
            run = self.root / name
            fixture(run)
            path = run / "raw" / name / "p001.json"
            path.parent.mkdir(exist_ok=True)
            path.write_text("{")
            result = invoke("b1_reconcile.py", "--run", run, "--out", run / "stageB")
            receipt = json.loads((run / "receipts/b1_reconcile.json").read_text())
            if name == "reader2_sonnet":
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(receipt["status"], "failed")
            else:
                self.assertEqual(result.returncode, 0)
                self.assertEqual(receipt["summary"]["reader3_invalid_pages"], [1])

    def test_review_is_bound_to_both_readers_and_the_exact_region(self):
        from review_upload_ink import record
        from upload_jobs import digest, write_json
        from ink_reviews import unreviewed_regions
        from PIL import Image

        r = self.root
        png = r / "pages/p001.png"
        png.parent.mkdir()
        Image.new("RGB", (50, 50), "white").save(png)
        flag = dict(page=1, bbox=[1, 1, 20, 20], words=["noise"])
        write_json(r / "receipts/b3_ink_coverage.json", dict(flagged_not_reviewed=[flag]))
        write_json(r / "receipts/upload_render_binding.json", dict(files={"pages/p001.png": digest(png)}))
        write_json(r / "receipts/upload_ink_reviews.json", dict(regions=[]))
        first = r / "raw/reader1_paddle/p001.json"
        second = r / "raw/reader2_sonnet/p001.json"
        write_json(first, {})
        write_json(second, {})
        with self.assertRaises(ValueError):
            record(r, 1, "")
        record(r, 1, "Visually checked decorative border")
        reviews = json.loads((r / "receipts/upload_ink_reviews.json").read_text())["regions"]
        self.assertEqual(reviews[0]["dependencies"]["raw/reader2_sonnet/p001.json"], digest(second))
        other = dict(flag, words=["balance"])
        self.assertEqual(unreviewed_regions([flag, other], reviews, png.parent, first.parent), [other])
        write_json(first, {"new": "data"})
        self.assertEqual(unreviewed_regions([flag], reviews, png.parent, first.parent), [flag])

    def test_extraction_audit_receipt_and_unresolved_confidence(self):
        from test_correctness import fixture, invoke

        run = self.root
        fixture(run)
        for stage, args in [
            ("b1_reconcile.py", ["--out", run / "stageB"]),
            ("c1_label_chunk.py", ["--recon", run / "stageB", "--out", run / "stageC"]),
        ]:
            r = invoke(stage, "--run", run, *args)
            self.assertEqual(r.returncode, 0, r.stderr)
        summary = json.loads((run / "receipts/b1_reconcile.json").read_text())["summary"]

        def rows(path):
            return [json.loads(line) for line in (run / path).read_text().splitlines()]

        cells = rows("stageC/cells_labeled.jsonl")
        tables = {t["table"]: t for t in rows("stageB/canonical/tables.jsonl")}
        beta = [c for c in cells if c["row_label"] == "Beta"]
        self.assertEqual([c["value"] for c in beta], ["20", "21"])
        self.assertTrue(
            all(c["verification"] == "single_reader" and "Beta" in tables[c["table"]]["rows"] for c in beta)
        )
        uncertain = [c for c in cells if c["verification"] == "UNRESOLVED"]
        self.assertEqual(len(uncertain), 1)
        self.assertEqual(summary["cell_disagree_unresolved"], len(uncertain))
        self.assertEqual(summary["cell_only_r1"], 4)
        chunks = rows("stageC/chunks.jsonl")
        self.assertTrue(any("777" in c["text"] and c["verification"] == "UNRESOLVED" for c in chunks))
        self.assertTrue(
            any("IMPORTANT" in c["text"] and c["verification"] == "single_reader" for c in chunks)
        )
