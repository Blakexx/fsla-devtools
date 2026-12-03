"""THE PLACEMENT: which executor runs a step, CPU or GPU, decided by the router at dispatch (Blake, 2026-11-29: placement
lives in the router, not Bazel; every executor is a provider offering the platforms it runs, and the router places every
step, CPU and GPU, by the same total cost). Bazel sees one execution platform per need set and never a provider
(fsla_devtools.graph.platforms), so a result is one cache entry whichever executor ran it; the router's platform router
sends each action of a placed route to the scheduler its placer chooses (our NativeLink fork's placed routes, `place`),
and the placer is this module, served by the router's supervisor on a Unix socket (`serve`, `SOCKET`).

THE EXECUTORS (`router.placed`): the desk, where it runs steps (`router.desk_runs`), ITS ONE WORKER (Blake, 2026-12-02:
all its cores, one memory part, every card offered; GPU actions serialize per card by the GPU lock and CPU actions
share by the per-action memory accounting) -- CPU work at 0 in its slots, and GPU work a card of it serves
(`router.desk_gpus`; 2026-11-29: under the router the desk is one more provider) at 0, always warm, each card's queue
its own steps under the host agent's GPU lock of that card: the lock's shared holders, every one asked by a step whose
platform grants `gpu_exclusive`, the step queued on the serving card that frees first (the worker's entrypoint takes
the first whose lock grants it); BuildBuddy (CPU at its plan's price, `router.PLAN`: 0
by default, under its transfer cap); each provider's box (its GPU platforms, and CPU work where its entry serves Bazel's
host platform, only on a box already up). Bazel's host platform's actions are THE CPU ROUTE's, placed among every
executor running them; a GPU platform's among the desk (refused where no card of it serves a need, naming why:
`router.card_serves`; a test's XML spawn, `boxes.XML_PROGRAM`, needs no GPU and is CPU work there) and the providers
serving it.

THE RULE, for each step the router asks about (`Placer.place`):
1. THE FILTER: an executor runs the step's kind of work (CPU work, or its GPU needs: its route lists it) and the step's
   needs, each a lock its machine's host agent offers (Blake, 2026-11-29: locks are per machine, offered per provider
   through its platforms -- a quiet host, `QUIET`, on the desk and a box, never BuildBuddy's shared hosts; a
   clock lock where the machine's agent offers one); a desk worker HAS ROOM FOR ITS MEMORY (Blake, 2026-12-02: actions
   declare a memory need the router places on and the worker enforces): the step's `EstimatedMemory`
   (fsla_devtools.needs.MEMORY; a test's XML spawn, and a step stating none, the worker's slot's share) at most the
   worker's whole part of the machine's memory budget (`memory_mb`, fsla_devtools.graph.build_limit.split) -- the
   worker's entrypoint refuses one larger, and holds the rest against that part, so one that does not fit beside the
   others waits; a box FITS THE STEP'S
   EXPECTED RUN (below; T140) -- the step, after its start and its queue, ends before the box's end less
   `boxes.END_MARGIN_SECS`: a warm box's absolute end (its start plus its `minutes`, the watchdog's cap: the idle hold
   is the lease, the cap the absolute maximum), a fresh one's `minutes` -- and a warm box ending too soon is replaced by
   a fresh one only while no step runs on it (destroyed first: a stopped box resumes with its own end). ITS TIMEOUT
   IS THE KILL BOUND: a step whose timeout runs past the box's end (`Option.cut_at`) is placed there all the same and
   killed at that end like any step past its deadline (the box's
   entrypoint, `boxes.DEADLINE`: a timeout, its result, never placed again), and the placer records that it was (`done`:
   `cut_at_box_end` in its log, the run kept as a bound, never a sample: `History.expected`). The box HAS BUDGET -- the
   step's worst case (its timeout at the booked price, plus a start where none is warm), with every step already placed
   on it, within the provider's spend book ceiling, its calendar month's cap and its start's own cap (`limits`); it is
   HEALTHY -- its key file present, no start of it failed in the last `FAULT_SECS` unless its box is warm since (a later
   start brought its worker up: a start that stopped at an unprepared image, then `bazel --gpu prepare` and a start by
   hand), and a tier it reads up (the fork's survey: a provider whose executors or tiers are down is absent from
   placement).
2. THE COST of each left (Blake, 2026-11-29: "we are always billing for my time rate, and then sometimes billing the
   providers rate, and just pick the smallest"): the time value (`router.gpu_time_value_dph`, dollars an hour of waiting,
   a placeholder the developer sets; one command's by `--gpu_urgency`, `TIME_VALUE_HEADER`) times the expected time to
   the result -- the queue's wait (until the slots the step asks free on that executor, and on a desk worker its memory
   too -- counted like slots, in `MEMORY_UNIT_MB` units of the worker's part -- by the expected ends of the
   steps placed on it: 0 where they are free; a step placed and not ended past its expected end still holds its slots,
   queued again behind the others for its expected run (`overdue_ends`); a quiet step asks all of them, so its wait is
   the executor's drain, and it holds the executor full while it runs), the start's wait (0 on a warm worker, else the
   median of its cold starts' waits: asked to first step), THE DATA MOVEMENT (the inputs none of the executor's reads
   holds, which the presence rule copies before the step goes there: their bytes at `cache_reach.copy_rate`) and the
   expected run (the step's
   recorded durations' median, else for CPU work the recent CPU steps' median of its program on that executor (a test's
   `test-setup.sh`, a compile's `gcc`: `program_class`), else of every program there, else its own runs on any, else
   every executor's recent CPU steps, and for GPU
   work the recent GPU steps' median (`GPU_CLASS`, never past its timeout), else its timeout, the default only with no
   run recorded) -- plus THE MONEY, MARGINAL: the desk 0; BuildBuddy its
   plan's price of the run and of the copy's transfer; a warm box only the time the step extends its life -- its idle
   end after the step (the step's expected end plus its idle hold) less its idle end before it (its steps' expected
   ends, or its last activity, plus its idle hold, never before now), each within its cap -- at its price, a cold one
   its start's billed part (billing begins to first step) and the run (`price`, the provider's source of truth, cached a
   day; 0 while monthly credits cover the step's worst case, the list price after). The smallest wins; ties go to the
   routes' order (the desk, BuildBuddy, then the machine config's). A provider that must start is started
   on demand (`bazel --gpu start`, detached), for a GPU step alone: CPU work goes to a box already up.
3. NOTHING LEFT: the router refuses the step at dispatch, naming each executor's reason.

THE RUNAWAY GUARDS (Blake asked how spend is bounded): the budget filter above; at most `MAX_RETRIES` retries of one
step across executors, each booked in the provider's book (`retries`), and only for an attempt that ended without a
result (a lost worker, a box that never came: the fork's placed routes) -- a non-zero exit is a result, never retried --
and a step whose last `MAX_RETRIES` + 1 attempts, over every operation Bazel sent of it, ended without a result is
refused for `STEP_FAULT_SECS` (`_faulting`), so Bazel's own resubmissions multiply nothing;
every start's own guards (fsla_devtools.graph.gpu: the book's refusal, the watchdog, the box's own idle guard and
`shutdown -h` at its cap); a test's XML spawn, with no timeout of its own, run under `boxes.XML_SECS` by an executor's
entrypoint; and each provider's book reconciled daily against its billed total where its API gives one (`refresh`).

FAST ENOUGH FOR EVERY ACTION (the budget, workflows/c7074ef4/placement-all-progress.md): the placer reads no file on
the dispatch path that has not changed (`_Cached`: the books and the boxes' states by their mtimes, the key files' rows
for `KEY_SECS`), keeps the steps' durations in memory (`History`, written at most every `HISTORY_WRITE_SECS`) and the
idle holds for `HOLD_SECS`.
"""
from __future__ import annotations

import bisect
import contextlib
import itertools
import json
import os
import socketserver
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from fsla_devtools import config
from fsla_devtools.agent import server as _server

#: a step's timeout where the router gives none: a test's is REAPI's Action.timeout; a device action's its exec property
#: `action_timeout_s` (fsla_devtools.graph.router.TIMEOUT: Bazel 9.3.1 drops a build action's timeout requirement)
DEFAULT_STEP_SECS = 3600
#: a timeout past this many seconds (thirty days) is no timeout at all
MAX_GIVEN_SECS = 30 * 86400
#: the router's retries of one step across providers (the fork's `placer.max_retries`)
MAX_RETRIES = 2
#: the client header that sets one command's time value (the front door's `--gpu_urgency`), dollars an hour
TIME_VALUE_HEADER = "x-fsla-time-value"
#: the client header naming the command itself (an id the front door makes): the start a step makes on demand is logged
#: with it (`Placer.place`'s "start"), and the front door prints it on the command's own output (`Announcer`)
COMMAND_HEADER = "x-fsla-command"
#: the command a box started on demand is named for where its step carried no command id
ROUTER_COMMAND = "router"
#: the client header naming the command's front door process (its pid), for the router's log of the actions it places
PID_HEADER = "x-fsla-pid"
#: the client header carrying the command's own idle hold, seconds (`--gpu_idle_hold=<minutes>`; 0: end its box as soon
#: as its steps finish): how long a box its steps ran on stays after its last step. The router holds a box for the
#: longest any recent command asked (`boxlog.asked_hold`), else the default (`boxes.hold`)
IDLE_HOLD_HEADER = "x-fsla-idle-hold"
#: the headers the router hands the placer (the fork's `placer.headers`)
HEADERS = (TIME_VALUE_HEADER, COMMAND_HEADER, PID_HEADER, IDLE_HOLD_HEADER)
#: `--gpu_urgency`'s words: `batch`, the cheapest money alone
URGENCIES = {"batch": 0.0}
#: a step's recorded durations kept, the median of which is its expected run
HISTORY = 5
#: A RUN KILLED AT ITS BOX'S END (T140) bounds the step's run from below: its expected run is at least this many times
#: the longest such run kept (never past its timeout), so the next placement asks a box of more life than it had
CUT_GROWTH = 2.0
#: a provider whose start failed is not placed on for this long
FAULT_SECS = 600
#: A STEP THAT KEEPS FAULTING IS REFUSED (GPU session 4: each faulted action placed ~18 times in ~10 s -- the fork's
#: MAX_RETRIES held for each operation, and Bazel sent the action again as a new operation, six times): a step whose
#: last `MAX_RETRIES` + 1 attempts, across every operation of it, ended without a result within `STEP_FAULT_SECS` is
#: refused at placement, naming the last fault, until that window passes since its last fault
STEP_FAULT_SECS = 600
#: THE PRESENCE RULE'S REFUSAL IS NO FAULT (the BuildBuddy blip, 2026-11-29): the router refusing a step whose inputs
#: are in no store that is up (the fork's platform_router_reach) says where the inputs are, not that the step or its
#: executor faults; the client is told FAILED_PRECONDITION naming each missing input, uploads them again and retries
#: (Bazel's own retrier, with its backoff), so the refusal never counts toward `STEP_FAULT_SECS`'s cap
NO_STORE_UP = "are in no store that is up"
#: how long a price, the month's credits and a reconciliation hold before they are read again
PRICE_SECS = 86400
CREDITS_SECS = 600
#: a placement the router never reported the end of is let go this long after its worst case would have ended
RESERVE_GRACE_SECS = 600
#: T320: a hold whose Bazel client (the front door's process, `PID_HEADER`) is gone is let go -- the fork's report of a
#: cancelled step can be lost (its connection to the placer refused, EAGAIN, when a burst filled the socket's backlog:
#: 482 reports lost on 2026-12-02, 28 holds never ended) -- the processes looked at again at most this often, seconds
CLIENT_LOOK_SECS = 5.0
#: the placer's socket accepts this many waiting connections (the stream server's own is 5, which a burst of placements
#: overflows: the fork's connect then fails at once and its `done` is lost)
BACKLOG = 1024
#: the placed steps' operations a `place` record lists as queued ahead (the rest as their count)
QUEUED_LOGGED = 40
#: the placer's socket in the router's state directory (fsla_devtools.graph.router.state_dir)
SOCKET = "placer.sock"
#: THE DRAIN (T315): the most a needed router restart waits for the steps placed and not ended to end, seconds; and the
#: slack past it after which a placer left draining admits again by itself (a restart that never came)
DRAIN_SECS = 600
DRAIN_SLACK_SECS = 60
#: THE ROUTER'S DEADLINE FOR THE PLACER'S ANSWER (the fork's `placer.timeout_s`, default 10 s): a new step's `place` is HELD
#: while the router drains (`Placer._admit`, up to the drain's bound and slack), so the deadline outlasts the hold, else
#: every step arriving in a drain failed "placer did not answer within 10 s" (T371: the gate flakes of 2026-12-02, each
#: inside a drain of drain.log: 13:07, 13:19, 13:57, 14:10); an answer is otherwise from memory in well under a ms
PLACE_ANSWER_SECS = DRAIN_SECS + DRAIN_SLACK_SECS + 30
#: THE SPEED OF THE DISPATCH PATH: a key file's row is read again after this many seconds, an idle hold after this many,
#: and the steps' durations are written at most this often
KEY_SECS = 10
HOLD_SECS = 60
HISTORY_WRITE_SECS = 5
#: the executors that are no box: the desk (its one worker, its cards in it) and BuildBuddy
#: (fsla_devtools.graph.router.placed)
DESK, BUILDBUDDY = "desk", "buildbuddy"
HERE = (DESK, BUILDBUDDY)
#: THE EXIT OF A STEP ITS WORKER REFUSED BEFORE IT RAN (fsla_devtools.agent.server.REFUSED, every action's entrypoint): a
#: need its machine can never grant, a routing bug (`Placer.done`)
REFUSED_EXIT = _server.REFUSED
#: a quiet host's property (fsla_devtools.graph.platforms.QUIET): the step asks every slot of its executor
QUIET = "host_quiet"
#: the history's key of every CPU step's runs, the expected run of a CPU step with none of its own; `CPU_CLASS` plus an
#: executor's scheduler its CPU steps', and plus `:` and a program's name its CPU steps of that program (`program_class`)
CPU_CLASS = "cpu:"
#: THE GPU STEPS' RUNS, the expected run of a GPU step with none of its own -- so a warm box's queue is what its steps
#: take, not their timeouts: their median, never past the step's timeout; the timeout only with no GPU run recorded
GPU_CLASS = "gpu:"
#: a Unix socket's path is at most this long
SOCKET_MAX = 107
#: A DESK WORKER'S MEMORY is counted in these, as its slots are (its part of the machine's memory budget is whole ones:
#: fsla_devtools.graph.build_limit.UNIT_MB, which a test holds this to)
MEMORY_UNIT_MB = 256


