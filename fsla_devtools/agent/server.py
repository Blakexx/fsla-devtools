#!/usr/bin/python3 -I
"""THE HOST AGENT (Blake, 2026-11-29: one host agent per machine, owned by fsla-devtools): a small process offering a
fixed list of operations over a unix socket, the one host input a sandboxed action reaches besides the driver and the
devices. A new privileged operation is a new listed function here, never a general shell.

THE OPERATIONS, one JSON object a line each way (`PROTOCOL`):
- `hello`: the agent's protocol, whether it runs as root, and what it offers (`gpu_lock`, `quiet_lock`, and
  `lock_clock` where its clock backend can lock this machine's clock);
- `gpu_lock {mode}` / `gpu_unlock`: THE GPU LOCK, `exclusive` (a measurement: the device to itself) or `shared` (a
  correctness run: up to `--gpu-slots` at once); a pending exclusive request holds back every new shared one, so a stream
  of correctness runs never starves a measurement; requests of one mode are granted in their order;
- `quiet_lock {mode}` / `quiet_unlock`: THE QUIET LOCK (Blake, 2026-11-29: one agent serves every lock), the host's "no
  build beside a measurement": `shared` by every other step (a build phase, a CPU tier's shard), any number at once,
  `exclusive` by the quiet step (a measurement, after the GPU lock), a pending exclusive request holding back every new
  shared one as the GPU lock's does;
- `file_lock {name}` / `file_unlock {name}`: A NAMED FILE LOCK, one exclusive holder of a name (`FILE_NAME`) at a time:
  the machine's own tools' mutual exclusion over one shared file each (the router's state, a GPU box's, the worktree
  census, a Bazel server's start), waiters granted in their order;
- `lock_clock {mhz}` / `unlock_clock`: THE SM CLOCK, at the requested level or, for `mhz` null, the card's default (the
  machine config's `clock.levels`, handed to the agent as `--level`), counted by its holders: the first locks, a second
  at the same level joins, one at another level is refused while the clock is held, and the last one out resets it;
- `status`: the holds; `retire`: the agent exits now where nothing is held (`bazel --agent stop`).

`hold --quiet MODE -- COMMAND` (a client, never under sudo) runs COMMAND holding the quiet lock on its own connection:
a box's action entrypoint, where no fsla_devtools is installed.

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

#: the protocol a client and this agent speak; a client refuses another
PROTOCOL = 1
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
_LEVEL = re.compile(r"-lgc (\d+),(\d+)")


class Refused(Exception):
    """A request the agent answers with `ok: false` and why."""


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

    def __init__(self, why: str):
        self.why = why

    def fixed(self) -> int | None:
        return None


class NvidiaSmi:
    """Linux, as root: the driver's own lock of the application clock range."""
    name = "nvidia-smi"

    def __init__(self, smi: str):
        self.smi = smi

    def fixed(self) -> int | None:
        return None

    def lock(self, mhz: int) -> None:
        _run([self.smi, "-lgc", f"{mhz},{mhz}"])

    def unlock(self) -> None:
        _run([self.smi, "-rgc"])


class WindowsTask:
    """WSL: the Windows host's elevated tasks, started and waited for (a task's start returns before it runs), its
    result nvidia-smi's own code."""
    name = "windows-task"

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

    def lock(self, mhz: int) -> None:
        if mhz != self.level:
            raise Refused(f"this host's clock task locks at {self.level} MHz, not {mhz}: fsla's `bazel run //:clock -- "
                          f"--mhz {mhz}` registers it at another level")
        self._task(TASKS["lock"])

    def unlock(self) -> None:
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
    """A test's backend: each call a line in its file; never as root."""
    name = "stub"

    def __init__(self, path: str):
        self.path = path

    def fixed(self) -> int | None:
        return None

    def _say(self, line: str) -> None:
        with open(self.path, "a") as out:
            out.write(line + "\n")
        if os.path.exists(self.path + ".refuse"):
            raise Refused(f"stub refuses: {line}")

    def lock(self, mhz: int) -> None:
        self._say(f"lock {mhz}")

    def unlock(self) -> None:
        self._say("unlock")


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


