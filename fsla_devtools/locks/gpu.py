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
lock of the box would serialize only what shares it. On this machine's platform the test takes the lock itself, through the
host agent's directory the hermetic sandbox mounts at its own path (fsla_devtools.graph.platforms.sandbox_lines).

**THE HOST AGENT HOLDS IT** (Blake, 2026-11-29; `fsla_devtools.agent`, README.md#the-host-agent): the lock is a
request to the machine's one agent over its socket (`host.agent_dir`), held for as long as the holder's connection is
open, so a holder that dies releases it with its connection, and a sandboxed device test reaches it through the one
mount of the agent's directory, never a lock directory. A shared holder, a step that is not the quiet one, also holds
the quiet lock shared, after the GPU on the same connection (`fsla_devtools.locks.host`: the quiet step exclusive, every
other step shared). A binary with no `gpu_lock()` of its own runs under
`python -m fsla_devtools.locks.gpu [--shared] -- <command...>`, never a raw `flock`.

**ONE A CARD (T138; the agent's protocol 2).** The lock is keyed by the card's uuid (nvidia-smi's `GPU-...`): a holder
names its card (`card=`, `--card`), so an exclusive step on one card of a desk holds back nothing on another, and a
pending exclusive request holds back new shared ones on its card alone. A desk card's step names its card
(fsla_devtools.graph.router.desk_gpu_action: `--card <uuid>`), a timing session the one card its process sees
(`visible_card`: CUDA_VISIBLE_DEVICES naming one uuid). A holder that names no card -- every caller before the lock had
cards, an fsla tool, a process that sees every card -- holds every card's lock at once, the whole machine's: today's
meaning, so an older client and a call naming nothing keep it. An agent an older checkout started (protocol 1) takes every
request as the whole machine's.

**TWO MODES (LOCKS brief, 2026-08-29).** Blake: "allow some controlled level of parallelism" -- MEASURED work needs the
device to itself, nothing else touching it while a number is read; CORRECTNESS work (the oracle, integration and CUDA
unit tiers, the sanitizer) only needs the device not to be mid-measurement, and two such runs interleaving corrupts
neither's answer. `mode="exclusive"` (default) excludes every other holder; `mode="shared"` admits up to
`host.gpu_shared_slots` correctness runs at once. A pending exclusive request holds back every new shared one (the
gap plain `flock()` left, which this lock's gate found: a second shared acquirer walked past a pending exclusive one),
so a stream of correctness runs never starves a measurement.

**NO HOLDER RUNS ON A DEAD STEP'S CLOCK.** The agent resets a clock whose last holder's connection closed holding it at
once (`fsla_devtools.locks.clock`), so no check is left to a GPU holder.

**A MEASUREMENT RUNS AT ITS OWN PRIORITY.** A shared holder lowers its own CPU and IO priority (`host.nice`), so a
correctness run yields to the host's other work; an exclusive holder never does: a measured process that host work can
preempt carries that work inside its samples.
"""
from __future__ import annotations

import contextlib
import os
import subprocess
import sys

from .. import agent
from . import host

#: Set to this process's pid on acquire, cleared on release. Presence alone (not an
#: exact pid match) is what a nested acquire checks -- a marker inherited from an
#: ancestor process through `exec` still proves "an ancestor already holds this",
#: which is the case that matters (see module docstring's subprocess case).
HELD_MARKER = "FSLA_GPU_LOCK_HELD"


def visible_card() -> str | None:
    """The one card this process sees, by uuid, where CUDA_VISIBLE_DEVICES names exactly one by its uuid (a desk card's
    step: fsla_devtools.graph.router.desk_gpu_action); None else -- the process may touch any card, so its lock is every
    card's."""
    seen = [d.strip() for d in os.environ.get("CUDA_VISIBLE_DEVICES", "").split(",") if d.strip()]
    return seen[0] if len(seen) == 1 and seen[0].startswith("GPU-") else None


@contextlib.contextmanager
def gpu_lock(*, mode: str = "exclusive", card: str | None = None):
    """GPU access, held for the `with` block's duration: the host agent's GPU lock in `mode` (the module docstring) of
    `card` (its uuid; None: every card, the whole machine), held by this block's own connection to it -- shared, with
    the quiet lock shared after it on the same connection (a step that is not the quiet one: `fsla_devtools.locks.host`),
    unless the process already holds that.

    Reentrant: if `FSLA_GPU_LOCK_HELD` is already set (this process or an ancestor already holds a `gpu_lock()`, in
    EITHER mode, or the platform holds the device: `platform`), this is a no-op context -- it asks the agent nothing.
    """
    if mode not in ("exclusive", "shared"):
        raise ValueError(f"gpu_lock: mode must be 'exclusive' or 'shared', got {mode!r}")
    if HELD_MARKER in os.environ:
        yield
        return
    with agent.session() as conn:
        what = f"the GPU lock {mode} of " + (card or "every card")
        host.trace(f"waiting for {what} ...")
        #: an agent an older checkout started (protocol 1) knows no card: its lock is the whole machine's
        conn.call("gpu_lock", mode=mode, **({"card": card} if card is not None and conn.protocol >= 2 else {}))
        host.trace(f"holding {what}")
        os.environ[HELD_MARKER] = str(os.getpid())
        quiet = (host.held_on(conn, "shared", "gpu_lock shared")
                 if mode == "shared" and host.QUIET_MARKER not in os.environ else contextlib.nullcontext())
        if mode == "shared":
            host.lower_priority("gpu_lock")
        try:
            with quiet:
                yield
        finally:
            os.environ.pop(HELD_MARKER, None)
            host.trace("released the GPU lock")


def _main(argv: list[str]) -> int:
    """`python -m fsla_devtools.locks.gpu [--shared|--exclusive] [--card UUID] [--step] [--label L] -- <command...>`

    A command under the GPU lock: the form for a binary with no `gpu_lock()` of its own (`cuda-gdb`, `ncu` run by
    hand). Exclusive unless `--shared`; of the card `--card` names (its uuid), else of every card (the whole machine);
    the command and its children see the lock held, so an fsla entry point inside it opens nothing. `--step`: a
    router's step on a desk card (fsla_devtools.graph.router.desk_gpu_action, which names its card), which is never the
    quiet one, so it holds the quiet lock shared after the GPU in either mode (every step but the quiet one
    holds it shared), and lowers no priority of its own beyond the shared holder's.
    """
    import argparse

    ap = argparse.ArgumentParser(prog="python -m fsla_devtools.locks.gpu")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--shared", action="store_true")
    mode.add_argument("--exclusive", action="store_true")
    ap.add_argument("--card", help="the card's uuid (GPU-...); none: every card, the whole machine")
    ap.add_argument("--step", action="store_true")
    ap.add_argument("--label", default="cli")
    ap.add_argument("cmd", nargs=argparse.REMAINDER)
    a = ap.parse_args(argv)
    cmd = a.cmd[1:] if a.cmd[:1] == ["--"] else a.cmd
    if not cmd:
        print("usage: python -m fsla_devtools.locks.gpu [--shared|--exclusive] [--card UUID] [--step] -- <command...>",
              file=sys.stderr)
        return 2
    #: by hand, outside the front door: the agent started where none answers
    agent.ensure().close()
    with gpu_lock(mode="shared" if a.shared else "exclusive", card=a.card):
        quiet = host.quiet(label=f"{a.label} (a step on the GPU)") if a.step else contextlib.nullcontext()
        with quiet:
            host.trace(f"running {a.label}")
            return subprocess.run(cmd).returncode


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv[1:]))
