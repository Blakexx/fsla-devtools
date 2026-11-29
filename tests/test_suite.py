"""The suite runner (fsla_devtools.graph.suite): a discovery that ran no test fails with unittest's no-tests status, one
that ran a passing test passes, one with a failing test fails."""
from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PASSING = "import unittest\n\nclass T(unittest.TestCase):\n    def test_holds(self):\n        pass\n"
FAILING = "import unittest\n\nclass T(unittest.TestCase):\n    def test_breaks(self):\n        self.fail()\n"


def run(directory: Path, *pattern: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-m", "fsla_devtools.graph.suite", "-s", str(directory), *pattern],
                          cwd=ROOT, capture_output=True, text=True)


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


if __name__ == "__main__":
    unittest.main()
