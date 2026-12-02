#!/usr/bin/python3 -I
"""THE HOST AGENT (Blake, 2026-11-29: one host agent per machine, owned by fsla-devtools): a small process offering a
fixed list of operations over a unix socket, the one host input a sandboxed action reaches besides the driver and the
devices. A new privileged operation is a new listed function here, never a general shell.

THE OPERATIONS, one JSON object a line each way (`PROTOCOL`):
- `hello {protocol}`: the protocol this connection speaks -- the one the client names where this agent speaks it, else
  this agent's own (`PROTOCOL`), and 1 for a client that names none (an older client, which refuses any other), so an
  older client still works -- the protocols the agent speaks (`protocols`), whether it runs as root, the machine's cards
  (`cards`, each its uuid and model) and what it offers (`gpu_lock`, `quiet_lock`, `file_lock`, and `lock_clock` where
  its clock backend can lock this machine's clock);
- `gpu_lock {mode, card}` / `gpu_unlock {card}`: THE GPU LOCK, ONE A CARD (protocol 2; T138), keyed by the card's uuid
  (nvidia-smi's `GPU-...`, the CUDA_VISIBLE_DEVICES a step on that card runs under): `exclusive` (a measurement: the
  card to itself) or `shared` (a correctness run: up to `--gpu-slots` at once on the card); a pending exclusive request
  holds back every new shared one on its card alone, so a stream of correctness runs never starves a measurement and a
  measurement on one card holds back nothing on another; requests are granted in their order. A request naming no card
  (`card` absent or null: protocol 1's only form, an older client's) is every card's -- the whole machine's lock, as
  before -- held on every card at once, so it waits for each card's holders and holds back what comes after it on each;
  a card the agent does not know is refused, naming the ones it does. `gpu_lock {mode, cards}` (offered as
  `gpu_lock_any`; Blake, 2026-12-02: the desk runs one worker, every card offered, GPU actions serialized per card by
  the GPU lock): the lock of ONE of the cards listed, the first that grants it, queued on each meanwhile, its reply
  naming the card (`card`) the step is then pinned to. `gpu_unlock` with no card releases every GPU hold of the
  connection;
- `quiet_lock {mode}` / `quiet_unlock`: THE QUIET LOCK (Blake, 2026-11-29: one agent serves every lock), the host's "no
  build beside a measurement": `shared` by every other step (a build phase, a CPU tier's shard), any number at once,
  `exclusive` by the quiet step (a measurement, after the GPU lock), a pending exclusive request holding back every new
  shared one as the GPU lock's does;
- `file_lock {name}` / `file_unlock {name}`: A NAMED FILE LOCK, one exclusive holder of a name (`FILE_NAME`) at a time:
  the machine's own tools' mutual exclusion over one shared file each (the router's state, a GPU box's, the worktree
  census, a Bazel server's start), waiters granted in their order;
- `memory_lock {pool, mb, budget_mb}` / `memory_unlock {pool}`: A WORKER'S MEMORY (Blake, 2026-12-02: actions declare a
  memory need the router places on and the worker enforces): a pool a worker (`pool`, its name: `HOLDER`'s text) of
  `budget_mb` -- its part of the machine's memory budget, the latest request's -- of which a request holds `mb`, granted
  in the requests' order while it fits beside the holders (a larger one at the head holds back the smaller ones after
  it, so it is never starved); a request larger than the whole budget is refused;
- `lock_clock {mhz, card}` / `unlock_clock`: THE SM CLOCK, at the requested level or, for `mhz` null, the card's
  default (the machine config's `clock.levels` by the card's model, handed to the agent as `--level`), counted by its
  holders: the first locks, a second at the same level joins, one at another level is refused while the clock is held,
  and the last one out resets it. ONE A CARD WHERE A CARD'S CLOCK IS ITS OWN: under `nvidia-smi` each card's SM clock is
  independent (`nvidia-smi -i <uuid> -lgc M,M` locks that card alone, `-i <uuid> -rgc` resets it; without `-i` both act
  on every card), so a request naming a card counts on that card's clock and one naming none on every card's; under
  `windows-task` the clock is the machine's (the registered tasks run `nvidia-smi -lgc M,M` / `-rgc` with no `-i`: every
  card of the Windows host at once), so a card named is the machine's clock;
- `status`: the holds; `retire`: the agent exits now where nothing is held (`bazel --agent stop`).

A BUSY LOCK WAITS NAMING ITS HOLDER (Blake, 2026-11-29: the worker enforces each action's declared needs): a request
may name its holder (`holder`, a word of the caller's: the action a worker runs, `HOLDER`), which `status` and a waiter
are told; a request asking `report_wait` is answered, while it waits, by one line `{"waiting": <the lock>, "holders":
[...]}` before its reply (an older client asks none and reads its one reply as before). A clock request asking `wait`
waits for the holders of another level to finish, where one asking none is refused while they hold (an older client's).

`hold [--memory NEED --memory-budget MB --memory-slots N] [--gpu MODE [--card UUID]] --quiet MODE [--clock default|MHZ]
[--holder NAME] -- COMMAND` (a client, never under sudo) runs COMMAND holding exactly those locks on its own connection
(the memory first, in its holder's worker's pool): EVERY ACTION'S ENTRYPOINT on every worker
(fsla_devtools.graph.worker), where no fsla_devtools is installed. A lock another holds waits, naming its holder; a need
this machine's agent can never grant (no clock lock, a card it does not have) is refused at once, exit `REFUSED`, its
reason on stderr as a ROUTING BUG (the router placed the action where its need cannot be served: the placer logs it).

EVERY HOLD IS A CONNECTION'S. A holder that dies closes its connection: its GPU, quiet and file locks are released and
its clock hold dropped -- and where it was the last, the clock is reset at once, so no step runs on a clock a dead holder
left locked. An agent that itself died holding the clock leaves its marker (`CLOCK_MARK`), and the next agent resets the
clock before it serves.

THE CLOCK BACKENDS, a fixed list chosen at start (`--clock`): `nvidia-smi` (Linux, as root: `nvidia-smi -lgc M,M`,
`nvidia-smi -rgc`); `windows-task` (WSL, where the driver refuses a lock from Linux: the elevated scheduled tasks
`gpu-lock` and `gpu-unlock` fsla's `bazel run //:clock -- --mhz N` registers, which lock at the one level the task's
launcher names); `stub:<file>` (a test: each call a line in the file, never under sudo); `none`. `auto` takes the first that
can run here; without one the agent offers no `lock_clock`, and a platform here grants no `gpu_clock_lock`.

UNDER SUDO (the desk's one sudoers rule names this file's installed copy alone; sudo sets `SUDO_UID`, which its caller
cannot unset) it reads no file of a user's, runs no program found on a user's PATH, takes no path from its arguments
and imports nothing but the standard library (`python3 -I`): its directory is `DEFAULT_DIR`, made by root (0755) and
refused where it is a link or another user's, its socket owned by the user sudo names with mode 0600, and a peer of
another user is refused (`SO_PEERCRED`). Root started by root (a box's system service, a test on a remote executor whose
user is root) is its own caller: its arguments are trusted, and `DEFAULT_DIR` is still made and checked as root's.
"""
from __future__ import annotations

