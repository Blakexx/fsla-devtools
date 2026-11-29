"""ONE gpu_lock() every GPU-touching tool takes ITSELF (moved from fsla's `tools/gpu_lock.py`; fsla's
docs/KERNEL_STANDARDS.md §14/§18, "why even have agents manage locks").

**BEFORE IT.** The GPU lock was half-and-half: the probe harness and fsla's `tools/sanitize_oracle.py` took the lock file
internally, but pytest and the bench harness relied on the CALLER wrapping the command in an EXTERNAL `flock` on the same
path. Two incidents came out of that split: a caller once wrapped a self-locking tool in such an external `flock` and
deadlocked 17 CPU-idle minutes (`flock` is held per open file description, so the wrapper's own lock blocks the wrapped
process's identical `fcntl.flock` call forever); and every brief had to restate the wrapping correctly by hand, a rule a
human has to remember rather than one a tool enforces.

**THE FIX.** Every GPU entry point calls `gpu_lock()` itself -- fsla's pytest session fixture, `tools/sanitize_oracle.py`
and `tools/compare.py`, and the measurement service. Nothing is invoked wrapped in an external `flock` again (fsla's
`tools/lint/lint_standards.py` finds the word if it comes back).

**REENTRANT BY CONSTRUCTION.** Acquiring the lock sets `FSLA_GPU_LOCK_HELD` in the process environment; a nested acquire
that finds the marker set is a no-op. `os.environ` is inherited by every subprocess a locked process spawns, so this
covers same-process re-entry (a fixture calling a helper that also locks) and the subprocess case (a tool locking once,
then launching `compute-sanitizer python -m pytest ...`, whose own fixture sees the marker and proceeds) -- a double
acquisition cannot deadlock by construction. A device test on a remote executor's platform starts with it set
(`platform`, its backend's environment: `//platforms:executor`): the platform's resources hold the device there, and a
lock of the box would serialize only what shares it. On this machine's platform the test takes the lock itself, in the
lock directory the hermetic sandbox mounts at its own path (fsla_devtools.graph.platforms.sandbox_lines).

**THE LOCK FILE.** `host.gpu_lock` in the dev config, default `/tmp/fsla-locks/fsla_gpu.lock`: in the lock directory,
one path on every machine, which a GPU-touching container's launcher mounts from its host at that same path, so a
container and the bare host serialize against the same lock. The lock is the files beside that path (`.wq`, `.rw`,
`.slotN`), never the path itself, so a binary with no `gpu_lock()` of its own runs under
`python -m fsla_devtools.locks.gpu [--shared] -- <command...>`, never a raw `flock`.

**TWO MODES (LOCKS brief, 2026-08-29).** Blake: "allow some controlled level of parallelism" -- MEASURED work needs the
device to itself, nothing else touching it while a number is read; CORRECTNESS work (the oracle, integration and CUDA
unit tiers, the sanitizer) only needs the device not to be mid-measurement, and two such runs interleaving corrupts
neither's answer. `mode="exclusive"` (default) holds the reader/writer file exclusively, so it also excludes every
shared holder. `mode="shared"` holds it shared plus one of `host.gpu_shared_slots` slot files, so that many correctness
runs proceed concurrently: the reader/writer lock of `fsla_devtools.locks.host` (`rw_lock`), plus a fixed pool.

**NO HOLDER RUNS ON A DEAD STEP'S CLOCK.** A holder resets the clock a clock lock's holder that died left locked
(`fsla_devtools.locks.clock.reset_orphaned`) before its block runs.

**A MEASUREMENT RUNS AT ITS OWN PRIORITY.** A shared holder lowers its own CPU and IO priority (`host.nice`), so a
correctness run yields to the host's other work; an exclusive holder never does: a measured process that host work can
preempt carries that work inside its samples.
"""
from __future__ import annotations

import contextlib
import fcntl
import os
import subprocess
import sys
import time

from ..config import machine
from . import clock, host

