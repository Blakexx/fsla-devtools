"""THE CLOCK'S PROOF (the clock lock itself is the worker's: an action that needs a fixed SM clock declares
`gpu_clock_lock`, at its card's default level or the one its `gpu_clock_mhz` states, and its worker's entrypoint locks
the card's clock through the machine's host agent for the whole action -- fsla_devtools.graph.worker; Blake,
2026-11-29). The action is handed the level it was locked at (`FSLA_GPU_CLOCK_MHZ`, `locked`), and proves it: it reads
the device's clock and judges the reading with `within`. An action that declares no clock lock runs at the card's own
clocks (Blake, 2026-11-27: real-world performance is measured at the card's own clocks), which it records, never judges.
"""
from __future__ import annotations

import os

TOLERANCE = 0.01
#: the level the action's worker locked the clock at, MHz (fsla_devtools.agent.server's `hold`), absent where none
LOCKED = "FSLA_GPU_CLOCK_MHZ"


def locked() -> dict | None:
    """The clock the action's worker locked for it: `{"mhz", "ghz"}`, or None where it holds none."""
    mhz = os.environ.get(LOCKED, "")
    return {"mhz": int(mhz), "ghz": int(mhz) / 1000.0} if mhz.isdigit() else None


def within(ghz: float | None, cfg: dict | None) -> bool:
    """whether a measured clock sits on the declared lock; an unlocked run is not judged."""
    return cfg is None or (ghz is not None and abs(ghz - cfg["ghz"]) <= TOLERANCE * cfg["ghz"])


__all__ = ["LOCKED", "TOLERANCE", "locked", "within"]
