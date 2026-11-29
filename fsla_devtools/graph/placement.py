"""THE PLACEMENT: which provider runs a GPU step, decided by the router at dispatch (Blake, 2026-11-29: placement lives
in the router, not Bazel; the router places a GPU step at dispatch by lowest expected cost). Bazel sees one execution
platform per need set and never a provider (fsla_devtools.graph.platforms), so a result is one cache entry whichever
provider ran it; the router's platform router sends each action of a platform the providers serve to the scheduler its
placer chooses (our NativeLink fork's placed routes, `place`), and the placer is this module, served by the router's
supervisor on a Unix socket (`serve`, `SOCKET`).

THE RULE, for each step the router asks about (`Placer.place`):
1. THE FILTER: a provider serves the step's needs (its route lists it); it COVERS THE STEP'S TIMEOUT -- a warm box the
   time left before its absolute end (its start plus its `minutes`, the watchdog's cap: the idle hold is the lease, the
   cap the absolute maximum), a fresh one its `minutes` less its start -- and a warm box ending too soon is replaced by a
   fresh one only while no step runs on it; it HAS BUDGET -- the step's worst case (its timeout at the booked price, plus
   a start where none is warm), with every step already placed on it, within the provider's spend book ceiling, its
   calendar month's cap and its start's own cap (`limits`); it is HEALTHY -- its key file present, no start of it failed
   in the last `FAULT_SECS`.
2. THE COST of each left (Blake, 2026-11-29: "we are always billing for my time rate, and then sometimes billing the
   providers rate, and just pick the smallest"): the time value (`host.gpu_time_value_dph`, dollars an hour of waiting,
   a placeholder the developer sets; one command's by `--gpu_urgency`, `TIME_VALUE_HEADER`) times the expected time to
   the result -- the queue's wait (until a slot that fits the step frees on that provider, by the expected ends of the
   steps placed on it: 0 where one is free; a busy provider wins while its wait is short), the start's wait (0 on a
   warm worker, else the median of its cold starts' waits: asked to first step) and the expected run (the step's
   recorded durations' median, else its timeout) -- plus the provider's money: its
   start's billed part (billing begins to first step) and the run at its price (`price`, the provider's source of truth,
   cached a day; 0 while monthly credits cover the step's worst case, the list price after). The smallest wins; ties go
   to the machine config's order. A provider that must start is started on demand (`bazel --gpu start`, detached).
3. NOTHING LEFT: the router refuses the step at dispatch, naming each provider's reason.

THE RUNAWAY GUARDS (Blake asked how spend is bounded): the budget filter above; at most `MAX_RETRIES` retries of one
step across providers, each booked in the provider's book (`retries`), and only for an attempt that ended without a
result (a lost worker, a box that never came: the fork's placed routes) -- a non-zero exit is a result, never retried;
every start's own guards (fsla_devtools.graph.gpu: the book's refusal, the watchdog, the box's own idle guard and
`shutdown -h` at its cap); and each provider's book reconciled daily against its billed total where its API gives one
(`refresh`).
"""
from __future__ import annotations

import contextlib
import json
import os
import socketserver
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from fsla_devtools import config

#: a step's timeout where the router gives none: a test's is REAPI's Action.timeout; a device action's its exec property
#: `action_timeout_s` (fsla_devtools.graph.router.TIMEOUT: Bazel 9.3.1 drops a build action's timeout requirement)
DEFAULT_STEP_SECS = 3600
#: a timeout past this many seconds (thirty days) is no timeout at all
MAX_GIVEN_SECS = 30 * 86400
#: the router's retries of one step across providers (the fork's `placer.max_retries`)
MAX_RETRIES = 2
#: the client header that sets one command's time value (the front door's `--gpu_urgency`), dollars an hour
TIME_VALUE_HEADER = "x-fsla-time-value"
#: the client header naming the ledger task of the command (its `FSLA_TASK`): the owner of a box its step starts
TASK_HEADER = "x-fsla-task"
#: the headers the router hands the placer (the fork's `placer.headers`)
HEADERS = (TIME_VALUE_HEADER, TASK_HEADER)
#: `--gpu_urgency`'s words: `batch`, the cheapest money alone
URGENCIES = {"batch": 0.0}
#: a step's recorded durations kept, the median of which is its expected run
HISTORY = 5
#: a provider whose start failed is not placed on for this long
FAULT_SECS = 600
#: how long a price, the month's credits and a reconciliation hold before they are read again
PRICE_SECS = 86400
CREDITS_SECS = 600
#: a placement the router never reported the end of is let go this long after its worst case would have ended
RESERVE_GRACE_SECS = 600
#: the placer's socket in the router's state directory (fsla_devtools.graph.router.state_dir)
SOCKET = "placer.sock"
#: a Unix socket's path is at most this long
SOCKET_MAX = 107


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
    start_billed: float = 0.0
    #: the wait for a slot that fits it, after the worker is ready
    queue_wait: float = 0.0
    #: a warm box that ends before the step would: a fresh one replaces it
    replace: bool = False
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
    #: the slots it holds and when it should begin and end (its expected run), the queue's model
    slots: int = 1
    begin: float = 0.0
    end: float = 0.0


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
    return float(config.machine("host.gpu_time_value_dph"))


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