import argparse
import contextlib
import fcntl
import json
import os
import re
import select
import signal
import socket
import stat
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

#: the protocol this agent speaks at most (2: the GPU lock and the clock lock name a card); it speaks each client's own
#: where it is listed in `PROTOCOLS`, and 1 to a client that names none in its hello (an older client)
PROTOCOL = 2
PROTOCOLS = (1, 2)
DEFAULT_DIR = "/var/tmp/fsla-agent"
SOCKET = "agent.sock"
#: the agent's own lock: one agent a directory
LOCK = "agent.lock"
#: the clock is locked while this file stands: an agent that died holding it leaves it, and the next one resets
CLOCK_MARK = "clock.locked"
#: as root, programs are found on this path alone (sudo's secure_path), never the caller's
ROOT_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
#: WSL's Windows side: the shell the scheduled tasks are started through, at Windows' own fixed path
POWERSHELL = "/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"
WSL_SMI = "/usr/lib/wsl/lib/nvidia-smi"
TASKS = {"lock": "gpu-lock", "unlock": "gpu-unlock"}
MODES = ("exclusive", "shared")
#: a named file lock's name: a word of the machine's tools, never a path
FILE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
#: a named file lock's key among the agent's locks
FILE = "file:"
#: the GPU lock's and the clock's one key where the agent knows no card (no driver, or a clock that is the machine's)
MACHINE = "*"
#: a card's uuid as nvidia-smi names it
UUID = re.compile(r"GPU-[0-9a-fA-F-]{8,64}")
_LEVEL = re.compile(r"-lgc (\d+),(\d+)")
#: A HOLDER'S NAME as a request names it (`holder`): printable, at most this long
HOLDER = re.compile(r"[\x20-\x7e]{1,200}")
#: `hold --card` naming THE MACHINE'S ONE CARD, as this agent knows its cards: a box's worker, whose machine is its card
#: (a Modal sandbox's one card; a Nebius box's) -- every card where the agent knows several or none
MACHINE_CARD = "machine"
#: THE EXIT OF A STEP REFUSED BEFORE IT RAN (`hold`): a need this machine can never grant -- a routing bug, which the
#: router's placer logs by this code (fsla_devtools.graph.placement)
REFUSED = 86


class Refused(Exception):
    """A request the agent answers with `ok: false` and why."""


class _Busy(Exception):
    """A clock held at another level, by `holders` (connections), which a request asking `wait` waits for."""

    def __init__(self, what: str, holders: list[int]):
        super().__init__(what)
        self.what, self.holders = what, holders


def _run(argv: list[str], timeout: int = 60) -> str:
    try:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=timeout,
                              env={"PATH": ROOT_PATH, "LANG": "C"})
    except (OSError, subprocess.TimeoutExpired) as failed:
        raise Refused(f"`{' '.join(argv[:3])}` did not run: {failed}") from None
    if done.returncode:
        raise Refused(f"`{' '.join(argv[:3])}` exited {done.returncode}: {(done.stderr or done.stdout).strip()[-300:]}")
    return done.stdout


def _which(name: str) -> str | None:
    for d in ROOT_PATH.split(":"):
        if os.access(os.path.join(d, name), os.X_OK):
            return os.path.join(d, name)
    return None


# -- the clock backends ------------------------------------------------------------------------------------------------


class NoClock:
    name = "none"
    per_card = False

    def __init__(self, why: str):
        self.why = why

    def fixed(self) -> int | None:
        return None


class NvidiaSmi:
    """Linux, as root: the driver's own lock of the application clock range -- each card's its own (`-i <uuid>`), every
    card's without one."""
    name = "nvidia-smi"
    per_card = True

    def __init__(self, smi: str):
        self.smi = smi

    def fixed(self) -> int | None:
        return None

    def _on(self, card: str | None) -> list[str]:
        return [self.smi, *(["-i", card] if card else [])]

    def lock(self, mhz: int, card: str | None = None) -> None:
        _run([*self._on(card), "-lgc", f"{mhz},{mhz}"])

    def unlock(self, card: str | None = None) -> None:
        _run([*self._on(card), "-rgc"])


class WindowsTask:
    """WSL: the Windows host's elevated tasks, started and waited for (a task's start returns before it runs), its
    result nvidia-smi's own code. The tasks run nvidia-smi with no `-i`: the clock is the machine's, every card's."""
    name = "windows-task"
    per_card = False

    def __init__(self, level: int):
        self.level = level

    def fixed(self) -> int | None:
        return self.level

    @staticmethod
    def _task(name: str) -> None:
        _run([POWERSHELL, "-NoProfile", "-NonInteractive", "-Command",
              f"$t = '{name}'; Start-ScheduledTask -TaskName $t; $w = [Diagnostics.Stopwatch]::StartNew(); "
              "while ((Get-ScheduledTask -TaskName $t).State -ne 'Running' -and $w.ElapsedMilliseconds -lt 3000) "
              "{ Start-Sleep -Milliseconds 50 }; while ((Get-ScheduledTask -TaskName $t).State -eq 'Running') "
              "{ Start-Sleep -Milliseconds 50 }; $r = (Get-ScheduledTaskInfo -TaskName $t).LastTaskResult; "
              "if ($r -ne 0) { [Console]::Error.WriteLine(\"$t exited $r (nvidia-smi's code)\"); exit 1 }"])

    def lock(self, mhz: int, card: str | None = None) -> None:
        if mhz != self.level:
            raise Refused(f"this host's clock task locks at {self.level} MHz, not {mhz}: fsla's `bazel run //:clock -- "
                          f"--mhz {mhz}` registers it at another level")
        self._task(TASKS["lock"])

    def unlock(self, card: str | None = None) -> None:
        self._task(TASKS["unlock"])

    @staticmethod
    def registered() -> int | None:
        """The level the registered lock task's launcher names, or None where there is no such task."""
        try:
            text = _run([POWERSHELL, "-NoProfile", "-NonInteractive", "-Command",
                         f"Get-Content (Get-ScheduledTask -TaskName '{TASKS['lock']}').Actions[0].Arguments.Trim([char]34)"])
        except Refused:
            return None
        found = _LEVEL.search(text)
        return int(found.group(1)) if found and found.group(1) == found.group(2) else None


class Stub:
    """A test's backend: each call a line in its file (the card after the level where one is named), a card's clock its
    own as nvidia-smi's; never as root."""
    name = "stub"
    per_card = True

    def __init__(self, path: str):
        self.path = path

    def fixed(self) -> int | None:
        return None

    def _say(self, line: str) -> None:
        with open(self.path, "a") as out:
            out.write(line + "\n")
        if os.path.exists(self.path + ".refuse"):
            raise Refused(f"stub refuses: {line}")

    def lock(self, mhz: int, card: str | None = None) -> None:
        self._say(f"lock {mhz}" + (f" {card}" if card else ""))

    def unlock(self, card: str | None = None) -> None:
        self._say("unlock" + (f" {card}" if card else ""))


