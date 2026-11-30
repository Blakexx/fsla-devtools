"""Heavy work that is no Bazel action runs inside the build's slice (T178): the front door's `bazel --heavy [-C DIR] --
<command...>` hands the command to the quiet lock's runner (the quiet lock shared, niced, in the slice) in `DIR`, and
refuses a form without its command or with no such directory.
`python -m unittest tests.test_heavy`"""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from fsla_devtools.graph import front_door


class FrontDoor(unittest.TestCase):
    def setUp(self):
        from fsla_devtools.locks import host

        self.calls = []
        saved, host._main = host._main, lambda argv: self.calls.append((Path.cwd(), argv)) or 0
        here = Path.cwd()
        self.addCleanup(os.chdir, here)
        self.addCleanup(setattr, host, "_main", saved)

    def test_the_command_runs_through_the_quiet_locks_runner_in_its_directory(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(front_door.heavy(["-C", d, "--", "cargo", "test", "-p", "x"]), 0)
            (where, argv), = self.calls
            self.assertEqual(where.resolve(), Path(d).resolve())
            self.assertEqual(argv, ["--label", "heavy", "--", "cargo", "test", "-p", "x"])

    def test_a_form_without_its_command_or_directory_is_refused(self):
        with self.assertRaisesRegex(SystemExit, "usage: bazel --heavy"):
            front_door.heavy(["cargo", "test"])
        with self.assertRaisesRegex(SystemExit, "no such directory"):
            front_door.heavy(["-C", "/nonexistent/t178", "--", "true"])
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()
