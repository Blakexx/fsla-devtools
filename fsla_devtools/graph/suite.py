"""A UNITTEST SUITE THAT RAN NOTHING FAILS: `python3 -m fsla_devtools.graph.suite -s DIR [-p PATTERN]` is unittest's
discovery, its arguments as `unittest discover` takes them, failing (exit 5, as Python 3.12's unittest does) when it ran
no test. A check over the tree's tracked files sees only what git tracks, so a test file never `git add`ed is not in
its copy: discovery finds nothing there, and on the environment's Python 3.11 unittest calls that a pass."""
from __future__ import annotations

import hashlib
import os
import sys
import unittest
from pathlib import Path

#: the exit status of a run that found no test (Python 3.12's unittest's `_NO_TESTS_EXITCODE`)
NO_TESTS = 5


def shard_of(test_id: str, shards: int) -> int:
    """The shard a test belongs to: its module's name, hashed, so a new test file lands in a shard on its own."""
    module = test_id.split(".")[0] if "." in test_id else test_id
    return int(hashlib.sha256(module.encode()).hexdigest(), 16) % shards


def select(suite: unittest.TestSuite, index: int, shards: int) -> unittest.TestSuite:
    """The tests of `suite` that belong to shard `index` of `shards`, whole modules at a time."""
    chosen = unittest.TestSuite()
    for test in suite:
        if isinstance(test, unittest.TestSuite):
            chosen.addTests(select(test, index, shards))
        elif shard_of(test.id(), shards) == index:
            chosen.addTest(test)
    return chosen


def main(argv: list[str]) -> int:
    shards = int(os.environ.get("TEST_TOTAL_SHARDS", "1"))
    index = int(os.environ.get("TEST_SHARD_INDEX", "0"))
    status = os.environ.get("TEST_SHARD_STATUS_FILE")
    if status:
        Path(status).touch()
    if shards == 1:
        program = unittest.main(module=None, argv=["suite", "discover", *argv], exit=False)
        result = program.result
    else:
        discovered = unittest.TestLoader().discover(argv[argv.index("-s") + 1] if "-s" in argv else ".")
        if discovered.countTestCases() == 0:
            result = unittest.TestResult()
        else:
            result = unittest.TextTestRunner().run(select(discovered, index, shards))
            return 0 if result.wasSuccessful() else 1
    if result.testsRun == 0:
        print("suite: discovery ran no test -- is the test file tracked (`git add`)? A check's copy of the tree holds "
              "only tracked files", file=sys.stderr)
        return NO_TESTS
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