@dataclass
class Option:
    """One provider's answer to one step: whether it takes it and why not, and its cost."""

    scheduler: str
    kind: str
    ok: bool = False
    why: str = ""
    warm: bool = False
    #: the start this step would wait for, seconds (0 warm), and its billed part (0 where another step began it)
    start_wait: float = 0.0
    #: the start the wait is of (`_start_estimate`): its kind, with an image rebuild where one is priced
    start_kind: str = ""
    start_billed: float = 0.0
    #: the wait for a slot that fits it, after the worker is ready
    queue_wait: float = 0.0
    #: the operations placed on its executor that its queue counts (a box's: the log's evidence of what holds it)
    queued: list = field(default_factory=list)
    queued_total: int = 0
    #: a warm box that ends before the step would: a fresh one replaces it
    replace: bool = False
    #: the desk's card a GPU step queues on (`router.desk_gpus`' index: the serving card that frees first), else -1
    card: int = -1
    #: where the step's expected run fits the box's life and its timeout does not: when the box's end kills it (its end
    #: less `boxes.END_MARGIN_SECS`), else 0
    cut_at: float = 0.0
    #: THE DATA MOVEMENT: the inputs its reads lack (the fork's survey), the copy's seconds and its transfer's money
    absent_bytes: int = 0
    transfer: float = 0.0
    transfer_money: float = 0.0
    #: a warm box: how long the step extends its life past its idle end (the marginal money's seconds)
    extends: float = 0.0
    expected: float = 0.0
    price_dph: float = 0.0
    price_source: str = ""
    worst: float = 0.0
    time_cost: float = 0.0
    money: float = 0.0
    total: float = 0.0


@dataclass
class Reserved:
    """A step placed and not yet ended: its worst case holds that much of its provider's budget."""

    operation: str
    scheduler: str
    kind: str
    worst: float
    until: float
    attempt: int
    at: float = field(default_factory=time.time)
    #: the GPU slots and the CPU slots it holds and when it should begin and end (its expected run), the queue's model
    slots: int = 1
    begin: float = 0.0
    end: float = 0.0
    cpu: int = 0
    #: the memory it holds of a desk worker's part, `MEMORY_UNIT_MB` units (0 elsewhere)
    memory: int = 0
    #: the desk's card whose GPU slots it holds (`Option.card`; -1: none), and whether it holds its executor whole (a
    #: quiet host)
    card: int = -1
    quiet: bool = False
    #: its timeout, and when its box's end kills it where that comes first (`Option.cut_at`, else 0)
    timeout: float = 0.0
    cut_at: float = 0.0
    #: its exec properties, its needs: what a routing bug names (`Placer.done`)
    properties: dict = field(default_factory=dict)
    #: its program, its run's class among its executor's CPU steps (`program_class`)
    program: str = ""
    #: its Bazel client's front door process (`PID_HEADER`), 0 where none was named: the hold goes with it
    pid: int = 0
    #: its affinity key (`router.AFFINITY`), "" where it states none, and its group's epoch when it was placed
    affinity: str = ""
    epoch: int = 0


@dataclass
class Group:
    """THE ACTIONS THAT DECLARED ONE AFFINITY KEY (`Placer.groups`): they run on one box. `scheduler` is the executor the
    first of them was placed on and `box` that executor's box once its state names one (a provider's box id: a resumed
    box keeps it, a replaced one has another; the desk is one box and holds none), `epoch` how many boxes the group has
    lost, `placed` the operations placed and not ended, and `finished` the operations that ended with a result on this
    box (what a lost box discards)."""

    key: str
    scheduler: str = ""
    box: str | None = None
    epoch: int = 0
    placed: set = field(default_factory=set)
    finished: dict = field(default_factory=dict)


def _pid(text: object) -> int:
    """A client's process id from its header, 0 where it names none."""
    try:
        return max(0, int(str(text)))
    except ValueError:
        return 0


def pid_alive(pid: int) -> bool:
    """Whether a process exists (a process of another user too)."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def step_timeout(request: dict) -> float:
    """A step's timeout, seconds: REAPI's (a test's), else its `action_timeout_s` exec property (a device action's),
    else `DEFAULT_STEP_SECS`."""
    from fsla_devtools.graph import router

    given = float(request.get("timeout_s") or 0)
    #: an action with no timeout of its own may come as the largest duration (2**64 s, seen 2026-11-29): none
    if 0 < given <= MAX_GIVEN_SECS:
        return given
    stated = (request.get("properties") or {}).get(router.TIMEOUT)
    with contextlib.suppress(TypeError, ValueError):
        if stated and float(stated) > 0:
            return float(stated)
    return float(DEFAULT_STEP_SECS)


def time_value(request: dict) -> float:
    """The time value of the step's command, dollars an hour: its header's (`--gpu_urgency`), else the machine's."""
    given = (request.get("headers") or {}).get(TIME_VALUE_HEADER)
    with contextlib.suppress(TypeError, ValueError):
        if given is not None and float(given) >= 0:
            return float(given)
    return float(config.machine("router.gpu_time_value_dph"))


def urgency_flags(rest: list[str]) -> tuple[list[str], list[str]]:
    """The front door's `--gpu_urgency=batch|<dollars an hour>` taken out of a command's arguments, and the Bazel flag
    that carries it to the router (`--remote_exec_header`: no part of any action's key)."""
    kept, flags, patterns = [], [], False
    for word in rest:
        if patterns or not word.startswith("--gpu_urgency="):
            kept.append(word)
            patterns = patterns or word == "--"
            continue
        value = word.split("=", 1)[1]
        dph = URGENCIES.get(value)
        if dph is None:
            try:
                dph = float(value)
            except ValueError:
                raise SystemExit(f"front door: --gpu_urgency is one of {sorted(URGENCIES)} or a time value in dollars an "
                                 f"hour, got {value!r}") from None
        if dph < 0:
            raise SystemExit(f"front door: --gpu_urgency's time value is at least 0, got {dph}")
        flags = [f"--remote_exec_header={TIME_VALUE_HEADER}={dph:g}"]
    return kept, flags


def idle_hold_flags(rest: list[str]) -> tuple[list[str], list[str]]:
    """The front door's `--gpu_idle_hold=<minutes>` (0: none) taken out of a command's arguments, and the Bazel flag that
    carries it to the router (a header, like `urgency_flags`'s)."""
    kept, flags, patterns = [], [], False
    for word in rest:
        if patterns or not word.startswith("--gpu_idle_hold="):
            kept.append(word)
            patterns = patterns or word == "--"
            continue
        value = word.split("=", 1)[1]
        try:
            minutes = float(value)
        except ValueError:
            raise SystemExit(f"front door: --gpu_idle_hold is the minutes a box stays after this command's last step "
                             f"(0: none), got {value!r}") from None
        if not 0 <= minutes <= 24 * 60:
            raise SystemExit(f"front door: --gpu_idle_hold is 0 to 1440 minutes, got {minutes:g}")
        flags = [f"--remote_exec_header={IDLE_HOLD_HEADER}={round(minutes * 60)}"]
    return kept, flags


def overdue_ends(capacity: int, held: list[tuple[float, float, int]], ready: float) -> list[tuple[float, int]]:
    """THE PLACED STEPS' ENDS AS THE QUEUE SEES THEM at `ready` (`held`: each step placed on an executor and not ended,
    its expected begin, its expected end and its slots there): a step whose expected end is still ahead ends then; A STEP
    PAST ITS EXPECTED END STILL HOLDS ITS SLOTS (T258, 2026-12-01: the desk's worker had 150 steps placed and queued
    whose 1.7 s expected runs had passed, its real wait 326 s, and the queue read 0 s): it ran long or never began, so it
    is queued again, in the order the steps were placed, for its expected run on the first slots free -- after the
    steps still within their runs -- never freeing a slot it has not given back."""
    within = sorted((end, slots) for _, end, slots in held if end > ready and slots)
    late = sorted((begin, end - begin, slots) for begin, end, slots in held if end <= ready and slots)
    if not late or capacity <= 0:
        return within
    #: each slot free at the last end placed on it: the latest ends of the steps within their runs, else now
    ends = sorted([end for end, slots in within for _ in range(slots)] + [ready] * capacity)[-capacity:]
    out = list(within)
    for _, run, slots in late:
        take = min(slots, capacity)
        start = max(ends[:take])
        end = start + max(run, 0.0)
        ends = sorted([*ends[take:], *([end] * take)])
        out.append((end, slots))
    return sorted(out)


def queue_wait_held(capacity: int, need: int, ends: list[tuple[float, int, str]], begin_of: Callable[[str], float],
                    ready: float) -> float:
    """`queue_wait` after `overdue_ends`, over the holders' standing order (`_Held.ends`, sorted by expected end): those
    ending after `ready` are the tail of it, read in place; only a step past its end (`begin_of`: an operation's expected
    begin) is queued again, and the answer is the same as `queue_wait(capacity, need, overdue_ends(...))`."""
    at = bisect.bisect_right(ends, (ready, float("inf")))
    if not at or capacity <= 0:
        return queue_wait_sorted(capacity, need, ends[at:], ready)
    within = ends[at:]
    #: each slot free at the last end placed on it: the latest ends of the steps within their runs, else now
    last: list[float] = []
    for end, slots, _ in reversed(within):
        last.extend([end] * min(slots, capacity - len(last)))
        if len(last) >= capacity:
            break
    free = sorted([ready] * (capacity - len(last)) + last)
    again = []
    for _, run, slots in sorted((begin_of(op), end - begin_of(op), slots) for end, slots, op in ends[:at]):
        take = min(slots, capacity)
        stop = max(free[:take]) + max(run, 0.0)
        free = sorted([*free[take:], *([stop] * take)])
        again.append((stop, slots, ""))
    merged = list(within)
    for item in again:
        bisect.insort(merged, item)
    return queue_wait_sorted(capacity, need, merged, ready)


def card_key(card: dict) -> str:
    """A desk card's slots' key among the desk's capacities (`router.desk_gpus`' entry)."""
    return card_key_of(card["index"])


def card_key_of(index: int) -> str:
    return f"gpu{index}"


def queue_wait(capacity: int, need: int, held: list[tuple[float, int]], ready: float) -> float:
    """THE QUEUE WAIT, seconds after `ready`: until `need` of a box's `capacity` slots are free, the steps placed on it
    (`held`: each its expected end and its slots) freeing theirs at their ends; 0 where a fitting slot is free."""
    need = max(1, min(need, capacity))
    running = sorted((end, slots) for end, slots in held if end > ready)
    used = sum(slots for _, slots in running)
    if capacity - used >= need:
        return 0.0
    #: the steps end in order, each freeing its slots: the first end after which enough are free (one pass, so the
    #: dispatch path stays fast with a whole executor's steps placed)
    for end, slots in running:
        used -= slots
        if capacity - used >= need:
            return end - ready
    return 0.0


