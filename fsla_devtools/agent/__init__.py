"""THE HOST AGENT'S CLIENT (the agent is `fsla_devtools.agent.server`,
docs/specs/machine/host-agent.md#the-host-agent): every lock of the
machine -- the GPU lock, the quiet lock and the clock lock, which every action's worker takes for it
(fsla_devtools.graph.worker: `fsla-host-agent hold`), and the machine's own tools' file locks (`fsla_devtools.locks.host`;
Blake, 2026-11-29: one agent serves every lock) -- is a request to its one agent over its socket (`agent.agent_dir`).

ON EVERY MACHINE THAT BUILDS (a desk, CI) the front door starts the agent on demand (`ensure`) before a command and holds
a connection for the command's whole run, so the agent never idles out under a build whose tests will need it; with no
connection for `agent.agent_idle_secs` it exits. It starts as root through one sudoers rule naming only its installed copy
(`INSTALLED`, a root-owned copy of `server.py`: `bazel --agent rule` prints the rule and the install), and where that
rule is not installed (CI, where no privileged operation is offered), as the user from the machine's pinned fsla-devtools
(`fsla_devtools.services`; this checkout where none is pinned) -- the GPU and
quiet locks alike, and the clock lock only where its backend needs no root (WSL's scheduled tasks). An agent an older
checkout started that lacks a lock this one takes (`NEEDED`) or speaks an older protocol than this checkout's
(`server.PROTOCOL`: 2, the GPU lock a card) is replaced once nothing is held of it. ON A BOX it is a
system service of the prepared image (fsla_devtools.graph.gpu). A platform grants `gpu_clock_lock` exactly when its
machine's agent offers `lock_clock` (fsla_devtools.graph.platforms).

`bazel --agent status|start|stop|rule`: the agent's state, a start, a retirement where nothing is held, and the sudoers
rule with its install; `checks()` is the machine check's row.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

from fsla_devtools import config
from fsla_devtools.agent import server

SERVER = Path(server.__file__).resolve()
#: the root-owned copy the desk's sudoers rule names: a copy, so no file the user can write ever runs as root
INSTALLED = Path("/usr/local/sbin/fsla-host-agent")
SUDOERS = Path("/etc/sudoers.d/fsla-host-agent")
#: how long a start waits for the agent's socket to answer (its clock backend's probe runs first: WSL's takes ~2 s)
START_SECS = 20
#: the locks this checkout takes of every agent: one an older checkout started that offers fewer is replaced (`ensure`)
NEEDED = ("gpu_lock", "quiet_lock", "file_lock", "memory_lock")


class Absent(Exception):
    """No agent answers at the socket."""


def directory() -> Path:
    return Path(config.machine("agent.agent_dir"))


def socket_path() -> Path:
    return directory() / server.SOCKET


class Connection:
    """One connection to the agent: its holds are this connection's, released when it closes. Its hello names this
    checkout's protocol (`server.PROTOCOL`), and the agent answers in the one this connection speaks (`protocol`): this
    checkout's, or 1 from an agent an older checkout started, which takes every GPU request as the whole machine's."""

    def __init__(self, sock: socket.socket):
        self.sock, self.reader = sock, sock.makefile("r", encoding="utf-8")
        self.hello = self.request("hello", protocol=server.PROTOCOL)
        self.protocol = self.hello.get("protocol")
        if self.protocol not in server.PROTOCOLS:
            self.close()
            raise SystemExit(f"host agent at {socket_path()} speaks protocol {self.protocol}, this checkout "
                             f"{list(server.PROTOCOLS)}: `bazel --agent stop`, then any bazel command starts this one"
                             + (f" (its installed copy {INSTALLED} is older: `bazel --agent rule` names the install)"
                                if self.hello.get("root") else ""))

    def cards(self) -> list[str]:
        """The machine's cards by uuid, as the agent knows them (none from an older agent)."""
        return [c["uuid"] for c in self.hello.get("cards", [])]

    def request(self, op: str, **fields) -> dict:
        self.sock.sendall((json.dumps({"op": op, **fields}) + "\n").encode())
        line = self.reader.readline()
        if not line:
            raise SystemExit(f"host agent at {socket_path()} closed the connection during {op}")
        return json.loads(line)

    def call(self, op: str, **fields) -> dict:
        """A request that must succeed: the agent's refusal fails the caller, naming it."""
        reply = self.request(op, **fields)
        if not reply.get("ok"):
            raise SystemExit(f"host agent: {op} refused: {reply.get('error')}")
        return reply

    def offers(self) -> list[str]:
        return list(self.hello.get("offers", []))

    def close(self) -> None:
        with contextlib.suppress(OSError):
            self.reader.close()
            self.sock.close()