def _wsl() -> bool:
    return os.path.exists("/proc/sys/fs/binfmt_misc/WSLInterop") or "microsoft" in Path(
        "/proc/sys/kernel/osrelease").read_text().lower()


def backend(choice: str, root: bool, sudo: bool = False):
    """The clock backend `choice` names (`auto`: the first that can run here); `sudo`: started through sudo."""
    if choice.startswith("stub:"):
        if sudo:
            raise SystemExit("host agent: the stub backend is a test's, never sudo's")
        return Stub(choice[len("stub:"):])
    if choice == "none":
        return NoClock("--clock none")
    if choice not in ("auto", "nvidia-smi", "windows-task"):
        raise SystemExit(f"host agent: --clock is auto, nvidia-smi, windows-task, none or stub:<file>, not {choice!r}")
    if choice in ("auto", "windows-task") and _wsl():
        level = WindowsTask.registered() if os.access(POWERSHELL, os.X_OK) else None
        return WindowsTask(level) if level else NoClock(
            "WSL: no gpu-lock task is registered (fsla's `bazel run //:clock -- --mhz N`)")
    if choice == "windows-task":
        return NoClock("not WSL")
    smi = _which("nvidia-smi")
    if not smi:
        return NoClock("no nvidia-smi")
    return NvidiaSmi(smi) if root else NoClock("not root: nvidia-smi -lgc needs root (`bazel --agent rule`)")


def cards() -> list[tuple[str, str]]:
    """The machine's cards, `(uuid, model)` as nvidia-smi names them, in its order; none without a driver."""
    smi = WSL_SMI if os.access(WSL_SMI, os.X_OK) else _which("nvidia-smi")
    if not smi:
        return []
    try:
        text = _run([smi, "--query-gpu=uuid,name", "--format=csv,noheader"])
    except Refused:
        return []
    found = []
    for line in text.splitlines():
        uuid, _, name = (f.strip() for f in line.partition(","))
        if UUID.fullmatch(uuid):
            found.append((uuid, name))
    return found


def card(found: list[tuple[str, str]]) -> str | None:
    """The machine's card model; None without a card or with cards of several models."""
    names = {name for _, name in found}
    return names.pop() if len(names) == 1 else None


# -- the agent -------------------------------------------------------------------------------------------------------


class ReadersWriter:
    """One lock a connection holds `exclusive` or `shared` (up to `slots` shared holders at once; None: any number): a
    pending exclusive request holds back every new shared one, and requests of one mode are granted in their order. Its
    state is the agent's one condition's, which every change notifies."""

    def __init__(self, name: str, slots: int | None):
        self.name, self.slots = name, slots
        self.exclusive: int | None = None
        self.shared: set[int] = set()
        self.queue: list[tuple[int, str]] = []

    def grantable(self, cid: int, mode: str) -> bool:
        if self.exclusive is not None:
            return False
        first_exclusive = next((c for c, m in self.queue if m == "exclusive"), None)
        if mode == "exclusive":
            return first_exclusive == cid and not self.shared
        return first_exclusive is None and (self.slots is None or len(self.shared) < self.slots)

    def holds(self, cid: int) -> bool:
        return cid == self.exclusive or cid in self.shared

    def held(self) -> bool:
        return self.exclusive is not None or bool(self.shared)

    def grant(self, cid: int, mode: str) -> None:
        if mode == "exclusive":
            self.exclusive = cid
        else:
            self.shared.add(cid)

    def release(self, cid: int) -> None:
        if self.exclusive == cid:
            self.exclusive = None
        self.shared.discard(cid)

    def holders(self) -> list[int]:
        return ([] if self.exclusive is None else [self.exclusive]) + sorted(self.shared)

    def status(self) -> dict:
        return {"exclusive": self.exclusive is not None, "shared": len(self.shared), "waiting": len(self.queue)}


def _summary(locks: list[ReadersWriter]) -> dict:
    """Several locks' status as one lock's: any held exclusive, and the distinct connections holding shared and
    waiting (a request for every card counted once)."""
    return {"exclusive": any(lock.exclusive is not None for lock in locks),
            "shared": len(set().union(*(lock.shared for lock in locks))),
            "waiting": len({cid for lock in locks for cid, _ in lock.queue})}


class MemoryPool:
    """A WORKER'S MEMORY (`memory_lock`): its budget, MB (the latest request's), each holder's part, and the requests
    waiting in their order -- the head granted once it fits beside the holders, so a large one serializes the requests
    after it and is never starved. Its state is the agent's one condition's."""

    def __init__(self, name: str, budget_mb: int):
        self.name, self.budget_mb = name, budget_mb
        self.held: dict[int, int] = {}
        self.queue: list[tuple[int, int]] = []

    def grantable(self, cid: int, mb: int) -> bool:
        return self.queue[:1] == [(cid, mb)] and sum(self.held.values()) + mb <= self.budget_mb

    def holders(self) -> list[int]:
        return sorted(self.held)

    def status(self) -> dict:
        return {"budget_mb": self.budget_mb, "held_mb": sum(self.held.values()), "holders": len(self.held),
                "waiting": len(self.queue)}


