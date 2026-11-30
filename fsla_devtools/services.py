"""THE MACHINE'S SERVICES START FROM ONE PIN (Blake, 2026-11-30: "machine services are started on demand"; one devtools
pin a machine): the router, the merge queue and the host agent each start on demand by what needs them, and each from
the machine config's pinned fsla-devtools commit, `host.router.devtools` -- its checkout under the build cache
(`devtools/<commit>`, fetched once and read-only by the front door stub's own `checkout`), never a worktree and never
the code of whichever checkout asked. `checkout` is the one resolver of it (the router's owner, `router.owner_checkout`,
is this checkout). Moving the machine's services to newer code is one machine config edit, which each takes up as
follows: the router at the next command (a front door's `ensure`: the pin is part of its restart digest, so it
restarts); the merge queue between landings (`stale`: a queue on other code exits once no lane is busy, never mid-push,
and starts the pin's); the host agent at its next start -- one already running from other code serves until its idle exit
(`host.agent_idle_secs`) or its retirement (`bazel --agent stop`), since an agent is replaced only where it lacks what a
client needs. Unset (a test's or a
scratch dev config), a service runs the code that starts it.
"""
from __future__ import annotations

from pathlib import Path

#: this checkout's root
ROOT = Path(__file__).resolve().parents[1]


def pinned() -> str | None:
    """The machine config's pinned fsla-devtools commit (`host.router.devtools`), or None."""
    from fsla_devtools import config

    return (config.machine("host.router") or {}).get("devtools") or None


def cached(commit: str) -> Path:
    """Where the commit's checkout lives: under the build cache (`<build_cache>/devtools/<commit>`)."""
    from fsla_devtools import config

    return Path(config.machine("host.build_cache")) / "devtools" / commit


def stale() -> bool:
    """Whether a pin is set and this process's code is not its checkout."""
    commit = pinned()
    return bool(commit) and cached(commit).resolve() != ROOT


def checkout(commit: str | None = None) -> Path | None:
    """The pinned commit's checkout (or `commit`'s), fetched where it is missing (the stub's `checkout`); this checkout
    where it is that one; None where the machine config pins none."""
    commit = commit or pinned()
    if not commit:
        return None
    if cached(commit).resolve() == ROOT:
        return ROOT
    from fsla_devtools.graph import router

    return Path(router._stub().checkout(commit, router.REMOTE))
