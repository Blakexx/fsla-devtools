"""THE HOST'S QUIET LOCK AND ITS FILE LOCKS: no build beside a measurement, and one writer of a shared file.

**THE QUIET LOCK.** A measurement needs the host to itself: no compile, test shard or sanitizer competing for its CPU
while a number is read (fsla's docs/measurement.md, "no build runs beside a session"). `quiet()` is that exclusion and
nothing else -- the host agent's quiet lock (`fsla_devtools.agent`; Blake, 2026-11-29: one agent serves every lock),
held by the holder's own connection to it, so a holder that dies releases it with its connection: every build phase
(the graph's front door), a CPU tier's shard and a CPU-heavy command under this module's CLI hold it SHARED, any number
at once; the quiet step, a measurement (a timing session, its memory pass, a diff over a side on the device), holds it
EXCLUSIVE, after the GPU lock, and while its request waits no new shared holder joins, so a stream of builds never
starves it. It counts nothing: how much CPU and memory the builds take is the build's limit
(`fsla_devtools.graph.build_limit`: each Bazel server's `--local_resources`, and the machine's slice where
`host.build_limit` is "machine"), never a pool of slots. A sandboxed CPU tier reaches the agent through the one mount of
its directory (`host.agent_dir`), never a lock directory; an action on an executor, which shares no host with a
measurement here, finds no agent's directory and holds nothing (`_on_an_executor`).

**EVERY STEP BUT THE QUIET ONE HOLDS IT SHARED** (Blake, 2026-11-29: a quiet host is a declared need, the quiet step
exclusive, every other step shared): a shared GPU holder (a device test, the sanitizer) holds it too, taken after the GPU
on the same connection (`fsla_devtools.locks.gpu`). **THE LOCK ORDER IS THE GPU, THEN THE QUIET LOCK**: a measurement
takes the GPU exclusive and then waits here for the builds to finish, a device test the GPU shared and then this lock
shared, and a holder here never then waits on the GPU, so the two orders never cross.

**REENTRANT BY CONSTRUCTION**: a hold sets `FSLA_QUIET_HELD` in the process environment; a nested `quiet()` that finds
it set is a no-op, so an outer tool that holds the lock and starts an inner one that also takes it cannot deadlock on
itself (a session's entry workers, a CLI command that runs a tool). `host.locks_trace` prints every hold and release,
for every lock here and in `fsla_devtools.locks.gpu` alike.

**FILE LOCKS.** A handful of the machine's own tools write ONE shared file of the machine from potentially-concurrent
invocations (the router's and a GPU box's state, the worktree census, a workspace's Bazel server start):
`file_lock(name)` is one named exclusive lock in `host.lock_dir`, short-held, reentrant the same way. They are the
host's tools' and never a sandboxed action's: no sandbox mounts the lock directory.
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

from .. import agent
from ..config import machine

QUIET_MARKER = "FSLA_QUIET_HELD"


def _lock_dir() -> Path:
    """`host.lock_dir`, the file locks' (`file_lock`), made on first use: a test battery points it at a throwaway
    directory."""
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


def _on_an_executor() -> bool:
    """Whether this is a test action on an executor: Bazel's test environment (`TEST_TMPDIR`) and no host agent's
    directory, which this machine's sandbox mounts into every action and an executor's has none of. An executor shares
    its host with no measurement of this machine (a box's runs one action at a time), so its shard holds nothing."""
    return "TEST_TMPDIR" in os.environ and not agent.directory().is_dir()


@contextmanager
def quiet(*, exclusive: bool = False, label: str = "quiet"):
    """The quiet lock for the block, the host agent's: shared for a build or a CPU-heavy tool, exclusive for a
    measurement (the module docstring), held by this block's own connection. Reentrant through `FSLA_QUIET_HELD`."""
    if QUIET_MARKER in os.environ:
        trace(f"reentrant quiet ({label}); an ancestor already holds it")
        yield
        return
    mode = "exclusive" if exclusive else "shared"
    if _on_an_executor():
        trace(f"no host agent's directory ({agent.directory()}): a test on an executor, the quiet lock not held ({label})")
        yield
        return
    with agent.session() as conn, held_on(conn, mode, label):
        yield


@contextmanager
def held_on(conn: agent.Connection, mode: str, label: str):
    """The quiet lock in `mode` for the block on the connection `conn` (one of the caller's: a GPU holder's own), its
    marker set; released with the block, or with the connection."""
    if "quiet_lock" not in conn.offers():
        raise SystemExit(f"host agent at {agent.socket_path()} (pid {conn.hello.get('pid')}) offers no quiet_lock: an "
                         "older checkout started it; any bazel command of this checkout replaces it once nothing is "
                         "held of it (`bazel --agent start`)")
    trace(f"waiting for the quiet lock {mode} ({label}) ...")
    conn.call("quiet_lock", mode=mode)
    trace(f"holding the quiet lock {mode} ({label})")
    os.environ[QUIET_MARKER] = str(os.getpid())
    try:
        yield
    finally:
        os.environ.pop(QUIET_MARKER, None)
        #: an agent gone with the connection holds nothing of it
        with contextlib.suppress(OSError, SystemExit):
            conn.request("quiet_unlock")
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
    #: by hand, outside the front door: the agent started where none answers
    agent.ensure().close()
    with quiet(exclusive=a.exclusive, label=a.label):
        lower_priority("host")
        return subprocess.run(build_limit.in_slice(cmd)).returncode


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv[1:]))
