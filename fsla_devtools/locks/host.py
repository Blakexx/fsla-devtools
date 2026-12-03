"""THE HOST'S QUIET LOCK AND ITS FILE LOCKS: no other step beside a quiet one, and one writer of a shared file.

**THE QUIET LOCK.** A measurement that declares `host_quiet` needs its machine to itself: no compile, test shard or
other step of ours competing for its CPU while a number is read. The lock is the host agent's (`fsla_devtools.agent`),
held by the holder's own connection, so a holder that dies releases it with its connection; EVERY ACTION'S WORKER takes
it (Blake, 2026-11-29: locks are per machine, and every worker takes, on its own machine, every lock its action needs:
fsla_devtools.graph.worker) -- shared for every action, exclusive under `host_quiet`, and while an exclusive request
waits no new shared holder joins, so a stream of steps never starves it. `quiet()` here is the one other holder: a
CPU-heavy command run by hand (a census compile, a clang-tidy translation unit), through this module's CLI, shared as an
action is. It counts nothing: how much CPU and memory the builds take is the build's limit
(`fsla_devtools.graph.build_limit`), never a pool of slots.

**THE LOCK ORDER IS THE GPU, THE QUIET LOCK, THEN THE CLOCK** (the worker's `fsla-host-agent hold`), so two orders never
cross.

**REENTRANT BY CONSTRUCTION**: a hold sets `FSLA_QUIET_HELD` in the process environment; a nested `quiet()` that finds
it set is a no-op. `agent.locks_trace` prints every hold and release.

**FILE LOCKS.** A handful of the machine's own tools write ONE shared file of the machine from potentially-concurrent
invocations (the router's and a GPU box's state, the worktree census, a workspace's Bazel server start):
`file_lock(name)` is one named exclusive lock, the host agent's too (`file_lock {name}`), held by the holder's
connection, short-held, reentrant the same way; it starts the agent where none answers, since a tool that takes one
may run before any Bazel command (`bazel --worktree`, `bazel --gpu`).
"""
from __future__ import annotations

import contextlib
import os
import shutil
import subprocess
import sys
from contextlib import contextmanager

from .. import agent
from ..config import machine

QUIET_MARKER = "FSLA_QUIET_HELD"


def trace(msg: str) -> None:
    if machine("agent.locks_trace"):
        print(f"[locks pid={os.getpid()}] {msg}", file=sys.stderr, flush=True)


def lower_priority(who: str) -> None:
    """A process lowers its own CPU and IO priority (`agent.nice`); children it starts inherit both. The CLI's command
    does."""
    if not machine("agent.nice"):
        return
    with contextlib.suppress(OSError):
        os.nice(10)
    ionice = shutil.which("ionice")
    if ionice is None:
        print(f"[{who}] ionice not on PATH; CPU niceness only", flush=True)
        return
    subprocess.run([ionice, "-c", "3", "-p", str(os.getpid())], check=False, capture_output=True)


@contextmanager
def quiet(*, exclusive: bool = False, label: str = "quiet"):
    """The quiet lock for the block, the host agent's: shared for a CPU-heavy command run by hand, exclusive for one
    that needs the machine to itself (the module docstring), held by this block's own connection. Reentrant through
    `FSLA_QUIET_HELD`."""
    if QUIET_MARKER in os.environ:
        trace(f"reentrant quiet ({label}); an ancestor already holds it")
        yield
        return
    mode = "exclusive" if exclusive else "shared"
    with agent.session() as conn, held_on(conn, mode, label):
        yield


@contextmanager
def held_on(conn: agent.Connection, mode: str, label: str):
    """The quiet lock in `mode` for the block on the connection `conn`, its marker set; released with the block, or with
    the connection."""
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
    """One short-held EXCLUSIVE lock over a single named shared artifact: the host agent's named file lock `name`, held
    by this block's own connection, the agent started where none answers.

    Not a counting resource -- this is mutual exclusion over ONE output (the router's state, a GPU box's, the worktree
    census, a workspace's Bazel server start), so two concurrent writers of the same artifact serialize instead of
    interleaving their writes.
    """
    label = label or name
    marker = _file_held_marker(name)
    if marker in os.environ:
        trace(f"reentrant file_lock({name})")
        yield
        return
    conn = agent.ensure()
    try:
        trace(f"waiting for file_lock({name}) ...")
        conn.call("file_lock", name=name)
        trace(f"holding file_lock({name}) ({label})")
        os.environ[marker] = str(os.getpid())
        try:
            yield
        finally:
            os.environ.pop(marker, None)
    finally:
        conn.close()
        trace(f"released file_lock({name})")


def _main(argv: list[str]) -> int:
    """`python -m fsla_devtools.locks.host [--exclusive] -- <command...>`

    A CPU-heavy command that is not a Bazel action (a census compile, a clang-tidy translation unit run by hand) as an
    action runs: under the quiet lock shared (`--exclusive`: alone, as a quiet step), niced (`agent.nice`), and, where
    `machine.build_limit` is "machine", inside the build's slice (`fsla_devtools.graph.build_limit.in_slice`).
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
