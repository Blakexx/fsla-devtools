"""THE BOX PROVIDERS: one interface every rented GPU box is reached through (Blake, 2026-11-29: no repository names a GPU
provider; behind a platform, devtools holds box providers implementing one interface), so a repository sees only its
execution platforms and switching provider is a dev config change (README.md#gpu-boxes).

A provider is a kind of the router's executors (`host.router`'s `{"<kind>": {settings}, "platforms": [...]}`,
fsla_devtools.graph.router) with its settings; `provider(kind, settings)` makes one. Every implementation keeps the
safeguards of the sessions it replaces (the 2026-11-15 rules, after a VM ran 13 hours):
- every call to the provider is logged with its arguments, exit code and reply (`settings["log"]`);
- a start is refused when the spend book plus its worst case passes the book's ceiling (`Book.refuse`);
- a detached watchdog on this machine ends the box at its cap and is never disarmed (`arm_watchdog`);
- nothing is counted gone, or stopped, until two independent reads agree (its record by id, and a successful listing),
  the delete repeated until then.
Credentials stay in each provider's own config: a provider's program reads them, this module never does.

THE INTERFACE (`Provider`):
- `start(image, minutes) -> Box`: a box booted from the image family, its watchdog armed at `minutes`;
- `status(box) -> Status`: its state and address, `verified` when the two reads agree;
- `stop(box)` / `resume(box)`: a stopped box keeps its disk (and its warm cache) and is billed for its disk alone, where
  the provider says so (`Provider.stops`); `resume` boots it again;
- `destroy(box) -> bool`: the box and its disk gone, by the two reads;
- `save_image(box, family) -> str`: its boot disk as an image of the family (the box stopped first);
- `cost(running_minutes, minutes) -> dollars` at the provider's cap prices, the book's unit.

What a provider may add (fsla_devtools.graph.gpu reads each where it is present):
- `rank`: its platforms register before those of a provider of a higher rank, so Bazel takes them for every need they
  meet (`RANKS`; Blake, 2026-11-29: Modal for every GPU action it can serve, a rented box for what Modal lacks);
- `limits() -> {"run", "month"}`: a start's own cap and the calendar month's, in dollars, besides the book's ceiling;
- `ends_at_cap`: the provider itself ends a box at its start's minutes (Modal's sandbox timeout), so its worst case is
  the cap and a minute, not the five a box's guest power-off and watchdog may take;
- `setup(root) -> script`: what goes into a fresh box over ssh before its worker starts (a box with no prepared image);
- `worker`: the commands that restart its worker, count its registrations, say whether it runs and end its session
  (`WORKER`, systemd's, by default);
- `volume`: a path on the box whose filesystem outlives the box, the worker's CAS tier between its disk and the router.
"""
from __future__ import annotations

import datetime as dt
import json
import subprocess
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Protocol


@dataclass
class Box:
    """A box as its provider made it: `id` its provider's, `name` its own (its disk is named after it)."""

    kind: str
    id: str
    name: str
    address: str | None = None
    #: when it was asked for, and the seconds it has run (running intervals, the stopped ones excluded)
    created: float = 0.0
    running_since: float | None = None
    running_secs: float = 0.0
    phases: dict[str, float] = field(default_factory=dict)

    def to_json(self) -> dict:
        return asdict(self)

    @classmethod
    def from_json(cls, data: dict) -> Box:
        return cls(**data)


@dataclass(frozen=True)
class Status:
    """A box's state as its provider answers (`RUNNING`, `STOPPED`, `GONE`, ...), its address, and whether two
    independent reads agree on it."""

    state: str
    address: str | None
    verified: bool


class Provider(Protocol):
    kind: str
    #: whether a stopped box is billed for its disk alone (else it is destroyed, never stopped)
    stops: bool

    def start(self, image: str, minutes: int) -> Box: ...
    def status(self, box: Box) -> Status: ...
    def stop(self, box: Box) -> Status: ...
    def resume(self, box: Box) -> Box: ...
    def destroy(self, box: Box) -> bool: ...
    def save_image(self, box: Box, family: str) -> str: ...
    def cost(self, running_minutes: float, minutes: float) -> float: ...


# -- the settings ----------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Setting:
    kind: str  #: str, path, int, float
    default: Any  #: None: required
    doc: str


def invalid_settings(schema: dict[str, Setting], value: Any) -> str | None:
    """Why a provider's settings are refused, or None: an object holding every required key and no unknown one, each
    of its kind."""
    if not isinstance(value, dict):
        return f"an object of its settings, got {value!r}"
    missing = [k for k, s in schema.items() if s.default is None and k not in value]
    unknown = sorted(set(value) - set(schema))
    if missing or unknown:
        return f"takes {sorted(schema)}: missing {missing}, unknown {unknown}"
    for k, v in value.items():
        kind = schema[k].kind
        ok = (isinstance(v, str) and bool(v)) if kind in ("str", "path") else \
            (isinstance(v, int) and not isinstance(v, bool) and v > 0) if kind == "int" else \
            (isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0)
        if not ok:
            return f"{k} is a {'non-empty string' if kind in ('str', 'path') else 'positive ' + kind}, got {v!r}"
    return None


def filled(schema: dict[str, Setting], value: dict) -> dict:
    """The settings with their defaults, paths' `~` expanded."""
    out = {k: s.default for k, s in schema.items() if s.default is not None} | value
    return {k: (str(Path(v).expanduser()) if schema[k].kind == "path" else v) for k, v in out.items()}


