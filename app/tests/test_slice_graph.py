"""Independent synthetic offline reviews. No model or database dependencies."""

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))
import json, unittest
from types import SimpleNamespace
from pathlib import Path

from answer_graph.checks import fact, verify_fact
from answer_graph.references import detect, Resolver, schedule, close
from answer_graph.graph import run_graph
from langgraph.checkpoint.memory import InMemorySaver
import test_answer_graph as fixture


class Script:
    def __init__(self):
        self.calls = []

    def request(self, role, *a, **kw):
        self.calls.append(dict(model=role, usd=0))
        if role == "CHECK_MODEL":
            return dict(pointers=[], verdict="supported")
        return dict(facts=[], calculations=[], clarify="")


class CitationTests(unittest.TestCase):
    def safe(self, kind, text, quote, expected):
        row = dict(
            source_id="s", document_id="a", file="memo", kind=kind, page=1, text=text
        )
        try:
            f = fact(row, dict(quote=quote, interpretation=""), Script())
        except ValueError:
            return
        if verify_fact(f):
            self.assertIn(expected, f["statement"])

    def test_doc_no_clipped_negation(self):
        self.safe(
            "text_section",
            "The motion was never approved.",
            "approved",
            "never approved",
        )

    def test_mail_no_softwrap_negation(self):
        self.safe(
            "message", "This request was not\napproved.", "approved", "not\napproved"
        )

    def test_mail_no_decimalsplit(self):
        self.safe(
            "message", "Payment will be 9.45 million.", "Payment will be 9.", "9.45"
        )

    def test_mail_no_abbreviation_clipping(self):
        self.safe(
            "message",
            "Renewals are permitted, e.g. subject to director approval.",
            "Renewals are permitted, e.g.",
            "approval",
        )

    def test_mail_no_hardwrap_supersession(self):
        row = dict(
            kind="message",
            text="There is no\napproval.",
            acts=[dict(span=[0, 11], state="overridden")],
        )
        with self.assertRaises(ValueError):
            fact(row, dict(quote="approval.", interpretation=""), Script())

    def test_multi_page_citation(self):
        row = dict(
            source_id="s",
            document_id="a",
            file="memo",
            kind="text_section",
            page=1,
            pages=[1, 2],
            printed_page="iv",
            text="[PDF page 1] Initial notes.\n[continues on PDF page 2]\nFinal proposal passed.",
        )
        try:
            f = fact(
                row, dict(quote="Final proposal passed.", interpretation=""), Script()
            )
        except ValueError:
            return
        self.assertTrue(
            f["source"]["page"] == 2 or 2 in (f["source"].get("pages") or []),
            f["source"],
        )


class Resolving(unittest.TestCase):
    def page(self, k, page, text, **kwargs):
        return dict(
            source_id=k,
            document_id="a",
            page=page,
            kind="text_section",
            file="doc",
            text=text,
            **kwargs
        )

    def test_empty_note_plus_other_note_with_cell(self):
        start = self.page("start", 1, "See Note 5.")
        heading = self.page(
            "heading",
            2,
            "Note 5 Special reserves\nNote 6 Dividends\nDividend income rose.",
        )
        other = dict(
            self.page("cell", 2, "Dividends | 9"),
            kind="cell",
            value="9",
            table="dividends",
        )
        rows = {"start": start, "heading": heading, "cell": other}
        corpus = SimpleNamespace(
            rows=rows, pages={("a", 1): ["start"], ("a", 2): ["heading", "cell"]}
        )
        branches, _, _ = schedule(Resolver(corpus), list(detect(start)), {}, 100, 5)
        branch = close(branches, {"a:2": dict(ids=["heading", "cell"])})[0]
        self.assertNotEqual(branch["status"], "resolved", branch)

    def test_empty_section_not_resolved(self):
        start = self.page("start", 1, "See section 5.")
        heading = self.page("heading", 2, "Section 5 Interest rates")
        corpus = SimpleNamespace(
            rows={"start": start, "heading": heading},
            pages={("a", 1): ["start"], ("a", 2): ["heading"]},
        )
        branches, _, _ = schedule(Resolver(corpus), list(detect(start)), {}, 100, 5)
        branch = close(branches, {"a:2": dict(ids=["heading"])})[0]
        self.assertNotEqual(branch["status"], "resolved", branch)

    def test_page_budget_does_not_feed_unread_continuation(self):
        from unittest.mock import patch
        import os

        t = fixture.AnswerGraph()
        t.setUp()
        self.addCleanup(t.doCleanups)
        c = t.c
        row = self.page(
            "start",
            1,
            "[PDF page 1] Initial.\n[continues on PDF page 2]\nDO_NOT_USE_UNREAD.",
            pages=[1, 2],
        )
        c.rows = {"start": row}
        c.pages = {("a", 1): ["start"], ("a", 2): ["start"]}
        c.search = lambda *a: [row]
        m = Script()
        read = []

        def submit(role, instruction, data, *a, **kw):
            if role == "ANSWER_MODEL":
                read.extend(x["content"] for x in data["sources"])
            return Script().request(role)

        m.request = submit
        with patch.dict(os.environ, ANSWER_PAGE_BUDGET="1"):
            rec = run_graph(c, m, InMemorySaver(), "Summary?", "unread")
        self.assertNotIn("DO_NOT_USE_UNREAD", " ".join(read), str(rec["pages_used"]))

    def test_current_request_filters_incompatible_year(self):
        t = fixture.AnswerGraph()
        t.setUp()
        self.addCleanup(t.doCleanups)
        c = t.c
        for k in ["a1", "a2"]:
            c.rows[k].update(period="2024", text=c.rows[k]["text"] + " 2024")
        original = c.request

        def submit(role, *args, **kw):
            data = original(role, *args, **kw)
            if role == "VISION_MODEL":
                data["period"] = "2024"
            return data

        c.values = iter(["1", "2"] * 3)
        c.request = submit
        rec = run_graph(c, c, InMemorySaver(), "Sales for 2022 only?", "year")
        self.assertNotEqual(rec["status"], "VERIFIED", rec["final"])

    def test_no_duplicate_resolution_when_nested_ref_is_seen_as_hit(self):
        t = fixture.AnswerGraph()
        t.setUp()
        self.addCleanup(t.doCleanups)
        c = t.c
        c.rows = dict(
            start=self.page("start", 1, "See page 2."),
            middle=self.page("middle", 2, "See page 3."),
            last=self.page("last", 3, "Resolved body."),
        )
        c.labels = {"a": {p: str(p) for p in range(1, 4)}}
        c.pages = {("a", p): [k] for p, k in enumerate(c.rows, 1)}
        c.search = lambda *a: [c.rows["start"], c.rows["middle"]]
        rec = run_graph(c, Script(), InMemorySaver(), "See the document", "seen")
        first = next(x for x in rec["branches"] if x["target"] == "2")
        child = next(x for x in rec["branches"] if x["target"] == "3")
        self.assertTrue(
            child["parent"] == first["ref_id"]
            or first["ref_id"] in child.get("parents", []),
            [(b["target"], b["parent"]) for b in rec["branches"]],
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
