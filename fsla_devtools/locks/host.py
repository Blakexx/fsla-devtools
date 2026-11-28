"""THE HOST'S QUIET LOCK AND ITS FILE LOCKS: no build beside a measurement, and one writer of a shared file.

**THE QUIET LOCK.** A measurement needs the host to itself: no compile, test shard or sanitizer competing for its CPU
while a number is read (fsla's docs/measurement.md, "no build runs beside a session"). `quiet()` is that exclusion and
nothing else -- one reader/writer lock in `host.lock_dir`: every build phase (the graph's front door), a CPU-only test
shard and a CPU-heavy command under this module's CLI hold it SHARED, any number at once; a measurement (a timing
session, its memory pass, a diff over a side on the device) holds it EXCLUSIVE, after the GPU lock. It counts nothing:
how much CPU and memory the builds take is the build's limit (`fsla_devtools.graph.build_limit`: each Bazel server's
`--local_resources`, and the machine's slice where `host.build_limit` is "machine"), never a pool of slots.

**THE LOCK ORDER IS THE GPU, THEN THE QUIET LOCK.** A measurement takes the GPU exclusive and then waits here for the
builds to finish; a holder of the GPU lock (a device test, the sanitizer) never also takes this lock -- the GPU lock
already keeps it apart from a measurement -- and a shared holder here never waits on the GPU, so the two orders never
cross.

**REENTRANT BY CONSTRUCTION**: a hold sets `FSLA_QUIET_HELD` in the process environment; a nested `quiet()` that finds
it set is a no-op, so an outer tool that holds the lock and starts an inner one that also takes it cannot deadlock on
itself (a session's entry workers, a CLI command that runs a tool). `host.locks_trace` prints every hold and release,
for every lock here and in `fsla_devtools.locks.gpu` alike.

**THE READER/WRITER PRIMITIVE** (`rw_lock`) is the GPU lock's too: one `{base}.rw` file locked shared or exclusive, and
one admission mutex `{base}.wq` held across an exclusive request's wait, because Linux's `flock()` gives a pending
exclusive request no priority over a fresh shared one -- without it a steady stream of builds would keep a measurement
waiting forever (found by `fsla_devtools.locks.gpu`'s own gate: a second shared holder walked past a pending exclusive
one).

**FILE LOCKS.** A handful of tools write ONE shared artifact from potentially-concurrent invocations (a ratify manifest,
a generated header, a workspace's Bazel server start): `file_lock(name)` is one named exclusive lock, short-held,
reentrant the same way.
"""
from __future__ import annotations

import contextlib
import fcntl
import os
import shutil
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path

from ..config import machine

QUIET_MARKER = "FSLA_QUIET_HELD"


def _lock_dir() -> Path:
    """`host.lock_dir`, made on first use: a test battery points it at a throwaway directory; host and containers share
    the real one."""
    path = Path(machine("host.lock_dir"))
    path.mkdir(parents=True, exist_ok=True)
    return path


def trace(msg: str) -> None:
    if machine("host.locks_trace"):
        print(f"[locks pid={os.getpid()}] {msg}", file=sys.stderr, flush=True)


def lower_priority(who: str) -> None:
    """A process lowers its own CPU and IO priority (`host.nice`); children it starts inherit both. A shared GPU holder
    and the CLI's command do; a measurement (an exclusive GPU holder, a timing session) never does."""
    if not machine("host.nice"):
        return
    with contextlib.suppress(OSError):
        os.nice(10)
    ionice = shutil.which("ionice")
    if ionice is None:
        print(f"[{who}] ionice not on PATH; CPU niceness only", flush=True)
        return
    subprocess.run([ionice, "-c", "3", "-p", str(os.getpid())], check=False, capture_output=True)


def _open(path: str) -> int:
    #: the lock directory is made on first use (a fresh boot's /tmp holds none)
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    return os.open(path, os.O_CREAT | os.O_RDWR, 0o666)


