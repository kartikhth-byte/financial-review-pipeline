"""Offline reproductions of the open customer audit findings."""

from copy import deepcopy
from email.message import EmailMessage
from io import BytesIO
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from zipfile import ZipFile, ZIP_STORED, ZIP_DEFLATED

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pipeline"))
from admin.proof import answer_rows
from admin.screen import reader_warnings
from answer_graph.checks import amount_matches, verify_fact
from answer_graph.graph import instruction_evidence
from answer_graph.retrieval import build_tools
from answer_graph.references import prepare_inventory
from answer_graph.service import expand_record
from answer_graph.accounting import timeline
from email_thread import parse_email, magic_type
from financial_numbers import canonical_unit
from reader_validation import valid_paddle, paddle_blocks
from reader_audit import compare_page
from verification import displayed_numbers
import test_answer_graph as graphs
import test_slice_simulation as sim


def letter(extra):
    m = EmailMessage()
    m["From"] = "Ola <ola@example.org>"
    m["To"] = "Rene <r@example.org>"
    m["References"] = "<original@example.org> <next@example.org>"
    m["Date"] = "Mon, 7 Dec 2026 08:00:00 +0000"
    m.set_content("New text.\n\n" + extra)
    return m


def archived(files, fmt=ZIP_STORED):
    buf = BytesIO()
    with ZipFile(buf, "w", compression=fmt) as z:
        for name, data in files:
            z.writestr(name, data)
    return buf.getvalue()


class Mail(unittest.TestCase):
    def test_incomplete_quote_has_no_silent_owner(self):
        for marker in [
            "-----Original Message-----\nFrom: Len <l@example.org>\n\n",
            "-----Original Message-----\n",
        ]:
            r = parse_email(letter(marker + "Cancelled.").as_bytes())
            current, prior = r["messages"]
            self.assertNotIn("Cancelled.", current["body"])
            self.assertEqual(current["reply_parent_id"], "<next@example.org>")
            self.assertIn("Cancelled.", prior["body"])
            self.assertTrue(prior["file_policy_hold"])
            self.assertEqual(prior["thread_split_confidence"], "uncertain")
            self.assertTrue(any(p["kind"] == "thread" for p in r["problems"]))

    def test_apple_gmail_and_uncertain_unmarked_reply(self):
        for text in [
            "Begin forwarded message:\nFrom: Ana <a@example.org>\nSubject: Prior\n\nOld",
            "On Mon, 7 Dec 2026 at 08:00, Ana <a@example.org> wrote:\n> Old",
        ]:
            r = parse_email(letter(text).as_bytes())
            self.assertEqual(r["messages"][1]["body"], "Old")
            self.assertNotIn("Old", r["messages"][0]["body"])
        r = parse_email(letter("El viernes, 4 dic 2026, María escribió:\nOld").as_bytes())
        self.assertIn("Old", r["messages"][0]["body"])
        self.assertEqual(r["messages"][0]["thread_split_confidence"], "uncertain")
        self.assertTrue(r["messages"][0]["file_policy_hold"])

    def test_lossless_fold_and_reply_chain(self):
        header = "From: Editor <e@example.org>\nSent: 4 Dec 2026 10:00 +0000\nX-Department-Tag: finance\n  service\nCc: Bob <b@example.org>,\n Dana <d@example.org>\nSubject: Forecast"
        m = letter(header + "\n\nCancel the review.")
        m["In-Reply-To"] = "<direct@example.org>"
        top, prior = parse_email(m.as_bytes())["messages"]
        self.assertEqual(top["reply_parent_id"], "<direct@example.org>")
        self.assertEqual(prior["raw_headers"], header)
        self.assertIn("d@example.org", str(prior["cc"]))
        self.assertEqual(prior["body"], "Cancel the review.")

    def test_zip_magic_and_exclusions(self):
        self.assertEqual(magic_type(b"A literal %PDF- example", "note.txt"), "text")
        for kind in (ZIP_STORED, ZIP_DEFLATED):
            m = letter("See archive.")
            z = archived(
                [
                    ("../escape.txt", b"escape"),
                    ("doc", b"%PDF-1.5"),
                    ("dup", b"%PDF-1.5"),
                    ("note.txt", b"Notice"),
                ],
                kind,
            )
            self.assertEqual(magic_type(z, "blob"), "zip")
            m.add_attachment(z, maintype="application", subtype="zip", filename="data.zip")
            root, bad, doc, dup, note = parse_email(m.as_bytes())["attachments"]
            self.assertIn("path", bad["reason"])
            self.assertEqual((doc["detected_type"], note["detected_type"]), ("pdf", "text"))
            self.assertEqual(dup["outcome"], "duplicate")
            self.assertEqual(root["archive_entries"], 4)
            self.assertEqual(len({x["part"] for x in [root, bad, doc, dup, note]}), 5)
        for option in ["MAX_DEPTH", "MAX_BYTES", "MAX_FILES"]:
            with patch("mail_containers." + option, 0):
                files = parse_email(m.as_bytes())["attachments"]
                self.assertTrue(files[0].get("archive_issue") or all(x.get("reason") for x in files[1:]))

    def test_native_msg_loader_and_malformed_refusal(self):
        from recon_msg import native_message
        from source_loaders import EmailLoader
        from mail_batch import envelopes

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "new.msg"
            path.write_bytes(native_message())
            self.assertEqual(list(envelopes(path)), [native_message()])
            docs = EmailLoader(path).load()
            self.assertEqual([d.page_content for d in docs], ["Please reconcile.", "Initial estimate."])
            self.assertIn("dana@example.org", docs[0].metadata["from"])
            self.assertEqual(docs[0].metadata["date"]["utc"], "2026-12-02T18:30:00+00:00")
            self.assertEqual(len({d.metadata["message_id"] for d in docs}), 2)
            path.write_bytes(native_message()[:400])
            with self.assertRaises((OSError, ValueError)):
                EmailLoader(path).load()