def queue_wait(capacity: int, need: int, held: list[tuple[float, int]], ready: float) -> float:
    """THE QUEUE WAIT, seconds after `ready`: until `need` of a box's `capacity` slots are free, the steps placed on it
    (`held`: each its expected end and its slots) freeing theirs at their ends; 0 where a fitting slot is free."""
    need = max(1, min(need, capacity))
    for t in sorted({ready, *(end for end, _ in held if end > ready)}):
        if capacity - sum(slots for end, slots in held if end > t) >= need:
            return t - ready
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


class History:
    """THE STEPS' DURATIONS, by the step (its command's digest), in the router's state directory: the last `HISTORY`
    runs of each, any provider's."""

    def __init__(self, path: Path):
        self.path = path

    def read(self) -> dict:
        try:
            return json.loads(self.path.read_text())
        except (OSError, ValueError):
            return {}

    def expected(self, step: str) -> float | None:
        from fsla_devtools.graph import boxes

        runs = self.read().get(step or "", [])
        return boxes.median([r["secs"] for r in runs]) if runs else None

    def record(self, step: str, secs: float, scheduler: str) -> None:
        if not step:
            return
        data = self.read()
        data[step] = [*data.get(step, []), {"secs": round(secs, 2), "scheduler": scheduler,
                                            "at": round(time.time())}][-HISTORY:]
        tmp = self.path.with_name(f".{self.path.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(data, indent=1, sort_keys=True) + "\n")
        tmp.replace(self.path)


class Prices:
    """THE PROVIDERS' PRICES, cached with their time in the router's state directory and read again after
    `PRICE_SECS`; the machine config's `price_dph` replaces a provider's own."""

    def __init__(self, path: Path):
        self.path = path

    def read(self) -> dict:
        try:
            return json.loads(self.path.read_text())
        except (OSError, ValueError):
            return {}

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
        if cached and now - cached.get("at", 0) < PRICE_SECS:
            return cached
        found = provider.price()
        data = self.read()
        data[kind] = {"dph": found.dph, "source": found.source, "at": now}
        tmp = self.path.with_name(f".{self.path.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(data, indent=1, sort_keys=True) + "\n")
        tmp.replace(self.path)
        return data[kind]


def task_of(request: dict) -> str | None:
    """The ledger task a step's start is owned by: its command's (`TASK_HEADER`), else the router's own (`FSLA_TASK`
    of the command that started it), else None."""
    from fsla_devtools.graph import boxes

    found = (request.get("headers") or {}).get(TASK_HEADER) or os.environ.get(boxes.OWNER_ENV)
    return found if found and boxes.OWNER.fullmatch(found) else None


def task_flags(env: dict | None = None) -> list[str]:
    """The front door's Bazel flag naming the command's task to the router (its `FSLA_TASK`), none without one."""
    from fsla_devtools.graph import boxes

    task = (os.environ if env is None else env).get(boxes.OWNER_ENV)
    return [f"--remote_exec_header={TASK_HEADER}={task}"] if task and boxes.OWNER.fullmatch(task) else []


def _start_command(kind: str, timeout: float, replace: str | None, task: str) -> list[str]:
    """The detached start of a provider's box for a step of `timeout` (`bazel --gpu start --for-secs`), owned by `task`,
    after ending a box too short-lived (`replace`: its stop or destroy)."""
    gpu = [sys.executable, "-m", "fsla_devtools.graph.gpu", "--provider", kind]
    start = [*gpu, "start", "--for-secs", str(int(timeout)), "--task", task]
    if not replace:
        return start
    import shlex

    return ["bash", "-c", f"{shlex.join([*gpu, replace])} && {shlex.join(start)}"]


class Placer:
    """The router's placer over its provider entries (`router.providers`), keeping the steps placed and not ended
    (`reserved`), the starts it made, and the faults it saw."""

    def __init__(self, routing: dict, folder: Path, now: Callable[[], float] = time.time,
                 starter: Callable[[str, list[str], Path], Any] | None = None):
        from fsla_devtools.graph import boxes, router

        self.folder = folder
        self.now = now
        self.starter = starter or self._spawn
        self.entries: dict[str, dict] = {}
        for entry in router.providers(routing):
            settings = boxes.filled(boxes.schemas()[entry["kind"]], entry["settings"])
            slots = [int(v) for p in entry["platforms"] for k, v in p["properties"].items() if k in router.CONSUMABLE]
            self.entries[entry["scheduler"]] = {**entry, "settings": settings, "capacity": max(slots, default=1),
                                                "provider": boxes.provider(entry["kind"], entry["settings"])}
        self.order = list(self.entries)
        self.history = History(folder / "steps.json")
        self.prices = Prices(folder / "prices.json")
        self.reserved: dict[str, Reserved] = {}
        self.starts: dict[str, Any] = {}
        self.faults: dict[str, tuple[float, str]] = {}
        self.credits: dict[str, tuple[float, float]] = {}
        #: when each start under way should have its worker ready
        self.ready: dict[str, float] = {}
        self.lock = threading.RLock()

    # -- what a provider is now ------------------------------------------------------------------------------------

    def _book(self, entry: dict):
        from fsla_devtools.graph import boxes

        return boxes.book(entry["kind"], entry["settings"])

    def _box(self, kind: str) -> tuple[dict | None, bool]:
        """A provider's box state and whether its worker is warm (up: running, its tunnel open)."""
        from fsla_devtools.graph import gpu

        state = gpu.read_state(kind)
        return state, gpu.up(state)

    def _starting(self, kind: str) -> bool:
        proc = self.starts.get(kind)
        return proc is not None and proc.poll() is None

    def _start_failed(self, kind: str) -> str | None:
        """Why its last start failed (and the fault recorded), or None."""
        proc = self.starts.get(kind)
        if proc is None or proc.poll() in (None, 0):
            return None
        log = self.folder / f"start-{kind}.log"
        tail = log.read_text(errors="replace").strip().splitlines()[-3:] if log.exists() else []
        why = f"its start failed (exit {proc.returncode}): {' / '.join(tail)[-300:]}"
        self.faults[kind] = (self.now(), why)
        del self.starts[kind]
        self.ready.pop(kind, None)
        return why

    def _healthy(self, entry: dict) -> str | None:
        from fsla_devtools.graph import router

        kind = entry["kind"]
        ok, what, fix = router.key_file_row(f"{kind}'s key file", entry["settings"]["key_file"])
        if not ok:
            return f"{what} ({fix})"
        self._start_failed(kind)
        fault = self.faults.get(kind)
        if fault and self.now() - fault[0] < FAULT_SECS:
            return f"unhealthy for {FAULT_SECS} s after a fault {self.now() - fault[0]:.0f} s ago: {fault[1]}"
        return None

    def _credits_left(self, entry: dict, book: Any) -> float | None:
        provider = entry["provider"]
        if not hasattr(provider, "credits"):
            return None
        kind = entry["kind"]
        cached = self.credits.get(kind)
        if cached is None or self.now() - cached[0] >= CREDITS_SECS:
            try:
                cached = (self.now(), float(provider.credits(book.month())))
            except (OSError, SystemExit, ValueError, KeyError) as unread:
                print(f"placer: {kind}'s credits unread ({unread}); none counted", file=sys.stderr, flush=True)
                cached = (self.now(), 0.0)
            self.credits[kind] = cached
        return max(0.0, cached[1] - sum(r.worst for r in self.reserved.values() if r.kind == kind))

    # -- one provider's answer -------------------------------------------------------------------------------------

    def assess(self, scheduler: str, timeout: float, step: str, value_dph: float, need: int = 1,
               task: str | None = None, clock: bool = False) -> Option:
        """One provider's answer to a step of `timeout` seconds (its command's digest `step`) asking `need` of its box's
        slots (`gpu_slots`), at `value_dph` dollars an hour of waiting: the filter, then the cost."""
        entry = self.entries[scheduler]
        kind, settings, provider = entry["kind"], entry["settings"], entry["provider"]
        out = Option(scheduler, kind)
        why = self._healthy(entry)
        if why:
            out.why = why
            return out
        now = self.now()
        book = self._book(entry)
        state, warm = self._box(kind)
        lifetime = settings["minutes"] * 60.0
        wait, billed = cold_medians([*book.samples(), *((state or {}).get("cold_starts") or [])], provider.avoids,
                                    provider.cold_start_secs)
        held = [r for r in self.reserved.values() if r.kind == kind]
        out.expected = self.history.expected(step) or timeout
        #: WHEN ITS WORKER IS READY: now where it is warm; where its start is under way, when that start should end
        #: (its money already held by the step that began it); else after a cold start of its own
        if warm:
            ready = now
        elif self._starting(kind):
            ready = max(now, self.ready.get(kind, now + wait))
        else:
            ready, out.start_billed = now + wait, billed
        out.start_wait = ready - now
        #: THE QUEUE: until a slot that fits the step frees, by the steps placed on it and their expected ends
        out.queue_wait = queue_wait(entry["capacity"], need, [(r.end, r.slots) for r in held], ready)
        begin = ready + out.queue_wait
        if warm and clock and "lock_clock" not in ((state.get("agent") or {}).get("offers") or []):
            #: a step that locks the clock runs only where the box's host agent offers the clock lock
            out.why = "its box's host agent offers no clock lock (gpu_clock_lock)"
            return out
        if warm:
            end = state["box"]["created"] + (state.get("minutes") or settings["minutes"]) * 60.0
            if begin + timeout <= end:
                out.warm = True
            elif held:
                out.why = (f"its box ends in {end - now:.0f} s (its start's cap), before this step could end ("
                           f"{begin - now:.0f} s to begin, its timeout {timeout:.0f} s), and {len(held)} step(s) are "
                           "placed on it")
                return out
            else:
                #: a fresh box replaces it: its own start, then the step
                out.replace, out.queue_wait = True, 0.0
                out.start_wait, out.start_billed = wait, billed
        task = task if task is not None else task_of({})
        if (not out.warm and not self._starting(kind)) and not task:
            out.why = ("its box must start, and no ledger task owns the start (the command's FSLA_TASK, the "
                       f"{TASK_HEADER} header)")
            return out
        if not out.warm and out.start_wait + out.queue_wait + timeout > lifetime:
            out.why = (f"a fresh box lives {lifetime:.0f} s (minutes {settings['minutes']}), short of its start "
                       f"{out.start_wait:.0f} s, its queue {out.queue_wait:.0f} s and this step's timeout {timeout:.0f} s")
            return out
        # the worst case, at the booked price: the step's timeout and, where it begins a start, that start's billed part
        minutes = (timeout + out.start_billed) / 60.0
        out.worst = float(provider.cost(minutes, minutes))
        holding = sum(r.worst for r in held)
        spent, ceiling = book.spent(), book.read()["ceiling"]
        limits = provider.limits() if hasattr(provider, "limits") else {}
        if spent + holding + out.worst > ceiling:
            out.why = (f"its book has ${ceiling - spent - holding:.2f} left of its ${ceiling:.2f} ceiling (placed steps "
                       f"hold ${holding:.2f}), this step's worst case ${out.worst:.2f} ({book.path})")
            return out
        if limits.get("month") is not None and book.month() + holding + out.worst > limits["month"]:
            out.why = (f"its month has ${limits['month'] - book.month() - holding:.2f} left of its "
                       f"${limits['month']:.2f} cap, this step's worst case ${out.worst:.2f}")
            return out
        if limits.get("run") is not None:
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
        out.time_cost = value_dph / 3600.0 * (out.start_wait + out.queue_wait + out.expected)
        out.money = effective / 3600.0 * (out.start_billed + out.expected)
        out.total = out.time_cost + out.money
        out.ok = True
        return out

    # -- the protocol ----------------------------------------------------------------------------------------------

    def handle(self, request: dict) -> dict:
        op = request.get("op")
        handler = {"place": self.place, "check": self.check, "done": self.done}.get(op)
        if handler is None:
            return {"refused": f"the placer has no op {op!r}"}
        with self.lock:
            return handler(request)

    def _expire(self) -> None:
        now = self.now()
        for operation, held in list(self.reserved.items()):
            if now > held.until:
                del self.reserved[operation]

    def place(self, request: dict) -> dict:
        """THE RULE (the module docstring): the cheapest provider that takes the step, started where it must be, its
        worst case held; or the refusal naming each provider's reason."""
        self._expire()
        timeout = step_timeout(request)
        value = time_value(request)
        step = request.get("command_digest") or ""
        candidates = [c for c in request.get("candidates", []) if c in self.entries]
        unknown = [c for c in request.get("candidates", []) if c not in self.entries]
        tried = set(request.get("tried") or [])
        from fsla_devtools.graph import router

        need = int((request.get("properties") or {}).get(router.SLOTS) or 1)
        task = task_of(request)
        clock = (request.get("properties") or {}).get("gpu_clock_lock") == router.GRANTED
        options = [self.assess(c, timeout, step, value, need, task, clock) for c in candidates]
        fresh = [o for o in options if o.ok and o.scheduler not in tried]
        takers = fresh or [o for o in options if o.ok]
        if not takers:
            reasons = [f"{o.kind}: {o.why}" for o in options] + [f"{c}: not a provider of this router" for c in unknown]
            needs = ", ".join(f"{k}={v}" for k, v in sorted((request.get("properties") or {}).items()))
            return {"refused": f"no provider takes this step ({needs}; timeout {timeout:.0f} s): " + "; ".join(reasons)}
        #: the smallest total; ties to the machine config's order (the candidates' order is the route's, the config's)
        chosen = min(takers, key=lambda o: (round(o.total, 9), candidates.index(o.scheduler)))
        kind = chosen.kind
        if not chosen.warm and not self._starting(kind):
            state, _ = self._box(kind)
            replace = None
            if chosen.replace:
                replace = "stop" if self.entries[chosen.scheduler]["provider"].stops else "destroy"
            self.starts[kind] = self.starter(kind, _start_command(kind, timeout, replace, task),
                                             self.folder / f"start-{kind}.log")
            self.ready[kind] = self.now() + chosen.start_wait
        operation = str(request.get("operation"))
        begin = self.now() + chosen.start_wait + chosen.queue_wait
        self.reserved[operation] = Reserved(operation, chosen.scheduler, kind, chosen.worst,
                                            begin + timeout + RESERVE_GRACE_SECS, int(request.get("attempt") or 0),
                                            slots=need, begin=begin, end=begin + chosen.expected)
        if int(request.get("attempt") or 0) > 0:
            self._book(self.entries[chosen.scheduler]).note("retries", {
                "operation": operation, "step": step, "attempt": int(request["attempt"]),
                "tried": sorted(tried), "why": (request.get("why") or "")[-500:], "worst_usd": round(chosen.worst, 4)})
        self._log("place", {"operation": operation, "step": step, "timeout_s": timeout, "time_value_dph": value,
                            "chosen": chosen.scheduler, "options": [asdict(o) for o in options]})
        return {"scheduler": chosen.scheduler}

    def check(self, request: dict) -> dict:
        """A step waiting in its provider's queue: a fault where that provider's start failed, or where its box is gone
        -- no worker up and no start under way (a lost box: its scheduler re-queued the step, which no worker will
        take)."""
        entry = self.entries.get(request.get("scheduler"))
        if entry is None:
            return {}
        kind = entry["kind"]
        why = self._start_failed(kind)
        fault = self.faults.get(kind)
        held = self.reserved.get(str(request.get("operation")))
        if why or (fault and held and fault[0] >= held.at):
            return {"fault": f"{kind}: {why or fault[1]}"}
        _, warm = self._box(kind)
        if not warm and not self._starting(kind):
            return {"fault": f"{kind}: its box is gone (no worker is up and no start is under way)"}
        return {}

    def done(self, request: dict) -> dict:
        """An attempt's end: its worst case let go, a result's duration recorded as its step's."""
        operation = str(request.get("operation"))
        held = self.reserved.get(operation)
        if held and held.scheduler == request.get("scheduler"):
            del self.reserved[operation]
        if request.get("outcome") in ("result", "timeout") and request.get("duration_s"):
            self.history.record(request.get("command_digest") or "", float(request["duration_s"]),
                                str(request.get("scheduler")))
        self._log("done", {k: request.get(k) for k in ("operation", "scheduler", "attempt", "outcome", "exit_code",
                                                         "duration_s", "retried", "error")})
        return {}

    # -- the provider's own reads, off the dispatch path -----------------------------------------------------------

    def refresh(self) -> list[str]:
        """Each provider's price read again where a day passed, and its book reconciled against its billed total where
        its API gives one (as of the date it names); what was done, one line a provider."""
        said = []
        for entry in self.entries.values():
            kind, settings, provider = entry["kind"], entry["settings"], entry["provider"]
            try:
                price = self.prices.refresh(kind, settings, provider, self.now())
                said.append(f"{kind}: price {'from the machine config' if price is None else price}")
            except (OSError, SystemExit, ValueError) as unread:
                said.append(f"{kind}: price unread ({unread})")
            said.append(f"{kind}: {reconcile(kind, settings, provider)}")
        return said

    def _spawn(self, kind: str, argv: list[str], log: Path) -> subprocess.Popen:
        from fsla_devtools.graph import front_door

        env = {k: v for k, v in os.environ.items() if not k.startswith("FSLA_FILE_LOCK_HELD_")}
        env.update({"PYTHONPATH": str(front_door.CHECKOUT), config.POINTER: str(config.directory())})
        print(f"placer: starting the {kind} box on demand: {' '.join(argv)}", file=sys.stderr, flush=True)
        with open(log, "ab") as out:
            return subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=out, stderr=out, env=env,
                                    start_new_session=True)

    def _log(self, what: str, record: dict) -> None:
        with open(self.folder / "placements.jsonl", "a") as log:
            log.write(json.dumps({"t": round(self.now(), 1), "op": what, **record}, default=str) + "\n")


def reconcile(kind: str, settings: dict, provider: Any, now: float | None = None) -> str:
    """THE RECONCILIATION of a provider's book (`Book.reconcile`), at most once a day: its billed total since the book's
    first session, where its API gives one, beside each session's booked and billed dollars where the provider's report
    attributes them (`billed_sessions`). Says what it did."""
    from fsla_devtools.graph import boxes

    book = boxes.book(kind, settings)
    try:
        data = book.read()
    except SystemExit as missing:
        return f"not reconciled: {missing}"
    last = (data.get("billed") or {}).get("checked")
    stamp = time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime(now or time.time()))
    if last and last[:10] == stamp[:10]:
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
            f"booked ${record['booked_to_then']:.2f} to then")


