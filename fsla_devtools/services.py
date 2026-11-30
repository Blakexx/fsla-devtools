"""THE MACHINE'S SERVICES START FROM ONE PIN (Blake, 2026-11-30: "machine services are started on demand"; one devtools
pin a machine): the router, the merge queue and the host agent each start on demand by what needs them, and each from
the machine config's pinned fsla-devtools commit, `host.router.devtools` -- its checkout under the build cache
(`devtools/<commit>`, fetched once and read-only by the front door stub's own `checkout`), never a worktree and never
the code of whichever checkout asked. Moving the machine's services to newer code is one machine config edit; a service
running other code than the pin's takes the pin's at its next quiet moment (the merge queue: between landings, never
mid-push; the host agent: when nothing is held of it). Unset (a test's or a scratch dev config), a service runs the code
that starts it.
"""
from __future__ import annotations

import re
from pathlib import Path

#: this checkout's root
ROOT = Path(__file__).resolve().parents[1]
_COMMIT = re.compile(r"[0-9a-f]{40}")


def pinned() -> str | None:
    """The machine config's pinned fsla-devtools commit (`host.router.devtools`), or None."""
    from fsla_devtools import config

    return (config.machine("host.router") or {}).get("devtools") or None


def running(root: Path = ROOT) -> str | None:
    """The commit a checkout under the build cache is (its directory's name), or None for any other checkout."""
    return root.name if _COMMIT.fullmatch(root.name) and root.parent.name == "devtools" else None


def checkout() -> Path | None:
    """The pinned commit's checkout, fetched where it is missing; None where the machine config pins none."""
    commit = pinned()
    if not commit:
        return None
    if running() == commit:
        return ROOT
    from fsla_devtools.graph import router

    return Path(router._stub().checkout(commit, router.REMOTE))


def stale() -> bool:
    """Whether this process's code is not the pinned commit's (a pin is set and this checkout is another)."""
    commit = pinned()
    return bool(commit) and running() != commit
