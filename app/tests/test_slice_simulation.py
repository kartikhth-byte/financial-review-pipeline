import unittest, json, hashlib, io, ast, threading
from copy import deepcopy
from pathlib import Path
from email.message import Message
from types import SimpleNamespace
from unittest.mock import patch, Mock
from urllib.parse import urlparse, parse_qs
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))
from admin import screen
from admin.inject import STAGES
import test_admin_proof as original


def digest(path):
    return {
        str(p.relative_to(path)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in path.rglob("*")
        if p.is_file()
    }


class Simulation(unittest.TestCase):
    def setUp(self):
        self.fx = original.Proof()
        self.fx.setUp()
        self.addCleanup(self.fx.doCleanups)
        self.case = self.fx.case
        self.docs = [
            dict(
                case_id="example",
                document_id="doc",
                run_path=str(self.case / "documents/01"),
            )
        ]
        self.conn = Mock()

        def sql(query, args=None):
            if query.startswith("SELECT to_regclass"):
                return Mock(
                    fetchone=lambda: [
                        "answer_proof" if "answer_proof" in query else None
                    ]
                )
            if query.startswith("SELECT record"):
                self.assertIn("WHERE case_id=%s AND scope=%s", query)
                self.assertEqual(args, ["example", screen.multi.scope_key(self.conn)])
                return [(x,) for x in self.fx.answers]
            raise AssertionError(f"Unexpected DB access: {query!r}")

        self.conn.execute.side_effect = sql
        for p in [
            patch.object(screen.multi, "selected", return_value=self.docs),
            patch.object(
                screen,
                "database_rows",
                side_effect=lambda conn, cid, did: self.fx.fetch(cid, did),
            ),
            patch("conversation.service.current", return_value={}),
            patch.object(screen, "save"),
        ]:
            p.start()
            self.addCleanup(p.stop)

    def edit(self, name, fn):
        path = self.case / f"receipts/{name}.json"
        v = json.loads(path.read_text())
        fn(v)
        path.write_text(json.dumps(v))

    def test_all(self):
        before = digest(self.case)
        answers = deepcopy(self.fx.answers)
        for stage in STAGES:
            with self.subTest(stage=stage):
                result = screen.simulate_loss(self.conn, "example", stage)
                self.assertEqual(result["outcome"], "detected", result)
                self.assertTrue(any(r["missing"] for r in result["rows"]), result)
                self.assertEqual(before, digest(self.case))
                self.assertEqual(answers, self.fx.answers)
                self.assertFalse(list(self.fx.root.parent.glob("proof-control-*")))
        screen.save.assert_not_called()

    def test_bad_selection(self):
        for case, stage in [("other", "reader"), ("example", "unsupported")]:
            with self.assertRaises(ValueError):
                screen.simulate_loss(self.conn, case, stage)
        self.docs.append(
            dict(
                case_id="example",
                document_id="doc2",
                run_path=str(self.fx.root / "other/documents/02"),
            )
        )
        with self.assertRaises(ValueError):
            screen.simulate_loss(self.conn, "example", "storage")

    def test_no_answer(self):
        self.fx.answers = []
        for stage in ["retrieval", "page_check"]:
            self.assertEqual(
                screen.simulate_loss(self.conn, "example", stage)["outcome"],
                "unavailable",
            )

    def test_bad_path(self):
        self.edit("process_email", lambda x: x["documents"][1].update(run="../outside"))
        for fn in [
            lambda: screen.simulate_loss(self.conn, "example", "chunking"),
            lambda: screen.selected_screen(self.conn),
        ]:
            with self.assertRaises(ValueError):
                fn()

    def test_held_path(self):
        self.edit(
            "process_email", lambda x: x["documents"][-1].update(run="../outside")
        )
        with patch(
            "admin.proof.records", wraps=screen.examine.__globals__["records"]
        ) as spy:
            with self.assertRaises(ValueError):
                screen.selected_screen(self.conn)
            self.assertFalse(
                [
                    p
                    for p in spy.call_args_list
                    if not p.args[0].resolve().is_relative_to(self.case)
                ]
            )

    def test_symlink(self):
        (self.case / "link").symlink_to(self.fx.root / "outside")
        with self.assertRaises(ValueError):
            screen.simulate_loss(self.conn, "example", "reader")

    def test_legacy(self):
        r = screen.selected_screen(self.conn)
        self.assertEqual(r["red"], 0)
        self.assertTrue(
            any(x["counted_from"] == "legacy observation only" for x in r["rows"])
        )
        self.assertTrue(all(row["items"] is not None for row in r["rows"]))
        self.assertEqual(r["answers"][0]["checkpoint_id"], "q")

    def test_inconsistent_upstream_holds(self):
        for receipt in ["a1_intake", "a2_admission"]:
            with self.subTest(receipt=receipt):
                self.edit(
                    receipt, lambda x: x.update(status="held", reason="manual review")
                )
                self.assertGreater(screen.selected_screen(self.conn)["red"], 0)
                self.edit(receipt, lambda x: x.update(status="ok"))

    def test_local_operator_route(self):
        node = ast.parse(
            (Path(screen.__file__).resolve().parents[1] / "ui_server.py").read_text()
        )
        fns = [
            x
            for x in ast.walk(node)
            if isinstance(x, ast.FunctionDef) and x.name in ("can_confirm", "do_POST")
        ]
        self.assertEqual(len(fns), 2)
        scope = dict(
            a=SimpleNamespace(host="127.0.0.1"),
            ASK_LOCK=threading.Lock(),
            json=json,
            urlparse=urlparse,
            parse_qs=parse_qs,
            conn=self.conn,
            ensure_db=Mock(),
            select_document=Mock(),
        )
        exec(
            compile(ast.Module(body=fns, type_ignores=[]), "<simulation>", "exec"),
            scope,
        )

        def send(
            *,
            authenticated=True,
            host="localhost:8000",
            remote=False,
            proxy=False,
            ctype="application/json",
            stage="reader",
            body=None,
        ):
            payload = json.dumps(body or dict(case_id="example", stage=stage)).encode()
            h = Message()
            h["Host"] = host
            h["Content-Type"] = ctype
            h["Content-Length"] = str(len(payload))
            if proxy:
                h["X-Forwarded-For"] = "outside"
            req = SimpleNamespace(
                path="/api/proof/simulate?case_id=example&document_id=doc",
                send=lambda a, b: (a, b),
                headers=h,
                client_address=("203.0.113.127" if remote else "127.0.0.1", 1234),
                rfile=io.BytesIO(payload),
                authed=lambda q: authenticated,
            )
            req.can_confirm = lambda: scope["can_confirm"](req)
            return scope["do_POST"](req)

        for kwargs in [
            dict(authenticated=False),
            dict(remote=True),
            dict(proxy=True),
            dict(host="public.example"),
            dict(ctype="text/plain"),
        ]:
            self.assertEqual(send(**kwargs)[0], 403, kwargs)
        for kwargs in [
            dict(body={"stage": "reader", "case_id": "example", "extra": 1}),
            dict(stage="bad"),
            dict(body={"stage": "reader", "case_id": "other"}),
            dict(stage="a" * 2000),
        ]:
            self.assertEqual(send(**kwargs)[0], 409, kwargs)
        status, body = send()
        self.assertEqual(status, 200)
        self.assertEqual(body["outcome"], "detected")


if __name__ == "__main__":
    unittest.main(verbosity=2)