class Agent:
    def __init__(self, where: Path, clock, levels: dict[str, int], found: list[tuple[str, str]], slots: int,
                 root: bool, card_name: str | None = None):
        self.where, self.clock, self.levels, self.slots, self.root = where, clock, levels, slots, root
        #: the machine's cards, uuid -> model, in nvidia-smi's order; the one model where all are one (or `card_name`)
        self.models = dict(found)
        self.card = card_name if card_name is not None else card(found)
        #: the GPU and quiet locks' state and their waiters; the clock's, apart, so a slow lock command holds back no
        #: request of either
        self.cond = threading.Condition()
        self.clock_mutex = threading.Lock()
        #: THE GPU LOCK, one a card (`MACHINE` alone where the agent knows none), each shared by up to `slots`; the quiet
        #: lock, shared by any number; each named file lock while held or asked for (`FILE` + its name), exclusive alone
        self.gpus = {uuid: ReadersWriter(f"the GPU lock of {uuid}", slots) for uuid in self.models} or {
            MACHINE: ReadersWriter("the GPU lock", slots)}
        self.locks = {"quiet": ReadersWriter("the quiet lock", None)}
        #: EACH WORKER'S MEMORY, by its name (`memory_lock`), while held or asked for
        self.pools: dict[str, MemoryPool] = {}
        #: THE CLOCK, one a card where a card's clock is its own (`clock.per_card`) and the agent knows its cards, else
        #: the machine's one (`MACHINE`): each key's level while held, and its holders
        keys = list(self.models) if getattr(clock, "per_card", False) and self.models else [MACHINE]
        self.clocks: dict[str, dict] = {key: {"level": None, "holders": set()} for key in keys}
        self.connections = 0
        self.last_seen = time.monotonic()
        self.retired = False
        #: each connection's holder, as its requests name it (`HOLDER`)
        self.names: dict[int, str] = {}

    def named(self, cids) -> list[str]:
        """The holders `cids` by their names (a connection that named none by its number)."""
        return [self.names.get(cid, f"connection {cid}") for cid in cids]

    def offers(self) -> list[str]:
        return ["gpu_lock", "quiet_lock", "file_lock", "memory_lock", "gpu_lock_any"] + (
            [] if isinstance(self.clock, NoClock) else ["lock_clock"])

    def default(self, key: str = MACHINE) -> int | None:
        model = self.models.get(key, self.card)
        return self.levels.get(model) if model else None

    def hello(self, asked=None) -> dict:
        """The hello in the protocol the client names (`asked`): its own where this agent speaks it, else this agent's;
        1 for a client that names none (an older client, which refuses any other)."""
        protocol = 1 if asked is None else asked if asked in PROTOCOLS else PROTOCOL
        return {"protocol": protocol, "protocols": list(PROTOCOLS), "root": self.root, "pid": os.getpid(),
                "offers": self.offers(),
                "cards": [{"uuid": uuid, "name": name} for uuid, name in self.models.items()],
                "clock": {"backend": self.clock.name, "card": self.card, "default_mhz": self.default(),
                          "fixed_mhz": self.clock.fixed(), "why_none": getattr(self.clock, "why", None),
                          "per_card": MACHINE not in self.clocks},
                "gpu_slots": self.slots}

    def status(self) -> dict:
        with self.clock_mutex:
            levels = {c["level"] for c in self.clocks.values() if c["holders"]}
            clock = {"mhz": levels.pop() if len(levels) == 1 else None,
                     "holders": len(set().union(*(c["holders"] for c in self.clocks.values())))}
            clocks = {key: {"mhz": c["level"], "holders": len(c["holders"])} for key, c in self.clocks.items()}
        with self.cond:
            cards = {key: {"gpu": lock.status(), **({"clock": clocks[key]} if key in clocks else {})}
                     for key, lock in self.gpus.items() if key != MACHINE}
            holders = {"quiet": self.named(self.locks["quiet"].holders()),
                       **{f"gpu {key}": self.named(lock.holders()) for key, lock in self.gpus.items() if lock.held()}}
            holders.update({f"memory {name}": self.named(pool.holders()) for name, pool in self.pools.items()})
            return {"gpu": _summary(list(self.gpus.values())), "quiet": self.locks["quiet"].status(),
                    "memory": {name: pool.status() for name, pool in self.pools.items()},
                    "holders": {k: v for k, v in holders.items() if v},
                    "files": {name[len(FILE):]: lock.status() for name, lock in self.locks.items()
                              if name.startswith(FILE)}, "clock": clock, "cards": cards,
                    "connections": self.connections}

    # the GPU lock, the quiet lock and the named file locks
    def gpu_keys(self, card) -> list[str]:
        """The GPU locks a request takes: its card's, or every card's where it names none."""
        if card is None:
            return list(self.gpus)
        if not isinstance(card, str) or card not in self.gpus or card == MACHINE:
            known = [key for key in self.gpus if key != MACHINE]
            raise Refused(f"no card {card!r} on this machine: its cards are {known}" if known else
                          f"no card {card!r}: this machine's agent knows no card (nvidia-smi names none), so its GPU "
                          "lock is the whole machine's, a request naming no card")
        return [card]

    def acquire(self, locks: list[ReadersWriter], cid: int, mode: str, gone, waiting=None) -> None:
        """`cid` holds every one of `locks` in `mode` once each grants it at once -- queued on each in the same order
        under the one condition, so two requests' orders agree on every lock they share and none waits on a holder that
        waits on it; a waiter whose connection closed (`gone`) leaves every queue. One that must wait is told once
        what it waits for and its holders (`waiting(what, holders)`)."""
        if mode not in MODES:
            raise Refused(f"mode is one of {list(MODES)}, not {mode!r}")
        with self.cond:
            for lock in locks:
                if lock.holds(cid):
                    raise Refused(f"this connection holds {lock.name} already")
            for lock in locks:
                lock.queue.append((cid, mode))
            try:
                blocked = [lock for lock in locks if not lock.grantable(cid, mode)]
                if blocked and waiting is not None:
                    ahead = [c for lock in blocked for c, m in lock.queue if m == "exclusive" and c != cid]
                    held = list(dict.fromkeys([c for lock in blocked for c in lock.holders()] + ahead))
                    waiting(", ".join(lock.name for lock in blocked), self.named(held))
                while not all(lock.grantable(cid, mode) for lock in locks):
                    self.cond.wait(0.5)
                    if gone():
                        raise ConnectionResetError
            finally:
                for lock in locks:
                    lock.queue.remove((cid, mode))
                self.cond.notify_all()
            for lock in locks:
                lock.grant(cid, mode)

    def lock(self, name: str, cid: int, mode: str, gone, waiting=None) -> None:
        """`cid` holds the quiet lock or the file lock `name` in `mode` once it is granted."""
        with self.cond:
            lock = self.locks.get(name) or self.locks.setdefault(name, ReadersWriter(f"the file lock {name[len(FILE):]}",
                                                                                     None))
            self.acquire([lock], cid, mode, gone, waiting)

    def gpu_lock(self, cid: int, mode: str, card, gone, waiting=None) -> None:
        self.acquire([self.gpus[key] for key in self.gpu_keys(card)], cid, mode, gone, waiting)

    def gpu_lock_any(self, cid: int, mode: str, cards, gone, waiting=None) -> str:
        """`cid` holds THE GPU LOCK OF ONE OF `cards` (the desk's one worker: the cards that serve a step; Blake,
        2026-12-02: GPU actions serialize per card by the GPU lock) in `mode`: the first, in their order, that grants it
        -- queued on each meanwhile, so an exclusive request holds back new shared ones on every card it waits for, and
        none is starved -- and that card's uuid."""
        if not isinstance(cards, list) or not cards or len(set(map(str, cards))) != len(cards):
            raise Refused(f"cards is a list of distinct cards by their uuids, not {cards!r}")
        if mode not in MODES:
            raise Refused(f"mode is one of {list(MODES)}, not {mode!r}")
        locks = {card: self.gpus[self.gpu_keys(card)[0]] for card in cards}
        with self.cond:
            for lock in locks.values():
                if lock.holds(cid):
                    raise Refused(f"this connection holds {lock.name} already")
            for lock in locks.values():
                lock.queue.append((cid, mode))
            try:
                free = next((card for card, lock in locks.items() if lock.grantable(cid, mode)), None)
                if free is None and waiting is not None:
                    held = list(dict.fromkeys(c for lock in locks.values() for c in
                                              [*lock.holders(), *(c for c, m in lock.queue if m == "exclusive" and
                                                                  c != cid)]))
                    waiting("the GPU lock of any of " + ", ".join(lock.name for lock in locks.values()),
                            self.named(held))
                while free is None:
                    self.cond.wait(0.5)
                    if gone():
                        raise ConnectionResetError
                    free = next((card for card, lock in locks.items() if lock.grantable(cid, mode)), None)
            finally:
                for lock in locks.values():
                    lock.queue.remove((cid, mode))
                self.cond.notify_all()
            locks[free].grant(cid, mode)
            return free

    def gpu_unlock(self, cid: int, card) -> None:
        with self.cond:
            for key in self.gpu_keys(card):
                self.gpus[key].release(cid)
            self.cond.notify_all()

    def unlock(self, name: str, cid: int) -> None:
        with self.cond:
            lock = self.locks.get(name)
            if lock is None:
                return
            lock.release(cid)
            if name.startswith(FILE) and not lock.held() and not lock.queue:
                del self.locks[name]
            self.cond.notify_all()

    def memory_lock(self, cid: int, pool, mb, budget_mb, gone, waiting=None) -> None:
        """`cid` holds `mb` of the worker `pool`'s memory of `budget_mb` (the pool's budget from now) once its request
        is the first waiting and fits beside the holders; a request larger than the budget is refused."""
        if not isinstance(pool, str) or not HOLDER.fullmatch(pool):
            raise Refused(f"a memory pool is named by its worker, printable text of at most 200 characters, not {pool!r}")
        for name, value in (("mb", mb), ("budget_mb", budget_mb)):
            if not isinstance(value, int) or isinstance(value, bool) or value < 1:
                raise Refused(f"a memory request's {name} is a whole MB of at least 1, not {value!r}")
        if mb > budget_mb:
            raise Refused(f"it needs {mb} MB of memory, more than {pool}'s whole budget of {budget_mb} MB (its part of "
                          "the machine's memory budget)")
        with self.cond:
            held = self.pools.get(pool)
            if held is not None and cid in held.held:
                raise Refused(f"this connection holds {pool}'s memory already")
            held = self.pools.setdefault(pool, MemoryPool(pool, budget_mb))
            held.budget_mb = budget_mb
            held.queue.append((cid, mb))
            try:
                if not held.grantable(cid, mb) and waiting is not None:
                    ahead = [c for c, _ in held.queue[:held.queue.index((cid, mb))]]
                    waiting(f"{mb} MB of {pool}'s memory ({sum(held.held.values())} of {budget_mb} MB held)",
                            self.named(list(dict.fromkeys(held.holders() + ahead))))
                while not held.grantable(cid, mb):
                    self.cond.wait(0.5)
                    if gone():
                        raise ConnectionResetError
                held.held[cid] = mb
            finally:
                held.queue.remove((cid, mb))
                if not held.held and not held.queue:
                    del self.pools[pool]
                self.cond.notify_all()

    def memory_unlock(self, cid: int, pool=None) -> None:
        """`cid`'s memory let go: of `pool`, or of every pool where it names none."""
        with self.cond:
            for name, held in list(self.pools.items()):
                if pool is None or name == pool:
                    held.held.pop(cid, None)
                    if not held.held and not held.queue:
                        del self.pools[name]
            self.cond.notify_all()

    def busy(self) -> bool:
        """Whether anything is held of this agent (a retirement waits for nothing to be); under the clock's mutex."""
        with self.cond:
            return (any(lock.held() for lock in [*self.locks.values(), *self.gpus.values()])
                    or any(pool.held for pool in self.pools.values())
                    or any(c["holders"] for c in self.clocks.values()))

    @staticmethod
    def file(name) -> str:
        if not isinstance(name, str) or not FILE_NAME.fullmatch(name):
            raise Refused(f"a file lock's name is a word of letters, digits, '_', '.' and '-' (at most 128), not {name!r}")
        return FILE + name

    # the clock
    def clock_keys(self, card) -> list[str]:
        """The clocks a request counts on: its card's where a card's clock is its own, every card's where it names
        none, and the machine's one where the clock is the machine's (a card named is checked all the same)."""
        if card is not None:
            self.gpu_keys(card)
        if MACHINE in self.clocks:
            return [MACHINE]
        return [card] if card is not None else list(self.clocks)

    def lock_clock(self, cid: int, mhz: int | None, card=None, gone=None, waiting=None) -> int:
        """The clock of `card` (None: every card) locked at `mhz` (None: the card's default), counted by its holders.
        Held at another level, it is refused -- or, given `gone` (the request asked `wait`), waited for until its
        holders are gone, told once (`waiting`)."""
        told = False
        while True:
            try:
                return self._lock_clock(cid, mhz, card, gone is not None)
            except _Busy as busy:
                if not told and waiting is not None:
                    waiting(busy.what, self.named(busy.holders))
                    told = True
            time.sleep(0.5)
            if gone():
                raise ConnectionResetError

    def _lock_clock(self, cid: int, mhz: int | None, card, wait: bool) -> int:
        if isinstance(self.clock, NoClock):
            raise Refused(f"this host's agent offers no clock lock ({self.clock.why})")
        keys = self.clock_keys(card)
        if mhz is not None:
            want = mhz
        else:
            defaults = {self.default(key) for key in keys}
            if len(defaults) > 1:
                raise Refused(f"no level asked and the cards' defaults differ ({sorted(defaults, key=str)}): ask one")
            want = defaults.pop()
            if want is None:
                raise Refused(f"no level asked and no default for this card ({self.card if card is None else card}): "
                              "the machine config's clock.levels names a card's")
        if not isinstance(want, int) or isinstance(want, bool) or not 100 <= want <= 5000:
            raise Refused(f"a level is a whole MHz in [100, 5000], not {want!r}")
        with self.clock_mutex:
            for key in keys:
                held = self.clocks[key]
                if cid in held["holders"]:
                    raise Refused("this connection holds the clock already")
                if held["holders"] and want != held["level"]:
                    what = f"the clock{'' if key == MACHINE else ' of ' + key} at {held['level']} MHz"
                    if wait:
                        raise _Busy(what, sorted(held["holders"]))
                    raise Refused(f"{what} is held by {len(held['holders'])} holder(s); {want} MHz waits for them")
            fresh = [key for key in keys if not self.clocks[key]["holders"]]
            if fresh and not any(c["holders"] for c in self.clocks.values()):
                (self.where / CLOCK_MARK).write_text(str(want))
            tried: list[str] = []
            try:
                for key in fresh:
                    tried.append(key)
                    self.clock.lock(want, None if key == MACHINE else key)
                    self.clocks[key]["level"] = want
            except BaseException:
                with contextlib.suppress(Refused):
                    self._reset("a lock that failed", tried)
                raise
            for key in keys:
                self.clocks[key]["holders"].add(cid)
            return want

    def _reset(self, why: str, keys: list[str] | None = None) -> None:
        """The clocks of `keys` reset (None: the machine's, every card's at once); the mark goes once none is held."""
        print(f"host agent: resetting the clock{'' if keys in (None, [MACHINE]) else ' of ' + ', '.join(keys)} ({why})",
              file=sys.stderr, flush=True)
        try:
            if keys is None:
                self.clock.unlock(None)
            else:
                for key in keys:
                    self.clock.unlock(None if key == MACHINE else key)
        finally:
            for key in (list(self.clocks) if keys is None else keys):
                self.clocks[key]["level"] = None
            if not any(c["holders"] for c in self.clocks.values()):
                with contextlib.suppress(FileNotFoundError):
                    (self.where / CLOCK_MARK).unlink()

    def unlock_clock(self, cid: int, why: str = "its last holder released it") -> None:
        with self.clock_mutex:
            emptied = []
            for key, held in self.clocks.items():
                if cid in held["holders"]:
                    held["holders"].discard(cid)
                    if not held["holders"]:
                        emptied.append(key)
            if emptied:
                self._reset(why, emptied)

    def close(self, cid: int) -> None:
        """A connection's end: its holds released; a clock it held last, reset."""
        with self.cond:
            names = list(self.locks)
        for name in names:
            self.unlock(name, cid)
        self.gpu_unlock(cid, None)
        self.memory_unlock(cid)
        with contextlib.suppress(Refused):
            self.unlock_clock(cid, "its last holder's connection closed holding it")
        with self.cond:
            self.names.pop(cid, None)

    def serve_one(self, conn: socket.socket, cid: int) -> None:
        reader = conn.makefile("r", encoding="utf-8")

        def gone() -> bool:
            readable, _, _ = select.select([conn], [], [], 0)
            if not readable:
                return False
            try:
                return conn.recv(1, socket.MSG_PEEK) == b""
            except OSError:
                return True

        try:
            for line in reader:
                try:
                    req = json.loads(line)
                    op = req.get("op")
                    holder = req.get("holder")
                    if holder is not None:
                        if not isinstance(holder, str) or not HOLDER.fullmatch(holder):
                            raise Refused(f"a holder is printable text of at most 200 characters, not {holder!r}")
                        with self.cond:
                            self.names[cid] = holder

                    def waiting(what: str, holders: list[str]) -> None:
                        conn.sendall((json.dumps({"waiting": what, "holders": holders}) + "\n").encode())

                    told = waiting if req.get("report_wait") else None
                    if op == "hello":
                        reply = {"ok": True, **self.hello(req.get("protocol"))}
                    elif op == "status":
                        reply = {"ok": True, **self.status()}
                    elif op == "gpu_lock" and "cards" in req:
                        reply = {"ok": True, "card": self.gpu_lock_any(cid, req.get("mode", "exclusive"),
                                                                       req.get("cards"), gone, told)}
                    elif op == "gpu_lock":
                        self.gpu_lock(cid, req.get("mode", "exclusive"), req.get("card"), gone, told)
                        reply = {"ok": True}
                    elif op == "gpu_unlock":
                        self.gpu_unlock(cid, req.get("card"))
                        reply = {"ok": True}
                    elif op == "quiet_lock":
                        self.lock("quiet", cid, req.get("mode", "exclusive"), gone, told)
                        reply = {"ok": True}
                    elif op == "quiet_unlock":
                        self.unlock("quiet", cid)
                        reply = {"ok": True}
                    elif op == "file_lock":
                        self.lock(self.file(req.get("name")), cid, "exclusive", gone, told)
                        reply = {"ok": True}
                    elif op == "file_unlock":
                        self.unlock(self.file(req.get("name")), cid)
                        reply = {"ok": True}
                    elif op == "memory_lock":
                        self.memory_lock(cid, req.get("pool"), req.get("mb"), req.get("budget_mb"), gone, told)
                        reply = {"ok": True}
                    elif op == "memory_unlock":
                        self.memory_unlock(cid, req.get("pool"))
                        reply = {"ok": True}
                    elif op == "lock_clock":
                        reply = {"ok": True, "mhz": self.lock_clock(cid, req.get("mhz"), req.get("card"),
                                                                    gone if req.get("wait") else None, told)}
                    elif op == "unlock_clock":
                        self.unlock_clock(cid)
                        reply = {"ok": True}
                    elif op == "retire":
                        with self.clock_mutex:
                            busy = self.busy()
                            self.retired = not busy
                        reply = {"ok": not busy, **({"error": "the agent holds locks: it retires when idle"} if busy
                                                    else {})}
                    else:
                        raise Refused(f"no operation {op!r}: the agent offers hello, status, gpu_lock, gpu_unlock, "
                                      "quiet_lock, quiet_unlock, file_lock, file_unlock, memory_lock, memory_unlock, "
                                      "lock_clock, unlock_clock, retire")
                except Refused as no:
                    reply = {"ok": False, "error": str(no)}
                except (ValueError, AttributeError):
                    reply = {"ok": False, "error": "a request is one JSON object a line"}
                conn.sendall((json.dumps(reply) + "\n").encode())
        except (ConnectionResetError, BrokenPipeError, OSError):
            pass
        finally:
            self.close(cid)
            with self.cond:
                self.connections -= 1
                self.last_seen = time.monotonic()
            with contextlib.suppress(OSError):
                conn.close()


