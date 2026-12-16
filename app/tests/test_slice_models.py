import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock
import embed

ROOT = Path(__file__).resolve().parents[1]


class Deployment(unittest.TestCase):
    def test_common_import_does_not_create_a_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "incoming"
            subprocess.run(
                [sys.executable, "-B", "-c", "import common"],
                cwd=ROOT / "pipeline",
                env={"PIPELINE_RUN": str(target)},
                check=True,
            )
            self.assertFalse(target.exists())

    def test_environment_follows_checkout_and_custom_volume(self):
        for volume in ("", "/tmp/external volume"):
            raw = subprocess.check_output(
                [
                    "bash",
                    "-eu",
                    "-c",
                    'source "$1"; printf "%s\\n" "$VENVS" "$PGDATA_ROOT" "$HF_HOME" "$PIPELINE_DSN"',
                    "_",
                    str(ROOT / "pipeline/env.sh"),
                ],
                env={
                    "PATH": os.environ["PATH"],
                    "PIPELINE_VOLUME": volume,
                    "PG_LOCAL": "1",
                },
                text=True,
            )
            envs, pg, cache, dsn = raw.splitlines()
            base = Path(volume or ROOT)
            self.assertEqual(
                Path(envs), base / ("bakeoff/venvs" if volume else ".venvs")
            )
            self.assertEqual(Path(pg), base / ("pipeline_db" if volume else ".pgdata"))
            self.assertEqual(Path(cache), base / ".huggingface")
            self.assertIn(pg + "/sock", dsn)

    def test_local_setup_includes_the_graph_dependencies(self):
        pins = set((ROOT / "locks/round2_runtime.txt").read_text().splitlines())
        self.assertLessEqual(
            pins, set((ROOT / "locks/mac_demo.txt").read_text().splitlines())
        )
        names = {line.split("==")[0] for line in pins}
        self.assertLessEqual(
            {
                "langchain-postgres",
                "langchain-core",
                "langchain-text-splitters",
                "langgraph",
                "langgraph-checkpoint-postgres",
                "pypdfium2",
            },
            names,
        )
        for script in ("setup_local.sh", "pipeline/setup_BC.sh"):
            self.assertIn("round2_runtime.txt", (ROOT / script).read_text())


class WindowEmbedding(unittest.TestCase):
    def test_tail_is_encoded_and_changes_vector(self):
        model = Mock(max_seq_length=11, default_prompt_name=None)
        model.tokenizer.encode.side_effect = lambda text, **kw: [0] + list(text) + [1]
        model.encode.side_effect = lambda texts, **kw: [
            [0.0, 1.0] if "尾" in s else [1.0, 0.0] for s in texts
        ]
        prefix = "long\n" + ("aa   bb" * 300)
        texts = [prefix + "尾", prefix + "x", "short"]
        coverage = []
        vectors = embed._encode_windows(model, texts, coverage)
        windows = iter(model.encode.call_args.args[0])
        for text, row in zip(texts, coverage, strict=True):
            self.assertEqual("".join(next(windows) for _ in row["tokens"]), text)
            self.assertEqual(sum(row["characters"]), len(text))
            self.assertEqual(row["tokens"], [n + 2 for n in row["characters"]])
            self.assertLessEqual(max(row["tokens"]), 11)
        self.assertNotEqual(vectors[0], vectors[1])
        self.assertEqual(vectors[2], [1.0, 0.0])

    def test_invalid_window_counts_never_pass(self):
        model = Mock(max_seq_length=3, default_prompt_name=None)
        model.tokenizer.encode.side_effect = lambda text, **kw: [0] + list(text) + [1]
        model.encode.return_value = [[1.0, 0.0]]
        with self.assertRaisesRegex(ValueError, "Missing embedding window"):
            embed._encode_windows(model, ["abcdef"], [])
        model.max_seq_length = 2
        with self.assertRaisesRegex(ValueError, "single character"):
            embed._encode_windows(model, ["x"], [])


class ShellPaths(unittest.TestCase):
    def test_pg_socket_is_one_argument_and_pod_setup_creates_tools(self):
        import shlex
        import shutil

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "example checkout"
            bin_dir = Path(tmp) / "bin"
            bin_dir.mkdir()
            for path in (
                "setup.sh",
                "pipeline/pg.sh",
                "pipeline/env.sh",
                "pipeline/setup_BC.sh",
            ):
                (root / path).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(ROOT / path, root / path)

            def fake(name, body="exit 0"):
                target = bin_dir / name
                target.write_text("#!/bin/bash\nset -eu\n" + body + "\n")
                target.chmod(0o700)

            for name in ("apt-get", "clamscan", "freshclam", "tesseract", "initdb"):
                fake(name)
            fake(
                "pg_ctl",
                """if [[ "$*" == *status* ]]; then exit 1; fi
while [[ $# -gt 0 ]]; do
    if [[ "$1" == "-o" ]]; then printf '%s' "$2"; exit; fi
    shift
done""",
            )
            fake(
                "uv",
                """if [[ "$1" == venv ]]; then
    mkdir -p "${!#}/bin"
    ln -s /usr/bin/true "${!#}/bin/python"
fi""".replace(
                    "/usr/bin/true", shutil.which("true")
                ),
            )
            env = dict(
                PATH=f"{bin_dir}:/usr/bin:/bin",
                PG_BIN=str(bin_dir),
                PG_LOCAL="1",
                HOME=tmp,
            )
            args = shlex.split(
                subprocess.check_output(
                    ["bash", "pipeline/pg.sh", "start"], cwd=root, env=env, text=True
                )
            )
            self.assertEqual(args[args.index("-k") + 1], str(root / ".pgdata/sock"))
            volume = Path(tmp) / "new volume"
            subprocess.run(
                ["bash", "setup.sh"],
                cwd=root,
                env=dict(env, PIPELINE_VOLUME=str(volume)),
                check=True,
                capture_output=True,
            )
            self.assertTrue((volume / "bakeoff/venvs/tools/bin/python").is_file())
