"""THE LANDING GATE, ONE ENTRY (Blake, 2026-11-30): the whole graph less what needs a device -- every target of the repository
built and every test run (`//...`) where the CPU workers serve its needs, run through the repository's
front door: no need set is served (`platforms:served` empty), so a target that declares a device need is
incompatible and skipped (it runs in a GPU session), and an unaffected target is a cache hit in the router's tiers.
THE QUEUE'S BAZEL SERVERS KEEP LESS (Blake, 2026-11-30): a queue worktree's server exits after 5 idle minutes (an
agent's keeps the machine's `host.server_idle_secs`), every command the queue runs there naming it, so none restarts
the server for another startup option; and the gate keeps no analysis state after it (`--nokeep_state_after_build`:
a lane's next gate analyses again, its actions still cache hits)

    python3 -m fsla_devtools.gate [--startup-arg=OPT]... [--bazel-arg=OPT]... [--verb test|build]

The local merge queue (`fsla_devtools.merge_queue`) imports `GATE` and `STARTUP`; each repository's CI runs this module
through the gate action (`.github/actions/gate`), adding only the options its own environment needs (its arch, its
candidate, the build event file). Standard library only: it runs before any environment exists."""
from __future__ import annotations

import argparse
import subprocess
import sys

STARTUP = ["--max_idle_secs=300"]
GATE = ["bazel", *STARTUP, "test", "--nokeep_state_after_build", "--noshow_progress", "--test_output=errors",
        "--lockfile_mode=error", "--keep_going", "--@fsla_devtools//platforms:served=", "--", "//..."]


def gate_command(extra: list[str] = (), startup: list[str] = (), verb: str = "test") -> list[str]:
    """`GATE` with the bazel options `extra` before its `--` and the startup options `startup` first. `verb="build"`
    is the same target set built and not tested (the nightly reproducibility build)."""
    command = [*GATE[:-2], *extra, *GATE[-2:]]
    if verb == "build":
        command.remove("--test_output=errors")
    command[len(STARTUP) + 1:len(STARTUP) + 2] = [verb]
    command[1:1] = startup
    return command


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--bazel-arg", action="append", default=[], help="a bazel option added before the targets (=OPT)")
    parser.add_argument("--startup-arg", action="append", default=[], help="a bazel startup option (=OPT)")
    parser.add_argument("--verb", choices=("test", "build"), default="test", help="build: the same targets, built")
    args = parser.parse_args(argv)
    return subprocess.run(gate_command(args.bazel_arg, args.startup_arg, args.verb), check=False).returncode


if __name__ == "__main__":
    sys.exit(main())
