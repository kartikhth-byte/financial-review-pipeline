import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "pipeline"))
from unittest import TestCase, main
from unittest.mock import Mock
from conversation.service import current
from conversation.policy import FILE_POLICY_VERSION
from conversation.understanding import record, resolve
from test_conversation_graph import act, thread
from answer_graph.service import bind_thread_acts


class Binding(TestCase):
    def probe(self, version, files):
        saved = {
            "files": files,
            "file_policy_version": version,
            "acts": [dict(state="current", kind="approve", quote="approved.")],
        }
        conn = Mock()
        conn.execute.return_value.fetchone.side_effect = [("conversations",), (saved,)]
        return current(conn, "scratch")

    def test_stale_with_file(self):
        self.assertTrue(
            self.probe(7, [dict(decision="consider")]).get("stale_file_policy")
        )

    def test_current_no_file(self):
        self.assertFalse(self.probe(FILE_POLICY_VERSION, []).get("stale_file_policy"))

    def test_stale_wrapped_decision_no_file(self):
        latest = record(
            thread("The renewal is not\napproved.")[0], act("approve", "approved.")
        )
        self.assertEqual(latest["state"], "uncertain")
        result = self.probe(7, [])
        self.assertFalse(
            any(
                a["kind"] == "approve" and a["state"] == "current"
                for a in result["acts"]
            ),
            result,
        )

    def test_span_recheck(self):
        import test_slice_instructions as instructions

        obj = instructions.Instructions("test_stale")
        obj.setUp()
        obj.acts[0]["quote"] = "do not use"
        with self.assertRaisesRegex(ValueError, "differs"):
            bind_thread_acts(obj.c, obj.acts)


if __name__ == "__main__":
    main(verbosity=2)