# -- the server ------------------------------------------------------------------------------------------------------


class _Handler(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        line = self.rfile.readline()
        try:
            answer = self.server.placer.handle(json.loads(line))
        except Exception as failed:  # noqa: BLE001 -- the router hears the placer's failure as a refusal, never a hang
            answer = {"refused": f"the placer failed: {type(failed).__name__}: {failed}"}
        self.wfile.write((json.dumps(answer) + "\n").encode())


class _Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True


def socket_path(folder: Path) -> Path:
    path = folder / SOCKET
    if len(str(path)) > SOCKET_MAX:
        raise SystemExit(f"the placer's socket {path} is longer than a Unix socket's {SOCKET_MAX} bytes: a shorter "
                         "host.build_cache")
    return path


def serve(routing: dict, folder: Path, refresh_secs: float = 3600.0) -> _Server:
    """The placer on its socket in `folder`, served by threads of this process (the router's supervisor), and its
    providers' prices and books refreshed off the dispatch path (`Placer.refresh`, its first at once)."""
    placer = Placer(routing, folder)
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
    return server


__all__ = ["DEFAULT_STEP_SECS", "HEADERS", "MAX_RETRIES", "SOCKET", "TASK_HEADER", "TIME_VALUE_HEADER", "History",
           "Option", "Placer", "Prices", "cold_medians", "queue_wait", "reconcile", "serve", "socket_path", "step_timeout",
           "task_flags", "task_of", "time_value", "urgency_flags"]
