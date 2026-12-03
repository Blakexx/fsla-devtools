"""THE ROUTER POLLS ITS PROVIDERS (Blake, 2026-12-01): its box log (`fsla_devtools.graph.boxlog`) is reconciled with what
each provider lists, so a box that ended on its own is recorded ended and a box the log never knew is recorded and flagged.

Why: a Modal sandbox ended itself by its box-side idle guard and its minder, which watches for the end, was gone before it
saw it (the minder ended at its tunnel's closing), so the log never recorded the end and `bazel --gpu boxes` and the box
watch reported the box "running past its hold". The log's writers are processes that come and go; the provider's listing
is the truth they all write toward, so the router's supervisor (`router.serve`) reads it as well.

THE INTERVAL, `POLL_SECS` = 60 s: a listing is one API call (Modal's client, the Nebius CLI), no more than a few seconds of
CPU and no money; the log's staleness it bounds is the minute a box can run unlogged, well under the 195 s past its hold at
which the box watch calls a box abandoned (`boxlog.SLACK_SECS`), so an ended box is booked before the watch speaks; and an
unknown box (the one that costs money unseen) is flagged within two reads, two minutes. A faster poll buys nothing -- the
minder reads a live box every 15 s -- and a slower one lets the watch cry wolf.

THE RECONCILIATION (`reconcile`), per provider whose listing answered (one that did not is skipped, never read as empty):
- a box the log has up that the listing lacks, and that the provider's own status read confirms gone (the provider's two
  reads agree, as `gpu.settle_gone` and `destroy` require), is recorded `end` (`by` `poll`); where this machine's state
  names it, `gpu.settle_gone` books its session in the spend book and clears the state (and writes the `end`), else the
  `end` carries the provider's rate over the box's minutes (`estimated`: the providers bill by the hour, for the whole
  app or project, never by the box, so there is no billed figure of its own to take);
- a box the listing has that the log has never named (not up, not ended) and this machine's state does not name, seen so
  in two polls running (a start's own record may be a moment behind its box), is recorded as a `start` with `found`, and
  said in the supervisor's log. Where a box was ended and the provider still lists it (a terminated sandbox lingers), it
  is known and flagged no more."""

from __future__ import annotations

import sys
import threading
import time
from collections.abc import Callable

from fsla_devtools.graph import boxlog

POLL_SECS = 60
#: the polls an unknown box is seen in before it is recorded
UNKNOWN_POLLS = 2


def reconcile(records: list[dict], listed: dict[str, list[dict] | None], now: float, *,
              confirm_gone: Callable[[str, str, str], bool], owned: Callable[[str, str], bool],
              settle: Callable[[str, str], bool], estimate: Callable[[str, dict, float], dict],
              strikes: dict[tuple[str, str], int]) -> list[dict]:
    """The events (each `{"event", "provider", "box", "name", ...}`) the log lacks, from its `records`, each provider's
    `listed` boxes (`{"id", "name", "state"}`; None where it did not answer), and the provider's reads:
    `confirm_gone(provider, box, name)` its own status read of a box the listing lacks, `owned(provider, box)`
    whether this machine's state of any of the provider's boxes (`max_boxes`) names `box`, `settle(provider, box)` the
    booking of the box the state names (True once it is booked: it writes the `end` itself), `estimate(provider, box,
    now)` the `end`'s minutes and dollars. `strikes` carries the
    unknown boxes' polls between calls."""
    out: list[dict] = []
    known = {(r.get("provider"), r.get("box")) for r in records if r.get("event")}
    for b in boxlog.current(records, now):
        found = listed.get(b["provider"])
        if found is None or b["box"] in {i["id"] for i in found}:
            continue
        if not confirm_gone(b["provider"], b["box"], b.get("name", "")):
            continue
        if owned(b["provider"], b["box"]):
            #: booked in the spend book and its state cleared, which writes the `end` itself (a box not yet settled is
            #: read again at the next poll)
            settle(b["provider"], b["box"])
            continue
        out.append({"event": "end", "provider": b["provider"], "box": b["box"], "name": b.get("name", ""), "gone": True,
                    "by": "poll", "estimated": True, **estimate(b["provider"], b, now)})
    for kind, found in listed.items():
        if found is None:
            continue
        here = {i["id"] for i in found}
        for gone in [k for k in strikes if k[0] == kind and k[1] not in here]:
            del strikes[gone]
        for item in found:
            key = (kind, item["id"])
            if key in known or owned(kind, item["id"]):
                strikes.pop(key, None)
                continue
            strikes[key] = strikes.get(key, 0) + 1
            if strikes[key] >= UNKNOWN_POLLS:
                del strikes[key]
                out.append({"event": "start", "provider": kind, "box": item["id"], "name": item.get("name", ""),
                            "command": None, "pid": None, "found": True, "state": item.get("state")})
                known.add(key)
    return out


