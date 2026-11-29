"""A UNITTEST SUITE THAT RAN NOTHING FAILS: `python3 -m fsla_devtools.graph.suite -s DIR [-p PATTERN]` is unittest's
discovery, its arguments as `unittest discover` takes them, failing (exit 5, as Python 3.12's unittest does) when it ran
no test. A check over the tree's tracked files sees only what git tracks, so a test file never `git add`ed is not in
its copy: discovery finds nothing there, and on the environment's Python 3.11 unittest calls that a pass."""
from __future__ import annotations

import sys
import unittest

#: the exit status of a run that found no test (Python 3.12's unittest's `_NO_TESTS_EXITCODE`)
NO_TESTS = 5


def main(argv: list[str]) -> int:
    program = unittest.main(module=None, argv=["suite", "discover", *argv], exit=False)
    if program.result.testsRun == 0:
        print("suite: discovery ran no test -- is the test file tracked (`git add`)? A check's copy of the tree holds "
              "only tracked files", file=sys.stderr)
        return NO_TESTS
    return 0 if program.result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
