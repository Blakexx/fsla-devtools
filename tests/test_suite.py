"""The suite runner (fsla_devtools.graph.suite): a discovery that ran no test fails with unittest's no-tests status, one
that ran a passing test passes, one with a failing test fails."""
from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PASSING = "import unittest\n\nclass T(unittest.TestCase):\n    def test_holds(self):\n        pass\n"
FAILING = "import unittest\n\nclass T(unittest.TestCase):\n    def test_breaks(self):\n        self.fail()\n"


def run(directory: Path, *pattern: str) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if not k.startswith("TEST_SHARD") and k != "TEST_TOTAL_SHARDS"}
    return subprocess.run([sys.executable, "-m", "fsla_devtools.graph.suite", "-s", str(directory), *pattern],
                          cwd=ROOT, capture_output=True, text=True, env=env)


class RanSomething(unittest.TestCase):
    def test_no_test_found_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "test_present.py").write_text(PASSING)
            done = run(Path(tmp), "-p", "device_*.py")
        self.assertEqual(done.returncode, 5, done.stderr)
        self.assertIn("ran no test", done.stderr)

    def test_a_passing_test_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "test_present.py").write_text(PASSING)
            self.assertEqual(run(Path(tmp)).returncode, 0)

    def test_a_failing_test_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "test_present.py").write_text(FAILING)
            self.assertEqual(run(Path(tmp)).returncode, 1)


class Shards(unittest.TestCase):
    def shard(self, directory: Path, index: int, total: int) -> subprocess.CompletedProcess:
        env = {**os.environ, "TEST_SHARD_INDEX": str(index), "TEST_TOTAL_SHARDS": str(total)}
        return subprocess.run([sys.executable, "-m", "fsla_devtools.graph.suite", "-s", str(directory)],
                              cwd=ROOT, capture_output=True, text=True, env=env)

    def test_every_test_runs_in_exactly_one_shard(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name in ("a", "b", "c", "d", "e"):
                Path(tmp, f"test_{name}.py").write_text(PASSING)
            counts = 0
            for index in range(3):
                done = self.shard(Path(tmp), index, 3)
                self.assertEqual(done.returncode, 0, done.stderr)
                ran = re.search(r"Ran (\d+) test", done.stderr)
                counts += int(ran[1]) if ran else 0
            self.assertEqual(counts, 5)

    def test_a_directory_with_no_test_fails_in_every_shard(self):
        with tempfile.TemporaryDirectory() as tmp:
            codes = {self.shard(Path(tmp), index, 3).returncode for index in range(3)}
        self.assertEqual(codes, {5})


if __name__ == "__main__":
    unittest.main()
