"""Strict box affinity, automatic (T394; `fsla_devtools.graph.epochs`): the marker the assembly's refusal prints, the
epoch file, the front door's rerun of a build whose session a lost box refused, and the rc line that carries the epochs
to the rounds' action keys (bazel/private/build/session.bzl)."""
from __future__ import annotations

import io
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fsla_devtools.graph import epochs, front_door

ROOT = Path(__file__).resolve().parents[1]
KEY = "@w//pkg:s"


class Epochs(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.file = Path(self.tmp.name) / "w" / "e.json"

    def test_the_marker_lines_name_each_key_once_through_a_terminal_s_returns(self):
        text = f"ERROR: x\r\n{epochs.MARKER} {KEY}\r\nnoise {epochs.MARKER} not-at-a-line-start\n{epochs.MARKER} {KEY}\n" \
               f"{epochs.MARKER} @w//pkg:t\n"
        self.assertEqual(epochs.stale_keys(text), [KEY, "@w//pkg:t"])
        self.assertEqual(epochs.stale_keys("SESSION NOT ASSEMBLED: none"), [])

    def test_a_bump_counts_on_and_a_missing_or_broken_file_holds_none(self):
        self.assertEqual(epochs.read(self.file), {})
        self.assertEqual(epochs.bump(self.file, [KEY]), {KEY: 1})
        self.assertEqual(epochs.bump(self.file, [KEY, "@w//pkg:t"]), {KEY: 2, "@w//pkg:t": 1})
        self.assertEqual(epochs.read(self.file), {KEY: 2, "@w//pkg:t": 1})
        self.file.write_text("[not json")
        self.assertEqual(epochs.read(self.file), {})

    def test_the_rc_line_carries_the_epochs_as_one_action_env_and_none_adds_nothing(self):
        self.assertEqual(epochs.rc_line({}), "")
        import shlex
        (word,) = shlex.split(epochs.rc_line({KEY: 2}))[1:]
        self.assertEqual(word.split("=", 1)[0], "--action_env")
        self.assertEqual(json.loads(word.split("=", 2)[2]), {KEY: 2})
        self.assertEqual(word.split("=", 2)[1], epochs.ENV)

    def test_the_rule_reads_the_same_names_the_front_door_writes(self):
        bzl = (ROOT / "bazel/private/build/session.bzl").read_text()
        self.assertIn(f'_EPOCHS_ENV = "{epochs.ENV}"', bzl)
        self.assertIn(f'_ROUND_ENV = "{epochs.ROUND_ENV}"', bzl)


class Rerun(unittest.TestCase):
    """`front_door.building`: a build that fails with the marker runs again, its keys bumped, and no other failure does."""

    def run_building(self, outputs: list[tuple[int, str]], restart=True):
        runs, bumped = [], []

        def fake(argv, err=None, command=None):
            runs.append(argv)
            return outputs[len(runs) - 1] if len(runs) <= len(outputs) else outputs[-1]

        def again(keys):
            bumped.append(keys)
            return ["bazel", "again"]

        with mock.patch.object(front_door, "_run", fake), mock.patch.object(sys, "stderr", io.StringIO()):
            code = front_door.building(["bazel"], "build", ["//x"], restart=again if restart else None)
        return code, runs, bumped

    def test_a_refused_session_is_run_again_with_its_epoch_bumped_until_it_assembles(self):
        stale = (1, f"SESSION NOT ASSEMBLED: x\n{epochs.MARKER} {KEY}\n")
        code, runs, bumped = self.run_building([stale, (0, "")])
        self.assertEqual((code, bumped), (0, [[KEY]]))
        self.assertEqual(runs[1][:2], ["bazel", "again"])

    def test_it_stops_after_the_restarts_and_returns_the_failure(self):
        stale = (1, f"{epochs.MARKER} {KEY}\n")
        code, runs, bumped = self.run_building([stale])
        self.assertEqual((code, len(runs), len(bumped)), (1, epochs.RESTARTS + 1, epochs.RESTARTS))

    def test_another_failure_or_a_command_with_no_restart_runs_once(self):
        self.assertEqual(self.run_building([(1, "ERROR: a test failed\n")])[1:], ([["bazel", "build", "//x"]], []))
        self.assertEqual(self.run_building([(1, f"{epochs.MARKER} {KEY}\n")], restart=False)[0], 1)
        self.assertEqual(len(self.run_building([(1, f"{epochs.MARKER} {KEY}\n")], restart=False)[1]), 1)
        #: a success that printed the marker (a kept-going build whose other target failed is code 1; never 0) runs once
        self.assertEqual(len(self.run_building([(0, f"{epochs.MARKER} {KEY}\n")])[1]), 1)

    def test_run_returns_the_output_it_passed_through(self):
        out = io.BytesIO()
        code, text = front_door._run([sys.executable, "-c", "import sys; sys.stderr.write('a\\nb\\n'); sys.exit(1)"], err=out)
        self.assertEqual((code, text, out.getvalue()), (1, "a\nb\n", b"a\nb\n"))


class AfterStore(unittest.TestCase):
    """A STORE LANDS WHAT IT STORES: after a build that stored samples, the machine's `front_door.after_store` runs, handed the
    labels the store step stored now; nothing runs with none configured or nothing stored, and its failure is not the
    build's."""

    def build(self, output: str, command):
        ran = []

        def fake_run(argv, check=False):
            ran.append(argv)
            return mock.Mock(returncode=3 if "fail" in argv[0] else 0)

        with mock.patch.object(front_door, "_run", lambda argv, err=None, command=None: (0, output)), \
                mock.patch.object(front_door.config, "machine", lambda key: command), \
                mock.patch.object(front_door.subprocess, "run", fake_run), mock.patch.object(sys, "stderr", io.StringIO()):
            code = front_door.building(["bazel"], "build", ["//x"])
        return code, ran

    def test_the_landing_runs_once_with_the_labels_stored_now(self):
        output = ("stored: @fsla//a:time sample r1\nalready stored: @fsla//b:time (held)\n"
                  "stored: @fsla//c:time sample r2 (a failure)\nstored: @fsla//a:time sample r1\n")
        self.assertEqual(front_door.stored_labels(output), ["@fsla//a:time", "@fsla//c:time"])
        self.assertEqual(self.build(output, ["land"]), (0, [["land", "@fsla//a:time", "@fsla//c:time"]]))

    def test_nothing_runs_with_nothing_stored_or_no_landing_configured(self):
        self.assertEqual(self.build("INFO: Build completed\n", ["land"]), (0, []))
        self.assertEqual(self.build("stored: @fsla//a:time sample r1\n", None), (0, []))

    def test_a_failed_landing_is_not_the_builds_failure(self):
        self.assertEqual(self.build("stored: @fsla//a:time sample r1\n", ["fail"])[0], 0)


class WorkspaceRc(unittest.TestCase):
    def test_the_workspace_rc_carries_its_epochs_and_only_when_it_has_some(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws, cache = Path(tmp) / "ws", Path(tmp) / "cache"
            ws.mkdir()
            (ws / "MODULE.bazel").write_text('module(name = "fsla_devtools")\n')
            with mock.patch.object(front_door, "_cache", return_value=cache), \
                    mock.patch.object(front_door.platforms, "rc_lines", return_value=[]):
                rc = front_door.workspace_rc(ws)
                self.assertNotIn("--action_env", rc.read_text())
                epochs.bump(front_door.epochs_file(ws), [KEY])
                self.assertEqual(front_door.workspace_rc(ws), rc, "one file per workspace, rewritten")
                self.assertTrue(re.search(rf"--action_env={epochs.ENV}=", rc.read_text()))
                self.assertIn(KEY, rc.read_text())


if __name__ == "__main__":
    unittest.main()