#: Set to this process's pid on acquire, cleared on release. Presence alone (not an
#: exact pid match) is what a nested acquire checks -- a marker inherited from an
#: ancestor process through `exec` still proves "an ancestor already holds this",
#: which is the case that matters (see module docstring's subprocess case).
HELD_MARKER = "FSLA_GPU_LOCK_HELD"


def _try_acquire(path: str):
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o666)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        return None
    return fd


@contextlib.contextmanager
def gpu_lock(path: str | None = None, *, mode: str = "exclusive"):
    """GPU access, held for the `with` block's duration.

    ONE reader/writer lock (`fsla_devtools.locks.host.rw_lock`: `{base}.rw`,
    admitted through `{base}.wq`, which closes the starvation gap plain
    `flock()` leaves -- a pending exclusive request has no priority over a
    fresh shared one, so a steady stream of shared acquirers could keep an
    exclusive one waiting forever; found by this file's own gate: a
    three-process repro where a second shared acquirer walked straight past a
    pending exclusive one) plus a `host.gpu_shared_slots`-sized counting pool
    that caps concurrent SHARED holders. `mode="exclusive"` holds `rw`
    exclusive, so no shared holder runs beside it; `mode="shared"` holds it
    shared and one slot file.

    Reentrant: if `FSLA_GPU_LOCK_HELD` is already set (this process or an ancestor
    already holds a `gpu_lock()`, in EITHER mode), this is a no-op context -- it
    neither opens nor waits on any lock file a second time.
    """
    if mode not in ("exclusive", "shared"):
        raise ValueError(f"gpu_lock: mode must be 'exclusive' or 'shared', got {mode!r}")
    if HELD_MARKER in os.environ:
        yield
        return
    base = path or machine("host.gpu_lock")
    slot_paths = [f"{base}.slot{i}" for i in range(machine("host.gpu_shared_slots"))]
    slot = None
    with host.rw_lock(base, exclusive=mode == "exclusive"):
        try:
            if mode == "shared":
                #: NEVER a hardcoded slot index here: which slot a given
                #: holder ends up with is a race, so waiting on slot 0
                #: specifically can wait on a slot nobody is about to free
                #: while a different one frees immediately (this module's own
                #: gate found it: releasing "the other" shared holder never
                #: unblocked a waiter pinned to slot 0). Poll the whole sweep
                #: instead -- any slot freeing is progress.
                while slot is None:
                    for candidate in slot_paths:
                        slot = _try_acquire(candidate)
                        if slot is not None:
                            break
                    if slot is None:
                        time.sleep(0.01)
            os.environ[HELD_MARKER] = str(os.getpid())
            #: no GPU work runs on a clock a dead step left locked (fsla_devtools.locks.clock)
            clock.reset_orphaned()
            if mode == "shared":
                host.lower_priority("gpu_lock")
            try:
                yield
            finally:
                os.environ.pop(HELD_MARKER, None)
        finally:
            if slot is not None:
                fcntl.flock(slot, fcntl.LOCK_UN)
                os.close(slot)


def _main(argv: list[str]) -> int:
    """`python -m fsla_devtools.locks.gpu [--shared] -- <command...>`

    A command under the GPU lock: the form for a binary with no `gpu_lock()` of its own (`cuda-gdb`, `ncu` run by
    hand). Exclusive unless `--shared`; the command and its children see the lock held, so an fsla entry point inside
    it opens nothing.
    """
    import argparse

    ap = argparse.ArgumentParser(prog="python -m fsla_devtools.locks.gpu")
    ap.add_argument("--shared", action="store_true")
    ap.add_argument("cmd", nargs=argparse.REMAINDER)
    a = ap.parse_args(argv)
    cmd = a.cmd[1:] if a.cmd[:1] == ["--"] else a.cmd
    if not cmd:
        print("usage: python -m fsla_devtools.locks.gpu [--shared] -- <command...>", file=sys.stderr)
        return 2
    with gpu_lock(mode="shared" if a.shared else "exclusive"):
        return subprocess.run(cmd).returncode


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv[1:]))