def _peer_uid(conn: socket.socket) -> int:
    creds = conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
    return struct.unpack("3i", creds)[1]


def _root_dir() -> Path:
    """`DEFAULT_DIR`, root's: made 0755 where absent; refused where it is a link, not a directory, another user's or
    writable by others (a user who made it first removes it: the front door does, as the user)."""
    with contextlib.suppress(FileExistsError):
        os.mkdir(DEFAULT_DIR, 0o755)
    st = os.lstat(DEFAULT_DIR)
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != 0 or st.st_mode & 0o022:
        raise SystemExit(f"host agent: {DEFAULT_DIR} is not root's own directory (mode {oct(st.st_mode)}, uid "
                         f"{st.st_uid}): remove it, as its owner, and start the agent again")
    return Path(DEFAULT_DIR)


def serve(a: argparse.Namespace) -> int:
    root = os.geteuid() == 0
    #: through the sudoers rule: the caller is a user, so nothing of the call is trusted
    sudo = root and "SUDO_UID" in os.environ
    if sudo and a.dir not in (None, DEFAULT_DIR):
        raise SystemExit(f"host agent: under sudo the agent serves at {DEFAULT_DIR} alone")
    if root and a.dir in (None, DEFAULT_DIR):
        where = _root_dir()
        owner = int(os.environ.get("SUDO_UID", "0"))
    elif root:
        where = Path(a.dir)
        where.mkdir(parents=True, exist_ok=True)
        owner = 0
    else:
        where = Path(a.dir or DEFAULT_DIR)
        where.mkdir(parents=True, exist_ok=True)
        owner = os.getuid()
    lock = os.open(where / LOCK, os.O_CREAT | os.O_RDWR, 0o644)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print(f"host agent: another agent serves {where}", file=sys.stderr)
        return 0
    levels = {}
    for item in a.level:
        name, _, mhz = item.rpartition("=")
        if not name or not mhz.isdigit():
            raise SystemExit(f"host agent: --level is CARD=MHZ, not {item!r}")
        levels[name] = int(mhz)
    #: a service stopped (SIGTERM) ends as an idle agent does: a clock still held is reset on the way out
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    #: THE SOCKET FIRST, before the clock backend's probe (WSL's takes ~2 s): a client that connects meanwhile waits in
    #: the backlog for its hello, so an agent replacing another leaves no gap in which nothing answers
    path = where / SOCKET
    with contextlib.suppress(FileNotFoundError):
        path.unlink()
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    old = os.umask(0o177)
    try:
        listener.bind(str(path))
    finally:
        os.umask(old)
    if root:
        os.chown(path, owner, -1)
    listener.listen(64)
    clock = backend(a.clock, root, sudo)
    if not sudo and (a.card is not None or a.uuid):
        #: a test's cards: each `--uuid UUID[=MODEL]`, its model `--card`'s where it names none
        found = [(uuid, model or a.card) for uuid, _, model in (u.partition("=") for u in a.uuid)]
        named = a.card
    else:
        found, named = cards(), None
    for uuid, _ in found:
        if not UUID.fullmatch(uuid):
            raise SystemExit(f"host agent: a card is named by its uuid (GPU-...), not {uuid!r}")
    agent = Agent(where, clock, levels, found, a.gpu_slots, root, named)
    if (where / CLOCK_MARK).exists() and not isinstance(clock, NoClock):
        #: an agent died holding the clock: reset it before anything is served
        with contextlib.suppress(Refused):
            agent._reset("an earlier agent ended holding it")
    print(f"host agent: pid {os.getpid()} at {path}, {'root' if root else 'unprivileged'}, offers "
          f"{agent.offers()} (cards {list(agent.models) or 'none'}, clock: {clock.name}"
          f"{' a card' if MACHINE not in agent.clocks else ''}, card {agent.card}, default {agent.default()} MHz)",
          file=sys.stderr, flush=True)
    cid = 0
    try:
        while not agent.retired:
            if not select.select([listener], [], [], 1.0)[0]:
                with agent.cond:
                    idle = agent.connections == 0 and time.monotonic() - agent.last_seen > a.idle_secs > 0
                if idle:
                    break
                continue
            conn, _ = listener.accept()
            if _peer_uid(conn) not in (owner, 0):
                conn.close()
                continue
            cid += 1
            with agent.cond:
                agent.connections += 1
            threading.Thread(target=agent.serve_one, args=(conn, cid), daemon=True).start()
    finally:
        listener.close()
        #: the socket is this agent's: it holds the directory's agent lock
        with contextlib.suppress(FileNotFoundError):
            path.unlink()
        with agent.clock_mutex:
            held = [key for key, c in agent.clocks.items() if c["holders"]]
            if held:
                for key in held:
                    agent.clocks[key]["holders"].clear()
                with contextlib.suppress(Refused):
                    agent._reset("the agent stopped holding it", held)
    print(f"host agent: pid {os.getpid()} exits ({'retired' if agent.retired else 'idle'})", file=sys.stderr, flush=True)
    return 0


