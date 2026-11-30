"""Timing entry executors for the timing system's tests: fixed elapsed times, a time that names its process, a call
that reads whether its reset ran exactly once since the call before, a set-up that cannot run (everywhere, or past the
first process), and a clock reader."""
from __future__ import annotations

import os
import time

from fsla_devtools.timing import Timed


def fixed(cell, params) -> Timed:
    ms = params["ms"] * cell.tokens
    return Timed(call=lambda: ms, built={"ms": ms, "held": os.environ.get("FSLA_GPU_LOCK_HELD"), "pid": os.getpid()},
                 instrument="fixed")


def counted_reset(cell, params) -> Timed:
    """A call that reads the resets run since the set-up less the calls before it: 0 where a reset restored each call's
    change once and none ran before the first call, 1 where one also ran before the first, below 0 where none ran."""
    state = {"calls": 0, "resets": 0}

    def call() -> float:
        ms = float(state["resets"] - state["calls"])
        state["calls"] += 1
        return ms

    def reset() -> None:
        state["resets"] += 1
        if params.get("sleep_s"):
            time.sleep(params["sleep_s"])

    return Timed(call=call, built={}, instrument="fixed", reset=reset)


def pid(cell, params) -> Timed:
    """A call whose time is its process's id: the processes of a bundle, each told apart by its median."""
    return Timed(call=lambda: float(os.getpid()), built={}, instrument="fixed")


def biased(cell, params) -> Timed:
    """A call whose time depends on the process it runs in: the first process to build it on a cell is twice as fast as
    any other, a difference between processes the pooled time's spread holds."""
    try:
        with open(os.path.join(os.environ["FAKE_BIAS_DIR"], cell.name), "x"):
            ms = 1.0
    except FileExistsError:
        ms = 2.0
    return Timed(call=lambda: ms, built={"pid": os.getpid()}, instrument="fixed")


def breaks(cell, params) -> Timed:
    """An entry that builds and then fails a call: a domain failure the session records while the rest are timed."""
    def call() -> float:
        raise RuntimeError(f"{cell.name}: this launch cannot run here")

    return Timed(call=call, built={}, instrument="fixed")


def unbuilt(cell, params) -> Timed:
    raise LookupError(f"{cell.name}: this binary carries no kernel for it")


def once(cell, params) -> Timed:
    """An entry the first process to build it on a cell builds, and no other."""
    try:
        with open(os.path.join(os.environ["FAKE_BIAS_DIR"], "once-" + cell.name), "x"):
            pass
    except FileExistsError:
        raise LookupError(f"{cell.name}: built once already") from None
    return Timed(call=lambda: 1.0, built={}, instrument="fixed")


def probe(cell, params) -> Timed:
    """What a worker runs under: the locks its session holds (the markers it inherited) and its priority."""
    nice = os.nice(0)
    return Timed(call=lambda: 1.0, built={"gpu": os.environ.get("FSLA_GPU_LOCK_HELD"),
                                          "host": os.environ.get("FSLA_QUIET_HELD"), "nice": nice},
                 instrument="fixed")


def other_clock(cell, params) -> Timed:
    return Timed(call=lambda: 1.0, built={}, instrument="another")


def clock() -> float:
    return float(os.environ.get("FAKE_CLOCK_GHZ", "1.0"))