def connect(path: Path | None = None) -> Connection:
    """A connection to the agent at `path` (default the config's), or `Absent`."""
    path = path or socket_path()
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        sock.connect(str(path))
        return Connection(sock)
    except (FileNotFoundError, ConnectionRefusedError, ConnectionResetError) as no:
        sock.close()
        raise Absent(f"no host agent answers at {path} ({no.strerror or no})") from None


def absent_hint(why: str) -> str:
    return (f"{why}: the front door starts it for every bazel command on a machine with a device; by hand, "
            "`bazel --agent start` (docs/specs/machine/host-agent.md#the-host-agent)")


def offers() -> list[str]:
    """What the running agent offers; none where no agent answers."""
    try:
        conn = connect()
    except Absent:
        return []
    try:
        return conn.offers()
    finally:
        conn.close()


@contextlib.contextmanager
def session() -> Iterator[Connection]:
    """A connection for a block, which fails naming how to start the agent where none answers."""
    try:
        conn = connect()
    except Absent as no:
        raise SystemExit(absent_hint(str(no))) from None
    try:
        yield conn
    finally:
        conn.close()


# -- the start, on demand ------------------------------------------------------------------------------------------


def serve_args() -> list[str]:
    """The agent's arguments from the machine config: its idle bound, the shared GPU holders, each card's level."""
    levels = config.machine("clock.levels") or {}
    return ["serve", "--idle-secs", str(config.machine("agent.agent_idle_secs")),
            "--gpu-slots", str(config.machine("agent.gpu_shared_slots")),
            *(f"--level={card}={mhz}" for card, mhz in sorted(levels.items()))]


def server_file() -> Path:
    """The agent's code a start runs: the machine's pinned fsla-devtools checkout's (`fsla_devtools.services`, one pin
    for every machine service), else -- no pin -- this checkout's."""
    from fsla_devtools import services

    pinned = services.checkout()
    return pinned / "fsla_devtools" / "agent" / "server.py" if pinned else SERVER


def installed_current() -> bool | None:
    """Whether the installed copy is the pinned agent (`server_file`; None: none is installed)."""
    if not INSTALLED.is_file():
        return None
    return hashlib.sha256(INSTALLED.read_bytes()).digest() == hashlib.sha256(server_file().read_bytes()).digest()


def _log():
    path = Path(config.machine("machine.scratch")) / "fsla-host-agent.log"
    path.parent.mkdir(parents=True, exist_ok=True)
    return open(path, "a")


def _detached(argv: list[str]) -> None:
    """`argv` started in its own session, its parent gone, so it is no child of this process (nor of what it execs)."""
    pid = os.fork()
    if pid == 0:
        try:
            os.setsid()
            with _log() as log:
                subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=log, stderr=log, close_fds=True)
        finally:
            os._exit(0)
    os.waitpid(pid, 0)


def start() -> str:
    """The agent started: as root through the sudoers rule where it is installed and the config's directory is root's
    (`server.DEFAULT_DIR`), else as the user from the pinned code (`server_file`); how, returned."""
    where = directory()
    if INSTALLED.is_file() and str(where) == server.DEFAULT_DIR:
        if where.is_dir() and not where.is_symlink() and where.stat().st_uid == os.getuid() != 0:
            #: an unprivileged agent's directory, which root refuses: its owner removes it (nothing answers there)
            for child in where.iterdir():
                child.unlink(missing_ok=True)
            where.rmdir()
        with _log() as log:
            done = subprocess.run(["sudo", "-n", "-b", str(INSTALLED), *serve_args()], stdin=subprocess.DEVNULL,
                                  stdout=log, stderr=subprocess.PIPE, text=True)
        if done.returncode == 0:
            return f"as root ({INSTALLED})"
        how = f"as the user: sudo refused {INSTALLED} ({done.stderr.strip()[-200:]})"
    else:
        how = "as the user" + ("" if INSTALLED.is_file() else f" (no {INSTALLED}: `bazel --agent rule`)")
    _detached([sys.executable, "-I", str(server_file()), *serve_args(), "--dir", str(where)])
    return how


