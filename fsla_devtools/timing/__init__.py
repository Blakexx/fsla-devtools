"""THE TIMING SYSTEM: interleaved timing, as the session program a device action runs (`session`, over
`bazel/defs.bzl`'s `timing_entry` and `exported_entry` targets): a session, each entry's calls spread over the processes
of its bundle and pooled, and the memory pass.

An ENTRY EXECUTOR, in the bundle, is `executor(cell, params) -> Timed`: `call()` runs one launch and returns its host
and GPU milliseconds and its kernels' windows, by the stopwatch `instrument` names (`stopwatch.py`); `built` describes
what it built; `reset()`, when the launch changes
what the next call reads (a carried state, a decode step), restores ONLY WHAT A CALL CHANGED -- the bytes the launch
wrote back to what the first call saw, never a fresh draw, build or allocation of the rest -- untimed, run before every
call that follows a call (never before the first: the set-up is what the first call sees), its time the record's
`reset` share; `outside_allocator()` returns device bytes its framework's allocator does not see. Every call does the
same work on the same data. An entry that cannot set up (a kernel this binary lacks) or that fails a call is a DOMAIN
failure: recorded in the session with its error and dropped from it, the rest timed. A clock read off the lock, two
stopwatches in one session, a worker that dies, or a crash of the timing itself fails the run.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path


def interpreter(root: Path, venv: str) -> str:
    """A bundle's interpreter: `venv` is its environment's mark (`pyvenv.cfg`) by its path under `root` (an entry
    description's `bundle.venv`, a runfiles path), whose directory is the environment -- so a description names no
    machine path and the run finds the environment wherever it runs."""
    return str((root / venv).parent / "bin" / "python3")


@dataclass(frozen=True)
class Timed:
    call: Callable[[], tuple[float, float, list, list]]
    built: dict
    instrument: str
    reset: Callable[[], None] | None = None
    outside_allocator: Callable[[], int] | None = None


__all__ = ["Timed", "interpreter"]
