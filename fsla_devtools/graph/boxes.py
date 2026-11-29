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
- `volume`: a path on the box whose filesystem outlives the box, the worker's CAS tier between its disk and the router;
- `withholds`: the grants its boxes cannot offer (Modal's: `gpu_clock_lock`), refused on a platform it serves;
- `ends_idle`: the box ends itself after the idle hold (Modal's sandbox), else this machine's minder stops it
  (fsla_devtools.graph.gpu.mind).

Every provider declares `cold_start_secs`, its measured cold start, the idle hold until its book records one (`hold`).
"""
from __future__ import annotations

import contextlib
import datetime as dt
import fcntl
import json
import os
import subprocess
from collections.abc import Iterator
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
    #: THE COLD START'S KIND its provider's last `start` or `resume` made (its `START_KINDS`): a box of an image, one
    #: resumed from stopped, a Modal sandbox
    start_kind: str | None = None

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
    kind: str  #: str, path, int, float; `int?` an int that may be absent
    default: Any  #: None: required (an optional kind's: absent unless set)
    doc: str


#: THE IDLE HOLD (Blake, 2026-11-29: a box holds idle about its measured cold start, and as that start goes down the
#: hold comes down too; how it is measured and bounded, the coordinator's T91 amendments): every provider records each
#: cold start it makes in its book's session, labelled by its kind (`START_KINDS`), and holds idle for the median of the
#: last `COLD_STARTS` of the kind the hold avoids (its provider's `avoids`), none of a new environment; its provider's
#: declared `cold_start_secs` until `HOLD_SAMPLES` exist; clamped to [`HOLD_MIN_SECS`, `idle_max_secs`]; never past the
#: budget left or the box's lifetime (`hold`)
COLD_STARTS = 5
HOLD_SAMPLES = 3
HOLD_MIN_SECS = 30
#: A COLD START'S KINDS, as a provider's `start` and `resume` say (`Box.start_kind`): a Nebius box booted from the image
#: family (`from_image`), one booted from an image this recipe has not prepared (`fresh`, found by
#: fsla_devtools.graph.gpu.start), one resumed from stopped (`resume_stopped`); a Modal sandbox (`sandbox`, labelled
#: with whether its Volume held the cache, `volume_warm`). A start is cold exactly when the provider's `start` or `resume`
#: ran; a live worker reused records nothing. A sample whose environment's digest differs from the provider's previous
#: one is labelled `new_environment` and never enters the median.
START_KINDS = ("from_image", "fresh", "resume_stopped", "sandbox")
HOLD_SETTINGS = {
    "idle_secs": Setting("int?", None, "the idle hold in seconds, replacing the one from the cold starts and its clamp "
                         "(the budget left and the box's lifetime still bound it)"),
    "idle_max_secs": Setting("int", 600, "the idle hold's most, in seconds (its least is 30)"),
}
#: THE BOOK'S SETTINGS, every provider's: its path (`book`, by default `books/<kind>.json` in the dev config's directory)
#: and the ceiling a book made on first use starts with (`ceiling`): a start without a ceiling is refused
BOOK_SETTINGS = {
    "ceiling": Setting("float?", None, "the dollars a book made on first use is capped at (an existing book keeps its "
                       "own)"),
}


def invalid_settings(schema: dict[str, Setting], value: Any) -> str | None:
    """Why a provider's settings are refused, or None: an object holding every required key and no unknown one, each
    of its kind."""
    if not isinstance(value, dict):
        return f"an object of its settings, got {value!r}"
    missing = [k for k, s in schema.items() if s.default is None and not s.kind.endswith("?") and k not in value]
    unknown = sorted(set(value) - set(schema))
    if missing or unknown:
        return f"takes {sorted(schema)}: missing {missing}, unknown {unknown}"
    for k, v in value.items():
        kind = schema[k].kind.rstrip("?")
        ok = (isinstance(v, str) and bool(v)) if kind in ("str", "path") else \
            (isinstance(v, int) and not isinstance(v, bool) and v > 0) if kind == "int" else \
            (isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0)
        if not ok:
            return f"{k} is a {'non-empty string' if kind in ('str', 'path') else 'positive ' + kind}, got {v!r}"
    return None


def filled(schema: dict[str, Setting], value: dict) -> dict:
    """The settings with their defaults, paths' `~` expanded."""
    out = {k: s.default for k, s in schema.items() if s.default is not None} | value
    return {k: (str(Path(v).expanduser()) if schema[k].kind.rstrip("?") == "path" else v) for k, v in out.items()}


#: WHAT EVERY ACTION'S ENTRYPOINT MARKS on a box (bash, `@ROOT@` the box's root; under /run, so a boot clears it): its
#: last action's start (`last-action`, the idle hold's clock) and, once, its first action's -- when it began and how
#: long the worker staged its inputs (the age of its directory under the work root) -- the end of the box's cold start
#: (fsla_devtools.graph.gpu.mind)
MARKS = "/run/fsla-box"
ACTION_MARKS = f"""(mkdir -p {MARKS}; touch {MARKS}/last-action
 if [ ! -e {MARKS}/first-action ]; then
   op=${{PWD#@ROOT@/work/}}; op=@ROOT@/work/${{op%%/*}}; now=$(date +%s)
   b=$(stat -c %W "$op" || echo 0); [ "$b" -gt 0 ] || b=$(stat -c %Y "$op" || echo "$now")
   echo "$now $((now - b))" > {MARKS}/first-action
 fi) 2>/dev/null || true
"""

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
    """Each provider kind's settings, with every provider's idle hold's (`HOLD_SETTINGS`)."""
    return {kind: settings | HOLD_SETTINGS | BOOK_SETTINGS for kind, (settings, _) in _modules().items()}


def withheld(kind: str) -> tuple[str, ...]:
    """The grants a provider kind's boxes cannot offer (its `withholds`): a platform it serves granting one is refused."""
    return tuple(getattr(_modules().get(kind, (None, None))[1], "withholds", ()))


def hold(cold: list[float], default: float, idle_secs: int | None = None, idle_max_secs: int = 600,
         bound: float | None = None) -> int:
    """THE IDLE HOLD in seconds: the median of the last `COLD_STARTS` cold starts (`cold`, of the kind the hold avoids),
    the provider's declared `default` until `HOLD_SAMPLES` exist, clamped to [`HOLD_MIN_SECS`, `idle_max_secs`];
    `idle_secs` where the machine config sets it, in their place; never past `bound` (the budget left, the box's
    lifetime)."""
    if idle_secs:
        secs = float(idle_secs)
    else:
        recent = sorted(cold[-COLD_STARTS:])
        mid = len(recent) // 2
        secs = (float(default) if len(recent) < HOLD_SAMPLES else
                recent[mid] if len(recent) % 2 else (recent[mid - 1] + recent[mid]) / 2)
        secs = min(max(secs, HOLD_MIN_SECS), idle_max_secs)
    if bound is not None:
        secs = min(secs, bound)
    return max(0, int(round(secs)))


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
    """THE SPEND BOOK, a provider's (`book`): `{"ceiling", "billed": {"dollars", "as_of"}?, "sessions": [...]}`,
    every session booked at the provider's cap prices. Spent is the provider's billed total as of its reconciliation
    plus every session since, or every session where none is reconciled; a start whose worst case passes the ceiling is
    refused before anything is rented."""

    def __init__(self, path: str | Path):
        self.path = Path(path)

    def read(self) -> dict:
        if not self.path.is_file():
            raise SystemExit(f"the spend book {self.path} is missing: a box is rented against a ceiling -- the provider "
                             "entry's `ceiling` makes the book on first use, or write it as {\"ceiling\": dollars, "
                             "\"sessions\": []}")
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

    @contextlib.contextmanager
    def _locked(self) -> Iterator[None]:
        """The book's own lock (`.<name>.lock` beside it), held around every read-modify-write: two worktrees booking
        at once lose no session."""
        fd = os.open(self.path.with_name(f".{self.path.name}.lock"), os.O_CREAT | os.O_RDWR, 0o666)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)

    def record(self, entry: dict) -> None:
        """A session booked, under the book's lock, its new text durable before it replaces the old (`_write`)."""
        with self._locked():
            book = self.read()
            book["sessions"].append({"date": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%MZ"), **entry})
            self._write(book)

    def _write(self, book: dict) -> None:
        """The book's new text through a temporary file, synced, renamed over it and the directory synced: a crash leaves
        the old book or the new one, never a torn one."""
        tmp = self.path.with_name(f".{self.path.name}.{os.getpid()}.tmp")
        with open(tmp, "w") as f:
            f.write(json.dumps(book, indent=1) + "\n")
            f.flush()
            os.fsync(f.fileno())
        tmp.replace(self.path)
        fd = os.open(self.path.parent, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def samples(self) -> list[dict]:
        """Every cold start its sessions recorded (each session's `cold_starts`), oldest first: each its `kind`, `secs`
        (the start's request to its first action beginning its command), `env` and labels."""
        return [c for s in self.read()["sessions"] for c in s.get("cold_starts", [])]

    def hold(self, default: float, settings: dict, avoids: dict, bound: float | None = None,
             pending: list[dict] = ()) -> int:
        """The provider's idle hold (`hold`) from the cold starts the hold avoids (`avoids`: the labels a sample
        matches, `{"kind": "resume_stopped"}`), its sessions' then the open session's (`pending`, not yet booked), none
        of a new environment; and its settings."""
        cold = [c["secs"] for c in [*self.samples(), *pending]
                if not c.get("new_environment") and all(c.get(k) == v for k, v in avoids.items())]
        return hold(cold, default, settings.get("idle_secs"), settings.get("idle_max_secs", 600), bound)

    def publish(self, message: str) -> str:
        """The book committed in the git checkout that holds it (as the result records are) and pushed where that
        commit is the branch's only one ahead of its upstream; quietly nothing where the book is in no checkout. Says
        what it did."""
        def git(*args: str) -> subprocess.CompletedProcess:
            return subprocess.run(["git", "-C", str(self.path.parent), *args], capture_output=True, text=True,
                                  timeout=300)

        try:
            if git("rev-parse", "--show-toplevel").returncode:
                return "not in a git checkout"
            git("add", "--", self.path.name)
            done = git("commit", "-q", "-m", message, "--", self.path.name)
            if done.returncode:
                return f"not committed: {(done.stderr or done.stdout).strip()[-300:]}"
            ahead = git("rev-list", "--count", "@{upstream}..HEAD")
            if ahead.returncode or ahead.stdout.strip() != "1":
                return "committed; not pushed (" + ("no upstream" if ahead.returncode else
                                                    f"{ahead.stdout.strip()} commits ahead, not this one alone") + ")"
            pushed = git("push", "-q")
            return "committed and pushed" if pushed.returncode == 0 else \
                f"committed; the push failed: {pushed.stderr.strip()[-300:]}"
        except (OSError, subprocess.TimeoutExpired) as late:
            return f"not published: {late}"


def labelled(sample: dict, before: list[dict]) -> dict:
    """A cold start `sample` labelled `new_environment` where its environment's digest (`env`) differs from the
    provider's previous sample's (`before`, oldest first)."""
    previous = next((c["env"] for c in reversed(before) if c.get("env")), None)
    return {**sample, "new_environment": bool(sample.get("env") and previous and sample["env"] != previous)}


def book(kind: str, settings: dict) -> Book:
    """A provider entry's spend book: its `book` path, or `books/<kind>.json` in the dev config's directory, made on
    first use with the entry's `ceiling` (a missing book with no ceiling refuses a start, `Book.read`)."""
    from fsla_devtools import config

    path = Path(settings["book"]).expanduser() if settings.get("book") else config.directory() / "books" / f"{kind}.json"
    made = Book(path)
    if not path.is_file() and settings.get("ceiling") is not None:
        path.parent.mkdir(parents=True, exist_ok=True)
        with made._locked():
            if not path.is_file():
                made._write({"ceiling": float(settings["ceiling"]), "sessions": []})
    return made


# -- the watchdog ----------------------------------------------------------------------------------------------------


def arm_watchdog(script: str, seconds: int, log: Path) -> int:
    """A detached process on this machine that runs `script` (the provider's delete of the box and its disk) after
    `seconds`, whatever becomes of the process that armed it; never disarmed. Returns its pid."""
    log.parent.mkdir(parents=True, exist_ok=True)
    with open(log, "ab") as out:
        proc = subprocess.Popen(["bash", "-c", f"sleep {int(seconds)}; echo \"watchdog: $(date -u +%FT%TZ) at the cap\"; "
                                 f"{script}"], stdin=subprocess.DEVNULL, stdout=out, stderr=out, start_new_session=True)
    return proc.pid


__all__ = ["BOOK_SETTINGS", "COLD_STARTS", "HOLD_MIN_SECS", "HOLD_SAMPLES", "HOLD_SETTINGS", "RANKS", "START_KINDS",
           "WORKER", "Book", "Box", "Provider", "Setting", "Status", "arm_watchdog", "book", "filled", "hold",
           "invalid_settings", "labelled", "provider", "rank", "schemas", "withheld"]