#: THE WORKER'S COMMANDS on a box whose image runs it as a systemd unit (a provider's `worker` replaces them)
WORKER = {
    "restart": "systemctl restart fsla-box-worker.service",
    "registered": "journalctl -u fsla-box-worker.service --since '-10min' --no-pager -o cat | "
                  "grep -ciE 'connected to scheduler|worker registered|registered with' || true",
    "active": "systemctl is-active fsla-box-worker.service",
    "end": "",
}
#: each provider kind's rank (`rank`): Modal's platforms first; a kind not named here after them
RANKS = {"modal": 0, "nebius": 1}


def _modules() -> dict:
    from fsla_devtools.graph import box_modal, box_nebius

    return {"modal": (box_modal.SETTINGS, box_modal.Modal), "nebius": (box_nebius.SETTINGS, box_nebius.Nebius)}


def schemas() -> dict[str, dict[str, Setting]]:
    """Each provider kind's settings."""
    return {kind: settings for kind, (settings, _) in _modules().items()}


def rank(kind: str) -> int:
    return RANKS.get(kind, max(RANKS.values()) + 1)


def provider(kind: str, settings: dict) -> Provider:
    """The provider of `kind` on its (validated) settings."""
    makers = {kind: maker for kind, (_, maker) in _modules().items()}
    if kind not in makers:
        raise SystemExit(f"no box provider of kind {kind!r}; the kinds are {sorted(makers)}")
    return makers[kind](filled(schemas()[kind], settings))


# -- the spend book --------------------------------------------------------------------------------------------------


class Book:
    """THE SPEND BOOK, a provider's (`settings["book"]`): `{"ceiling", "billed": {"dollars", "as_of"}?, "sessions": [...]}`,
    every session booked at the provider's cap prices. Spent is the provider's billed total as of its reconciliation
    plus every session since, or every session where none is reconciled; a start whose worst case passes the ceiling is
    refused before anything is rented."""

    def __init__(self, path: str | Path):
        self.path = Path(path)

    def read(self) -> dict:
        if not self.path.is_file():
            raise SystemExit(f"the spend book {self.path} is missing: a box is rented against a ceiling, written there "
                             "as {\"ceiling\": dollars, \"sessions\": []}")
        return json.loads(self.path.read_text())

    def spent(self) -> float:
        book = self.read()
        billed = book.get("billed")
        if not billed:
            return round(sum(s["dollars"] for s in book["sessions"]), 4)
        return round(billed["dollars"] + sum(s["dollars"] for s in book["sessions"] if s["date"] > billed["as_of"]), 4)

    def left(self) -> float:
        return round(self.read()["ceiling"] - self.spent(), 4)

    def month(self, now: dt.datetime | None = None) -> float:
        """The calendar month's (UTC, of `now`) spend: its booked sessions, or, where the book is reconciled within the
        month, the billed total as of then plus the month's sessions since (a billed total that spans months only
        overstates the month, never understates it)."""
        stamp = (now or dt.datetime.now(dt.timezone.utc)).strftime("%Y-%m")
        book = self.read()
        sessions = [s for s in book["sessions"] if s["date"].startswith(stamp)]
        billed = book.get("billed")
        if billed and billed["as_of"].startswith(stamp):
            return round(billed["dollars"] + sum(s["dollars"] for s in sessions if s["date"] > billed["as_of"]), 4)
        return round(sum(s["dollars"] for s in sessions), 4)

    def refuse(self, worst: float, run: float | None = None, month: float | None = None) -> None:
        """Refuse a start whose worst case passes the ceiling, its own cap `run`, or with this month's sessions the
        month's cap `month` (a provider's `limits`)."""
        spent, ceiling = self.spent(), self.read()["ceiling"]
        if spent + worst > ceiling:
            raise SystemExit(f"refused, nothing rented: ${spent:.2f} spent, this box up to ${worst:.2f}, the ceiling "
                             f"${ceiling:.2f} ({self.path})")
        if run is not None and worst > run:
            raise SystemExit(f"refused, nothing rented: this start up to ${worst:.2f}, a start's cap ${run:.2f} (fewer "
                             "minutes, or the provider's run_usd)")
        this_month = self.month()
        if month is not None and this_month + worst > month:
            raise SystemExit(f"refused, nothing rented: ${this_month:.2f} booked this month, this start up to "
                             f"${worst:.2f}, the month's cap ${month:.2f} ({self.path})")

    def record(self, entry: dict) -> None:
        book = self.read()
        book["sessions"].append({"date": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%MZ"), **entry})
        tmp = self.path.with_name(f".{self.path.name}.tmp")
        tmp.write_text(json.dumps(book, indent=1) + "\n")
        tmp.replace(self.path)


# -- the watchdog ----------------------------------------------------------------------------------------------------


def arm_watchdog(script: str, seconds: int, log: Path) -> int:
    """A detached process on this machine that runs `script` (the provider's delete of the box and its disk) after
    `seconds`, whatever becomes of the process that armed it; never disarmed. Returns its pid."""
    log.parent.mkdir(parents=True, exist_ok=True)
    with open(log, "ab") as out:
        proc = subprocess.Popen(["bash", "-c", f"sleep {int(seconds)}; echo \"watchdog: $(date -u +%FT%TZ) at the cap\"; "
                                 f"{script}"], stdin=subprocess.DEVNULL, stdout=out, stderr=out, start_new_session=True)
    return proc.pid


__all__ = ["Book", "Box", "Provider", "RANKS", "Setting", "Status", "WORKER", "arm_watchdog", "filled",
           "invalid_settings", "provider", "rank", "schemas"]
