"""Generalized offline reproductions for the integrated independent re-review."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "pipeline"))
from answer_graph import references as refs, graph, retrieval
from answer_graph.continuation import resolve
from test_r3_report_regressions import item, document, follow
import test_answer_graph as graphs


def located(*rows):
    """Construct verified line offsets independently of chunk enumeration."""
    c = document(*rows)
    c.navigation_layout = {}
    for row in rows:
        offsets = []
        start = 0
        for line, (top, height) in zip(row["text"].splitlines(), row.get("coords", ())):
            offsets.append([row["page"], top, height, start, start + len(line)])
            start += len(line) + 1
        if offsets:
            c.navigation_layout[row["source_id"]] = offsets
    return c


def traverse(c, target):
    ptr = next(p for p in refs.indexed_refs(c.rows["s1"]) if p["target"] == target)
    branches, read, _ = refs.schedule(refs.Resolver(c), [ptr], {}, 50, 4)
    return refs.close(branches, {f"{d}:{p}": dict(ids=c.pages[d, p]) for d, p in read})[0]


class Boundaries(unittest.TestCase):
    def test_positioned_rows_before_after_overlapping_and_missing(self):
        for top, expected, state in [(100, [4], "resolved"), (22, [4, 5], "resolved"),
                                     (45, [4], "unresolved"), (None, [4], "unresolved")]:
            with self.subTest(top=top):
                table = item("Borrowings | 76,204", 5, "table_row", coords=[(top, 10)] if top else [])
                table["source_id"] = "table"
                c = located(item("Details in note 9.6.", 1),
                            item("Note 9.6 Guarantees\nThe debt is secured.", 4),
                            table, item("Note 10 On-balance arrangements\nIncome was 71.", 5,
                                        coords=[(50, 12), (80, 10)]))
                r = traverse(c, "9.6")
                self.assertEqual((r["pages"], r["status"]), (expected, state))
                if state == "unresolved":
                    self.assertTrue(r["reason"])

    def test_cell_positions_recover_order_only_for_one_fully_visible_row(self):
        a = item("Value | 23 | 29",5,"table_row",units=["a","b"])
        cells = {name: dict(kind="cell",document_id="doc",table="t",page=5,bbox=[x,y,x+20,y+10])
                 for name,x,y in [("a",20,71),("b",60,72)]}
        def geometry(blocked=()):
            return retrieval.row_geometry(a,["a","b"],cells,blocked)
        self.assertEqual(geometry(),[[5,71,11,0,len(a["text"])]])
        self.assertIsNone(geometry({"a"}))
        for key,value in [("table","another"),("page",8),("document_id","x"),("bbox",None),
                          ("bbox",[5,9,30,17]),("bbox",[5,70,30,float("nan")])]:
            with patch.dict(cells["b"],{key:value}):
                self.assertIsNone(geometry())
        cells.pop("a")
        self.assertIsNone(geometry())

    def test_missing_heading_coordinates_cannot_certify_previous_note(self):
        row = item("Vehicle leases 1,000", 5, "table_row", coords=[(82, 9)])
        row["source_id"] = "vehicles"
        c = located(item("See note 9.", 1), item("Note 9 Options\nTotal expense 500.", 4),
                    item("Note 10 Rents\nIncome was 71.", 5), row)
        self.assertEqual(traverse(c, "9")["status"], "unresolved")

    def test_forward_gaps_and_backwards_or_duplicate_boundaries(self):
        for next_label, state in [("17", "resolved"), ("6", "unresolved"), ("12", "unresolved")]:
            r = follow("See note 12.", item("Note 12 Borrowings\nNet debt was 12.", 4),
                       item("Coupons fell by two points.", 5),
                       item(f"Note {next_label} Costs\nTax payable was 9.", 6))
            self.assertEqual(r["status"], state)
            if state == "resolved":
                self.assertEqual(r["pages"], [4, 5])

    def test_same_level_display_title_with_a_shared_page(self):
        c = located(item('Refer to the “Operating performance” section.', 1),
                    item("Operating performance\nOur margin was stable throughout the period.", 3,
                         coords=[(50, 16), (78, 10)]),
                    item("Subheading\nDemand increased during the quarter.", 4,
                         coords=[(48, 12), (67, 10)]),
                    item("Prices edged down this year.\nMarket outlook\nFurther orders followed.", 5,
                         coords=[(50, 10), (155, 16), (189, 10)]))
        result = traverse(c, "Operating performance")
        self.assertEqual((result["status"], result["pages"]), ("resolved", [3, 4, 5]))
        c.navigation_layout.clear()
        self.assertEqual(traverse(c, "Operating performance")["reason"], "section extent not established")

    def test_local_contents_and_locator_result_preserve_uncertain_end(self):
        c = document(item("Section Three Operations Pages 3-4",1),
                     item("Note 7 Sales\nRevenue was 500.",3),item("Income rose.",4))
        c.labels = {"doc":{3:"3",4:"4"}}
        self.assertEqual(traverse(c,"3-4")["pages"],[3,4])
        found = retrieval.build_tools(c,None,None)["read_note"].invoke(dict(document_id="doc",target="7"))
        self.assertEqual(found["results"][0]["page"],3)
        self.assertFalse(found["extent_established"])
        self.assertIn("extent",found["reason"])

    def test_title_match_alone_and_missing_middle_are_visible(self):
        c = located(item('Read the "Net returns" chapter.', 1),
                    item("Net returns\nNet gains reached their highest level.", 3, coords=[(2, 14), (22, 9)]),
                    item("Financing needs\nTotal debt increased.", 5, coords=[(2, 14), (23, 9)]))
        self.assertEqual(traverse(c, "Net returns")["unavailable"], [4])
        del c.rows["s5"]
        self.assertEqual(traverse(c, "Net returns")["status"], "unresolved")

    def test_financial_caption_next_to_a_note_is_not_an_external_owner(self):
        c = document(item("Overseas Income Tax (Note 6)",1),item("Note 6 Taxation\nTax fell to 12.",3))
        self.assertEqual(traverse(c,"6")["status"],"resolved")

    def test_external_owner_inheritance_acronyms_postal_and_self_references(self):
        for text in ("Apply the Seabird Stewardship Framework section 3.",
                     "Consult Northern Stewardship Guide, page 3.",
                     "Consult pages 3 and 4 of the Information Circular.",
                     "The interpretation follows Circular 2025/12, page 3.",
                     "Read the Directive first. Page 3 of that document is mandatory.",
                     "See Chapter III, page 3 of our parent company's accounts.",
                     "Apply the Regulator’s RFS section 3.",
                     "P. O. Box 99, Section 3, Harbor City.",
                     "For advice see sections 3 and 9 of the Offering Memorandum.",
                     "Apply Advisory Note 6, page 3 of that note."):
            row = item(text, 1)
            c = document(row, item("Section 3 Rates\nThe annual rate is 3.", 3))
            c.labels = {"doc": {3: "3", 4: "4"}}
            pointers = list(refs.indexed_refs(row))
            self.assertTrue(pointers, text)
            for pointer in pointers:
                pages, why = refs.Resolver(c).pages(pointer)
                self.assertEqual(pages, [], text)
                self.assertIn("outside-document", why, text)
        for text in ("On page 3 of the business review of this annual report.",
                     "See page 3 of this report.", "SEE PAGE 3 of the consolidated financial statements.",
                     "PO Box 492. See page 3 of our annual report."):
            c = document(item(text, 1), item("Margin increased.", 3))
            c.labels = {"doc": {3: "3"}}
            self.assertEqual(traverse(c, "3")["status"], "resolved", text)

    def test_elliptical_subparts_keep_source_offsets_on_existing_indices(self):
        for text, expected in [
            ("See note 6(d), (g) and (p).", ["6(d)", "6(g)", "6(p)"]),
            ("Refer to note 8(c)(ii) and (v).", ["8(c)(ii)", "8(c)(v)"]),
            ("Costs in note 11 153.7 89.2", ["11"]),
        ]:
            row = item(text, 1)
            row["reference_index"] = refs.index_chunk(dict(row, chunk_id="c"))["reference_index"]
            pointers = list(refs.indexed_refs(row))
            self.assertEqual([r["target"] for r in pointers], expected)
            for r in pointers:
                self.assertEqual(text[slice(*r["span"])], r["printed"])
            row["reference_index"]["refs"].clear()
            with self.assertRaises(ValueError):
                list(refs.indexed_refs(row))

    def test_standalone_and_cell_abbreviations_survive_a_legacy_empty_index(self):
        for row in [item("Note 13(e) and (n)",1),
                    item("Deposits | Note | 13(e) and (n)",1,"cell",column="Note",value="13(e) and (n)")]:
            row["reference_index"]=refs.index_chunk(dict(row,chunk_id="c"))["reference_index"]
            self.assertEqual([p["target"] for p in refs.indexed_refs(row)],["13(e)","13(n)"])

    def test_physical_heading_is_not_a_citation_when_joined_to_prose(self):
        for title in ["4 Note 8.4 Handling charges", "# Note 3 On-site security",
                      "Note 8.1 Maintenance and repairs"]:
            row = item(title + " Contract terms apply to all suppliers.\nSee note 5.", 1)
            self.assertEqual([p["target"] for p in refs.indexed_refs(
                row, layout=[[1, 20, 10, 0, len(title)]])], ["5"])


class IntakeAndReceipts(unittest.TestCase):
    def test_nested_msg_has_stable_identity_and_unique_multipart_boundaries(self):
        from mail_containers import envelope
        from recon_msg import native_message
        from email_thread import parse_email
        raw = native_message()
        messages = [envelope(raw) for _ in range(5)]
        self.assertEqual(len({sha256(m.as_bytes()).digest() for m in messages}), 1)
        boundaries = [p.get_boundary() for p in messages[0].walk() if p.get_content_maintype() == "multipart"]
        self.assertGreater(len(boundaries), 1)
        self.assertEqual(len(set(boundaries)), len(boundaries))
        self.assertEqual(parse_email(raw)["messages"], parse_email(raw)["messages"])

    def test_spanish_outlook_date_sender_and_body_are_attributed(self):
        from email_thread import parse_email
        from test_reconciliation import letter
        raw = letter("De: Sofía Ortiz <sofia@example.org>\nEnviado el: lunes, 6 de abril de 2026 13:10 +0200\n"
                     "Para: Fran <fran@example.org>\nAsunto: Cobros\n\nEl saldo es 142.").as_bytes()
        messages = parse_email(raw)["messages"]
        self.assertEqual(len(messages), 2)
        old = next(m for m in messages if "El saldo" in m["body"])
        self.assertIn("sofia@example.org", str(old["from"]))
        self.assertIn("Enviado el:", old["raw_headers"])
        self.assertEqual(old["subject"], "Cobros")
        self.assertIn("2026-04-06", str(old))

    def test_unseen_requests_policy_and_corruption(self):
        from c3_receipt import record, reconcile
        with TemporaryDirectory() as td:
            root = Path(td)
            path = root / "manifest/questions.json"
            out = root / "answers"
            out.mkdir()
            source = root / "requests.json"
            rows = [dict(id="net", question="Net margin?"),
                    dict(id="missing", question="Next year's rate?", expected_status="ABSTAINED")]
            source.write_text(json.dumps(rows))
            record(path, source)
            for q in rows:
                answer = dict(q, status=q.get("expected_status", "VERIFIED"),
                              answer=dict(abstained=q["id"] == "missing", claims=[]))
                (out / (q["id"] + ".json")).write_text(json.dumps(answer))
            self.assertTrue(reconcile(root, path))
            source.write_text(json.dumps(rows[:1]))
            with self.assertRaises(ValueError):
                record(path, source)
            for bad in ([], rows + rows, [dict(rows[0], expected_status="HELD")], rows[:1]):
                path.write_text(json.dumps(bad))
                self.assertFalse(reconcile(root, path))
            path.unlink()
            self.assertFalse(reconcile(root, path))


class Checkpoints(unittest.TestCase):
    def test_foreign_request_for_still_pending_turn_is_rejected(self):
        pending = [dict(request_id="real", corpus_fp="v2", status="CLARIFY",
                        record=dict(question="Period?", checkpoint_id="c", status="CLARIFY"))]
        self.assertEqual(resolve(pending, "v2", "real", "April")[0], "Period?")
        with self.assertRaises(ValueError):
            resolve(pending, "v2", "not-real", "April")

    def test_concurrent_direct_resumes_have_one_winner(self):
        fx = graphs.AnswerGraph()
        self.addCleanup(fx.doCleanups)
        fx.setUp()
        valid = fx.c.proposal
        fx.c.proposal = dict(facts=[], calculations=[], clarify="Period?")
        self.assertEqual(fx.graph()["status"], "CLARIFY")
        fx.c.proposal = valid
        original, entered, go = fx.c.request, Event(), Event()

        def blocked(*args, **kwargs):
            entered.set()
            if not go.wait(8):
                raise AssertionError("resume deadline")
            return original(*args, **kwargs)

        fx.c.request = blocked
        with ThreadPoolExecutor(2) as pool:
            winner = pool.submit(fx.graph, resume="Current")
            try:
                self.assertTrue(entered.wait(8))
                with self.assertRaisesRegex(ValueError, "progress"):
                    pool.submit(fx.graph, resume="Prior").result(timeout=5)
            finally:
                go.set()
            self.assertEqual(winner.result(timeout=8)["status"], "VERIFIED")
        with self.assertRaisesRegex(ValueError, "interrupted"):
            fx.graph(resume="Prior")

    def test_duplicate_settlement_preserves_the_original_event(self):
        from budget import BudgetCorruption, SliceLedger
        with TemporaryDirectory() as td, patch.dict(os.environ, SLICE_BUDGET_USD="1", ANSWER_BUDGET_USD="1"):
            path = Path(td) / "synthetic.jsonl"
            ledger = SliceLedger(path)
            ticket = ledger.reserve("answer", "demo", .05, "mock", "fixture")
            ledger.settle(ticket, .02)
            before = path.read_bytes()
            with self.assertRaises(BudgetCorruption):
                ledger.settle(ticket, .01)
            self.assertEqual(path.read_bytes(), before)

    def test_historical_permission_revocation_even_when_source_still_exists(self):
        row = item("Cash flow", 9)
        request = dict(question="How much?", sources=[graph.selection_source(row, "S5")])
        rec = graph.selection_receipt(request, {"S5": "s9"})
        corpus = SimpleNamespace(rows={"s9": row}, authorize=Mock(return_value=row))
        self.assertEqual(graph.restore_evidence_request(rec, corpus), request)
        corpus.authorize.side_effect = ValueError("changed scope")
        with self.assertRaisesRegex(ValueError, "changed scope"):
            graph.restore_evidence_request(rec, corpus)


class AuditProbes(unittest.TestCase):
    def test_h48_delivery_survives_storage_retrieval_and_selection(self):
        from multi_document import ref
        with TemporaryDirectory() as td:
            run = Path(td)
            (run / "stageC").mkdir()
            (run / "stageC/cells_labeled.jsonl").write_text("")
            (run / "stageC/chunks.jsonl").write_text('{"chunk_id":"x"}\n')
            doc = dict(case_id="case", document_id="child", document_name="schedule.txt",
                       run_path=td, schema_name="unit")
            meta = dict(carrier_message="M7", archive_path=["sub/schedule.txt"])
            conn = Mock()
            conn.execute.side_effect = [Mock(fetchall=Mock(return_value=rows)) for rows in [
                [(1, "i")], [("x", "text_section", 1, "Projected receipts", meta, "local", [], None)], [], []]]
            with patch.object(retrieval.documents, "resolve", return_value=doc), \
                    patch.object(retrieval.embed, "name", return_value="local"):
                corpus = retrieval.Corpus(conn, [doc])
            sid = ref(doc, "x")
            tool = retrieval.build_tools(corpus, None, None)["read_page"]
            row = tool.invoke(dict(document_id="child", page=1))["results"][0]
            self.assertEqual(row["carrier_message"], "M7")
            chosen = graph.selection_source(corpus.authorize(sid, "child"), "S1")
            self.assertEqual(chosen["carrier_message"], "M7")

    def test_h51_l11_reader_shapes_and_loss_across_text_tables_figures(self):
        from reader_validation import paddle_blocks, valid_paddle
        from reader_audit import compare_page
        data = dict(schema="blocks-v1", blocks=[
            dict(id=9, text="Loan facility 931", type="text", bbox=[4, 1, 53, 21]),
            dict(id=14, text="<td>21.9</td> 3 441 870", type="table", bbox=[4, 23, 171, 95])])
        classic = dict(schema="paddle-v1", parsing_res_list=[
            dict(block_id=9, block_content="Loan facility 931", block_label="text", block_bbox=[4, 1, 53, 21]),
            dict(block_id=14, block_content="<td>21.9</td> 3 441 870", block_label="table", block_bbox=[4, 23, 171, 95])])
        self.assertEqual(paddle_blocks(data), paddle_blocks(classic))
        reading = dict(blocks=[dict(text="Loan facility 931")],
                       tables=[dict(cells=[dict(raw="21.9"), dict(raw="3")])],
                       figures=[dict(datapoints=[dict(value="441"), dict(value="870")])])
        for shape in (data, classic):
            self.assertTrue(valid_paddle(shape))
            self.assertFalse(compare_page(8, paddle_blocks(shape), reading)["outlier"])
            cut = compare_page(8, paddle_blocks(shape), dict(reading, tables=[], figures=[]))
            self.assertEqual((cut["numbers"], cut["outlier"]), ([5, 1], True))
        self.assertFalse(valid_paddle(dict(data, parsing_res_list=classic["parsing_res_list"])))
        self.assertFalse(valid_paddle(dict(data, schema="blocks-v99")))

    def test_l13_tiebreak_and_cell_coordinates_reach_admin(self):
        from admin.screen import reader_warnings
        with TemporaryDirectory() as td:
            reports = Path(td) / "stageB/reports"
            reports.mkdir(parents=True)
            (reports / "reconcile_summary.json").write_text(
                json.dumps(dict(reader3_pages_missing=[11], reader3_invalid_pages=[12])))
            (reports / "disagreements.csv").write_text(
                "page,status,table,cell_id,row_label,col_header\n13,disagree_unresolved,T2,X,Service fee,Prior\n"
                "14,agreed,T2,Y,Pensions,Current\n")
            warnings = list(reader_warnings(Path(td), "file-B", {}))
            self.assertEqual([w["page"] for w in warnings], [11, 12, 13])
            self.assertEqual([warnings[-1][k] for k in ("document","table","cell","row","column")],
                             ["file-B","T2","X","Service fee","Prior"])

    def test_r13_last_relevant_decision_outweighs_a_later_unrelated_one(self):
        corpus = SimpleNamespace(rows={}, requires_thread_policy=True)
        for n, topic, action in [(5,"Quarry","approve"), (7,"Quarry","reject"), (9,"Seaport","approve")]:
            text = f"{topic} {action}"+("d" if action=="approve" else "ed")
            corpus.rows[str(n)] = dict(kind="message", document_id="thread", text=text, chrono=n,
                acts=[dict(kind=action, topic=topic, entities=[topic], state="current", span=[0, len(text)])])
        def check(key):
            source = dict(document_id="thread", source_id=key, span=[0, len(corpus.rows[key]["text"])])
            return graph.instruction_evidence("Was Quarry approved?", corpus, {"F1": dict(source=source)})
        self.assertIsNotNone(check("5"))
        self.assertIsNone(check("7"))
        self.assertIsNotNone(check("9"))

    def test_r17_no_stale_or_out_of_range_preview(self):
        from answer_graph.models import digest
        from multi_document import ref
        doc = dict(case_id="d", document_id="r", document_name="paper")
        key, text = ref(doc,"p"), "x"*240 + " end"
        row = dict(source_id=key, document_id="r", text=text, page=7,
                   reference_index=dict(preview=text[:220]))
        entry = dict(id="p", digest=digest(text), excerpt=text[:120])
        c = SimpleNamespace(docs={"r":doc}, pages={("r",7):[key], ("r",8):[]}, rows={key:row},
                            blocked=set(), authorize=lambda sid,d: row,
                            range_summaries={"r":[dict(pages=[dict(page=7, entries=[entry])])]})
        tool = retrieval.build_tools(c,None,None)["read_range"]
        def read(page):
            return tool.invoke(dict(document_id="r", page_from=page, page_to=page))
        self.assertEqual(read(8)["summaries"], [])
        self.assertEqual(read(7)["results"][0]["sources"][0]["omitted_characters"], 24)
        row["text"] = text[:-1]+"?"
        with self.assertRaises(ValueError):
            read(7)
        c.blocked.add(key)
        self.assertEqual(read(7)["summaries"], [])

    def make_answer(self):
        t = graphs.AnswerGraph()
        self.addCleanup(t.doCleanups)
        t.setUp()
        t.c.rows["a1"]["text"] = "Sales 1"
        return t, t.graph()

    def test_r24_same_calculation_and_citations_in_json_ui_and_pdf(self):
        import pypdfium2 as pdfium
        from answer_graph.export import render_pdf
        from answer_graph.service import expand_record
        t, rec = self.make_answer()
        t.c.blocked = set()
        t.c.authorize = lambda sid,d: t.c.rows[sid]
        expanded = expand_record(rec,t.c)
        wire = json.dumps(expanded)
        answer = json.loads(wire)
        self.assertEqual(answer["final"][-1]["ids"], ["D1"])
        self.assertEqual(answer["derived"]["D1"]["inputs"], {"a":"F1","b":"F2"})
        self.assertTrue(answer["claim_steps"]["D1"])
        js = (ROOT / "tests/slice_ui.js").read_text().split("const untrusted=")[0]
        js += """ctx.rec=rec;console.log(vm.runInContext("auditedAnswer(rec,'r24')",ctx));"""
        markup = subprocess.run(["node","-e",js],cwd=ROOT,input=wire,text=True,
                                capture_output=True,check=True).stdout
        with pdfium.PdfDocument(render_pdf(expanded)) as pdf:
            pages = []
            for index in range(len(pdf)):
                from contextlib import closing
                with closing(pdf[index]) as page, closing(page.get_textpage()) as text:
                    pages.append(text.get_text_range())
        for visible in (markup," ".join(pages)):
            for statement in answer["final"]:
                self.assertIn(statement["text"], visible)
            for key in ("F1","F2","D1"):
                self.assertIn(key, visible)

    def test_l57_distinct_retrieval_calculation_and_final_loss(self):
        from admin.proof import answer_rows
        _, rec = self.make_answer()
        def red(record):
            return {r["stage"] for r in answer_rows("d", [record]) if r["red"]}
        self.assertFalse(red(rec))
        for kind, stage in (("search","retrieval"), ("calculate","calculation"), ("final","answer")):
            copy = deepcopy(rec)
            if kind == "final":
                copy["final"].pop()
            else:
                next(s for s in copy["steps_log"] if s.get("tool") == kind)["output"]["results"].pop()
            self.assertIn(stage, red(copy))
        self.assertFalse(red(rec))


class AdditionalDestinations(unittest.TestCase):
    def test_parent_bounded_by_subnotes_can_share_start_with_the_previous_note(self):
        c = document(item("See note 16.", 1),
                     item("Note 15 Leases\nExpenses fell.\nNote 16.1 Costs\nTotal costs were 102.", 6),
                     item("Note 16.2 Provisions\nClosing balance 84.", 7),
                     item("Note 18 Assets\nCash increased by 16.", 8))
        r = traverse(c,"16")
        self.assertEqual((r["status"],r["pages"]),("resolved",[6,7]))
        c.rows["s7"]["text"] = "Note 16.3 Movement\nSales were 10."
        self.assertEqual(traverse(c,"16")["status"],"unresolved")
        c.rows["s6"]["text"] = "Note 16.2 Rates\nWe paid 25."
        self.assertEqual(traverse(c,"16")["status"],"unresolved")

    def test_single_decimal_without_a_bounded_sibling_run_stays_unresolved(self):
        r = follow("Refer to note 18.",item("Note 18.1 Creditors\nFees were paid.",5))
        self.assertEqual(r["status"],"unresolved")

    def test_citation_and_destination_in_one_chunk_require_distinct_positions(self):
        row = item("Note 8 Policy\nSee note 8(c).\n(c) Benefits\nExpenses were 33.\n(d) Plans\nThe scheme ended.",1,
                   coords=[(10,14),(34,9),(55,12),(78,9),(99,12),(120,9)])
        c = located(row)
        self.assertEqual(traverse(c,"8(c)")["status"],"resolved")
        c.navigation_layout.clear()
        self.assertEqual(traverse(c,"8(c)")["status"],"unresolved")

    def test_registered_office_in_prose_does_not_erase_an_entire_note(self):
        r = follow("See note 33.",item("33 SUBSIDIARIES\nThe registered office of each subsidiary is listed in this schedule.",6),
                   item("33 SUBSIDIARIES (continued)\nThe group owns three more companies.",7))
        self.assertEqual((r["pages"],r["status"]),([6,7],"resolved"))

    def test_table_marker_can_bind_to_a_prose_footnote_with_roman_sibling(self):
        head = item("Note 5 Costs", 5, coords=[(12,13)])
        table = item("(i) | Cost 54\n(ii) | Cost 22",5,"table_row",coords=[(34,9),(49,9)])
        table["source_id"]="table"
        body = item("(i) This payment includes the lease for offices.\n(ii) A reduction applies to the previous year.\nNote 6 Taxes",
                    5,coords=[(99,8),(132,8),(175,13)])
        body["source_id"]="body"
        c = located(item("See note 5(i).",1), head, table, body)
        self.assertEqual(traverse(c,"5(i)")["status"],"resolved")
        c.blocked.add("table")
        self.assertEqual(traverse(c,"5(i)")["status"],"unresolved")

    def test_indefinite_article_after_note_label_is_not_an_identifier(self):
        self.assertFalse(list(refs.indexed_refs(item("Note: A formal application was filed.",1))))
        self.assertEqual([r["target"] for r in refs.indexed_refs(item("See note A.",1))],["A"])