def cold_medians(samples: list[dict], avoids: dict, default: float) -> tuple[float, float]:
    """A provider's start, seconds: the median wait (asked to first step) and the median billed part (billing begins to
    first step) of its last cold starts of the kind its idle hold avoids, none of a new environment; its declared cold
    start until `boxes.HOLD_SAMPLES` exist. A sample from before the split (one number) is its wait, and its billed part
    the same (never less)."""
    from fsla_devtools.graph import boxes

    kept = [c for c in samples if not c.get("new_environment") and all(c.get(k) == v for k, v in avoids.items())]
    kept = kept[-boxes.COLD_STARTS:]
    if len(kept) < boxes.HOLD_SAMPLES:
        return float(default), float(default)
    return (boxes.median([float(c["secs"]) for c in kept]),
            boxes.median([float(c.get("billed_secs", c["secs"])) for c in kept]))


#: WHAT AN IMAGE REBUILD ADDS TO A START (T414's measure, 2026-12-03: 535 s to a first step against 261 s, 245 s of it the
#: start's re-preparing and saving the image after a pin moved the recipe): the cost priced where the placer's choice
#: would trigger it and no sample of its own kind exists
IMAGE_REBUILD_SECS = 245.0


def start_medians(samples: list[dict], kind: str, rebuilt: bool, pin: str | None) -> tuple[float, float] | None:
    """A start KIND's wait and billed part, medians of its last `boxes.COLD_STARTS` samples of that kind alone: `kind` (a
    resume of a stopped box `resume_stopped`, a create from the image `from_image`) with or without the image rebuild
    (`rebuilt`: the start re-prepared and saved its image), none of a new environment. A SAMPLE FROM BEFORE A WORKER
    CHANGE IS DROPPED, never decayed: a sample stands for the start under the NativeLink release it ran (`pin`, its
    asset digest), and one under another -- or labelled none, from before the label -- timed a different staging (T414:
    220 s of copies under fsla.10, a hardlink of each executable input under fsla.11), so no weight of it is right;
    the kind waits for `boxes.HOLD_SAMPLES` of its own under the pin, then None (the caller's default)."""
    from fsla_devtools.graph import boxes

    kept = [c for c in samples if not c.get("new_environment") and c.get("kind") == kind
            and bool(c.get("rebuilt")) == rebuilt and (pin is None or c.get("pin") == pin)]
    kept = kept[-boxes.COLD_STARTS:]
    if len(kept) < boxes.HOLD_SAMPLES:
        return None
    return (boxes.median([float(c["secs"]) for c in kept]),
            boxes.median([float(c.get("billed_secs", c["secs"])) for c in kept]))


class History:
    """THE STEPS' DURATIONS, by the step (its command's digest), in the router's state directory: the last `HISTORY`
    runs of each, any executor's, and the last of every CPU step's (`CPU_CLASS`) and every GPU step's (`GPU_CLASS`). Kept
    in memory, read once and written
    at most every `HISTORY_WRITE_SECS` (`flush`), never once a step."""

    #: the CPU steps' runs kept, and the GPU steps': the expected run of a step with none of its own is its class's median
    CLASS_RUNS = 50

    def __init__(self, path: Path, now: Callable[[], float] = time.time):
        self.path = path
        self.now = now
        self.data = self.read()
        self.written = now()
        self.dirty = False
        self.flushing = threading.Lock()

    def read(self) -> dict:
        try:
            return json.loads(self.path.read_text())
        except (OSError, ValueError):
            return {}

    def expected(self, step: str, cpu: bool = False, scheduler: str | None = None,
                 most: float | None = None, program: str = "") -> float | None:
        """A step's expected run, a median: a GPU step's own runs, any executor's, else the recent GPU steps' (never past
        `most`, its timeout); CPU work's own runs on the executor
        asked about (`scheduler`), else the recent CPU steps OF ITS PROGRAM there (`program_class`; T258: a test's
        input tree, its runfiles' 6 GB environment, is no compile's -- the desk's tests ran 72 s, its CPU steps' median
        1.7 s), else every recent CPU step there (an executor's start of an action is its own: the
        desk's docker start is not BuildBuddy's), else its own runs anywhere, else every executor's recent CPU steps.
        A run killed at its box's end (`cut`) is no sample, only a bound: the step runs longer than it did, so its
        expected run is at least `CUT_GROWTH` times its longest such run, at most `most` (its timeout)."""
        from fsla_devtools.graph import boxes

        own = self.data.get(step or "", [])
        whole = [r for r in own if not r.get("cut")]
        if cpu:
            runs = ([r for r in whole if r.get("scheduler") == scheduler]
                    or self.data.get(program_class(scheduler or "", program) or "")
                    or self.data.get(CPU_CLASS + (scheduler or "")) or whole or self.data.get(CPU_CLASS, []))
        else:
            runs = whole or self.data.get(GPU_CLASS, [])
        found = boxes.median([r["secs"] for r in runs]) if runs else None
        if found is not None and not whole and most is not None:
            found = min(found, most)
        cut = [r["secs"] for r in own if r.get("cut")]
        if not cut:
            return found
        bound = CUT_GROWTH * max(cut)
        return max(found or 0.0, bound if most is None else min(bound, most))

    def record(self, step: str, secs: float, scheduler: str, cpu: bool = False, cut: bool = False,
               program: str = "") -> None:
        """A run of a step: its seconds and executor (and, CPU work, among its executor's CPU steps and those of its
        `program` there); `cut`, a run killed at its box's end (a bound, never a sample, and never among the CPU
        steps')."""
        if not step:
            return
        entry = {"secs": round(secs, 2), "scheduler": scheduler, "at": round(time.time()), **({"cut": True} if cut else {})}
        self.data[step] = [*self.data.get(step, []), entry][-HISTORY:]
        if cpu and not cut:
            for key in (CPU_CLASS, CPU_CLASS + scheduler, program_class(scheduler, program)):
                if key:
                    self.data[key] = [*self.data.get(key, []), entry][-self.CLASS_RUNS:]
        elif not cut:
            self.data[GPU_CLASS] = [*self.data.get(GPU_CLASS, []), entry][-self.CLASS_RUNS:]
        self.dirty = True

    def flush(self) -> None:
        """Written from a snapshot (`record` replaces a step's list and never edits one), so a request is never held for
        the serializing and the file write (T342: 90 ms of the 2.5 MB state, every `HISTORY_WRITE_SECS`)."""
        with self.flushing:
            if not self.dirty:
                return
            self.dirty = False
            snapshot = dict(self.data)
            tmp = self.path.with_name(f".{self.path.name}.{os.getpid()}.tmp")
            try:
                tmp.write_text(json.dumps(snapshot, indent=1, sort_keys=True) + "\n")
                tmp.replace(self.path)
            except OSError:
                self.dirty = True
                raise
            self.written = self.now()


class _Cached:
    """A JSON file read again only once its mtime or size changed, and looked at at most every `LOOK_SECS`: the
    dispatch path reads none that did not."""

    #: how stale a file's reading may be (a box's state, a book: each changes at a start, a stop, a session's end)
    LOOK_SECS = 0.5

    def __init__(self) -> None:
        self.seen: dict[str, tuple[tuple[int, int], Any, float]] = {}

    def read(self, path: Path, read: Callable[[], Any]) -> Any:
        key = str(path)
        held = self.seen.get(key)
        now = time.monotonic()
        if held and now - held[2] < self.LOOK_SECS:
            return held[1]
        try:
            st = os.stat(key)
            stamp = (st.st_mtime_ns, st.st_size)
        except OSError:
            stamp = (0, -1)
        if held and held[0] == stamp:
            self.seen[key] = (stamp, held[1], now)
            return held[1]
        value = read()
        self.seen[key] = (stamp, value, now)
        return value