@contextmanager
def rw_lock(base: str, *, exclusive: bool):
    """`{base}.rw` held shared or exclusive for the block, admitted through `{base}.wq` (the module docstring): an
    exclusive request holds `wq` across its whole wait, so no new shared holder joins while it is outstanding; a shared
    request holds `wq` only for its own uncontended join."""
    wq = _open(f"{base}.wq")
    rw = _open(f"{base}.rw")
    try:
        fcntl.flock(wq, fcntl.LOCK_EX)
        try:
            fcntl.flock(rw, fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
        finally:
            fcntl.flock(wq, fcntl.LOCK_UN)
            os.close(wq)
        yield
    finally:
        fcntl.flock(rw, fcntl.LOCK_UN)
        os.close(rw)


@contextmanager
def quiet(*, exclusive: bool = False, label: str = "quiet"):
    """The quiet lock for the block: shared for a build or a CPU-heavy tool, exclusive for a measurement (the module
    docstring). Reentrant through `FSLA_QUIET_HELD`."""
    if QUIET_MARKER in os.environ:
        trace(f"reentrant quiet ({label}); an ancestor already holds it")
        yield
        return
    mode = "exclusive" if exclusive else "shared"
    trace(f"waiting for the quiet lock {mode} ({label}) ...")
    with rw_lock(str(_lock_dir() / "fsla_quiet"), exclusive=exclusive):
        trace(f"holding the quiet lock {mode} ({label})")
        os.environ[QUIET_MARKER] = str(os.getpid())
        try:
            yield
        finally:
            os.environ.pop(QUIET_MARKER, None)
            trace(f"released the quiet lock ({label})")


#: One marker per named file lock, so holding the manifest lock does not make
#: a nested acquire of the (unrelated) records-db lock a no-op -- only a
#: SECOND acquire of the SAME name is reentrant.
def _file_held_marker(name: str) -> str:
    return f"FSLA_FILE_LOCK_HELD_{name}"


@contextmanager
def file_lock(name: str, *, label: str | None = None):
    """One short-held EXCLUSIVE lock over a single named shared artifact.

    Not a counting resource -- this is mutual exclusion over ONE output (the records database, a ratify manifest, the
    generated selection header, a workspace's Bazel server start), so two concurrent writers of the same artifact
    serialize instead of interleaving their writes.
    """
    label = label or name
    marker = _file_held_marker(name)
    if marker in os.environ:
        trace(f"reentrant file_lock({name})")
        yield
        return
    path = _lock_dir() / f"fsla_file_lock_{name}.lock"
    fd = os.open(str(path), os.O_CREAT | os.O_RDWR, 0o666)
    try:
        trace(f"waiting for file_lock({name}) ...")
        fcntl.flock(fd, fcntl.LOCK_EX)
        trace(f"holding file_lock({name}) ({label})")
        os.environ[marker] = str(os.getpid())
        try:
            yield
        finally:
            os.environ.pop(marker, None)
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)
        trace(f"released file_lock({name})")


def _main(argv: list[str]) -> int:
    """`python -m fsla_devtools.locks.host [--exclusive] -- <command...>`

    A CPU-heavy command that is not a Bazel action (a census compile, a clang-tidy translation unit run by hand) as a
    build runs: under the quiet lock shared (`--exclusive`: alone, as a measurement), niced (`host.nice`), and, where
    `host.build_limit` is "machine", inside the build's slice (`fsla_devtools.graph.build_limit.in_slice`).
    """
    import argparse

    from ..graph import build_limit

    ap = argparse.ArgumentParser(prog="python -m fsla_devtools.locks.host")
    ap.add_argument("--exclusive", action="store_true")
    ap.add_argument("--label", default="cli")
    ap.add_argument("cmd", nargs=argparse.REMAINDER)
    a = ap.parse_args(argv)
    cmd = a.cmd[1:] if a.cmd[:1] == ["--"] else a.cmd
    if not cmd:
        print("usage: python -m fsla_devtools.locks.host [--exclusive] -- <command...>", file=sys.stderr)
        return 2
    with quiet(exclusive=a.exclusive, label=a.label):
        lower_priority("host")
        return subprocess.run(build_limit.in_slice(cmd)).returncode


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv[1:]))