def offers(a: argparse.Namespace) -> int:
    """`offers`: the running agent's hello, as JSON (a box's check reads it over ssh)."""
    path = Path(a.dir or DEFAULT_DIR) / SOCKET
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(10)
            s.connect(str(path))
            s.sendall((json.dumps({"op": "hello", "protocol": PROTOCOL}) + "\n").encode())
            print(s.makefile("r").readline().strip())
    except OSError as no:
        print(json.dumps({"ok": False, "error": f"no agent at {path}: {no}"}))
        return 1
    return 0


#: how long `hold` waits for an agent to answer (a box's agent starting beside its worker)
HOLD_CONNECT_SECS = 60


def _refused(why: str) -> int:
    """A need this machine's agent can never grant: refused at once, a routing bug (`REFUSED`)."""
    print(f"fsla-host-agent: ROUTING BUG -- the step was refused before it ran: {why}", file=sys.stderr, flush=True)
    return REFUSED


#: A MEMORY NEED'S UNITS (fsla_devtools.needs.memory_mb's, which a test holds this to: this file imports nothing of
#: fsla_devtools): binary, a bare number bytes
_MEMORY_UNITS = {"": 1, "b": 1, "k": 2**10, "kb": 2**10, "kib": 2**10, "m": 2**20, "mb": 2**20, "mib": 2**20,
                 "g": 2**30, "gb": 2**30, "gib": 2**30, "t": 2**40, "tb": 2**40, "tib": 2**40}
