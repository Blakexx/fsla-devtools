"""THE ROUTER'S BOX LOG: a durable record of the boxes the router rents and the actions it places on them, which no task
or agent owns (Blake, 2026-12-01: the router knows Bazel, not our tasks; boxes are the router's resource, shared as it
decides).

It extends the placer's own log, `placements.jsonl` in the router's state directory (`router.state_dir()`), rather than
a SQLite beside it: the log already holds every placement the placer makes, the front door already tails it for a
start's announcement, and the processes that rent a box (`bazel --gpu start`, its minder, a stop) are not the placer's,
so each appends one whole line with one `O_APPEND` write -- atomic where a database would need a lock and a schema for
a record read whole and folded. A line is a JSON object with `t` (epoch seconds) and `op`:

- `place`: an action placed (the placer's): `operation`, `step` (its digest), `program` (its mnemonic), `needs`,
  `chosen` (the executor), `box` (its provider's kind), `command` (the requesting command's id, `placement.COMMAND_HEADER`)
  and `pid` (its front door's process, `placement.PID_HEADER`), `timeout_s`; `done` ends it (`outcome`, `duration_s`);
  and `idle_hold_s`: the idle hold its command asked (`--gpu_idle_hold`, seconds; null where it asked none);
- `start`: a box started on demand for a step (the placer's; the command's output announces it);
- `box`: a box's lifecycle, each its `event` with `provider`, `box` (its id) and `name`:
  `start` (`command`, `pid`, `minutes`; `resumed` for a stopped box resumed), `ready` (its worker registered), `idle`
  (`since`, `hold`: no action in flight since then, stopped at the hold) and `busy`, `stop` (its disk kept: `dollars`
  to date), and `end` (its session booked: `minutes`, `running_minutes`, `dollars`, `gone` once the provider's two
  reads agree it is; `by` `poll` where the router's poll (`fsla_devtools.graph.boxpoll`) found the provider no longer
  listing a box the log had up, and `estimated` where its dollars are the provider's rate over its minutes, not a
  billed figure), or `by` `stopped_expiry` (with `reason`) where the router destroyed a stopped box that was extra or the
  provider's last past its `stopped_keep_secs` (T415). A `start` the poll writes for a box the provider lists and the log never
  knew carries `found`: the box was not started by the router's commands, and `bazel --gpu boxes` flags it.

`current(records, now)` folds the box events to the boxes not ended, with their state and idle time;
`bazel --gpu boxes` prints them, and the machine's box watch reads that.
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

NAME = "placements.jsonl"
#: a box idle this long past its hold is one whose minder is gone: the box's own guard ends it at its hold plus its margin
#: (120 s) at its next poll (30 s), and the minder reads it every 15 s, so a box past that is one nothing ended (T241: the
#: 120 s this was named a box "past its hold" in the very window its guard was still counting)
SLACK_SECS = 195


def path() -> Path:
    from fsla_devtools.graph import router

    return router.state_dir() / NAME


def append(op: str, **record) -> None:
    """One line, whole, at the log's end. A log never fails what it records."""
    line = (json.dumps({"t": round(time.time(), 1), "op": op, **record}, default=str) + "\n").encode()
    try:
        where = path()
        where.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(where, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
        try:
            os.write(fd, line)
        finally:
            os.close(fd)
    except OSError as error:
        print(f"gpu: the box log was not written: {error}", file=sys.stderr)


def event(what: str, provider: str, box: str, name: str = "", **record) -> None:
    append("box", event=what, provider=provider, box=box, name=name, **record)


def read(where: Path | None = None) -> list[dict]:
    """The box events of the log, in order (the placer's own lines are skipped unparsed)."""
    out = []
    try:
        with open(where or path(), "rb") as f:
            for line in f:
                if b'"op": "box"' in line:
                    try:
                        out.append(json.loads(line))
                    except ValueError:
                        continue
    except OSError:
        pass
    return out


#: a command's idle hold counts for this long after its last step was placed on the box, and a hold of 0 (none) is
#: this many seconds, the settle between a command's steps
RECENT_SECS = 3600
ZERO_HOLD_SECS = 30
#: A STEP PLACED ON A BOX AND NOT YET BEGUN THERE (T404): the router placed it, its inputs' survey and its scheduler's
#: queue are still ahead of it, and the box shows no action yet; its box is not idle for this long after the place (a
#: place whose `done` never comes -- a router restarted under it -- holds the box no longer). Measured: a probe placed
#: on the warm box 25 s before the minder stopped it at its hold (T404 run A, 23:00:51 PST), which sent the step to a
#: second, new box and a cold staging
PLACED_SECS = 300


class HoldWatch:
    """The idle holds commands asked, read from the log as it grows (`place` records' `idle_hold_s`, by their box's
    provider): `asked(provider)` is the longest any command asked within `RECENT_SECS`, or None where none did (the
    default hold stands), and the time of the latest ask."""

    def __init__(self, where: Path | None = None):
        self.where, self.at, self.asks = where, 0, []
        #: each operation's latest place (its time and executor) until its `done` on that executor (`placed`)
        self.open: dict[str, tuple[float, str]] = {}

    def poll(self) -> None:
        try:
            with open(self.where or path(), "rb") as f:
                f.seek(self.at)
                data = f.read()
        except OSError:
            return
        whole = data.rfind(b"\n") + 1
        self.at += whole
        for line in data[:whole].splitlines():
            if b'"op": "done"' in line:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                held = self.open.get(str(r.get("operation")))
                if held and held[1] == r.get("scheduler"):
                    del self.open[str(r.get("operation"))]
                continue
            if b'"op": "place"' in line and b'"chosen"' in line:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                self.open[str(r.get("operation"))] = (float(r["t"]), str(r.get("chosen")))
            if b'"op": "place"' in line and b'"idle_hold_s": null' not in line and b'"idle_hold_s"' in line:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if r.get("idle_hold_s") is not None:
                    self.asks.append((r["t"], r.get("box"), int(r["idle_hold_s"])))

    def placed(self, scheduler: str, now: float | None = None) -> int:
        """The steps placed on `scheduler` (an executor: `NEBIUS_0`) within `PLACED_SECS` whose `done` has not come: work
        on its way to the box, which its minder counts as in flight."""
        self.poll()
        now = time.time() if now is None else now
        stale = [op for op, (t, _) in self.open.items() if now - t > PLACED_SECS]
        for op in stale:
            del self.open[op]
        return sum(1 for _, chosen in self.open.values() if chosen == scheduler)

    def asked(self, provider: str, now: float | None = None) -> tuple[int, float] | None:
        self.poll()
        now = time.time() if now is None else now
        held = [(t, s) for t, p, s in self.asks if p == provider and now - t <= RECENT_SECS]
        return (max(s for _, s in held), max(t for t, _ in held)) if held else None


def current(records: list[dict], now: float | None = None) -> list[dict]:
    """The boxes not ended, from the box events: each `provider`, `box`, `name`, `state` (`starting` until its worker
    registered, `busy`, `idle`, `stopped`), `started`, `command`, `pid`, `idle_secs` and `hold` where idle, `past_hold`
    where it is idle past its hold and `SLACK_SECS`, and `dollars` so far where a stop booked them."""
    now = time.time() if now is None else now
    boxes: dict[tuple[str, str], dict] = {}
    for r in records:
        key = (r.get("provider"), r.get("box"))
        what = r.get("event")
        if what == "start":
            b = boxes.setdefault(key, {"provider": key[0], "box": key[1], "started": r["t"]})
            b.update(name=r.get("name") or b.get("name", ""), command=r.get("command"), pid=r.get("pid"),
                     minutes=r.get("minutes"), state="starting", idle_since=None)
            if not r.get("resumed"):
                b["started"] = r["t"]
            b["found"] = bool(r.get("found"))
        elif key in boxes:
            b = boxes[key]
            if what == "ready":
                b["state"], b["idle_since"] = "busy", None
            elif what == "idle":
                b["state"], b["idle_since"], b["hold"] = "idle", r.get("since"), r.get("hold")
            elif what == "busy":
                b["state"], b["idle_since"] = "busy", None
            elif what == "stop":
                b["state"], b["idle_since"], b["dollars"] = "stopped", None, r.get("dollars")
                b["stopped_at"] = r["t"]
            elif what == "end" and r.get("gone", True):
                del boxes[key]
    out = []
    for b in boxes.values():
        if b["state"] == "idle" and b.get("idle_since"):
            b["idle_secs"] = round(max(0.0, now - b["idle_since"]), 1)
            b["past_hold"] = bool(b.get("hold") is not None and b["idle_secs"] > b["hold"] + SLACK_SECS)
        out.append(b)
    return sorted(out, key=lambda b: b["started"])


def report(as_json: bool = False, now: float | None = None) -> int:
    """`bazel --gpu boxes`: the boxes the router rents now, from its log."""
    found = current(read(), now)
    if as_json:
        print(json.dumps(found))
        return 0
    if not found:
        print("gpu: the router's log names no box up")
    for b in found:
        idle = f", idle {b['idle_secs']:.0f} s of its hold {b['hold']} s" + (" -- PAST ITS HOLD" if b["past_hold"] else "") \
            if "idle_secs" in b else ""
        print(f"gpu: {b['provider']} box {b['box']} ({b['name']}): {b['state']}{idle}"
              + (f"; stopped {(time.time() - b['stopped_at']) / 3600:.1f} h ago" if b["state"] == "stopped"
                 and b.get("stopped_at") else "")
              + ("; FOUND BY THE POLL, started by no command of the router's" if b.get("found") else "") + "; started "
              f"{time.strftime('%Y-%m-%d %H:%M:%SZ', time.gmtime(b['started']))} by command {b.get('command')} (pid "
              f"{b.get('pid')})" + (f"; ${b['dollars']:.2f} so far" if b.get("dollars") is not None else ""))
    return 0