def expired(records: list[dict], listed: dict[str, list[dict] | None], now: float, *,
            holder: Callable[[str, str], str | None], extra: Callable[[str, str], bool],
            keep: Callable[[str], float | None], seen: dict[tuple[str, str], float]) -> list[tuple[str, str, str]]:
    """THE SCALER'S DOWN (T415, Blake 2026-12-03): the stopped boxes to destroy, each `(kind, box, name)`: listed STOPPED by
    its provider, named by this machine's state (`holder(kind, box)`: its name; a box that is no state's is never touched)
    and either EXTRA (`extra(kind, name)`: another box of the provider was used more recently,
    `gpu.is_extra`: destroyed at once, as
    the minder destroys an extra box whose idle hold ended) or the provider's last, stopped longer than `keep(kind)`
    seconds (`stopped_keep_secs`; None: never). A box is stopped since its `stop` event in the log; one the log does not
    know stopped (its idle guard powered it off, an image saved from it) since the poll first saw it so (`seen`, kept
    between calls, dropped when the box is no longer listed stopped). A running box is never in it."""
    stopped_at = {(b["provider"], b["box"]): b["stopped_at"] for b in boxlog.current(records, now)
                  if b["state"] == "stopped" and b.get("stopped_at")}
    out = []
    for kind, found in listed.items():
        if found is None:
            continue
        here = {i["id"] for i in found if i.get("state") == "STOPPED"}
        for gone in [k for k in seen if k[0] == kind and k[1] not in here]:
            del seen[gone]
        for box in sorted(here):
            since = stopped_at.get((kind, box), seen.setdefault((kind, box), now))
            name = holder(kind, box)
            if not name:
                continue
            limit = keep(kind)
            if extra(kind, name) or (limit is not None and now - since > limit):
                out.append((kind, box, name))
    return out


