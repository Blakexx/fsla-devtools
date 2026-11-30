"""The one landing gate (fsla_devtools.gate): the queue runs `GATE`, and CI's added options come before the target
patterns, a startup option first, the build verb the same targets without the test output flag."""
from __future__ import annotations

import unittest

from fsla_devtools import gate
from fsla_devtools import merge_queue as mq


class Gate(unittest.TestCase):
    def test_the_queue_runs_the_one_command(self):
        self.assertIs(mq.GATE, gate.GATE)
        self.assertEqual(gate.gate_command(), gate.GATE)
        self.assertEqual(gate.GATE[:4], ["bazel", "--max_idle_secs=300", "test", "--nokeep_state_after_build"])

    def test_added_options_and_the_build_verb(self):
        built = gate.gate_command(["--x"], ["--output_base=/o"], "build")
        self.assertEqual(built[:4], ["bazel", "--output_base=/o", "--max_idle_secs=300", "build"])
        self.assertNotIn("--test_output=errors", built)
        self.assertEqual(built[-3:], ["--x", "--", "//..."])

    def test_a_value_beginning_with_dashes_is_taken_whole(self):
        seen = []
        import subprocess
        from unittest import mock
        with mock.patch.object(subprocess, "run", lambda cmd, check: seen.append(cmd) or mock.Mock(returncode=0)):
            self.assertEqual(gate.main(["--bazel-arg=--remote_download_minimal", "--verb", "build"]), 0)
        self.assertIn("--remote_download_minimal", seen[0])


if __name__ == "__main__":
    unittest.main()