class Readers(unittest.TestCase):
    def test_equivalent_schemas_and_rejection(self):
        from test_correctness import fixture, invoke

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            fixture(root)
            path = root / "raw/reader1_paddle/p001.json"
            original = json.loads(path.read_text())
            alternate = dict(
                schema="blocks-v1",
                blocks=[
                    dict(
                        id=b["block_id"],
                        text=b["block_content"],
                        type=b["block_label"],
                        bbox=b["block_bbox"],
                    )
                    for b in original["parsing_res_list"]
                ],
            )
            self.assertEqual(paddle_blocks(original), paddle_blocks(alternate))
            for candidate in (original, alternate):
                self.assertTrue(valid_paddle(candidate))
                path.write_text(json.dumps(candidate))
                result = invoke("b1_reconcile.py", "--run", root, "--out", root / "stageB")
                self.assertEqual(result.returncode, 0, result.stderr)
                cells = (root / "stageB/canonical/cells.jsonl").read_bytes()
                if candidate is original:
                    baseline = cells
                else:
                    self.assertEqual(cells, baseline)
            for bad in [
                dict(alternate, schema="blocks-v2"),
                dict(alternate, **original),
                dict(alternate, blocks=[]),
                dict(alternate, blocks=[{}]),
            ]:
                self.assertFalse(valid_paddle(bad))
            with self.assertRaisesRegex(ValueError, "unsupported"):
                paddle_blocks(dict(schema="v7"))

    def test_valid_but_sparse_reader_flagged(self):
        row = compare_page(
            14,
            [dict(block_content="Amount 48.3")] * 15,
            dict(blocks=[dict(text="Revenue 7")], tables=[], figures=[]),
        )
        self.assertEqual(row, dict(page=14, blocks=[15, 1], numbers=[15, 1], outlier=True))
        self.assertFalse(
            compare_page(
                1,
                [dict(block_content="Revenue 0")],
                dict(blocks=[dict(text="Revenue 0")], tables=[], figures=[]),
            )["outlier"]
        )

    def test_evidence_is_run_specific_and_cells_reach_screen(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            for d in ["receipts", "answers", "stageB/reports"]:
                (base / d).mkdir(parents=True)
            (base / "stageB/reports/reconcile_summary.json").write_text(
                json.dumps(
                    dict(
                        reader3_pages_missing=[5],
                        reader3_invalid_pages=[7],
                        cell_disagree_unresolved=1,
                        reader_counts=[dict(page=12, blocks=[10, 1], numbers=[7, 0], outlier=True)],
                    )
                )
            )
            (base / "stageB/reports/disagreements.csv").write_text(
                "page,cell_id,table,row_label,col_header,status\n5,C9,T9,Rebate,July,disagree_unresolved\n"
            )
            (base / "receipts/c2_verify.json").write_text('{"status":"ok"}')
            (base / "questions.json").write_text('[{"id":"Q1"},{"id":"Q2"}]')
            (base / "answers/Q1.json").write_text(
                json.dumps(dict(question="Check", status="HELD", answer="x" * 2000 + "TAIL"))
            )
            subprocess.run(
                [sys.executable, str(ROOT / "pipeline/evidence.py"), "--run", temp],
                capture_output=True,
                check=True,
            )
            text = (base / "EVIDENCE.md").read_text()
            for phrase in ["1 of 2", "1 HELD", "1 missing", "1 unresolved", "2 pages without"]:
                self.assertIn(phrase, text.splitlines()[2])
            for phrase in ["Q2", "Rebate", "C9", "TAIL", "reader3_invalid_pages", "reader3_pages_missing"]:
                self.assertIn(phrase, text)
            for phrase in ["p109", "Opus", "Sonnet", "PaddleOCR", "p18"]:
                self.assertNotIn(phrase, text)
            warnings = list(reader_warnings(base, "file3", {}))
            self.assertEqual({w["page"] for w in warnings}, {5, 7, 12})
            self.assertEqual(next(w["cell"] for w in warnings if w.get("row") == "Rebate"), "C9")
            self.assertEqual(len(warnings), 4)


class Values(unittest.TestCase):
    def test_structured_directions_amount_and_unit(self):
        pairs = [
            ("rose by", "decreased by", "EUR million"),
            ("a augmenté de", "a diminué de", "millions de EUR"),
            ("stieg um", "sank um", "Mio. EUR"),
            ("subió", "disminuyó", "millones de EUR"),
        ]
        for up, down, unit in pairs:
            self.assertEqual(canonical_unit(unit), "EUR million")
            for sign, verb in [(1, up), (-1, down)]:
                self.assertEqual(displayed_numbers(verb + " 37"), {str(sign * 37)})
                value = "(37)" if sign < 0 else "37"
                stored = dict(value=value, unit=unit, row="Total", column="East", period="2025")
                seen = dict(
                    value=str(sign * 37), unit="EUR million", row="Total", column="East", period="2025"
                )
                self.assertTrue(amount_matches(stored, seen))
                for change in [
                    dict(value=str(-sign * 37)),
                    dict(value="9"),
                    dict(unit="EUR billion"),
                    dict(unit="USD million"),
                ]:
                    self.assertFalse(amount_matches(stored, dict(seen, **change)))
                fact = dict(
                    kind="reported",
                    check="page_checked",
                    value=seen["value"],
                    unit=seen["unit"],
                    stored=stored,
                    reading=seen,
                    source=dict(source_id="c1"),
                    statement=" | ".join(seen[k] for k in ("row", "column", "period", "value", "unit")),
                )
                self.assertTrue(verify_fact(fact))
                self.assertFalse(verify_fact(dict(fact, statement="A different narrative.")))
        self.assertEqual(canonical_unit("(in USD)"), "USD")
        self.assertEqual(canonical_unit("GBP bn"), "GBP billion")
        self.assertNotEqual(canonical_unit("EUR per share"), "EUR")

    def test_latest_citation_by_topic_and_language(self):
        for subject, verb, query in [
            ("Atlas", "approved", "Was Atlas approved?"),
            ("Atlas", "aprobado", "¿Está aprobado Atlas?"),
            ("Atlas", "approuvé", "Atlas est approuvé ?"),
            ("Atlas", "genehmigt", "Ist Atlas genehmigt?"),
        ]:
            c = SimpleNamespace(rows={}, requires_thread_policy=True)
            for i, name in enumerate((subject, subject, "Orion"), 1):
                text = name + " " + verb
                c.rows[str(i)] = dict(
                    kind="message",
                    document_id="thread",
                    text=text,
                    chrono=i,
                    acts=[
                        dict(
                            kind="approve",
                            span=[0, len(text)],
                            state="current",
                            topic=name,
                            entities=[name],
                        )
                    ],
                )

            def check(sid):
                return instruction_evidence(
                    query,
                    c,
                    {
                        "F1": dict(
                            source=dict(
                                document_id="thread", source_id=sid, span=[0, len(c.rows[sid]["text"])]
                            )
                        )
                    },
                )

            self.assertIsNotNone(check("1"))
            self.assertIsNone(check("2"))
            self.assertIsNotNone(check("3"))
            c.rows["2"]["acts"][0]["state"] = "overridden"
            self.assertIsNotNone(check("2"))
        self.assertTrue(
            instruction_evidence(
                "Tell me more",
                c,
                dict(F1=dict(statement="Use this basis.", source={"document_id": "report"})),
            )
        )
        self.assertTrue(instruction_evidence("Which basis applies?", c, {}))

    def test_persisted_range_summaries_respect_page_and_policy(self):
        from multi_document import ref

        doc = dict(document_id="report", case_id="fresh", document_name="notes.pdf")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "stageC").mkdir()
            path = root / "stageC/chunks.jsonl"
            path.write_text(
                "".join(
                    json.dumps(dict(chunk_id=str(i), text=f"Detail {i}", page=i)) + "\n"
                    for i in range(1, 12)
                )
            )
            prepare_inventory(root, "fresh", "report", "notes.pdf", dict(carrier_message="M6", part="1.8"))
            chunks = list(map(json.loads, path.read_text().splitlines()))
            summaries = [group for row in chunks for group in row.get("range_summaries", [])]
            self.assertEqual([(group["first"], group["last"]) for group in summaries], [(1, 8), (9, 11)])
            c = SimpleNamespace(
                docs={"report": doc},
                pages={},
                rows={},
                blocked=set(),
                range_summaries={"report": summaries},
            )
            for row in chunks:
                sid = ref(doc, row["chunk_id"])
                c.rows[sid] = dict(row, source_id=sid)
                c.pages["report", row["page"]] = [sid]
            c.authorize = lambda sid, d: c.rows[sid]
            tools = build_tools(c, None, None)
            c.blocked.add(ref(doc, "8"))
            result = tools["read_range"].invoke(dict(document_id="report", page_from=7, page_to=9))
            self.assertEqual([r["page"] for r in result["summaries"]], [7, 9])
            self.assertNotIn("Detail 8", json.dumps(result))
            self.assertNotIn("Detail 10", json.dumps(result))
            hit = tools["read_page"].invoke(dict(document_id="report", page=7))["results"][0]
            self.assertEqual(
                (hit["document_id"], hit["filename"], hit["carrier_message"]), ("report", "notes.pdf", "M6")
            )
            summaries[0]["pages"][6]["entries"][0]["excerpt"] = "corrupt"
            with self.assertRaises(ValueError):
                tools["read_range"].invoke(dict(document_id="report", page_from=7, page_to=9))