class BoxPoll:
    """The poll of the router's providers (`once`), each kind served by the router, and its thread (`start`)."""

    def __init__(self, kinds: list[str] | None = None):
        self.kinds = kinds
        self.strikes: dict[tuple[str, str], int] = {}
        self.cache: dict[str, tuple[dict, object]] = {}
        #: the destroy of a box stopped past its limit (`gpu.destroy`); a seam for tests
        self.destroyer: Callable[..., int] | None = None
        #: the boxes first seen listed STOPPED, by the poll's clock (`expired`)
        self.stopped_seen: dict[tuple[str, str], float] = {}

    def provider(self, kind: str):
        from fsla_devtools.graph import boxes, gpu

        if kind not in self.cache:
            _, settings, _, _ = gpu._served(kind)
            self.cache[kind] = (settings, boxes.provider(kind, settings))
        return self.cache[kind]

    def served(self) -> list[str]:
        from fsla_devtools.graph import router

        routing = router.settings()
        return [e["kind"] for e in (router.providers(routing) if routing else [])] if self.kinds is None else self.kinds

    def names(self, kind: str) -> list[str]:
        """The names of the boxes the router's entry of `kind` runs (`router.instance_name`), the first the kind's."""
        from fsla_devtools.graph import router

        routing = router.settings()
        return [e["name"] for e in (router.providers(routing) if routing else []) if e["kind"] == kind] or [kind]

    def once(self, now: float | None = None) -> list[dict]:
        """One poll: each served provider's listing read, the log reconciled, the events written; returns them."""
        from fsla_devtools.graph import boxes, gpu

        now = time.time() if now is None else now
        listed: dict[str, list[dict] | None] = {}
        for kind in dict.fromkeys(self.served()):
            try:
                listed[kind] = self.provider(kind)[1].listing()
            except (SystemExit, Exception) as error:  # noqa: BLE001 -- a poll never fails the router, nor reads a failure as empty
                print(f"router: the {kind} listing was not read: {error}", file=sys.stderr, flush=True)
                listed[kind] = None

        #: each provider keeps its own provider-side resources to what it needs (Modal's older apps stopped); the router
        #: knows only boxes, so it asks and reads no names
        for kind in listed:
            tidy = getattr(self.provider(kind)[1], "reconcile", None)
            if tidy:
                try:
                    tidy()
                except (SystemExit, Exception) as error:  # noqa: BLE001 -- never fails the poll
                    print(f"router: the {kind} reconcile failed: {error}", file=sys.stderr, flush=True)

        def confirm(kind: str, box: str, name: str) -> bool:
            seen = self.provider(kind)[1].status(boxes.Box(kind=kind, id=box, name=name))
            return seen.state == "GONE" and seen.verified

        def holder(kind: str, box: str) -> str | None:
            """The name of the provider's box whose state records `box` (`max_boxes`: each has its own state)."""
            for name in self.names(kind):
                state = gpu.read_state(name)
                if state and state.get("box") and state["box"]["id"] == box:
                    return name
            return None

        def owned(kind: str, box: str) -> bool:
            return holder(kind, box) is not None

        def settle(kind: str, box: str) -> bool:
            settings, provider = self.provider(kind)
            return gpu.settle_gone(holder(kind, box) or kind, provider, settings, box)

        def estimate(kind: str, b: dict, at: float) -> dict:
            settings, provider = self.provider(kind)
            minutes = max(0.0, (at - b["started"]) / 60.0)
            if getattr(provider, "ends_at_cap", False) and b.get("minutes"):
                minutes = min(minutes, b["minutes"] + 1)
            return {"minutes": round(minutes, 1), "running_minutes": round(minutes, 1),
                    "dollars": provider.cost(minutes, minutes)}

        events = reconcile(boxlog.read(), listed, now, confirm_gone=confirm, owned=owned, settle=settle,
                           estimate=estimate, strikes=self.strikes)
        for e in map(dict, events):
            what, kind, box, name = e.pop("event"), e.pop("provider"), e.pop("box"), e.pop("name", "")
            boxlog.event(what, kind, box, name, **e)
            print(f"router: the poll recorded the {'FOUND start' if e.get('found') else what} of {kind} box {box} "
                  f"({name})", flush=True)
        self.destroy_expired(listed, now, holder)
        return events

    def destroy_expired(self, listed: dict[str, list[dict] | None], now: float,
                        holder: Callable[[str, str], str | None]) -> list[str]:
        """The stopped extra boxes, and the provider's last past its keep, destroyed (`expired`): each by `gpu.destroy`,
        which books it, writes its `end` (`by` `stopped_expiry`) and leaves the box's image alone.
        A failing destroy is
        tried again at the next poll. Returns the names destroyed."""
        from fsla_devtools.graph import gpu

        done = []
        for kind, box, name in expired(boxlog.read(), listed, now, holder=holder, extra=lambda k, n: gpu.is_extra(n),
                                       keep=lambda k: self.provider(k)[0].get("stopped_keep_secs"),
                                       seen=self.stopped_seen):
            print(f"router: the {kind} box {box} ({name}) is stopped and extra, or past its keep: destroying it",
                  flush=True)
            try:
                if (self.destroyer or gpu.destroy)(name, expired="stopped: extra, or past its keep") == 0:
                    done.append(name)
                    self.stopped_seen.pop((kind, box), None)
            except (SystemExit, Exception) as error:  # noqa: BLE001 -- never fails the poll; tried again at the next
                print(f"router: the destroy of the {kind} box {box} failed: {error}", file=sys.stderr, flush=True)
        return done

    def run(self, stop: threading.Event) -> None:
        while not stop.wait(POLL_SECS):
            try:
                self.once()
            except Exception as error:  # noqa: BLE001 -- a poll that fails is tried again at the next
                print(f"router: the box poll failed: {error!r}", file=sys.stderr, flush=True)

    def start(self) -> threading.Event:
        stop = threading.Event()
        threading.Thread(target=self.run, args=(stop,), daemon=True, name="box-poll").start()
        return stop


__all__ = ["BoxPoll", "POLL_SECS", "UNKNOWN_POLLS", "expired", "reconcile"]