def lacking(conn: Connection) -> list[str]:
    """The locks of `NEEDED` the agent at `conn` does not offer, and the GPU lock a card where it speaks an older
    protocol (an agent an older checkout started)."""
    return [op for op in NEEDED if op not in conn.offers()] + (
        [f"GPU lock a card (protocol {server.PROTOCOL})"] if (conn.protocol or 0) < server.PROTOCOL else [])


def _replace(conn: Connection) -> None:
    """An older agent retired (`lacking`), once nothing is held of it -- waiting, saying so once, while something is --
    and gone: its directory's agent lock free, so the start that follows is the one that serves."""
    said = False
    while True:
        reply = conn.request("retire")
        if reply.get("ok"):
            break
        if not said:
            print(f"host agent: the running agent (pid {conn.hello.get('pid')}) offers no {', '.join(lacking(conn))}; "
                  "it is replaced once nothing is held of it, waiting ...", file=sys.stderr, flush=True)
            said = True
        time.sleep(1.0)
    conn.close()
    deadline = time.monotonic() + START_SECS
    while not _unserved():
        if time.monotonic() > deadline:
            raise SystemExit(f"host agent: the retired agent at {directory()} did not exit in {START_SECS} s")
        time.sleep(0.05)


def _unserved() -> bool:
    """Whether no agent holds the directory's agent lock (`server.LOCK`), which an agent holds until it exits."""
    import fcntl

    try:
        fd = os.open(directory() / server.LOCK, os.O_RDONLY)
    except FileNotFoundError:
        return True
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        return True
    except OSError:
        return False
    finally:
        os.close(fd)


def ensure() -> Connection:
    """A connection to the machine's agent, started where none answers or where the one that answers is older than this
    checkout (`lacking`): the front door's, held for its command."""
    try:
        conn = connect()
    except Absent:
        conn = None
    if conn is not None:
        if not lacking(conn):
            return conn
        _replace(conn)
    how = start()
    deadline = time.monotonic() + START_SECS
    while True:
        try:
            conn = connect()
            break
        except Absent as no:
            if time.monotonic() > deadline:
                raise SystemExit(f"host agent: started {how}, and nothing answers at {socket_path()} after "
                                 f"{START_SECS} s ({no}); its log is {Path(config.machine('machine.scratch'))}/"
                                 "fsla-host-agent.log") from None
            time.sleep(0.1)
    if lacking(conn):
        conn.close()
        raise SystemExit(f"host agent: started {how}, it offers no {', '.join(lacking(conn))}: "
                         + (f"its installed copy {INSTALLED} is older than this checkout (`bazel --agent rule` names "
                            "the install)" if conn.hello.get("root") else "it is older than this checkout"))
    return conn


#: the front door's connection, held across its exec of Bazel until the command ends
_KEPT: list[Connection] = []


def keep() -> Connection:
    """`ensure`'s connection kept open for the rest of this process and what it execs (the descriptor inherited)."""
    conn = ensure()
    os.set_inheritable(conn.sock.fileno(), True)
    _KEPT.append(conn)
    return conn


# -- the rule, the status, the check -------------------------------------------------------------------------------


def rule(user: str | None = None) -> str:
    user = user or os.environ.get("USER") or "USER"
    return f"{user} ALL=(root) NOPASSWD: {INSTALLED}"