class Audit(unittest.TestCase):
    def setUp(self):
        test = graphs.AnswerGraph()
        self.addCleanup(test.doCleanups)
        test.setUp()
        self.c = test.c
        self.rec = test.graph()
        self.c.blocked = set()

        def authorize(sid, doc):
            row = self.c.rows[sid]
            if row["document_id"] != doc or sid in self.c.blocked:
                raise ValueError("restricted")
            return row

        self.c.authorize = authorize

    def test_export_rehydrates_only_unchanged_visible_rows(self):
        from answer_graph.export import render_pdf
        import pypdfium2 as pdfium

        expanded = expand_record(self.rec, self.c)

        def search(rec):
            return next(s for s in rec["steps_log"] if s.get("tool") == "search")

        original = search(self.rec)
        self.assertFalse(any("text" in row for row in original["output"]["results"]))
        restored = search(json.loads(json.dumps(expanded)))
        self.assertEqual(
            [r["text"] for r in restored["output"]["results"]], [x["text"] for x in self.c.rows.values()]
        )
        self.assertIn("F1", restored["claims"])
        self.assertTrue(any(st.get("inputs", {}).get("resolved_requests") for st in expanded["steps_log"]))
        with pdfium.PdfDocument(render_pdf(expanded)) as doc:
            body = "".join(doc[i].get_textpage().get_text_range() for i in range(len(doc)))
            self.assertIn("resolution was accepted", body)
        key = next(iter(self.c.rows))
        self.c.blocked.add(key)
        with self.assertRaises(ValueError):
            expand_record(self.rec, self.c)
        self.c.blocked.clear()
        self.c.rows[key]["text"] += " changed"
        with self.assertRaises(ValueError):
            expand_record(self.rec, self.c)

    def test_step_viewer_renders_full_export_as_text(self):
        js = (ROOT / "tests/slice_ui.js").read_text().split("const untrusted=")[0]
        js = js.replace(
            "document:{querySelector:el,addEventListener(){}",
            'document:{querySelector:el,addEventListener(name,fn){if(name==="click"&&String(fn).includes("data-step-output"))ctx.click=fn}',
        )
        js += """
ctx.rec=rec;
const markup=vm.runInContext("auditedAnswer(rec,'id')",ctx);
assert(markup.includes('data-step-output="2"'));
ctx.fetch=async url=>{assert(url.startsWith('/api/export?'));return {ok:true,json:async()=>rec}};
const pre={hidden:true}, btn={nextElementSibling:pre,dataset:{rid:'id',stepOutput:'2'}};
ctx.click({target:{closest:q=>q==='[data-step-output]'?btn:null}}).then(()=>{
 assert(!pre.hidden);assert(pre.textContent.includes('resolution was accepted'));
 assert(!pre.innerHTML);
}).catch(e=>{console.error(e);process.exitCode=1});
"""
        rec = expand_record(self.rec, self.c)
        result = subprocess.run(
            ["node", "-e", js], cwd=ROOT, input=json.dumps(rec), capture_output=True, text=True
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_correlated_retrieval_loss_and_retries(self):
        def red(rec):
            return [r for r in answer_rows("example", [rec]) if r["red"]]

        self.assertFalse(red(self.rec))
        for defect in ["delete", "count", "cursor", "attempt", "summary", "identity"]:
            rec = deepcopy(self.rec)
            s = next(step for step in rec["steps_log"] if step.get("tool") == "search")
            output = s["output"]
            if defect == "delete":
                for rows in [s["source_ids"], s["result_ids"], output["results"]]:
                    rows.pop()
                output["total"] -= 1
                output["returned"] -= 1
            elif defect == "identity":
                output["results"][0]["source_id"] = "other"
            elif defect == "summary":
                rec.pop("searches")
            elif defect == "cursor":
                s["input"]["cursor"] = 1
            elif defect == "count":
                rec["searches"][0]["returned"] += 1
            else:
                s["attempt"] += 1
            self.assertTrue(red(rec), defect)
        rec = deepcopy(self.rec)
        step = next(step for step in rec["steps_log"] if step.get("tool") == "search")
        retrieve = next(step for step in rec["steps_log"] if step.get("node") == "retrieve")
        rec["steps_log"][0:0] = deepcopy([step, retrieve])
        for n, s in enumerate(rec["steps_log"], 1):
            s["number"] = n
        rec["steps"] += 2
        self.assertFalse(red(rec))
        rec["steps_log"][1]["outputs"]["searches"][0]["returned"] -= 1
        self.assertTrue(red(rec))

    def test_portable_trace_has_no_source_text(self):
        data = timeline(self.rec)
        self.assertEqual(len(data["traceEvents"]), self.rec["steps"])
        self.assertNotIn("Sales", json.dumps(data))
        self.assertNotIn(self.rec["checkpoint_id"], json.dumps(data))
        self.assertEqual(
            [e["args"]["step"] for e in data["traceEvents"]], list(range(1, self.rec["steps"] + 1))
        )

    def test_budget_callbacks_update_once_and_fail_closed(self):
        import test_slice_contract

        item = test_slice_contract.Contract()
        self.addCleanup(item.doCleanups)
        item.setUp()
        item.api.messages.create.return_value = item.reply("tool_use")
        callback = item.models.accounting
        with patch.object(callback, "on_custom_event", wraps=callback.on_custom_event) as events:
            item.models.request("ANSWER_MODEL", "synthetic", {}, dict(type="object"))
            self.assertEqual([call.args[0] for call in events.call_args_list], ["reserve", "settle"])
            self.assertEqual(len({call.kwargs["run_id"] for call in events.call_args_list}), 1)
            records = item.ledger._read()[1]
            self.assertEqual([r["state"] for r in records], ["reserved", "settled"])
            self.assertEqual(records[-1]["usd"], item.models.calls[0]["usd"])
        with patch.object(callback, "on_custom_event", side_effect=ValueError("ledger unavailable")):
            with self.assertRaisesRegex(ValueError, "ledger unavailable"):
                item.models.request("ANSWER_MODEL", "another", {}, dict(type="object"))
        self.assertEqual(item.api.messages.create.call_count, 1)


class NegativeControls(unittest.TestCase):
    def test_all_loss_controls_display_missing_ids(self):
        from admin import screen
        from admin.inject import STAGES

        fx = sim.Simulation()
        self.addCleanup(fx.doCleanups)
        fx.setUp()
        before = sim.digest(fx.case)
        answers = deepcopy(fx.fx.answers)
        results = {k: screen.simulate_loss(fx.conn, "example", k) for k in STAGES}
        self.assertEqual(before, sim.digest(fx.case))
        self.assertEqual(answers, fx.fx.answers)
        js = (
            (ROOT / "tests/slice_ui.js").read_text().split("const untrusted=")[0]
            + """
const proof={case_id:'example',red:0,rows:[],controls:Object.keys(rec)};
ctx.fetch=async (path,opt)=>{
 if(path.startsWith('/api/proof/simulate?')){
  const body=JSON.parse(opt.body);assert.strictEqual(body.case_id,'example');
  return {ok:true,json:async()=>rec[body.stage]};
 }
 return {ok:true,json:async()=>proof};
};
(async()=>{
 await vm.runInContext('ACTIVE_DOCUMENT={case_id:"example",document_ids:["doc"]};loadProof()',ctx);
 const button=el('#loss-test'),target=el('#loss-result');
 for(const k of proof.controls){
  el('#loss-stage').value=k;
  await button.onclick({currentTarget:button});
  const hits=rec[k].rows.flatMap(r=>r.missing);
  assert(target.textContent.includes('Simulated mismatch detected')&&target.textContent.includes(k));
  assert(hits.length&&hits.every(id=>target.textContent.includes(id)));
  assert(!button.disabled);
 }
})().catch(e=>{console.error(e);process.exitCode=1});
"""
        )
        subprocess.run(["node", "-e", js], cwd=ROOT, input=json.dumps(results), text=True, check=True)

    def test_omitted_mime_outcomes_and_reader_losses_hit_screen(self):
        from admin.proof import examine
        from admin import inventory
        from mail_containers import envelope
        from admin.proof import compare
        import test_admin_proof

        fx = test_admin_proof.Proof()
        self.addCleanup(fx.doCleanups)
        fx.setUp()
        rows = []

        def check(name, observed):
            missing = [dict(r, document_id=name) for r in observed if r["red"]]
            self.assertTrue(missing, name)
            rows.extend(missing)

        for kind in ["html", "nested", "extra", "duplicate names", "archive", "protected"]:
            m = letter("Check.")
            if kind == "html":
                m.set_content("<p>Received 735.</p>", subtype="html")
                (fx.case / "input/test.eml").write_bytes(m.as_bytes())
                check(kind, [r for r in examine(fx.case, fx.fetch) if r["item_kind"] == "messages"])
                continue
            if kind == "nested":
                m.add_attachment(letter("Important earlier text."))
            elif kind == "archive":
                m.add_attachment(
                    archived([("data.txt", b"Old balance")]),
                    maintype="application",
                    subtype="zip",
                    filename="records.zip",
                )
            elif kind == "protected":
                from reportlab.pdfgen.canvas import Canvas

                buf = BytesIO()
                c = Canvas(buf, encrypt="fixture-only")
                c.drawString(80, 500, "Total")
                c.save()
                m.add_attachment(
                    buf.getvalue(), maintype="application", subtype="pdf", filename="locked.pdf"
                )
            else:
                m.add_attachment("First", filename="same.txt")
                if kind == "duplicate names":
                    m.add_attachment("Second", filename="same.txt")
            raw = m.as_bytes()
            parsed = parse_email(raw)
            message = envelope(raw)
            a1 = dict(
                attachments=[dict(a, staged_as="f") for a in parsed["attachments"]][:-1], not_staged=[]
            )
            parts = [p for p in parsed["parts"] if p["role"] != "nested_email"]
            observed = []

            def add(*args):
                observed.append(compare(*args))

            inventory.attachments(add, message, parts, a1)
            inventory.archive_inventory(add, message, a1)
            check(kind, observed)
        # Real tool log with a missing result, not an operator-declared omission.
        record = deepcopy(fx.answers[0])
        record["steps_log"][0]["output"]["results"] = []
        check("truncated tool", answer_rows("example", [record]))
        js = (
            (ROOT / "tests/slice_ui.js").read_text().split("const untrusted=")[0]
            + """
ctx.fetch=async()=>({ok:true,json:async()=>({case_id:'example',red:rec.length,rows:rec})});
(async()=>{
 await vm.runInContext('loadProof()',ctx);
 const html=el('#proofcol').innerHTML;
 assert(html.includes('Mismatch · '));
 for(const row of rec){
  assert(html.includes(row.document_id));
  assert(html.includes(row.item_kind));
  assert(row.items.length);
  for(const it of row.items)assert(html.includes(vm.runInContext('esc('+JSON.stringify(it.item_id)+')',ctx)));
 }
})().catch(e=>{console.error(e);process.exitCode=1});
"""
        )
        subprocess.run(["node", "-e", js], cwd=ROOT, input=json.dumps(rows), text=True, check=True)


class SourceLabels(unittest.TestCase):
    def test_later_page_uses_its_own_printed_number(self):
        from test_slice_multipage import EndToEnd

        fixture = EndToEnd()
        self.addCleanup(fixture.doCleanups)
        rec = fixture.run_case(
            "The first meeting closed.\n[continues on PDF page 2]\nThe appeal succeeded.",
            "The appeal succeeded.",
        )
        source = rec["facts"]["F1"]["source"]
        self.assertEqual((source["page"], source["printed_page"]), (2, "v"))

    def test_pageless_document_counts_and_generated_header(self):
        from answer_graph.graph import run_graph
        from langgraph.checkpoint.memory import InMemorySaver
        from test_slice_graph import Script
        from docx import Document
        from o1_office import Builder, read_docx

        g = graphs.AnswerGraph()
        self.addCleanup(g.doCleanups)
        g.setUp()
        c = g.c
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "decision.docx"
            doc = Document()
            doc.add_paragraph("The appeal succeeded.")
            doc.save(path)
            builder = Builder(path.name, "word")
            read_docx(path, builder)
            native = builder.chunks[0]
        c.rows = {
            "only": dict(
                source_id="only",
                document_id="a",
                file=path.name,
                kind=native["kind"],
                page=None,
                text=native["text"],
            )
        }
        c.pages = {}
        c.labels = {"a": {}}

        class Fake(Script):
            def request(self, role, *args, **kwargs):
                if role == "ANSWER_MODEL":
                    return dict(
                        facts=[dict(source_id="S1", quote="The appeal succeeded.", interpretation="")],
                        calculations=[],
                        clarify="",
                    )
                return dict(pointers=[], verdict="supported")

        result = run_graph(c, Fake(), InMemorySaver(), "What was the outcome?", "native")
        self.assertEqual(result["facts"]["F1"]["source"]["file"], "decision.docx")
        self.assertEqual(result["documents_consulted"], ["a"])
        self.assertFalse(result["pages_used"])
        self.assertNotIn("paragraph 1", result["facts"]["F1"]["statement"])