def card() -> str | None:
    """The machine's card model, as nvidia-smi names it; None without a driver or with cards of several models."""
    smi = WSL_SMI if os.access(WSL_SMI, os.X_OK) else _which("nvidia-smi")
    if not smi:
        return None
    try:
        names = {line.strip() for line in _run([smi, "--query-gpu=name", "--format=csv,noheader"]).splitlines()
                 if line.strip()}
    except Refused:
        return None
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

    def held(self) -> bool:
        return self.exclusive is not None or bool(self.shared)

    def release(self, cid: int) -> None:
        if self.exclusive == cid:
            self.exclusive = None
        self.shared.discard(cid)

    def status(self) -> dict:
        return {"exclusive": self.exclusive is not None, "shared": len(self.shared), "waiting": len(self.queue)}


class Agent:
    def __init__(self, where: Path, clock, levels: dict[str, int], card_name: str | None, slots: int, root: bool):
        self.where, self.clock, self.levels, self.card, self.slots, self.root = where, clock, levels, card_name, slots, root
        #: the GPU and quiet locks' state and their waiters; the clock's, apart, so a slow lock command holds back no
        #: request of either
        self.cond = threading.Condition()
        self.clock_mutex = threading.Lock()
        #: the GPU lock, shared by up to `slots`; the quiet lock, shared by any number; each named file lock while held or
        #: asked for (`FILE` + its name), exclusive alone
        self.locks = {"gpu": ReadersWriter("the GPU lock", slots), "quiet": ReadersWriter("the quiet lock", None)}
        #: the clock: its level while held, and its holders
        self.level: int | None = None
        self.clock_holders: set[int] = set()
        self.connections = 0
        self.last_seen = time.monotonic()
        self.retired = False

    def offers(self) -> list[str]:
        return ["gpu_lock", "quiet_lock", "file_lock"] + ([] if isinstance(self.clock, NoClock) else ["lock_clock"])

    def default(self) -> int | None:
        return self.levels.get(self.card) if self.card else None

    def hello(self) -> dict:
        return {"protocol": PROTOCOL, "root": self.root, "pid": os.getpid(), "offers": self.offers(),
                "clock": {"backend": self.clock.name, "card": self.card, "default_mhz": self.default(),
                          "fixed_mhz": self.clock.fixed(), "why_none": getattr(self.clock, "why", None)},
                "gpu_slots": self.slots}

    def status(self) -> dict:
        with self.clock_mutex:
            clock = {"mhz": self.level, "holders": len(self.clock_holders)}
        with self.cond:
            return {"gpu": self.locks["gpu"].status(), "quiet": self.locks["quiet"].status(),
                    "files": {name[len(FILE):]: lock.status() for name, lock in self.locks.items()
                              if name.startswith(FILE)}, "clock": clock, "connections": self.connections}

    # the GPU lock, the quiet lock and the named file locks
    def lock(self, name: str, cid: int, mode: str, gone) -> None:
        """`cid` holds the lock `name` in `mode` once it is granted; a waiter whose connection closed (`gone`) leaves
        the queue."""
        if mode not in MODES:
            raise Refused(f"mode is one of {list(MODES)}, not {mode!r}")
        with self.cond:
            lock = self.locks.get(name) or self.locks.setdefault(name, ReadersWriter(f"the file lock {name[len(FILE):]}",
                                                                                     None))
            if cid == lock.exclusive or cid in lock.shared:
                raise Refused(f"this connection holds {lock.name} already")
            lock.queue.append((cid, mode))
            try:
                while not lock.grantable(cid, mode):
                    self.cond.wait(0.5)
                    if gone():
                        raise ConnectionResetError
            finally:
                lock.queue.remove((cid, mode))
                self.cond.notify_all()
            if mode == "exclusive":
                lock.exclusive = cid
            else:
                lock.shared.add(cid)

    def unlock(self, name: str, cid: int) -> None:
        with self.cond:
            lock = self.locks.get(name)
            if lock is None:
                return
            lock.release(cid)
            if name.startswith(FILE) and not lock.held() and not lock.queue:
                del self.locks[name]
            self.cond.notify_all()

    @staticmethod
    def file(name) -> str:
        if not isinstance(name, str) or not FILE_NAME.fullmatch(name):
            raise Refused(f"a file lock's name is a word of letters, digits, '_', '.' and '-' (at most 128), not {name!r}")
        return FILE + name

    # the clock
    def lock_clock(self, cid: int, mhz: int | None) -> int:
        if isinstance(self.clock, NoClock):
            raise Refused(f"this host's agent offers no clock lock ({self.clock.why})")
        want = mhz if mhz is not None else self.default()
        if want is None:
            raise Refused(f"no level asked and no default for this card ({self.card}): the machine config's "
                          "clock.levels names a card's")
        if not isinstance(want, int) or isinstance(want, bool) or not 100 <= want <= 5000:
            raise Refused(f"a level is a whole MHz in [100, 5000], not {want!r}")
        with self.clock_mutex:
            if cid in self.clock_holders:
                raise Refused("this connection holds the clock already")
            if self.clock_holders:
                if want != self.level:
                    raise Refused(f"the clock is held at {self.level} MHz by {len(self.clock_holders)} holder(s); "
                                  f"{want} MHz waits for them")
            else:
                (self.where / CLOCK_MARK).write_text(str(want))
                try:
                    self.clock.lock(want)
                except BaseException:
                    with contextlib.suppress(Refused):
                        self._reset("a lock that failed")
                    raise
                self.level = want
            self.clock_holders.add(cid)
            return want

    def _reset(self, why: str) -> None:
        print(f"host agent: resetting the clock ({why})", file=sys.stderr, flush=True)
        try:
            self.clock.unlock()
        finally:
            self.level = None
            with contextlib.suppress(FileNotFoundError):
                (self.where / CLOCK_MARK).unlink()

    def unlock_clock(self, cid: int, why: str = "its last holder released it") -> None:
        with self.clock_mutex:
            if cid not in self.clock_holders:
                return
            self.clock_holders.discard(cid)
            if not self.clock_holders:
                self._reset(why)

    def close(self, cid: int) -> None:
        """A connection's end: its holds released; a clock it held last, reset."""
        with self.cond:
            names = list(self.locks)
        for name in names:
            self.unlock(name, cid)
        with contextlib.suppress(Refused):
            self.unlock_clock(cid, "its last holder's connection closed holding it")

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
                    if op == "hello":
                        reply = {"ok": True, **self.hello()}
                    elif op == "status":
                        reply = {"ok": True, **self.status()}
                    elif op in ("gpu_lock", "quiet_lock"):
                        self.lock(op.removesuffix("_lock"), cid, req.get("mode", "exclusive"), gone)
                        reply = {"ok": True}
                    elif op in ("gpu_unlock", "quiet_unlock"):
                        self.unlock(op.removesuffix("_unlock"), cid)
                        reply = {"ok": True}
                    elif op == "file_lock":
                        self.lock(self.file(req.get("name")), cid, "exclusive", gone)
                        reply = {"ok": True}
                    elif op == "file_unlock":
                        self.unlock(self.file(req.get("name")), cid)
                        reply = {"ok": True}
                    elif op == "lock_clock":
                        reply = {"ok": True, "mhz": self.lock_clock(cid, req.get("mhz"))}
                    elif op == "unlock_clock":
                        self.unlock_clock(cid)
                        reply = {"ok": True}
                    elif op == "retire":
                        with self.cond, self.clock_mutex:
                            busy = any(lock.held() for lock in self.locks.values()) or bool(self.clock_holders)
                            self.retired = not busy
                        reply = {"ok": not busy, **({"error": "the agent holds locks: it retires when idle"} if busy
                                                    else {})}
                    else:
                        raise Refused(f"no operation {op!r}: the agent offers hello, status, gpu_lock, gpu_unlock, "
                                      "quiet_lock, quiet_unlock, file_lock, file_unlock, lock_clock, unlock_clock, "
                                      "retire")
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
    agent = Agent(where, clock, levels, a.card if a.card is not None and not sudo else card(), a.gpu_slots, root)
    if (where / CLOCK_MARK).exists() and not isinstance(clock, NoClock):
        #: an agent died holding the clock: reset it before anything is served
        with contextlib.suppress(Refused):
            agent._reset("an earlier agent ended holding it")
    print(f"host agent: pid {os.getpid()} at {path}, {'root' if root else 'unprivileged'}, offers "
          f"{agent.offers()} (clock: {clock.name}, card {agent.card}, default {agent.default()} MHz)",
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
            if agent.clock_holders:
                agent.clock_holders.clear()
                with contextlib.suppress(Refused):
                    agent._reset("the agent stopped holding it")
    print(f"host agent: pid {os.getpid()} exits ({'retired' if agent.retired else 'idle'})", file=sys.stderr, flush=True)
    return 0


def offers(a: argparse.Namespace) -> int:
    """`offers`: the running agent's hello, as JSON (a box's check reads it over ssh)."""
    path = Path(a.dir or DEFAULT_DIR) / SOCKET
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(10)
            s.connect(str(path))
            s.sendall(b'{"op": "hello"}\n')
            print(s.makefile("r").readline().strip())
    except OSError as no:
        print(json.dumps({"ok": False, "error": f"no agent at {path}: {no}"}))
        return 1
    return 0


#: how long `hold` waits for an agent to answer (a box's agent starting beside its worker)
HOLD_CONNECT_SECS = 60


def hold(a: argparse.Namespace) -> int:
    """`hold --quiet shared|exclusive -- COMMAND...`: COMMAND run holding the agent's quiet lock in that mode on this
    process's own connection, its exit code this one's -- A BOX'S ACTION ENTRYPOINT (fsla_devtools.graph.gpu, box_modal:
    Blake, 2026-11-29, a quiet host is a declared need the host agent's quiet lock guarantees on the machine: the quiet
    step exclusive, every other step shared), where no fsla_devtools is installed. Never under sudo: it runs a command."""
    if "SUDO_UID" in os.environ:
        raise SystemExit("host agent: `hold` runs a command, never under sudo")
    cmd = a.command[1:] if a.command[:1] == ["--"] else a.command
    if not cmd:
        raise SystemExit("usage: fsla-host-agent hold --quiet shared|exclusive -- COMMAND...")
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
                raise SystemExit(f"host agent: none answers at {path} ({no}): the step holds no quiet lock") from None
            time.sleep(0.5)
    reader = s.makefile("r", encoding="utf-8")
    s.sendall((json.dumps({"op": "quiet_lock", "mode": a.quiet}) + "\n").encode())
    reply = json.loads(reader.readline() or "{}")
    if not reply.get("ok"):
        raise SystemExit(f"host agent: the quiet lock {a.quiet} refused: {reply.get('error', 'no answer')}")
    try:
        return subprocess.run(cmd).returncode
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
    s.add_argument("--gpu-slots", type=int, default=2, help="shared GPU holders at once")
    s.add_argument("--idle-secs", type=int, default=600, help="exit after this long with no connection; 0: never")
    o = sub.add_parser("offers", help="print the running agent's hello")
    o.add_argument("--dir")
    h = sub.add_parser("hold", help="run a command holding the quiet lock (a box's action entrypoint)")
    h.add_argument("--dir")
    h.add_argument("--quiet", choices=MODES, required=True)
    h.add_argument("command", nargs=argparse.REMAINDER)
    a = ap.parse_args(argv)
    return {"serve": serve, "offers": offers, "hold": hold}[a.cmd](a)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