def install_text(user: str | None = None) -> str:
    """What Blake runs once, as root: the agent's root-owned copy and the one sudoers rule naming it."""
    return (f"# the host agent as root (docs/specs/machine/host-agent.md#the-host-agent): a root-owned copy of the machine's\n"
            f"# pinned agent, and\n"
            f"# one sudoers rule naming that copy alone; run again after an agent change (`bazel --agent status` says so)\n"
            f"sudo install -o root -g root -m 0755 {server_file()} {INSTALLED}\n"
            f"echo '{rule(user)}' | sudo tee {SUDOERS}.new >/dev/null\n"
            f"sudo chmod 0440 {SUDOERS}.new && sudo visudo -cf {SUDOERS}.new && sudo mv {SUDOERS}.new {SUDOERS}\n"
            f"bazel --agent stop   # the running agent, if unprivileged, retires; the next command starts it as root\n")


def describe(hello: dict) -> str:
    clock = hello.get("clock", {})
    lock = ("lock_clock" in hello.get("offers", [])
            and f"lock_clock ({clock.get('backend')}{', a card' if clock.get('per_card') else ''}, "
            f"{clock.get('card')}, default {clock.get('default_mhz')} MHz"
            + (f", fixed at {clock['fixed_mhz']} MHz" if clock.get("fixed_mhz") else "") + ")")
    quiet = ", quiet_lock" if "quiet_lock" in hello.get("offers", []) else ""
    cards = [c["uuid"] for c in hello.get("cards", [])]
    return (f"pid {hello.get('pid')}, protocol {hello.get('protocol')}, "
            f"{'root' if hello.get('root') else 'unprivileged'}, offers gpu_lock "
            f"({hello.get('gpu_slots')} shared a card, {len(cards)} card(s){': ' + ', '.join(cards) if cards else ''})"
            f"{quiet}"
            + (f", {lock}" if lock else f"; no clock lock ({clock.get('why_none')})"))


def checks() -> list[tuple[bool, str, str]]:
    """The machine check's row (`(ok, what, fix)`), on every machine: the agent answers (started here where none does,
    or replaced where an older one does) and what it offers; its installed copy current; the clock lock offered where a
    card's level is set."""
    try:
        conn = ensure()
    except SystemExit as no:
        return [(False, f"host agent: {no}", "bazel --agent start; its log names why")]
    try:
        hello = conn.hello
    finally:
        conn.close()
    current = installed_current()
    rows = [(True, f"host agent at {socket_path()}: {describe(hello)}", "")]
    if current is False:
        rows.append((False, f"host agent: the installed copy {INSTALLED} is not the machine's pinned agent",
                     "bazel --agent rule (reinstall the copy)"))
    elif current is None:
        rows.append((True, f"host agent: no root copy installed ({INSTALLED}); it runs as the user", ""))
    clock = hello.get("clock", {})
    if "lock_clock" in hello.get("offers", []) and clock.get("default_mhz") is None:
        rows.append((False, f"host agent: no default level for {clock.get('card')}",
                     f"set clock.levels {{\"{clock.get('card')}\": <MHz>}} in {config.directory() / 'clock.json'}"))
    return rows


def stop() -> int:
    try:
        conn = connect()
    except Absent as no:
        print(f"host agent: {no}")
        return 0
    try:
        reply = conn.request("retire")
    finally:
        conn.close()
    print("host agent: retired" if reply.get("ok") else f"host agent: {reply.get('error')}")
    return 0 if reply.get("ok") else 1


def main(argv: list[str]) -> int:
    """`bazel --agent status|start|stop|rule`."""
    cmd = argv[0] if argv else "status"
    if cmd == "rule":
        print(install_text())
        return 0
    if cmd == "stop":
        return stop()
    if cmd == "start":
        conn = ensure()
        print(f"host agent at {socket_path()}: {describe(conn.hello)}")
        conn.close()
        return 0
    if cmd == "status":
        try:
            conn = connect()
        except Absent as no:
            print(f"host agent: {no}")
            return 1
        try:
            print(f"host agent at {socket_path()}: {describe(conn.hello)}")
            print(json.dumps(conn.call("status"), sort_keys=True))
        finally:
            conn.close()
        return 0
    raise SystemExit("usage: bazel --agent status|start|stop|rule")


__all__ = ["INSTALLED", "NEEDED", "Absent", "Connection", "checks", "connect", "ensure", "install_text", "keep",
           "lacking", "main", "offers", "rule", "session", "start", "stop"]