_MEMORY_SIZE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([A-Za-z]*)\s*$")


def memory_mb(value: object) -> int | None:
    """A memory need's whole MB (rounded up) from an `EstimatedMemory` value (`3400MB`, `8GB`, bytes), or None."""
    found = _MEMORY_SIZE.match(str(value)) if value not in (None, "") else None
    if not found or found.group(2).lower() not in _MEMORY_UNITS:
        return None
    size = float(found.group(1)) * _MEMORY_UNITS[found.group(2).lower()]
    return -(-int(size) // 2**20) if size > 0 else None


def hold(a: argparse.Namespace) -> int:
    """`hold [--memory NEED --memory-budget MB --memory-slots N --memory-pool WORKER] [--gpu shared|exclusive [--card
    UUID]...] --quiet shared|exclusive [--clock default|MHZ] [--holder NAME] -- COMMAND...`: COMMAND run holding, on this
    process's own connection, first the memory its action needs of its worker's (`--memory-budget`, given: the action's
    `EstimatedMemory` NEED, else the budget over the worker's `--memory-slots`, of the pool `--memory-pool` names) --
    refused at once where it is larger than the whole budget, and skipped, said on stderr, where the agent is older
    than the memory lock (it offers none) -- then the GPU lock in `--gpu`'s mode (of the card
    `--card` names or, naming none, of every card: the whole machine's; naming several, of the first of them whose lock
    grants it -- the desk's one worker's GPU step, pinned to that card by CUDA_VISIBLE_DEVICES, the first named alone
    where the agent is older than `gpu_lock_any`), then the quiet lock in its mode, then the clock lock (`--clock`: the
    card's default level, or MHZ) -- its exit code this one's. EVERY ACTION'S ENTRYPOINT
    (fsla_devtools.graph.worker; Blake, 2026-11-29: the worker enforces each action's declared needs, in one place), where
    no fsla_devtools is installed. A lock another holds waits, its holder named on stderr; a need the agent can never
    grant (it offers no clock lock, knows no such card, has no default level for the card) is refused at once
    (`REFUSED`: a routing bug). The command sees the level the clock was locked at (`FSLA_GPU_CLOCK_MHZ`), none where
    no clock was asked. Never under sudo: it runs a command."""
    if "SUDO_UID" in os.environ:
        raise SystemExit("host agent: `hold` runs a command, never under sudo")
    cmd = a.command[1:] if a.command[:1] == ["--"] else a.command
    if not cmd:
        raise SystemExit("usage: fsla-host-agent hold [--gpu shared|exclusive [--card UUID]] --quiet shared|exclusive "
                         "[--clock default|MHZ] [--holder NAME] -- COMMAND...")
    cards = list(a.card or [])
    if cards and a.gpu is None:
        raise SystemExit("host agent: `hold --card` names the card of the GPU lock `--gpu` asks for")
    if len(cards) > 1 and MACHINE_CARD in cards:
        raise SystemExit(f"host agent: `hold --card {MACHINE_CARD}` is the machine's one card, named alone")
    a.card = cards[0] if len(cards) == 1 else None
    if a.clock is not None and a.clock != "default" and not a.clock.isdigit():
        return _refused(f"the clock level is `default` or a whole MHz, not {a.clock!r}")
    memory = None
    if a.memory_budget is not None:
        need = memory_mb(a.memory) if a.memory else None
        if a.memory and need is None:
            return _refused(f"its memory need (EstimatedMemory) is a size -- `<n>MB`, `<n>GB` or bytes -- not "
                            f"{a.memory!r}")
        memory = need or max(1, a.memory_budget // max(1, a.memory_slots))
        if memory > a.memory_budget:
            return _refused(f"it needs {memory} MB of memory (EstimatedMemory {a.memory}), more than this worker's "
                            f"({a.memory_pool}) whole part of the machine's memory budget, {a.memory_budget} MB")
    path = Path(a.dir or DEFAULT_DIR) / SOCKET
    deadline = time.monotonic() + HOLD_CONNECT_SECS
    while True:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            s.connect(str(path))
            break
        except OSError as no:
            s.close()
            if time.monotonic() > deadline:
                raise SystemExit(f"host agent: none answers at {path} ({no}): the step holds no lock") from None
            time.sleep(0.5)
    reader = s.makefile("r", encoding="utf-8")
    named = {"holder": a.holder} if a.holder else {}

    def ask(op: str, **fields) -> dict:
        s.sendall((json.dumps({"op": op, **named, **fields}) + "\n").encode())
        while True:
            reply = json.loads(reader.readline() or "{}")
            if "waiting" not in reply:
                return reply
            print(f"fsla-host-agent: {a.holder or 'the step'} waits for {reply['waiting']}, held by "
                  f"{', '.join(reply.get('holders') or ['nobody yet'])}", file=sys.stderr, flush=True)

    hello = ask("hello", protocol=PROTOCOL)
    env = dict(os.environ)
    env.pop("FSLA_GPU_CLOCK_MHZ", None)
    if a.card == MACHINE_CARD:
        #: the machine's one card, named, so its lock is that card's as everywhere and the step sees it alone
        known = [c["uuid"] for c in hello.get("cards") or []]
        a.card = known[0] if len(known) == 1 else None
        if a.card:
            env["CUDA_VISIBLE_DEVICES"] = a.card
    if len(cards) > 1 and "gpu_lock_any" not in (hello.get("offers") or []):
        print(f"fsla-host-agent: this machine's host agent is older than the GPU lock of several cards: "
              f"{a.holder or 'the step'} takes the first, {cards[0]} (the agent's next start offers the choice)",
              file=sys.stderr, flush=True)
        a.card, cards = cards[0], cards[:1]
        env["CUDA_VISIBLE_DEVICES"] = a.card
    if a.clock is not None and "lock_clock" not in (hello.get("offers") or []):
        why = (hello.get("clock") or {}).get("why_none") or "its clock backend is none"
        return _refused(f"it needs the clock lock (gpu_clock_lock), and this machine's host agent offers none ({why})")
    if memory is not None and "memory_lock" not in (hello.get("offers") or []):
        print(f"fsla-host-agent: this machine's host agent is older than the memory lock: {a.holder or 'the step'} "
              f"runs without holding its {memory} MB (its worker's container limit still holds it; the agent's next "
              "start offers the lock)", file=sys.stderr, flush=True)
        memory = None
    #: THE LOCK ORDER IS THE MEMORY, THE GPU, THE QUIET LOCK, THEN THE CLOCK (fsla_devtools.locks.host), on the one
    #: connection: the memory is the worker's admission, so a step waiting for it holds nothing else
    asks = ([(f"{memory} MB of memory", "memory_lock", {"pool": a.memory_pool, "mb": memory,
                                                         "budget_mb": a.memory_budget})] if memory is not None else []) + (
        [("the GPU lock " + a.gpu, "gpu_lock", {"mode": a.gpu, **({"cards": cards} if len(cards) > 1 else
                                                                   {"card": a.card})})] if a.gpu else []) + [
        ("the quiet lock " + a.quiet, "quiet_lock", {"mode": a.quiet})] + (
        [("the clock lock", "lock_clock", {"mhz": None if a.clock == "default" else int(a.clock), "card": a.card,
                                           "wait": True})] if a.clock is not None else [])
    for what, op, fields in asks:
        reply = ask(op, report_wait=True, **fields)
        if not reply.get("ok"):
            return _refused(f"{what}: this machine's host agent refuses it ({reply.get('error', 'no answer')})")
        if op == "lock_clock":
            env["FSLA_GPU_CLOCK_MHZ"] = str(reply["mhz"])
        if op == "gpu_lock" and reply.get("card"):
            #: one card of several granted: the step is pinned to it, and its clock lock is that card's
            env["CUDA_VISIBLE_DEVICES"] = reply["card"]
            for _, later, asked in asks:
                if later == "lock_clock":
                    asked["card"] = reply["card"]
    try:
        return subprocess.run(cmd, env=env).returncode
    finally:
        with contextlib.suppress(OSError):
            s.close()


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="fsla-host-agent")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve", help="serve until idle (or forever, --idle-secs 0)")
    s.add_argument("--dir", help=f"the agent's directory (never under sudo, whose is {DEFAULT_DIR})")
    s.add_argument("--clock", default="auto", help="auto, nvidia-smi, windows-task, none, or stub:<file> (a test's)")
    s.add_argument("--level", action="append", default=[], help="CARD=MHZ: a card model's default level")
    s.add_argument("--card", help="the card model (a test's, never under sudo; else nvidia-smi's)")
    s.add_argument("--uuid", action="append", default=[],
                   help="UUID[=MODEL]: a card of the machine (a test's, never under sudo; else nvidia-smi's)")
    s.add_argument("--gpu-slots", type=int, default=2, help="shared GPU holders at once")
    s.add_argument("--idle-secs", type=int, default=600, help="exit after this long with no connection; 0: never")
    o = sub.add_parser("offers", help="print the running agent's hello")
    o.add_argument("--dir")
    h = sub.add_parser("hold", help="run a command holding the locks its action needs (every action's entrypoint): "
                                    "its worker's memory where --memory-budget gives it, the GPU lock where --gpu asks "
                                    "it, the quiet lock, the clock where --clock asks it")
    h.add_argument("--dir")
    h.add_argument("--gpu", choices=MODES, help="the GPU lock too, before the quiet lock, in this mode")
    h.add_argument("--card", action="append", help="the card of --gpu's lock, by its uuid; none: every card (the whole "
                   "machine); several: the first of them whose lock grants it, the step pinned to it")
    h.add_argument("--quiet", choices=MODES, required=True)
    h.add_argument("--clock", help="the clock lock too, last: `default` (the card's level) or a whole MHz")
    h.add_argument("--holder", help="the holder's name, which a waiter is told (the action)")
    h.add_argument("--memory", default="", help="the action's memory need, its EstimatedMemory (`3400MB`, `8GB`, bytes); "
                                                "empty: its slot's share of --memory-budget")
    h.add_argument("--memory-budget", type=int, help="its worker's part of the machine's memory budget, MB: the memory "
                                                     "is held first, against it (none: no memory is held)")
    h.add_argument("--memory-slots", type=int, default=1, help="its worker's actions at once (a share's divisor)")
    h.add_argument("--memory-pool", default="worker", help="its worker's name, whose memory it holds")
    h.add_argument("command", nargs=argparse.REMAINDER)
    a = ap.parse_args(argv)
    return {"serve": serve, "offers": offers, "hold": hold}[a.cmd](a)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
