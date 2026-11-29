"""THE CLOCK LOCK (moved from fsla's `tools/clock_lock.py`): each step that needs a fixed clock locks it and unlocks it
itself, on every platform, through the machine's one counted lock (Blake, 2026-11-29), which the host agent holds
(`fsla_devtools.agent`, README.md#the-host-agent).

A GPU's boost governor moves the SM clock with power, and a kernel number is comparable
across runs only at one clock (fsla's `docs/internals/common/sm_clock.md`). How a clock is locked
is a fact about the HOST, so it is the agent's: one of its fixed backends (`nvidia-smi -lgc` as root on Linux, the
Windows host's elevated scheduled tasks under WSL), never a command a config names -- a card's clock its own under
nvidia-smi (`-i <uuid>` locks that card alone), the machine's one under WSL's tasks (their `-lgc` names no card).
A step asks for a level, or for the
card's default (the machine config's `clock.levels`); the agent locks it for the machine's first holder, joins a second
at the same level, and resets it when the last one out releases it -- or when the last holder's connection closes, so a
step that died holding never leaves the clock locked under the next. No host keeps its clock locked between steps.

The proof is the caller's: it reads the device's clock and judges the reading with `within`. A host whose agent offers
no clock lock runs UNLOCKED, which a caller states rather than assumes -- and so does a platform that holds the device
(`FSLA_GPU_LOCK_HELD=platform`) on a machine with no agent (Modal has none); on any other machine an agent that does
not answer fails the step.
"""
from __future__ import annotations

import contextlib
import os
from collections.abc import Iterator

from .. import agent

TOLERANCE = 0.01


def within(ghz: float | None, cfg: dict | None) -> bool:
    """whether a measured clock sits on the declared lock; an unlocked run is not judged."""
    return cfg is None or (ghz is not None and abs(ghz - cfg["ghz"]) <= TOLERANCE * cfg["ghz"])


def _connect() -> agent.Connection | None:
    from .gpu import HELD_MARKER

    try:
        return agent.connect()
    except agent.Absent as no:
        if os.environ.get(HELD_MARKER) == "platform":
            return None
        raise SystemExit(agent.absent_hint(str(no))) from None


#: this process's hold: a nested hold asks nothing again
_HELD: list[dict | None] = []


@contextlib.contextmanager
def held(mhz: int | None = None, card: str | None = None) -> Iterator[dict | None]:
    """The clock of `card` (its uuid; None: every card) locked for the block at `mhz`, or at the card's default:
    `{"mhz", "ghz"}`, the level the agent locked; None where this host's agent offers no clock lock, where nothing is
    held. A card's clock is its own where the agent's backend locks one card (nvidia-smi's `-i`), else the machine's
    (WSL's scheduled tasks), so the card named is the machine's clock there."""
    if _HELD:
        if mhz is not None and _HELD[-1] and mhz != _HELD[-1]["mhz"]:
            raise SystemExit(f"CLOCK: a nested hold asks {mhz} MHz under this process's hold at {_HELD[-1]['mhz']}")
        _HELD.append(_HELD[-1])
        try:
            yield _HELD[-1]
        finally:
            _HELD.pop()
        return
    conn = _connect()
    try:
        cfg = None
        if conn is not None and "lock_clock" in conn.offers():
            reply = conn.request("lock_clock", mhz=mhz,
                                 **({"card": card} if card is not None and conn.protocol >= 2 else {}))
            if not reply.get("ok"):
                raise SystemExit(f"CLOCK: the host agent refuses the lock: {reply.get('error')}")
            cfg = {"mhz": reply["mhz"], "ghz": reply["mhz"] / 1000.0}
        _HELD.append(cfg)
        try:
            yield cfg
        finally:
            _HELD.pop()
            if cfg is not None:
                conn.request("unlock_clock")
    finally:
        if conn is not None:
            conn.close()


__all__ = ["TOLERANCE", "held", "within"]