class Prices:
    """THE PROVIDERS' PRICES, cached with their time in the router's state directory and read again after
    `PRICE_SECS`; the machine config's `price_dph` replaces a provider's own."""

    def __init__(self, path: Path):
        self.path = path
        self.cache = _Cached()

    def read(self) -> dict:
        def load() -> dict:
            try:
                return json.loads(self.path.read_text())
            except (OSError, ValueError):
                return {}

        return self.cache.read(self.path, load)

    def get(self, kind: str, settings: dict, provider: Any, now: float) -> tuple[float, str]:
        """Its price in dollars a running hour and its source: the config's, else the cached one while fresh, else the
        booked rate (`cost` of an hour) until the refresh reads the provider's."""
        if settings.get("price_dph") is not None:
            return float(settings["price_dph"]), "the machine config (price_dph)"
        cached = self.read().get(kind)
        if cached and now - cached.get("at", 0) < PRICE_SECS:
            when = time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime(cached["at"]))
            return float(cached["dph"]), f"{cached['source']}, as of {when}"
        return float(provider.cost(60, 60)), "the booked rate (no price read yet)"

    def refresh(self, kind: str, settings: dict, provider: Any, now: float) -> dict | None:
        if settings.get("price_dph") is not None:
            return None
        cached = self.read().get(kind)
        #: a provider that counts actual dollars (`cost`) is read once by this process even where the cache is fresh
        if cached and now - cached.get("at", 0) < PRICE_SECS and getattr(provider, "price_read", True) is not None:
            return cached
        found = provider.price()
        data = self.read()
        data[kind] = {"dph": found.dph, "source": found.source, "at": now}
        tmp = self.path.with_name(f".{self.path.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(data, indent=1, sort_keys=True) + "\n")
        tmp.replace(self.path)
        return data[kind]


def command_flags(command: str, pid: int | None = None) -> list[str]:
    """The front door's Bazel flags naming the command (its id, and its process) to the router: the start it announces,
    and the router's log of the actions placed for it."""
    return [f"--remote_exec_header={COMMAND_HEADER}={command}",
            *([f"--remote_exec_header={PID_HEADER}={pid}"] if pid else [])]


def program_class(scheduler: str, program: str) -> str | None:
    """The history's key of an executor's recent CPU steps of one program (its file's name: a test's `test-setup.sh`,
    `python3`, `gcc`), or None for a step that names none."""
    name = os.path.basename(program or "")
    return f"{CPU_CLASS}{scheduler}:{name}" if name else None


def needs_of(properties: dict, cpu: bool = False) -> list[str]:
    """What sent a step where it went: each capability its platform asks (`platforms.GRANTS`), else a GPU -- and none
    for CPU work (Bazel's host platform's actions and a test's XML spawn need no device: T258, the log's `["gpu"]` on
    every CPU step read as a device need)."""
    from fsla_devtools.graph import platforms, router

    if cpu:
        return []
    asked = [g for g in platforms.GRANTS if properties.get(g) == router.GRANTED]
    return asked or ["gpu"]


def _secs(value: Any) -> int | None:
    """A header's whole seconds, or None where it is absent or no number."""
    try:
        return max(0, int(str(value))) if value not in (None, "") else None
    except ValueError:
        return None


def _start_command(kind: str, timeout: float, replace: str | None, command: str = "", pid: str = "",
                   idle_hold: int | None = None) -> list[str]:
    """The detached start of a provider's box for a step of `timeout` (`bazel --gpu start --for-secs`), for the
    requesting command `command` (its id and process, for the box's name and the router's log), after ending a box too
    short-lived (`replace`: its stop or destroy)."""
    gpu = [sys.executable, "-m", "fsla_devtools.graph.gpu", "--provider", kind]
    #: a step that came with no command id (a client that is no front door's command) is the router's own start, named so
    #: (`ROUTER_COMMAND`), never `hand`: no hand started it
    start = [*gpu, "start", "--for-secs", str(int(timeout)), "--command", command or ROUTER_COMMAND,
             *(["--pid", pid] if pid.isdigit() else []),
             *(["--idle-hold", str(idle_hold)] if idle_hold is not None else [])]
    if not replace:
        return start
    import shlex

    return ["bash", "-c", f"{shlex.join([*gpu, replace])} && {shlex.join(start)}"]


@dataclass
class Step:
    """One step as the placer weighs it: its timeout, its command's digest, the time value, the slots it asks (GPU, and
    CPU), whether it locks the clock, whether it is CPU work (Bazel's host platform's, or a test's XML spawn)
    or needs a quiet host, and what each candidate's reads lack of its inputs (the fork's survey, by scheduler)."""

    timeout: float
    digest: str
    value: float
    need: int = 1
    clock: bool = False
    cpu: bool = False
    quiet: bool = False
    absent: dict = field(default_factory=dict)
    #: its platform's properties (a desk card's filter, `router.card_serves`), and whether it asks the card to itself
    #: (its platform grants `gpu_exclusive`: one action at a time on the device)
    properties: dict = field(default_factory=dict)
    exclusive: bool = False
    #: its command's id (`COMMAND_HEADER`) and its program, for the start's announcement
    command: str = ""
    pid: str = ""
    #: its command's own idle hold (`IDLE_HOLD_HEADER`), seconds, or None
    idle_hold: int | None = None
    program: str = ""
    #: its memory need, MB (`EstimatedMemory`, fsla_devtools.needs.MEMORY), or None: it states none, or it is a test's
    #: XML spawn (which carries its test's properties and needs no more than a slot's share)
    memory_mb: int | None = None
    #: it JOINS its affinity group's box, where earlier members of the group are placed or finished: its worst case adds
    #: no money to the book (the group's first member held it; the box's end, its start's cap, bounds the group's cost)
    joins: bool = False


class _Book:
    """A provider's spend book read through the placer's cache (`_Cached`): every reading method of `boxes.Book`."""

    def __init__(self, book: Any, cache: _Cached):
        self._book, self._cache = book, cache

    def read(self) -> dict:
        return self._cache.read(self._book.path, self._book.read)

    def __getattr__(self, name: str) -> Any:
        method = getattr(type(self._book), name, None)
        if not callable(method):
            return getattr(self._book, name)
        return lambda *a, **k: method(self, *a, **k)


class _Held(dict):
    """THE STEPS PLACED AND NOT ENDED (`Placer.reserved`, operation -> `Reserved`), indexed as they come and go so a
    place reads what it needs without a pass over every step in flight (T342: 2,900 placed in two seconds, each place's
    passes over all of them, the 2,900th 3 ms and its client's 10 s deadline passed): by executor and by box kind, the
    earliest end of any hold's worst case (`next_until`), and, for each executor and kind of slot a step asks, its
    holders sorted by expected end (`ends`)."""

    def __init__(self) -> None:
        super().__init__()
        self.by_scheduler: dict[str, dict[str, Reserved]] = {}
        self.by_kind: dict[str, dict[str, Reserved]] = {}
        self.next_until = float("inf")
        #: (executor, kind of slot) -> (what a hold of that kind holds, its holders sorted by (end, slots, operation))
        self.indexes: dict[tuple[str, str], tuple[Callable[[Reserved], int], list[tuple[float, int, str]]]] = {}

    def __setitem__(self, operation: str, held: Reserved) -> None:
        if operation in self:
            del self[operation]
        super().__setitem__(operation, held)
        self.by_scheduler.setdefault(held.scheduler, {})[operation] = held
        self.by_kind.setdefault(held.kind, {})[operation] = held
        self.next_until = min(self.next_until, held.until)
        for (scheduler, _), (holds, ends) in self.indexes.items():
            if scheduler == held.scheduler and holds(held):
                bisect.insort(ends, (held.end, holds(held), operation))

    def __delitem__(self, operation: str) -> None:
        held = self[operation]
        super().__delitem__(operation)
        self.by_scheduler[held.scheduler].pop(operation, None)
        self.by_kind[held.kind].pop(operation, None)
        for (scheduler, _), (holds, ends) in self.indexes.items():
            if scheduler == held.scheduler and holds(held):
                at = bisect.bisect_left(ends, (held.end, holds(held), operation))
                if at < len(ends) and ends[at][2] == operation:
                    del ends[at]

    def pop(self, operation, *default):
        if operation in self:
            held = self[operation]
            del self[operation]
            return held
        if default:
            return default[0]
        raise KeyError(operation)

    def clear(self) -> None:
        for operation in list(self):
            del self[operation]

    def ends(self, scheduler: str, key: str, holds: Callable[[Reserved], int]) -> list[tuple[float, int, str]]:
        """The executor's holders of `key` slots sorted by expected end, built once and kept as holds come and go."""
        found = self.indexes.get((scheduler, key))
        if found is None:
            found = (holds, sorted((r.end, holds(r), r.operation) for r in self.by_scheduler.get(scheduler, {}).values()
                                   if holds(r)))
            self.indexes[(scheduler, key)] = found
        return found[1]


def queue_wait_sorted(capacity: int, need: int, ends: list[tuple[float, int, str]], ready: float) -> float:
    """`queue_wait` over holders already sorted by end, all of them ending after `ready`: the slots used are their sum
    and the first end after which enough are free is one search in the running sum, never a pass in Python."""
    need = max(1, min(need, capacity))
    used = sum(slots for _, slots, _ in ends)
    if capacity - used >= need:
        return 0.0
    freed = bisect.bisect_left(list(itertools.accumulate(slots for _, slots, _ in ends)), used - (capacity - need))
    return ends[freed][0] - ready if freed < len(ends) else 0.0


class Placer:
    """The router's placer over its executors (`router.placed`), keeping the steps placed and not ended (`reserved`),
    the starts it made, the faults it saw and each executor's last step's end."""

    def __init__(self, routing: dict, folder: Path, now: Callable[[], float] = time.time,
                 starter: Callable[[str, list[str], Path], Any] | None = None, watch: Path | None = None,
                 alive: Callable[[int], bool] = pid_alive):
        self.folder = folder
        self.alive = alive
        self.client_looked = 0.0
        self.now = now
        self.starter = starter or self._spawn
        self.routing = routing
        self.entries = self._entries(routing)
        #: THE SETTINGS FOLLOW THE MACHINE CONFIG (T118's finding: they reached the placer only on a router restart): the
        #: file `watch` (the served placer's router file) looked at at most every `_Cached.LOOK_SECS` and, changed, read
        #: again (`reload`)
        self.watch = watch
        self.watched = (time.monotonic(), self._stamp())
        self._derived(routing)
        self.history = History(folder / "steps.json", now)
        self.prices = Prices(folder / "prices.json")
        self.reserved = _Held()
        self.starts: dict[str, Any] = {}
        #: THE AFFINITY GROUPS, by key (`Group`): where each key's actions are placed
        self.groups: dict[str, Group] = {}
        #: when each group was first placed (a start that failed since is its box never come)
        self.group_at: dict[str, float] = {}
        self.faults: dict[str, tuple[float, str]] = {}
        #: each step's attempts that ended without a result, by its command's digest: (when, the fault), the latest
        #: `MAX_RETRIES` + 1 kept, cleared by a result
        self.step_faults: dict[str, list[tuple[float, str]]] = {}
        self.credits: dict[str, tuple[float, float]] = {}
        #: when each start under way should have its worker ready
        self.ready: dict[str, float] = {}
        #: when each executor's last step ended (the marginal money's idle end), this placer's own knowledge
        self.last_end: dict[str, float] = {}
        self.cache = _Cached()
        self.keys: dict[str, tuple[float, str | None]] = {}
        self.boxes: dict[str, tuple[float, dict | None, bool]] = {}
        self.log_file: Any = None
        self.left = 0
        self.holds: dict[str, tuple[float, float]] = {}
        self.lock = threading.RLock()
        #: set while the router admits new steps; cleared by a drain (`drain`), when `place` holds a first attempt
        self.admitting = threading.Event()
        self.admitting.set()
        self.drain_until = 0.0

    @staticmethod
    def _entries(routing: dict) -> dict[str, dict]:
        """Every executor the router places on (`router.placed`), by its scheduler, with its capacities (`gpu` slots,
        `cpu` slots) and, a provider's, its filled settings and its provider."""
        from fsla_devtools.graph import boxes, router

        entries: dict[str, dict] = {}
        for entry in router.placed(routing):
            kind = entry["kind"]
            if kind == DESK:
                #: THE DESK'S ONE WORKER: its CPU slots, each card's GPU slots (`gpu<index>`) and, its actions at once,
                #: what a slot's share of its memory divides by (the entrypoint's FSLA_SLOTS)
                cards = entry.get("cards") or []
                capacity = {"gpu": 0, "cpu": int(entry["settings"].get("slots", router.DESK_SLOTS)),
                            **{card_key(c): int(c["slots"]) for c in cards}}
                entries[entry["scheduler"]] = {**entry, "capacity": capacity,
                                               "inflight": capacity["cpu"] + sum(int(c["slots"]) for c in cards)}
                continue
            if kind == BUILDBUDDY:
                capacity = {"gpu": 0, "cpu": int(config.machine("router.remote_jobs") or 80)}
                entries[entry["scheduler"]] = {**entry, "capacity": capacity}
                continue
            settings = boxes.filled(boxes.schemas()[kind], entry["settings"])
            slots = [int(v) for p in entry["platforms"] for k, v in p["properties"].items() if k in router.CONSUMABLE]
            capacity = {"gpu": max(slots, default=1), "cpu": int(settings["cpu_slots"]) if entry.get("cpu") else 0}
            entries[entry["scheduler"]] = {**entry, "settings": settings, "capacity": capacity["gpu"],
                                           "capacities": capacity, "provider": boxes.provider(kind, entry["settings"])}
        for entry in entries.values():
            entry.setdefault("name", entry["kind"])
            entry.setdefault("capacities", entry.get("capacity"))
            #: a desk worker's memory, whole units of its part (none: not counted)
            entry["capacities"]["memory"] = int(entry.get("memory_mb") or 0) // MEMORY_UNIT_MB
        return entries

    def _derived(self, routing: dict) -> None:
        from fsla_devtools.graph import cache_reach

        self.order = list(self.entries)
        self.copy_rate = cache_reach.copy_rate(routing, cache_reach.DESK) if routing else cache_reach.COPY_MB_S["local"]

    def _stamp(self) -> tuple[int, int] | None:
        if self.watch is None:
            return None
        try:
            st = os.stat(self.watch)
        except OSError:
            return (0, -1)
        return (st.st_mtime_ns, st.st_size)

    def reload(self) -> bool:
        """THE MACHINE CONFIG READ AGAIN where its file changed (`watch`): the executors' settings -- a provider's prices,
        caps and book, BuildBuddy's plan, the desk's slots, the copy rates, the time value -- replaced in place, the
        steps placed and the starts, faults and history kept; the cached prices of a provider, its credits and its hold
        read again. The executors themselves are the router's NativeLink's: a config that adds or drops one restarts the
        router (`router.ensure`), and an executor this NativeLink does not route to is never asked about. Whether it
        read the config again."""
        from fsla_devtools.graph import router

        held = self.watched
        if self.watch is None or time.monotonic() - held[0] < _Cached.LOOK_SECS:
            return False
        stamp = self._stamp()
        self.watched = (time.monotonic(), stamp)
        if stamp == held[1]:
            return False
        try:
            #: read whole first, so a config refused leaves the one in use: the files the router reads, and no other
            config.read({name: config.MACHINE[name] for name in config.ROUTER_FILES}, owns_directory=False)
            config.reload()
            routing = router.settings()
            entries = self._entries(routing) if routing else None
        except (SystemExit, OSError, ValueError, KeyError) as refused:
            print(f"placer: the machine config changed and is refused ({refused}); the settings stay as they were",
                  file=sys.stderr, flush=True)
            return False
        if entries is None:
            return False
        self.routing, self.entries = routing, entries
        self._derived(routing)
        self.holds.clear()
        self.reserved.indexes.clear()
        self.credits.clear()
        self.keys.clear()
        self._log("reload", {"config": str(self.watch), "executors": list(entries)})
        return True

    # -- what an executor is now -----------------------------------------------------------------------------------

    def _book(self, entry: dict):
        from fsla_devtools.graph import boxes

        if "book" not in entry:
            entry["book"] = _Book(boxes.book(entry["kind"], entry["settings"]), self.cache)
        return entry["book"]

    def _box(self, name: str) -> tuple[dict | None, bool]:
        """A provider's box's (`name`: its kind, or `<kind>-<n>` for its other boxes, `router.instance_name`) state and
        whether its worker is warm (up: running, its tunnel open), looked at at most every `_Cached.LOOK_SECS`."""
        from fsla_devtools.graph import gpu

        held = self.boxes.get(name)
        now = time.monotonic()
        if held is None or now - held[0] >= _Cached.LOOK_SECS:
            state = self.cache.read(gpu.state_path(name), lambda: gpu.read_state(name))
            held = (now, state, gpu.up(state))
            self.boxes[name] = held
        return held[1], held[2]

    def _start_estimate(self, entry: dict, provider: object, book: object, state: dict | None) -> tuple[float, float, str]:
        """THE START THE PLACER WOULD MAKE, its wait and billed part, from the samples of its own kind (`start_medians`)
        under the worker's present pin: a resume where the box is stopped, else a create from the image; the image
        REBUILD (`gpu.rebuild_owed`: the image or the box was prepared by another recipe than the one now) priced where
        it would be triggered -- its own samples, else the plain start's and `IMAGE_REBUILD_SECS`."""
        from fsla_devtools.graph import gpu

        stopped = bool(state and state.get("state") == "stopped")
        kind = "resume_stopped" if stopped else "from_image"
        rebuild = gpu.rebuild_owed(entry, state)
        pin = gpu.worker_pin()
        samples = [*book.samples(), *((state or {}).get("cold_starts") or [])]
        default = float(provider.cold_start_secs)
        label = kind + (" with an image rebuild" if rebuild else "")
        if rebuild:
            own = start_medians(samples, kind, True, pin)
            if own:
                return own[0], own[1], label
        plain = start_medians(samples, kind, False, pin) or (default, default)
        extra = IMAGE_REBUILD_SECS if rebuild else 0.0
        return plain[0] + extra, plain[1] + extra, label

    def _starting(self, name: str) -> bool:
        proc = self.starts.get(name)
        return proc is not None and proc.poll() is None

    def _start_failed(self, name: str) -> str | None:
        """Why the box's last start failed (and the fault recorded), or None."""
        proc = self.starts.get(name)
        if proc is None or proc.poll() in (None, 0):
            return None
        log = self.folder / f"start-{name}.log"
        tail = log.read_text(errors="replace").strip().splitlines()[-3:] if log.exists() else []
        why = f"its start failed (exit {proc.returncode}): {' / '.join(tail)[-300:]}"
        from fsla_devtools.graph import boxes

        if proc.returncode != boxes.PREEMPTED_EXIT:
            self.faults[name] = (self.now(), why)
        #: A PREEMPTION IS NO FAULT (T373): a start that ended preempted past its retries holds no provider unhealthy; the
        #: step's next placement starts again
        del self.starts[name]
        self.ready.pop(name, None)
        return why

    def _key_row(self, what: str, path: str) -> str | None:
        """A key file's row (`router.key_file_row`), read again after `KEY_SECS`: why it is not usable, or None."""
        from fsla_devtools.graph import router

        held = self.keys.get(path)
        if held is None or self.now() - held[0] >= KEY_SECS:
            ok, said, fix = router.key_file_row(what, path)
            held = (self.now(), None if ok else f"{said} ({fix})")
            self.keys[path] = held
        return held[1]

    def _healthy(self, entry: dict) -> str | None:
        kind = entry["kind"]
        if kind == DESK:
            return None
        why = self._key_row(f"{kind}'s key file", entry["settings"]["key_file"])
        if why or kind == BUILDBUDDY:
            return why
        name = entry["name"]
        self._start_failed(name)
        fault = self.faults.get(name)
        if fault and not self._starting(name) and self._box(name)[1]:
            #: a failed start leaves no warm box (`gpu.start` closes the tunnel when its worker fails), so a warm one is a
            #: later start's, whose worker is up: the fault is past
            del self.faults[name]
            fault = None
        if fault and self.now() - fault[0] < FAULT_SECS:
            return f"unhealthy for {FAULT_SECS} s after a fault {self.now() - fault[0]:.0f} s ago: {fault[1]}"
        return None

    def _credits_left(self, entry: dict, book: Any) -> float | None:
        provider = entry["provider"]
        if not hasattr(provider, "credits"):
            return None
        kind = entry["kind"]
        #: only what `refresh_credits` read, never a call to the provider: Modal's summary takes seconds, and a place
        #: waiting on it held every other (T342); none read yet counts none
        cached = self.credits.get(kind)
        return max(0.0, (cached[1] if cached else 0.0) - sum(r.worst for r in self.reserved.values() if r.kind == kind))

    def refresh_credits(self) -> None:
        """Each provider's credits left, read from its API (`credits`, slow, never under the placer's lock) and kept for
        `_credits_left`; one that does not answer counts none until the next read."""
        for entry in list(self.entries.values()):
            #: a provider's credits and price are read once, by its first box's entry (`max_boxes`)
            if entry["kind"] in HERE or entry["name"] != entry["kind"] or not hasattr(entry["provider"], "credits"):
                continue
            kind, provider = entry["kind"], entry["provider"]
            try:
                found = float(provider.credits(self._book(entry).month()))
            except (OSError, SystemExit, ValueError, KeyError) as unread:
                print(f"placer: {kind}'s credits unread ({unread}); none counted", file=sys.stderr, flush=True)
                found = 0.0
            self.credits[kind] = (self.now(), found)

    def _hold(self, entry: dict, book: Any, state: dict) -> float:
        """A warm box's idle hold, seconds (the minder's, `gpu.mind`), read again after `HOLD_SECS`."""
        name = entry["name"]
        held = self.holds.get(name)
        if held is None or self.now() - held[0] >= HOLD_SECS:
            provider = entry["provider"]
            try:
                hold = float(book.hold(provider.cold_start_secs, entry["settings"], provider.avoids, None,
                                       state.get("cold_starts", [])))
            except (OSError, SystemExit, ValueError, KeyError):
                hold = float(provider.cold_start_secs)
            held = (self.now(), hold)
            self.holds[name] = held
        return held[1]

    # -- one executor's answer -------------------------------------------------------------------------------------

    def assess(self, scheduler: str, timeout: float, step: str, value_dph: float, need: int = 1,
               clock: bool = False, cpu: bool = False, quiet: bool = False, absent: dict | None = None) -> Option:
        """One executor's answer to a step of `timeout` seconds (its command's digest `step`) asking `need` of a box's
        GPU slots (`gpu_slots`) -- or one CPU slot, CPU work (`cpu`); every slot, a quiet host (`quiet`) -- at
        `value_dph` dollars an hour of waiting, its reads lacking `absent` of its inputs (the fork's survey): the
        filter, then the cost."""
        return self._assess(scheduler, Step(timeout, step, value_dph, need, clock, cpu, quiet,
                                            {scheduler: absent} if absent else {}))

    def _assess(self, scheduler: str, s: Step) -> Option:
        entry = self.entries[scheduler]
        kind = entry["kind"]
        out = Option(scheduler, kind)
        if s.cpu and not entry.get("cpu") and kind in HERE:
            out.why = "it runs no CPU work"
            return out
        if not s.cpu and (kind == BUILDBUDDY or (kind == DESK and not entry.get("cards"))):
            out.why = "it has no GPU: it runs CPU work alone (Bazel's host platform's actions, a test's XML spawn)"
            return out
        if not s.cpu and kind == DESK:
            why = self._cards_refuse(entry, s)
            if why:
                out.why = why
                return out
        if s.quiet and kind == BUILDBUDDY:
            out.why = "BuildBuddy's executors share their hosts: no quiet host"
            return out
        whole = entry["capacities"]["memory"]
        if whole and self.memory_units(entry, s) > whole:
            out.why = (f"it needs {s.memory_mb} MB of memory (EstimatedMemory), more than this worker's whole part of the "
                       f"machine's memory budget, {entry['memory_mb']} MB: its entrypoint would refuse it")
            return out
        why = self._box_refuses(entry, s) if kind not in HERE and not s.cpu else None
        why = why or self._healthy(entry)
        if why:
            out.why = why
            return out
        lacking = s.absent.get(scheduler) or {}
        if lacking and not lacking.get("reads_up", True):
            out.why = "none of the tiers it reads is up"
            return out
        if lacking.get("blobs") and not lacking.get("copy_to_up", True):
            out.why = f"it lacks {lacking['blobs']} inputs and no tier it reads is up to copy them into"
            return out
        out.absent_bytes = int(lacking.get("bytes") or 0)
        out.transfer = out.absent_bytes / (self.copy_rate * 1e6)
        #: THE EXPECTED RUN: its recorded runs' median, else its class's (`History.expected`), its timeout only with none
        out.expected = self.history.expected(s.digest, s.cpu, scheduler, s.timeout, s.program) or s.timeout
        if kind in HERE:
            return self._assess_here(entry, s, out)
        return self._assess_box(entry, s, out)

    @staticmethod
    def serving(entry: dict, s: Step) -> list[dict]:
        """The desk's cards that serve the GPU step (`router.card_serves`: its architecture, its grants -- a quiet host
        among them, what the machine's host agent offers -- and the card it names), in their order."""
        from fsla_devtools.graph import router

        return [c for c in entry.get("cards") or [] if router.card_serves(c, {"properties": s.properties}) is None]

    @staticmethod
    def _cards_refuse(entry: dict, s: Step) -> str | None:
        """Why no card of the desk's one worker takes the GPU step, or None: each card's reason (`router.card_serves`),
        one card's alone."""
        from fsla_devtools.graph import router

        why = [(c, router.card_serves(c, {"properties": s.properties})) for c in entry.get("cards") or []]
        if any(w is None for _, w in why):
            return None
        if len(why) == 1:
            return why[0][1]
        return "no card of it serves the step: " + "; ".join(f"card {c['index']}: {w}" for c, w in why)

    @staticmethod
    def _box_refuses(entry: dict, s: Step) -> str | None:
        """Why a box does not take the GPU step, or None: one of its platforms offers every need the step declares --
        its architecture and each grant (the one capability match, `fsla_devtools.needs.unmet`). The router's routes
        match a step by a subset of its properties, so this is the guarantee that a need beyond the route's is served
        (the router the first layer, the worker's refusal the second)."""
        from fsla_devtools import needs
        from fsla_devtools.graph import platforms, router

        props = s.properties
        if router.ARCH_PROPERTY not in props:
            return None
        asked = [props[router.ARCH_PROPERTY]] + [g for g in platforms.GRANTS if props.get(g) == router.GRANTED]
        best = None
        for p in entry.get("platforms") or []:
            offers = [p["properties"].get(router.ARCH_PROPERTY)] + [k for k, v in p["properties"].items()
                                                                    if v == router.GRANTED]
            lacking = needs.unmet(asked, offers)
            if not lacking:
                return None
            best = lacking if best is None or len(lacking) < len(best) else best
        return f"none of its platforms offers {', '.join(best or asked)}, which the step needs"

    @staticmethod
    def memory_units(entry: dict, s: Step) -> int:
        """The `MEMORY_UNIT_MB` units of a desk worker's memory the step holds there, as its entrypoint holds them
        (fsla_devtools.agent.server.hold): its need, rounded up, else its slot's share of the worker's part; 0 on an
        executor whose memory is not counted."""
        caps = entry["capacities"]
        if not caps.get("memory"):
            return 0
        if s.memory_mb:
            return -(-s.memory_mb // MEMORY_UNIT_MB)
        return max(1, caps["memory"] // max(1, entry.get("inflight") or caps["cpu"]))

    def _queue(self, entry: dict, s: Step, ready: float, card: dict | None = None) -> float:
        """THE QUEUE's wait after `ready`: until the slots the step asks of each kind -- every one, a quiet step --
        are free, and on a desk worker the memory it needs of the worker's part (`memory_units`), the steps placed on
        the executor freeing theirs at their expected ends, one past its end queued again for its run
        (`overdue_ends`). On the desk's one worker a GPU step asks the slots of its `card` (every one where it asks the
        card to itself), and a quiet step every slot of every kind, CPU and each card's: the quiet lock is the
        machine's, so it waits for the desk's every step (its drain) and holds the desk whole while it runs."""
        caps = entry["capacities"]
        scheduler = entry["scheduler"]
        key = card_key(card) if card is not None else "gpu"
        if s.quiet:
            needs = {k: caps[k] for k in caps if k != "memory"}
        elif s.cpu:
            needs = {"cpu": 1}
        elif card is not None and s.exclusive:
            needs = {key: caps[key]}
        else:
            needs = {key: s.need}
        #: THE WORKER'S MEMORY, counted like its slots (the steps on this worker alone: each worker's part is its own)
        needs["memory"] = self.memory_units(entry, s)

        def holds(k: str) -> Callable[[Reserved], int]:
            if k == "cpu":
                return lambda r: caps["cpu"] if r.quiet and entry["kind"] == DESK else r.cpu
            if k == "memory":
                return lambda r: r.memory
            if k == "gpu":
                return lambda r: r.slots
            #: a desk card's slots: the steps it holds, and a quiet step holds every card whole
            return lambda r: caps[k] if r.quiet else (r.slots if card_key_of(r.card) == k else 0)

        #: only the kinds the step asks of (T342), from the holders' standing order (`_Held.ends`, `queue_wait_held`); a
        #: quiet step's drain looks at every kind, the whole pass (`overdue_ends`)
        waits = []
        slow = []
        for k in caps:
            if not (s.quiet or (needs.get(k) and caps[k])):
                continue
            if s.quiet:
                slow.append(k)
                continue
            ends = self.reserved.ends(scheduler, k, holds(k))
            waits.append(queue_wait_held(caps[k], needs[k], ends, lambda op: self.reserved[op].begin, ready)
                         if ends else 0.0)
        held = list(self.reserved.by_scheduler.get(scheduler, {}).values()) if slow else []
        ends = {k: overdue_ends(caps[k], [(r.begin, r.end, holds(k)(r)) for r in held], ready) for k in slow}
        waits += [queue_wait(caps[k], needs[k], ends[k], ready) for k in ends if needs.get(k) and caps[k]]
        #: a quiet step waits for every step on it whatever their kinds (its drain)
        if s.quiet:
            waits.append(max([0.0, *(end - ready for k in ends for end, _ in ends[k])]))
        return max(waits, default=0.0)

    def _assess_here(self, entry: dict, s: Step, out: Option) -> Option:
        """The desk (CPU at 0) or BuildBuddy (its plan's price of the run and of the copy's transfer, `router.PLAN`)."""
        now = self.now()
        out.warm = True
        if entry["kind"] == DESK and not s.cpu:
            #: THE SERVING CARD THAT FREES FIRST (the worker's entrypoint holds the first whose lock grants it)
            out.queue_wait, chosen = min((self._queue(entry, s, now, c), c["index"]) for c in self.serving(entry, s))
            out.card = chosen
        else:
            out.queue_wait = self._queue(entry, s, now)
        if entry["kind"] == BUILDBUDDY:
            out.price_dph = float(entry["settings"].get("price_dph") or 0.0)
            per_gb = float(entry["settings"].get("transfer_usd_per_gb") or 0.0)
            out.transfer_money = per_gb * out.absent_bytes / 1e9
            out.price_source = f"its plan: ${out.price_dph:g} a running hour, ${per_gb:g} a GB of transfer"
        else:
            card = next((c for c in entry.get("cards") or [] if c["index"] == out.card), None)
            out.price_source = "the desk: 0" + (f" (card {card['index']}, {card['device']['name']}, "
                                                f"{'exclusive' if s.exclusive else 'shared'})" if card else "")
        out.time_cost = s.value / 3600.0 * (out.queue_wait + out.transfer + out.expected)
        out.money = out.price_dph / 3600.0 * out.expected + out.transfer_money
        out.total = out.time_cost + out.money
        out.ok = True
        return out

    def _assess_box(self, entry: dict, s: Step, out: Option) -> Option:
        from fsla_devtools.graph import boxes

        kind, settings, provider = entry["kind"], entry["settings"], entry["provider"]
        name = entry["name"]
        timeout = s.timeout
        now = self.now()
        book = self._book(entry)
        state, warm = self._box(name)
        if s.cpu and not warm:
            out.why = "its box is not up: CPU work goes to a box already up, never one started for it"
            return out
        lifetime = settings["minutes"] * 60.0
        wait, billed, out.start_kind = self._start_estimate(entry, provider, book, state)
        #: the steps placed on this box; its provider's book is held by every box's (`max_boxes`)
        held = list(self.reserved.by_scheduler.get(entry["scheduler"], {}).values())
        elsewhere = [r for r in self.reserved.by_kind.get(kind, {}).values() if r.scheduler != entry["scheduler"]]
        #: WHEN ITS WORKER IS READY: now where it is warm; where its start is under way, when that start should end
        #: (its money already held by the step that began it); else after a cold start of its own
        if warm:
            ready = now
        elif self._starting(name):
            ready = max(now, self.ready.get(name, now + wait))
        else:
            ready, out.start_billed = now + wait, billed
        out.start_wait = ready - now
        #: THE QUEUE: until the slots that fit the step free, by the steps placed on it and their expected ends (the
        #: operations it counts logged beside it: GPU session 4's queue grew to 41,987 s, which no replay reproduces)
        out.queue_wait = self._queue(entry, s, ready)
        #: the last `QUEUED_LOGGED` of them and the count: a line of every one made a burst's log lines grow with it
        queued = list(self.reserved.by_scheduler.get(entry["scheduler"], {}))
        out.queued, out.queued_total = queued[-QUEUED_LOGGED:], len(queued)
        begin = ready + out.queue_wait
        if warm and s.clock and "lock_clock" not in ((state.get("agent") or {}).get("offers") or []):
            #: a step that locks the clock runs only where the box's host agent offers the clock lock
            out.why = "its box's host agent offers no clock lock (gpu_clock_lock)"
            return out
        #: THE LIFE A STEP FITS (T140): its expected run within the box's end, less the margin its kill and its
        #: result's upload take (`boxes.END_MARGIN_SECS`); its timeout is the kill bound and the money's worst case, and
        #: a step whose timeout runs past the box's end is killed there (`cut_at`, the entrypoint's `boxes.DEADLINE`)
        margin = float(boxes.END_MARGIN_SECS)
        if warm:
            end = state["box"]["created"] + (state.get("minutes") or settings["minutes"]) * 60.0
            if begin + out.expected <= end - margin:
                out.warm = True
                out.cut_at = end - margin if begin + timeout > end - margin else 0.0
            elif held or s.cpu:
                out.why = (f"its box ends in {end - now:.0f} s (its start's cap), before this step's expected run "
                           f"could end ({begin - now:.0f} s to begin, its expected run {out.expected:.0f} s, "
                           f"{margin:.0f} s before the end)"
                           + (f", and {len(held)} step(s) are placed on it" if held else ""))
                return out
            else:
                #: a fresh box replaces it: its own start, then the step
                out.replace, out.queue_wait = True, 0.0
                out.start_wait, out.start_billed = wait, billed
        if not out.warm and out.start_wait + out.queue_wait + out.expected > lifetime - margin:
            out.why = (f"a fresh box lives {lifetime:.0f} s (minutes {settings['minutes']}), short of its start "
                       f"{out.start_wait:.0f} s, its queue {out.queue_wait:.0f} s, this step's expected run "
                       f"{out.expected:.0f} s and {margin:.0f} s before its end")
            return out
        if not out.warm and out.start_wait + out.queue_wait + timeout > lifetime - margin:
            out.cut_at = now + lifetime - margin
        # the worst case, at the booked price: the step's timeout and, where it begins a start, that start's billed part
        minutes = (timeout + out.start_billed) / 60.0
        out.worst = float(provider.cost(minutes, minutes))
        holding = sum(r.worst for r in [*held, *elsewhere])
        spent, ceiling = book.spent(), book.read()["ceiling"]
        limits = provider.limits() if hasattr(provider, "limits") else {}
        if s.joins:
            #: A GROUP NEVER SPLITS FOR MONEY (T402): the rounds of a timing session are placed in one burst and run
            #: one at a time, each with a timeout of 30 minutes (worst case $2.64 on Modal) that the real run (a minute)
            #: never nears; summed, they passed the box's $7 cap at the third round, which moved the group to
            #: another box with two rounds already running on this one. The first member held the group's worst case;
            #: the rest ride the same box, whose end the cap sets (`cut_at`), so they hold nothing more
            out.worst = 0.0
        elif spent + holding + out.worst > ceiling:
            out.why = (f"its book has ${ceiling - spent - holding:.2f} left of its ${ceiling:.2f} ceiling (placed steps "
                       f"hold ${holding:.2f}), this step's worst case ${out.worst:.2f} ({book.path})")
            return out
        if not s.joins and limits.get("month") is not None and book.month() + holding + out.worst > limits["month"]:
            out.why = (f"its month has ${limits['month'] - book.month() - holding:.2f} left of its "
                       f"${limits['month']:.2f} cap, this step's worst case ${out.worst:.2f}")
            return out
        if not s.joins and limits.get("run") is not None:
            so_far = 0.0
            if out.warm:
                box = state["box"]
                running = box.get("running_secs", 0.0) + (now - box["running_since"] if box.get("running_since") else 0)
                so_far = float(provider.cost(running / 60.0, (now - box["created"]) / 60.0))
            if so_far + holding + out.worst > limits["run"]:
                out.why = (f"its start's cap ${limits['run']:.2f} has ${limits['run'] - so_far - holding:.2f} left, "
                           f"this step's worst case ${out.worst:.2f}")
                return out
        out.price_dph, out.price_source = self.prices.get(kind, settings, provider, now)
        credits = self._credits_left(entry, book)
        effective = 0.0 if credits is not None and out.worst <= credits else out.price_dph
        if credits is not None:
            out.price_source += f"; credits ${credits:.2f} left this month" + (" cover it: priced at 0"
                                                                               if effective == 0 else ": list price")
        if out.warm:
            #: MARGINAL MONEY (Blake, 2026-11-29): a box already up costs only the time the step extends its life -- its
            #: idle end after the step less its idle end before it. Its idle end is when it last works (its steps'
            #: expected ends, else its last step's end, else its worker's start) plus its idle hold, never past its cap;
            #: one that has passed (its minder stops it at its next look) is now. The minder restarts the hold after the
            #: step's end, so a step inside the idle window still moves the end (T118's finding): it is charged that
            #: extension, never 0 -- a stream of steps keeping a box up pays for every hold it keeps
            box = state["box"]
            busy = max([self.last_end.get(name, state.get("registered_at") or box["created"]),
                        *(r.end for r in held)])
            cap_end = box["created"] + (state.get("minutes") or settings["minutes"]) * 60.0
            hold = self._hold(entry, book, state)
            idle_end = min(max(now, busy + hold), cap_end)
            new_end = min(max(idle_end, begin + out.expected + hold), cap_end)
            out.extends = max(0.0, new_end - idle_end)
            out.money = effective / 3600.0 * out.extends
        else:
            out.money = effective / 3600.0 * (out.start_billed + out.expected)
        out.time_cost = s.value / 3600.0 * (out.start_wait + out.queue_wait + out.transfer + out.expected)
        out.total = out.time_cost + out.money
        out.ok = True
        return out

    # -- the protocol ----------------------------------------------------------------------------------------------

    def handle(self, request: dict) -> dict:
        op = request.get("op")
        handler = {"place": self.place, "check": self.check, "done": self.done, "drain": self.drain,
                   "reap": self.reap}.get(op)
        if handler is None:
            return {"refused": f"the placer has no op {op!r}"}
        if op == "place" and not int(request.get("attempt") or 0):
            self._admit()
        asked = time.perf_counter()
        with self.lock:
            self.waited_us = round((time.perf_counter() - asked) * 1e6)
            return handler(request)

    def _admit(self) -> None:
        """A new step's `place` held while the router drains for a restart (`drain`): its stream stays open, so Bazel
        sees a slow start and no failure; released when the drain is cancelled or past its bound (a restart that never
        came). A step's later attempt is never held -- it belongs to work in flight, which the drain waits on."""
        while not self.admitting.is_set():
            left = self.drain_until - time.time()
            if left <= 0:
                self.admitting.set()
                return
            self.admitting.wait(min(left, 5.0))

    def drain(self, request: dict) -> dict:
        """THE DRAIN (T315), `{"op": "drain", "on": true|false}`: on, no new step is admitted (`_admit`) and the answer
        counts the steps placed and not ended (`in_flight`) -- the router's restart waits for it to reach 0, bounded;
        off, admission resumes."""
        if request.get("on", True):
            if self.admitting.is_set():
                self.drain_until = time.time() + DRAIN_SECS + DRAIN_SLACK_SECS
            self.admitting.clear()
            self._expire(force=True)
            return {"in_flight": len(self.reserved), "operations": sorted(self.reserved)[:20]}
        self.admitting.set()
        return {"in_flight": len(self.reserved)}

    def _expire(self, force: bool = False) -> list[str]:
        """EVERY HOLD'S END THE PLACER ITSELF SEES (T320): a hold past its worst case's end (its timeout, or its box's end,
        and the grace), and a hold whose Bazel client process is gone (`CLIENT_LOOK_SECS`; `force`: now) -- the fork's
        report of a cancelled step can be lost, and a hold nothing ends keeps its worst case against the book. Each is
        logged as its `done` (`expired`, `client_gone`); the operations let go."""
        now = self.now()
        looked = force or now - self.client_looked >= CLIENT_LOOK_SECS or now < self.client_looked
        if looked:
            self.client_looked = now
        elif now <= self.reserved.next_until:
            return []
        gone: dict[int, bool] = {}
        let_go = []
        for operation, held in list(self.reserved.items()):
            why = None
            if now > held.until:
                why = "expired"
            elif looked and held.pid and gone.setdefault(held.pid, not self.alive(held.pid)):
                why = "client_gone"
            if why is None:
                continue
            del self.reserved[operation]
            let_go.append(operation)
            self._log("done", {"operation": operation, "scheduler": held.scheduler, "attempt": held.attempt,
                               "outcome": "released", "box": held.kind, "released": why,
                               "worst_usd": round(held.worst, 4), "pid": held.pid})
        self.reserved.next_until = min((r.until for r in self.reserved.values()), default=float("inf"))
        return let_go

    def reap(self, request: dict) -> dict:
        """`{"op": "reap"}`, the one-shot reconcile of the holds: those past their end or whose client is gone let go now;
        the answer counts what is left and what it holds of each provider's budget."""
        let_go = self._expire(force=True)
        holding: dict[str, float] = {}
        for held in self.reserved.values():
            holding[held.scheduler] = round(holding.get(held.scheduler, 0.0) + held.worst, 2)
        return {"released": len(let_go), "operations": let_go[:50], "in_flight": len(self.reserved), "holding": holding}

    def step(self, request: dict) -> Step:
        """The step a place request asks about (`Step`): CPU work where it carries no GPU architecture or is a test's
        XML spawn (its program, `boxes.XML_PROGRAM`, whose timeout an executor's entrypoint holds it to)."""
        from fsla_devtools import needs as memory
        from fsla_devtools.graph import boxes, router

        props = request.get("properties") or {}
        xml = str(request.get("program") or "").endswith(boxes.XML_PROGRAM)
        cpu = xml or router.ARCH_PROPERTY not in props
        timeout = float(boxes.XML_SECS) if xml and not 0 < float(request.get("timeout_s") or 0) <= MAX_GIVEN_SECS \
            else step_timeout(request)
        return Step(timeout=timeout, digest=request.get("command_digest") or "", value=time_value(request),
                    need=int(props.get(router.SLOTS) or 1),
                    command=(request.get("headers") or {}).get(COMMAND_HEADER) or "",
                    pid=(request.get("headers") or {}).get(PID_HEADER) or "",
                    idle_hold=_secs((request.get("headers") or {}).get(IDLE_HOLD_HEADER)),
                    program=str(request.get("program") or ""),
                    clock=props.get("gpu_clock_lock") == router.GRANTED or bool(props.get(router.CLOCK_MHZ)), cpu=cpu,
                    quiet=props.get(QUIET) == router.GRANTED, absent=request.get("absent") or {},
                    properties=dict(props), exclusive=props.get("gpu_exclusive") == router.GRANTED,
                    memory_mb=None if xml else memory.memory_mb(props.get(memory.MEMORY)))

    # -- affinity ------------------------------------------------------------------------------------------------------

    def _lost(self, group: Group) -> str | None:
        """Why the group's box is lost (its executor gone from the router, its box destroyed, preempted or replaced by
        another, or a start that never brought one), or None. A box that is only stopped, or resumed with a new worker
        process, is the same box: its provider's id is the same."""
        if not group.scheduler:
            return None
        entry = self.entries.get(group.scheduler)
        if entry is None:
            return f"its executor {group.scheduler} is gone from the router"
        kind = name = entry["name"]
        if entry["kind"] in HERE:
            return None
        state, _ = self._box(name)
        ident = ((state or {}).get("box") or {}).get("id")
        if group.box is None:
            if ident:
                group.box = str(ident)
                return None
            if self._start_failed(kind) or (self.faults.get(kind) and self.faults[kind][0] >= self.group_at.get(group.key, 0)):
                return f"{kind}'s start for it failed and no box came"
            return None
        if str(ident or "") != group.box:
            return f"its box {group.box} is gone ({'no box' if not ident else 'replaced by ' + str(ident)})"
        return None

    def _invalidate(self, group: Group, why: str) -> None:
        """THE GROUP'S BOX IS LOST: the rounds it finished there are discarded (logged by operation: the record each
        carries names its box, and the assembly refuses a set from more than one), the group forgets its executor, and its
        next action -- an in-flight one placed again, a new one -- picks one box for the whole group again."""
        self._log("affinity_lost", {"key": group.key, "scheduler": group.scheduler, "box": group.box, "epoch": group.epoch,
                                    "why": why, "discarded": sorted(group.finished), "in_flight": sorted(group.placed)})
        group.finished.clear()
        group.scheduler, group.box = "", None
        group.epoch += 1

    def place(self, request: dict) -> dict:
        """THE RULE (the module docstring): the cheapest executor that takes the step, started where it must be, its
        worst case held; or the refusal naming each executor's reason."""
        from fsla_devtools.graph import boxes, router

        self.reload()
        self._expire()
        s = self.step(request)
        storm = self._faulting(s.digest)
        if storm:
            self._log("refused", {"operation": str(request.get("operation")), "step": s.digest, "why": storm})
            return {"refused": storm}
        candidates = [c for c in request.get("candidates", []) if c in self.entries]
        unknown = [c for c in request.get("candidates", []) if c not in self.entries]
        tried = set(request.get("tried") or [])
        #: AFFINITY: every action of a key is placed on the executor (the box) the first was; where that box is lost the
        #: group is invalidated and the next picks one again
        key = str(s.properties.get(router.AFFINITY) or "")
        group = self.groups.setdefault(key, Group(key)) if key else None
        if group is not None:
            lost = self._lost(group)
            if lost:
                self._invalidate(group, lost)
            if group.scheduler:
                candidates = [c for c in candidates if c == group.scheduler]
                if not candidates:
                    return {"refused": f"this step's affinity group {key!r} runs on {group.scheduler}, which is not one of "
                                       f"its candidates"}
        #: a member joining a group already on its box (one placed or finished there) rides it: no money of its own
        s.joins = group is not None and bool(group.scheduler) and bool(group.placed or group.finished)
        options = [self._assess(c, s) for c in candidates]
        if group is not None and group.scheduler and not any(o.ok for o in options) \
                and self.entries[group.scheduler]["kind"] not in HERE:
            #: the group's box cannot take this step (its end comes first, its book is spent): the box is lost to the
            #: group, which restarts together on one new box
            self._invalidate(group, f"its box cannot take this step: {options[0].why}")
            candidates = [c for c in request.get("candidates", []) if c in self.entries]
            options = [self._assess(c, s) for c in candidates]
        fresh = [o for o in options if o.ok and o.scheduler not in tried]
        takers = fresh or [o for o in options if o.ok]
        if not takers:
            reasons = [f"{o.kind}: {o.why}" for o in options] + [f"{c}: not an executor of this router" for c in unknown]
            needs = ", ".join(f"{k}={v}" for k, v in sorted((request.get("properties") or {}).items()))
            return {"refused": f"no provider takes this step ({needs}; timeout {s.timeout:.0f} s): " + "; ".join(reasons)}
        #: the smallest total; ties to the routes' order (the candidates' order: the desk, BuildBuddy, the config's)
        chosen = min(takers, key=lambda o: (round(o.total, 9), candidates.index(o.scheduler)))
        kind = chosen.kind
        name = self.entries[chosen.scheduler]["name"]
        if kind not in HERE and not chosen.warm and not self._starting(name):
            #: a box too short-lived is DESTROYED, never stopped: a stopped box resumes with its own creation and
            #: `minutes` (its watchdog's cap, `gpu.start`'s end), so a stop and a start would hand back the same short
            #: life and every step after would replace it again (live, T143 2026-11-29: four resumes of one box)
            replace = "destroy" if chosen.replace else None
            self.starts[name] = self.starter(name, _start_command(name, s.timeout, replace, s.command, s.pid, s.idle_hold),
                                             self.folder / f"start-{name}.log")
            self.ready[name] = self.now() + chosen.start_wait
            from fsla_devtools.graph import boxes

            self._log("start", {"command": s.command, "provider": kind, "step": s.digest,
                                "program": s.program, "needs": needs_of(s.properties, s.cpu), "instance": name,
                                "box": boxes.box_name(kind, "<time>", s.command)})
        operation = str(request.get("operation"))
        if group is not None:
            if not group.scheduler:
                group.scheduler = chosen.scheduler
                #: a box about to be replaced is no box of the group's: it binds to the one that comes
                state, _ = self._box(name) if kind not in HERE else (None, False)
                group.box = None if chosen.replace or not state else str((state.get("box") or {}).get("id") or "") or None
                self.group_at[key] = self.now()
            group.placed.add(operation)
        begin = self.now() + chosen.start_wait + chosen.queue_wait + chosen.transfer
        caps = self.entries[chosen.scheduler]["capacities"]
        if chosen.card >= 0:
            #: a desk card's slots: every one, asked to itself or quiet; else its need
            whole = caps[card_key_of(chosen.card)]
            gpu_slots = whole if s.quiet or s.exclusive else s.need
        else:
            gpu_slots = caps["gpu"] if s.quiet else (0 if s.cpu else s.need)
        cpu_slots = caps["cpu"] if s.quiet else (1 if s.cpu else 0)
        #: let go once its worst case would have ended: its timeout, or its box's end where that kills it first
        last = min(begin + s.timeout, chosen.cut_at + boxes.END_MARGIN_SECS) if chosen.cut_at else begin + s.timeout
        self.reserved[operation] = Reserved(operation, chosen.scheduler, kind, chosen.worst,
                                            last + RESERVE_GRACE_SECS, int(request.get("attempt") or 0),
                                            slots=gpu_slots, begin=begin, end=begin + chosen.expected, cpu=cpu_slots,
                                            timeout=s.timeout, cut_at=chosen.cut_at, properties=s.properties,
                                            program=s.program, pid=_pid(s.pid),
                                            memory=self.memory_units(self.entries[chosen.scheduler], s),
                                            card=chosen.card, quiet=s.quiet, affinity=key,
                                            epoch=group.epoch if group is not None else 0)
        if int(request.get("attempt") or 0) > 0 and kind not in HERE:
            self._book(self.entries[chosen.scheduler]).note("retries", {
                "operation": operation, "step": s.digest, "attempt": int(request["attempt"]),
                "tried": sorted(tried), "why": (request.get("why") or "")[-500:], "worst_usd": round(chosen.worst, 4)})
        self._log("place", {"operation": operation, "step": s.digest, "timeout_s": s.timeout, "time_value_dph": s.value,
                            "waited_us": getattr(self, "waited_us", 0),
                            "cpu": s.cpu, "quiet": s.quiet, "program": request.get("program"), "memory_mb": s.memory_mb,
                            "needs": needs_of(s.properties, s.cpu), "command": s.command, "pid": s.pid,
                            "idle_hold_s": s.idle_hold, "box": name, "chosen": chosen.scheduler,
                            **({"affinity": key, "affinity_epoch": group.epoch, "affinity_box": group.box}
                               if group is not None else {}),
                            "options": [dict(vars(o)) for o in options]})
        return {"scheduler": chosen.scheduler}

    def check(self, request: dict) -> dict:
        """A step waiting in its provider's queue: a fault where that provider's start failed, or where its box is gone
        -- no worker up and no start under way (a lost box: its scheduler re-queued the step, which no worker will
        take). The desk and BuildBuddy are never faulted here."""
        entry = self.entries.get(request.get("scheduler"))
        if entry is None or entry["kind"] in HERE:
            return {}
        kind = entry["name"]
        why = self._start_failed(kind)
        fault = self.faults.get(kind)
        held = self.reserved.get(str(request.get("operation")))
        if why or (fault and held and fault[0] >= held.at):
            return {"fault": f"{kind}: {why or fault[1]}"}
        group = self.groups.get(held.affinity) if held and held.affinity else None
        if group is not None and held.epoch < group.epoch:
            #: its group's box was lost after it was placed (the fork asks while it waits in the queue): the fork places
            #: it again, with the rest of the group, on the group's new box
            return {"fault": f"{kind}: its affinity group {held.affinity!r} moved to another box"}
        _, warm = self._box(kind)
        if not warm and not self._starting(kind):
            return {"fault": f"{kind}: its box is gone (no worker is up and no start is under way)"}
        return {}

    def done(self, request: dict) -> dict:
        """An attempt's end: its worst case let go, its executor's last end noted, a result's duration recorded as its
        step's (and, CPU work, among the CPU steps'); a step killed at its box's end (`cut`) recorded as that, its run a
        bound and never a sample."""
        operation = str(request.get("operation"))
        held = self.reserved.get(operation)
        cpu = cut = False
        if held and held.scheduler == request.get("scheduler"):
            cpu = held.cpu > 0 and held.slots == 0
            cut = self._cut(held, request)
            del self.reserved[operation]
            group = self.groups.get(held.affinity)
            if group is not None:
                group.placed.discard(operation)
                if request.get("outcome") == "result" and group.scheduler == held.scheduler:
                    group.finished[operation] = group.epoch
        entry = self.entries.get(request.get("scheduler"))
        if entry is not None:
            self.last_end[entry["name"]] = self.now()
        digest = request.get("command_digest") or ""
        if request.get("outcome") == "fault" and digest and NO_STORE_UP not in str(request.get("error") or ""):
            kept = self.step_faults.setdefault(digest, [])
            kept.append((self.now(), str(request.get("error") or "no result")[-300:]))
            del kept[:-(MAX_RETRIES + 1)]
        elif request.get("outcome") in ("result", "timeout", "cached"):
            self.step_faults.pop(digest, None)
        if request.get("outcome") in ("result", "timeout") and request.get("duration_s"):
            self.history.record(digest, float(request["duration_s"]), str(request.get("scheduler")), cpu, cut,
                                held.program if held else "")
        elif cut and held:
            #: no result came back (the box ended before it was told): the time it ran is the bound
            self.history.record(digest, max(0.0, self.now() - held.begin), str(request.get("scheduler")), cpu, cut,
                                held.program)
        self._log("done", {**{k: request.get(k) for k in ("operation", "scheduler", "attempt", "outcome", "exit_code",
                                                            "duration_s", "retried", "error")},
                           "box": entry["name"] if entry is not None else None,
                           **({"cut_at_box_end": True, "cut_at": round(held.cut_at, 1), "timeout_s": held.timeout}
                              if cut else {})})
        if request.get("outcome") == "result" and request.get("exit_code") == REFUSED_EXIT:
            self._routing_bug(request, held, entry)
        return {}

    def _faulting(self, digest: str) -> str | None:
        """Why a step is refused for faulting (`STEP_FAULT_SECS`), or None: its last `MAX_RETRIES` + 1 attempts, over
        every operation of it, each ended without a result within the window."""
        kept = [f for f in self.step_faults.get(digest, []) if self.now() - f[0] < STEP_FAULT_SECS]
        self.step_faults[digest] = kept
        if not digest or len(kept) < MAX_RETRIES + 1:
            if not kept:
                self.step_faults.pop(digest, None)
            return None
        again = STEP_FAULT_SECS - (self.now() - kept[-1][0])
        return (f"this step's last {len(kept)} attempts ended without a result (the last: {kept[-1][1]}); it is placed "
                f"again in {again:.0f} s, or once its executors are fixed and the placer restarted")

    def _routing_bug(self, request: dict, held: Reserved | None, entry: dict | None) -> None:
        """A ROUTING BUG (Blake, 2026-11-29: the router is the first layer, the worker the second): the worker refused
        the step before it ran, since its machine can never grant one of its needs (the entrypoint's exit
        `REFUSED_EXIT`, its reason on the step's stderr) -- so this placer placed it where a need cannot be served.
        Logged with the action, the executor, its needs and the ones the executor's entry lacks, never retried (a
        non-zero exit is a result)."""
        from fsla_devtools.graph import platforms, router

        props = held.properties if held else {}
        needs = sorted(k for k, v in props.items() if k in platforms.GRANTS and v == router.GRANTED)
        if props.get(router.ARCH_PROPERTY):
            needs.insert(0, f"{router.ARCH_PROPERTY}={props[router.ARCH_PROPERTY]}")
        lacking: list[str] | str = "unknown (the step was not placed by this placer)"
        if entry is not None and held is not None:
            if entry["kind"] == DESK and props.get(router.ARCH_PROPERTY) and entry.get("cards"):
                lacking = self._cards_refuse(entry, Step(0, "", 0, properties=props)) or "none by its entry"
            elif entry["kind"] in HERE:
                lacking = "a GPU" if props.get(router.ARCH_PROPERTY) else "none by its entry"
            else:
                lacking = "none by its entry: its box's agent offers less than its platforms grant"
        record = {"operation": request.get("operation"), "scheduler": request.get("scheduler"),
                  "step": request.get("command_digest"), "needs": needs, "lacking": lacking,
                  "why": "the worker refused the step before it ran: its machine can never grant a need the step "
                         "declares, so the placer placed it where that need cannot be served"}
        self._log("routing_bug", record)
        print(f"placer: ROUTING BUG -- {json.dumps(record, sort_keys=True)}", file=sys.stderr, flush=True)

    def _cut(self, held: Reserved, request: dict) -> bool:
        """Whether an attempt placed where its box's end comes before its timeout (`Reserved.cut_at`) was killed at
        that end: a timeout before its own (the entrypoint's `boxes.DEADLINE`), or no result once the box's end came."""
        if not held.cut_at:
            return False
        if request.get("outcome") == "timeout":
            secs = request.get("duration_s")
            return secs is None or float(secs) < held.timeout
        return request.get("outcome") == "fault" and self.now() >= held.cut_at

    # -- the provider's own reads, off the dispatch path -----------------------------------------------------------

    def refresh(self) -> list[str]:
        """Each provider's price read again where a day passed, and its book reconciled against its billed total where
        its API gives one (as of the date it names); what was done, one line a provider. The steps' durations
        written where they changed."""
        said = []
        self.history.flush()
        for entry in self.entries.values():
            if entry["kind"] in HERE or entry["name"] != entry["kind"]:
                continue
            kind, settings, provider = entry["kind"], entry["settings"], entry["provider"]
            try:
                price = self.prices.refresh(kind, settings, provider, self.now())
                said.append(f"{kind}: price {'from the machine config' if price is None else price}")
            except (OSError, SystemExit, ValueError) as unread:
                said.append(f"{kind}: price unread ({unread})")
            said.append(f"{kind}: {reconcile(kind, settings, provider)}")
        return said

    def _spawn(self, kind: str, argv: list[str], log: Path) -> subprocess.Popen:
        from fsla_devtools.graph import front_door, router

        env = router.service_env(front_door.CHECKOUT)
        print(f"placer: starting the {kind} box on demand: {' '.join(argv)}", file=sys.stderr, flush=True)
        with open(log, "ab") as out:
            return subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=out, stderr=out, env=env,
                                    start_new_session=True)

    def client_left(self) -> None:
        """A client gone before its answer (NativeLink's scheduler gave up on its deadline, or a probe closed): counted,
        and said once, never a traceback a request (T342: 2,190 in a day)."""
        self.left += 1
        if self.left == 1:
            print("placer: a client left before its answer (counted; not said again)", file=sys.stderr, flush=True)

    def _log(self, what: str, record: dict) -> None:
        if self.log_file is None:
            self.log_file = open(self.folder / "placements.jsonl", "a", buffering=1)  # noqa: SIM115 -- the placer's life
        self.log_file.write(json.dumps({"t": round(self.now(), 1), "op": what, **record}, default=str) + "\n")


def reconcile(kind: str, settings: dict, provider: Any, now: float | None = None, force: bool = False) -> str:
    """THE RECONCILIATION of a provider's book (`Book.reconcile`), at most once a day: its billed total since the book's
    first session, where its API gives one, beside each session's booked and billed dollars where the provider's report
    attributes them (`billed_sessions`), each session so attributed repriced at its billed dollars (T366: the book counts
    actual dollars). `force` reads again within the day. Says what it did."""
    from fsla_devtools.graph import boxes

    book = boxes.book(kind, settings)
    try:
        data = book.read()
    except SystemExit as missing:
        return f"not reconciled: {missing}"
    last = (data.get("billed") or {}).get("checked")
    stamp = time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime(now or time.time()))
    if last and last[:10] == stamp[:10] and not force:
        return f"reconciled today ({data['billed']['as_of']}: ${data['billed']['dollars']:.2f})"
    if not hasattr(provider, "billed"):
        return "not reconciled: its provider gives no billed total"
    since = min((s["date"] for s in data["sessions"]), default=None)
    try:
        billed = provider.billed(since)
    except (OSError, SystemExit, ValueError) as unread:
        return f"not reconciled: {unread}"
    if billed.dollars is None:
        return f"not reconciled: {billed.source}: {billed.why}"
    record = book.reconcile(billed)
    return (f"reconciled: billed ${record['dollars']:.2f} as of {record['as_of']} ({record['source']}), "
            f"counted ${record['booked_to_then']:.2f} to then; {record.get('repriced', 0)} of "
            f"{record.get('sessions_in_bill', 0)} sessions repriced at their billed "
            f"dollars, by month {record.get('by_month', 'unknown')}")


# -- the server ------------------------------------------------------------------------------------------------------


class _Handler(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        try:
            line = self.rfile.readline()
        except OSError:
            return self.server.placer.client_left()
        if not line:
            return self.server.placer.client_left()
        try:
            answer = self.server.placer.handle(json.loads(line))
        except Exception as failed:  # noqa: BLE001 -- the router hears the placer's failure as a refusal, never a hang
            answer = {"refused": f"the placer failed: {type(failed).__name__}: {failed}"}
        try:
            self.wfile.write((json.dumps(answer) + "\n").encode())
            self.wfile.flush()
        except OSError:
            self.server.placer.client_left()

    def finish(self) -> None:
        #: the client's pipe closed under the final flush: `handle` already counted it
        with contextlib.suppress(OSError):
            super().finish()


class _Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True
    request_queue_size = BACKLOG


def socket_path(folder: Path) -> Path:
    path = folder / SOCKET
    if len(str(path)) > SOCKET_MAX:
        raise SystemExit(f"the placer's socket {path} is longer than a Unix socket's {SOCKET_MAX} bytes: a shorter "
                         "machine.build_cache")
    return path


def ask(folder: Path, request: dict, timeout: float = 10.0) -> dict:
    """One request to the placer served in `folder` (a line of JSON each way); its answer, or `{"refused": why}` where
    no placer answers or it does not know the op."""
    import socket

    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(timeout)
            sock.connect(str(socket_path(folder)))
            sock.sendall((json.dumps(request) + "\n").encode())
            return json.loads(sock.makefile().readline())
    except (OSError, ValueError) as why:
        return {"refused": f"no placer answered: {why}"}


def spawn(folder: Path) -> subprocess.Popen:
    """THE PLACER'S PROCESS (`python -m fsla_devtools.graph.placement serve FOLDER`, the router's supervisor's child): its
    socket bound before this returns, its output in `FOLDER/placer.log`; it ends with its parent."""
    from fsla_devtools.graph import front_door, router

    path = socket_path(folder)
    path.unlink(missing_ok=True)
    env = router.service_env(front_door.CHECKOUT)
    with open(folder / "placer.log", "ab") as log:
        proc = subprocess.Popen([sys.executable, "-m", "fsla_devtools.graph.placement", "serve", str(folder)],
                                stdin=subprocess.DEVNULL, stdout=log, stderr=log, env=env, cwd=folder)
    deadline = time.time() + 30
    while not path.exists() and proc.poll() is None and time.time() < deadline:
        time.sleep(0.05)
    return proc


def main(argv: list[str]) -> int:
    """`serve FOLDER`: the placer on its socket in FOLDER until its parent (the router's supervisor) is gone."""
    if argv[:1] != ["serve"] or len(argv) != 2:
        raise SystemExit("usage: python -m fsla_devtools.graph.placement serve FOLDER")
    from fsla_devtools.graph import router

    parent = os.getppid()
    serve(router.settings(), Path(argv[1]))
    while os.getppid() == parent:
        time.sleep(1)
    return 0


def serve(routing: dict, folder: Path, refresh_secs: float = 3600.0) -> _Server:
    """The placer on its socket in `folder`, served by threads of this process (the router's supervisor), and its
    providers' prices and books refreshed off the dispatch path (`Placer.refresh`, its first at once)."""
    placer = Placer(routing, folder, watch=config.file("router"))
    path = socket_path(folder)
    path.unlink(missing_ok=True)
    server = _Server(str(path), _Handler)
    server.placer = placer
    threading.Thread(target=server.serve_forever, daemon=True, name="placer").start()

    def refresh() -> None:
        while True:
            for line in placer.refresh():
                print(f"placer: {line}", flush=True)
            time.sleep(refresh_secs)

    threading.Thread(target=refresh, daemon=True, name="placer refresh").start()

    def upkeep() -> None:
        """What a request never waits on (T342): the credits read every `CREDITS_SECS`, the history written every
        `HISTORY_WRITE_SECS`."""
        credits_at = 0.0
        while True:
            if time.monotonic() - credits_at >= CREDITS_SECS:
                credits_at = time.monotonic()
                placer.refresh_credits()
            try:
                placer.history.flush()
            except OSError as unwritten:
                print(f"placer: the steps' durations unwritten ({unwritten})", file=sys.stderr, flush=True)
            time.sleep(HISTORY_WRITE_SECS)

    threading.Thread(target=upkeep, daemon=True, name="placer upkeep").start()
    return server


__all__ = ["BUILDBUDDY", "COMMAND_HEADER", "CPU_CLASS", "GPU_CLASS", "DEFAULT_STEP_SECS", "DESK", "HEADERS", "History",
           "IDLE_HOLD_HEADER", "MAX_RETRIES", "Option", "PID_HEADER", "Placer", "Prices", "QUIET", "ROUTER_COMMAND",
           "SOCKET", "Step", "DRAIN_SECS", "PLACE_ANSWER_SECS", "ask",
           "TIME_VALUE_HEADER", "IMAGE_REBUILD_SECS", "cold_medians", "start_medians", "command_flags", "idle_hold_flags",
           "needs_of",
           "overdue_ends", "pid_alive", "program_class", "queue_wait", "reconcile", "serve", "socket_path", "spawn",
           "step_timeout", "time_value", "urgency_flags"]


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
