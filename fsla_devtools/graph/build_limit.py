"""THE BUILD'S LIMIT: how much of the machine its Bazel servers may take, chosen by `host.build_limit` (never detected).

**ONE MACHINE MEMORY BUDGET** (`split`; Blake, 2026-12-02: one budget split across the build slice and the desk's
worker containers): the machine's memory less THE HEADROOM (`host.memory_headroom_gb`, null `HEADROOM_SHARE` of it and
at least `HEADROOM_MIN_MB`: the router and its supervisor -- their MemoryLow inside it -- the host agent, the shells and
agents driving the builds and the kernel), split into the desk's workers' containers (fsla_devtools.graph.router
`desk_workers`: the CPU worker `host.router.desk.memory_gb`, null `CPU_SHARE` of the budget; each card's
`gpu_memory_gb`, null `CARDS_SHARE` of it over the cards) and THE BUILDS, the rest. Every part is a ceiling the
kernel holds (a container's `--memory`, the slice's MemoryMax), so their sum is under the machine's memory by the
headroom and no part can take another's (on 2026-12-02 the slice's 18.6 GiB and the containers' 11.7 + 16 GiB summed
to ~46 GiB of a 23.5 GiB machine). The machine check says the split and refuses a part below its floor.

**THE BUILDS' BUDGET** (`budget`) is the builds' part: every CPU but `HEADROOM_CPUS`, memory up to the part less
`MAX_ABOVE_MB` before the kernel throttles (MemoryHigh) and the part itself before it kills (MemoryMax), and swap up to
THE SWAP CAP (`host.build_swap_gb`, null a third of the machine's swap: MemorySwapMax), so what runs beside the builds
keeps its own (the 2026-11-30 OOM: a cargo build beside a dozen Bazel servers filled the machine and its swap, the
router's start hung in its stores' metadata scan and every build failed for ~5 minutes). A cicc of a unit that parses
torch's extension header peaks near 2.9 GB, and each compile declares what it takes (fsla's `bazel/cuda.bzl`,
`resource_set`, and the same size as its `EstimatedMemory` exec property to an executor: the router's placer and the
desk worker's entrypoint count it against the worker's part), so a server's own scheduler admits what fits.

**"server"** (the default; a rented box, CI, a container: one Bazel server building at a time): each server is told the
budget (`--local_resources`, `resources`) and nothing else is set up. Two servers building at once would each take the
whole budget, so the front door refuses a command while another server on the machine is BUSY with one (`refuse_busy`:
its output base lock is held), naming "machine" and how to set it up -- an idle server only holds its memory, and a
bundle's server (a commit the environment builds) stays up idle after its build.

**"machine"** (a desk, where several checkouts build at once): every server runs inside one systemd user slice,
`SLICE`, whose `MemoryHigh=`, `MemoryMax=` and `CPUQuota=` are the budget (`slice_unit`, installed and started by
`bazel run //:dev_slice`, this module's `main`), so the sum over every server is held by the kernel: memory past
MemoryHigh is throttled and reclaimed, a kill comes only past MemoryMax. Each server is still told the whole budget:
alone it is the fastest build, and beside others the slice, not a guess at how many there are, keeps the machine safe.

HEAVY WORK THAT IS NO BAZEL ACTION runs in the slice too (`in_slice`): `bazel --heavy -- <command...>` (the front
door's, `fsla_devtools.locks.host`'s runner: the quiet lock shared, niced, in a scope of the slice), the route fsla's
action hook names for a bare `cargo build`/`cargo test` for the NativeLink fork, which builds outside Bazel.

THE ROUTER IS PROTECTED (`ROUTER_SLICE`, `in_router_slice`): under "machine" its supervisor -- and so NativeLink, the
placer and the desk workers' relays -- runs in a scope of `fsla-router.slice`, whose MemoryLow (`ROUTER_LOW_MB`, on the
slice, its scope and `fsla.slice` above them: the kernel here protects no level whose ancestors do not) keeps
NativeLink's memory and its stores' metadata from a reclaim while other memory can go, so a start -- after a moved
pin or a crash -- reads its files' metadata from memory, not the disk. The system's levels above the user manager
(`ANCESTORS`) take the same MemoryLow by the owner's one-time step, without which a reclaim across the whole machine
protects nothing.

A server joins the slice when its workspace's front door starts it (`hold`): the client that starts it runs in a
transient scope of the slice (`systemd-run --user --scope`, `SCOPE` a workspace), because a process in a login
session's scope cannot move itself into the user manager's tree (the kernel asks for write access to the two cgroups'
common ancestor, which is root's); and the server carries `--experimental_cgroup_parent` naming that scope, a leaf of
the slice (a slice with children holds no process of its own), so a server started without it is one Bazel restarts. A
server found running outside its scope -- started before the slice, or by a command whose startup options differ -- is
shut down and started again into it, which the front door says.

The machine check (fsla's `bazel run //:check`) runs `checks`: the machine's memory budget and its split (each part
at least its floor), the mode, and under "machine" systemd, the headroom covering the router's MemoryLow, the user
manager, the slice, the memory and cpu controllers delegated to the user manager and every live server inside its
scope, the router's slice and its MemoryLow down from the machine's root to the running router, each failure with its
fix. The one-time privileged setup is the owner's: `/etc/wsl.conf` `[boot] systemd=true` and
`/etc/systemd/system/user@.service.d/delegate.conf` delegating the controllers (`DELEGATE`), both read at WSL's next
start, and the MemoryLow of the system's levels above the user manager (`ancestor_steps`), in force at once.
"""
from __future__ import annotations

import hashlib
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from fsla_devtools import config

MODES = ("server", "machine")
SLICE = "fsla-build.slice"
ROUTER_SLICE = "fsla-router.slice"
#: the slice both nest in (systemd's prefix rule), which passes the router's protection down
PARENT = "fsla.slice"
#: the override of the "server" refusal, which says why (a person who knows the other server is about to stop)
OVERRIDE = "BUILD_LIMIT_OVERRIDE"
#: the CPUs the builds leave to the shells and agents driving them
HEADROOM_CPUS = 2
#: THE HEADROOM where the machine names none (`host.memory_headroom_gb` null): this share of its memory, at least
#: `HEADROOM_MIN_MB` (measured 2026-12-01 beside the parts: the router's NativeLink 0.26 GB and its slice ~1 GB, an
#: agent's shell 0.5 GB, the kernel 1.1 GB)
HEADROOM_SHARE = 1 / 8
HEADROOM_MIN_MB = 2048
#: THE DESK WORKERS' PARTS where the desk names none: the CPU worker this share of the budget, the cards together this
#: share (each card an equal part)
CPU_SHARE = 1 / 3
CARDS_SHARE = 1 / 4
#: a worker's part is whole multiples of this (the router's placer counts memory in it: fsla_devtools.graph.placement)
UNIT_MB = 256
#: the least a part may be: the builds' MemoryHigh (a Bazel server's JVM and a compile beside it) and a desk worker's
MIN_BUILD_MB = 4096
MIN_WORKER_MB = 1024
#: MemoryMax this far above MemoryHigh: the backstop, never reached by a load the throttle keeps up with
MAX_ABOVE_MB = 1024
#: THE SWAP CAP's share of the machine's swap where it names none (`host.build_swap_gb`): the router's MemoryLow holds
#: only while a reclaim has swap to put the builds' pages in (the kernel breaks it rather than kill once swap is full,
#: measured), so the builds never take all of it -- they are throttled at MemoryHigh, and only a build is killed, at
#: MemoryMax with its swap full
SWAP = 1 / 3
#: THE ROUTER'S MemoryLow, measured (fsla_devtools.graph.limit_trial `start`, 2026-11-30): NativeLink on a store
#: of 128,000 files (the desk's tiers hold ~132,000) holds 300 MB after its start -- its scan's dentries and inodes
#: 175 MB, the directories' pages 47 MB, its own 70 MB -- and the live router's NativeLink is 261 MB resident, with the
#: supervisor, the placer and the relays 110 MB beside it. A GiB covers the tiers' growth to twice their files. What it
#: holds: under a load that filled a 2.5 GB parent, the scan's metadata stayed (174 MB) where the load could still swap,
#: and went (to 8 MB, the start 17.3 s against 1.6 s warm) once the parent's swap was full -- the kernel breaks a
#: MemoryLow rather than kill; the builds' MemoryHigh below the reserve kept it (174 MB, the start 1.9 s) in both
ROUTER_LOW_MB = 1024
#: the one-time root setup that delegates the controllers to the user manager (systemd delegates only pids and memory
#: by default before v252), and the line that runs systemd under WSL
DELEGATE = Path("/etc/systemd/system/user@.service.d/delegate.conf")
DELEGATE_TEXT = "[Service]\nDelegate=cpu cpuset io memory pids\n"
WSL_CONF = "/etc/wsl.conf: [boot] systemd=true"
CONTROLLERS = ("cpu", "memory")


@dataclass(frozen=True)
class Budget:
    cpus: int
    memory_mb: int  #: MemoryHigh and each server's `--local_resources=memory`
    max_mb: int  #: MemoryMax: the builds' part of the machine's memory budget (`split`)
    reserve_mb: int  #: what the builds leave beside them: the headroom and the desk workers' parts
    swap_mb: int  #: MemorySwapMax (`host.build_swap_gb`)


@dataclass(frozen=True)
class Split:
    """ONE MACHINE MEMORY BUDGET and its parts, MB: the machine's memory, the headroom outside the budget, each desk
    worker's container by its name (`cpu`, `gpu0`, ...: fsla_devtools.graph.router.desk_workers) and the builds' (the
    rest: the slice's MemoryMax), each part's source beside it."""
    machine_mb: int
    headroom_mb: int
    workers: dict[str, int]
    builds_mb: int
    sources: dict[str, str]

    @property
    def budget_mb(self) -> int:
        return self.machine_mb - self.headroom_mb

    def red(self) -> list[str]:
        """Why the split cannot hold, one reason a part: the builds or a worker below its floor."""
        out = [f"the desk's {name} worker's part {mb} MB is below {MIN_WORKER_MB} MB"
               for name, mb in self.workers.items() if mb < MIN_WORKER_MB]
        if self.builds_mb - MAX_ABOVE_MB < MIN_BUILD_MB:
            out.insert(0, f"the builds' part {self.builds_mb} MB leaves them a MemoryHigh below {MIN_BUILD_MB} MB")
        return out

    def text(self) -> str:
        parts = ", ".join([f"builds {self.builds_mb}M (the rest)",
                           *(f"desk {name} worker {mb}M ({self.sources[name]})" for name, mb in self.workers.items())])
        return (f"one memory budget {self.budget_mb}M = the machine's {self.machine_mb}M less the headroom "
                f"{self.headroom_mb}M ({self.sources['headroom']}): {parts}")


def _total_mb(meminfo: Path, key: str = "MemTotal") -> int:
    with meminfo.open() as f:
        return next((int(line.split()[1]) // 1024 for line in f if line.startswith(f"{key}:")), 0)


def _units(mb: float) -> int:
    """`mb` down to whole `UNIT_MB`."""
    return int(mb) // UNIT_MB * UNIT_MB


def split(router: dict | None = None, meminfo: Path = Path("/proc/meminfo")) -> Split:
    """THE MACHINE'S MEMORY BUDGET SPLIT (the module docstring): the headroom (`host.memory_headroom_gb`, null
    `HEADROOM_SHARE` of the machine, at least `HEADROOM_MIN_MB`), each desk worker where the desk runs steps (the CPU
    worker `desk.memory_gb`, null `CPU_SHARE` of the budget; each card of `host.devices` `desk.gpu_memory_gb`, null an
    equal part of `CARDS_SHARE` of it), whole `UNIT_MB`, and the builds the rest. `router` is the router's settings
    (`host.router`, read where none is given)."""
    from fsla_devtools.graph import devices

    total = _total_mb(meminfo)
    stated = config.machine("host.memory_headroom_gb")
    headroom = max(HEADROOM_MIN_MB, int(total * HEADROOM_SHARE)) if stated is None else int(stated * 1024)
    sources = {"headroom": "host.memory_headroom_gb" if stated is not None else
               f"{HEADROOM_SHARE:.3g} of the machine, at least {HEADROOM_MIN_MB}M"}
    budget_mb = total - headroom
    router = config.machine("host.router") if router is None else router
    desk = router["desk"]
    workers: dict[str, int] = {}
    if desk.get("platforms"):
        given = desk.get("memory_gb")
        workers["cpu"] = _units(given * 1024 if given else budget_mb * CPU_SHARE)
        sources["cpu"] = "host.router.desk.memory_gb" if given else f"{CPU_SHARE:.3g} of the budget"
        cards = devices.configured()
        for i, _ in enumerate(cards):
            given = desk.get("gpu_memory_gb")
            workers[f"gpu{i}"] = _units(given * 1024 if given else budget_mb * CARDS_SHARE / len(cards))
            sources[f"gpu{i}"] = ("host.router.desk.gpu_memory_gb" if given else
                                  f"{CARDS_SHARE:.3g} of the budget over {len(cards)} card(s)")
    return Split(machine_mb=total, headroom_mb=headroom, workers=workers, builds_mb=budget_mb - sum(workers.values()),
                 sources=sources)


def budget(*, cpus: int | None = None, meminfo: Path = Path("/proc/meminfo"), parts: Split | None = None) -> Budget:
    """The builds' budget: the machine's CPUs less `HEADROOM_CPUS`; the builds' part of the machine's memory budget
    (`split`) as MemoryMax and `MAX_ABOVE_MB` less as MemoryHigh, refused where that is below `MIN_BUILD_MB`; the swap
    cap as MemorySwapMax (`SWAP` of the machine's swap where it names none, never more than it has)."""
    parts = parts or split(meminfo=meminfo)
    high = parts.builds_mb - MAX_ABOVE_MB
    if high < MIN_BUILD_MB:
        raise SystemExit(f"{config.directory() / 'host.json'}: the machine's memory budget leaves the builds {high} MB "
                         f"of MemoryHigh, below {MIN_BUILD_MB} MB ({parts.text()}): a smaller memory_headroom_gb or "
                         "smaller desk workers (host.router.desk memory_gb, gpu_memory_gb)")
    return Budget(cpus=max(1, (cpus or os.cpu_count() or 4) - HEADROOM_CPUS), memory_mb=high, max_mb=parts.builds_mb,
                  reserve_mb=parts.machine_mb - high, swap_mb=swap_cap(meminfo))


def swap_cap(meminfo: Path = Path("/proc/meminfo")) -> int:
    """The builds' swap in MB: `host.build_swap_gb`, or `SWAP` of the machine's swap; never more than it has."""
    have = _total_mb(meminfo, "SwapTotal")
    stated = config.machine("host.build_swap_gb")
    return min(have, int(have * SWAP) if stated is None else int(stated * 1024))


def mode() -> str:
    """`host.build_limit`, refused unless it is one of `MODES`."""
    value = config.machine("host.build_limit")
    if value not in MODES:
        raise SystemExit(f"{config.directory() / 'host.json'}: build_limit is {value!r}, one of {list(MODES)}")
    return value


def resources(b: Budget) -> list[str]:
    """Each server's share, in either mode: the whole budget, and the GPU's shared slots as the resource a device test
    takes (`resources:gpu:1`; the GPU lock holds the machine to `host.gpu_shared_slots`)."""
    return [f"--local_resources=cpu={b.cpus}", f"--local_resources=memory={b.memory_mb}",
            f"--local_resources=gpu={config.machine('host.gpu_shared_slots')}"]


def slice_unit(b: Budget) -> str:
    """The slice's unit file, sized from the budget."""
    return (f"# written by fsla_devtools.graph.build_limit (bazel run //:dev_slice), sized from this machine; rewritten "
            f"when it changes\n[Unit]\nDescription=The FSLA builds: every Bazel server of the machine's checkouts\n\n"
            f"[Slice]\nMemoryAccounting=yes\nCPUAccounting=yes\nMemoryHigh={b.memory_mb}M\nMemoryMax={b.max_mb}M\n"
            f"MemorySwapMax={b.swap_mb}M\n"
            f"CPUQuota={b.cpus * 100}%\n")


def router_units() -> dict[str, str]:
    """The router's slice and the slice above both, each holding the router's MemoryLow."""
    head = "# written by fsla_devtools.graph.build_limit (bazel run //:dev_slice); rewritten when it changes\n[Unit]\n"
    body = f"\n[Slice]\nMemoryAccounting=yes\nMemoryLow={ROUTER_LOW_MB}M\n"
    return {PARENT: f"{head}Description=The FSLA slices: the builds' and the router's{body}",
            ROUTER_SLICE: f"{head}Description=The FSLA router: NativeLink and its supervisor, kept from the builds' "
                          f"reclaim{body}"}


def units(b: Budget) -> dict[str, str]:
    """Every unit file `dev_slice` writes, by name."""
    return {SLICE: slice_unit(b), **router_units()}


def unit_path(name: str = SLICE) -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "systemd" / "user" / name


def manager_cgroup(uid: int | None = None) -> str:
    """The user manager's cgroup, under which its units live."""
    uid = os.getuid() if uid is None else uid
    return f"/user.slice/user-{uid}.slice/user@{uid}.service"


def slice_cgroup(uid: int | None = None, name: str = SLICE) -> str:
    """A slice's cgroup: systemd nests a slice under the slice its name's prefix names (`a-b.slice` in `a.slice`)."""
    parts = name.removesuffix(".slice").split("-")
    return manager_cgroup(uid) + "".join("/" + "-".join(parts[:i + 1]) + ".slice" for i in range(len(parts)))


def ancestors(uid: int | None = None) -> list[tuple[str, str]]:
    """The system's levels above the user manager, each `(unit, cgroup)`, root first: a MemoryLow below them protects
    only within them unless each of them holds it too."""
    uid = os.getuid() if uid is None else uid
    return [("user.slice", "/user.slice"), (f"user-{uid}.slice", f"/user.slice/user-{uid}.slice"),
            (f"user@{uid}.service", manager_cgroup(uid))]


def ancestor_steps(uid: int | None = None) -> str:
    """The owner's one-time step that gives the system's levels the router's MemoryLow (persistent, in force at once)."""
    return "; ".join(f"sudo systemctl set-property {unit} MemoryLow={ROUTER_LOW_MB}M" for unit, _ in ancestors(uid))


def scope(workspace: Path) -> str:
    """The transient scope a workspace's server runs in."""
    return f"fsla-bazel-{hashlib.sha256(str(workspace.resolve()).encode()).hexdigest()[:12]}.scope"


def server_cgroup(workspace: Path, uid: int | None = None) -> str:
    return f"{slice_cgroup(uid)}/{scope(workspace)}"


def startup(workspace: Path) -> list[str]:
    """The startup options a workspace's server carries: under "machine", its scope in the slice."""
    return [f"--experimental_cgroup_parent={server_cgroup(workspace)}"] if mode() == "machine" else []


@dataclass(frozen=True)
class Server:
    pid: int
    workspace: Path
    output_base: Path
    cgroup: str


def servers(proc: Path = Path("/proc")) -> list[Server]:
    """Every Bazel server this machine's process table shows: a process whose arguments are a Bazel server's (its
    `A-server.jar`, `--output_base=`, `--workspace_directory=`), with its cgroup."""
    found = []
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            argv = (entry / "cmdline").read_bytes().split(b"\0")
            groups = (entry / "cgroup").read_text()
        except OSError:
            continue
        words = [w.decode(errors="replace") for w in argv]
        if not any(w.endswith("/A-server.jar") for w in words):
            continue
        opts = dict(w[2:].split("=", 1) for w in words if w.startswith("--") and "=" in w)
        if "output_base" not in opts or "workspace_directory" not in opts:
            continue
        unified = next((line[3:] for line in groups.splitlines() if line.startswith("0::")), "")
        found.append(Server(int(entry.name), Path(opts["workspace_directory"]), Path(opts["output_base"]), unified))
    return sorted(found, key=lambda s: s.pid)


def _held(path: Path, locks: Path) -> bool:
    """Whether a lock is held on `path`'s inode (`/proc/locks` names each by its device and inode)."""
    try:
        st = path.stat()
        table = locks.read_text()
    except OSError:
        return False
    for line in table.splitlines():
        fields = line.split()
        where = next((f for f in fields if f.count(":") == 2), None)
        if where is None:
            continue
        major, minor, inode = where.split(":")
        if int(inode) == st.st_ino and (int(major, 16), int(minor, 16)) == (os.major(st.st_dev), os.minor(st.st_dev)):
            return True
    return False


def busy(server: Server, locks: Path = Path("/proc/locks")) -> bool:
    """Whether a server is running a command: its client holds the output base's lock while it does."""
    return _held(server.output_base / "lock", locks)


def refuse_busy(workspace: Path, *, proc: Path = Path("/proc"), locks: Path = Path("/proc/locks")) -> None:
    """Under "server": refused while another server of the machine is busy, naming "machine"."""
    mine = workspace.resolve()
    others = [s for s in servers(proc) if s.workspace.resolve() != mine and busy(s, locks)]
    if not others:
        return
    if os.environ.get(OVERRIDE):
        print(f"front door: {OVERRIDE}={os.environ[OVERRIDE]!r}: building beside {len(others)} busy server(s)",
              file=sys.stderr)
        return
    named = ", ".join(f"{s.workspace} (pid {s.pid})" for s in others)
    raise SystemExit(
        f"front door: refused -- another Bazel server is building on this machine: {named}. host.build_limit is "
        f"\"server\", which gives each server the whole machine, so two at once overrun it. Where several checkouts "
        f"build at once, set \"build_limit\": \"machine\" in {config.directory() / 'host.json'} and run `bazel run "
        f"//:dev_slice` (the slice every server joins; `bazel run //:check` names what it needs); or wait for that "
        f"build, or {OVERRIDE}=\"<why>\".")


def _systemctl(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["systemctl", "--user", *args], capture_output=True, text=True)


def manager_up() -> bool:
    """Whether the user's systemd manager answers."""
    try:
        return _systemctl("show", "--property=Version").returncode == 0
    except OSError:
        return False


def checks_text() -> str:
    """The machine check's rows as a refusal shows them, one a line, each red one with its fix."""
    return "\n".join(f"  {'ok ' if ok else 'RED'}  {what}" + ("" if ok else f"  -- {fix}") for ok, what, fix in checks())


def hold(workspace: Path, head: list[str], command: str | None) -> None:
    """The workspace's server in its place before a command runs: under "server", no other server busy; under
    "machine", the server running in its scope of the slice -- started there through `systemd-run`, or restarted into
    it when it runs elsewhere. `head` is the client and every startup option the command runs with."""
    if mode() == "server":
        refuse_busy(workspace)
        return
    if command == "shutdown":
        return
    from fsla_devtools.locks import host

    want, unit = server_cgroup(workspace), scope(workspace)
    with host.file_lock(f"bazel-server-{unit.removesuffix('.scope')}", label=f"{workspace.name}'s Bazel server"):
        mine = [s for s in servers() if s.workspace.resolve() == workspace.resolve()]
        if mine and all(s.cgroup == want for s in mine):
            return
        if not manager_up():
            rows = checks_text()
            raise SystemExit(f"front door: refused -- host.build_limit is \"machine\" and systemd's user manager does "
                             f"not answer, so no server can start in {SLICE}:\n{rows}")
        for s in mine:
            print(f"front door: {workspace.name}'s Bazel server (pid {s.pid}) runs in {s.cgroup or 'no cgroup'}, outside "
                  f"{SLICE}: restarting it into {want}", file=sys.stderr)
            subprocess.run([*head, "shutdown"], cwd=workspace, check=False)
        started = subprocess.run(["systemd-run", "--user", "--scope", "--quiet", "--collect", f"--slice={SLICE}",
                                  f"--unit={unit}", "--", *head, "info", "server_pid"], cwd=workspace,
                                 capture_output=True, text=True)
        now = [s for s in servers() if s.workspace.resolve() == workspace.resolve()]
        if started.returncode or not now or any(s.cgroup != want for s in now):
            where = ", ".join(f"pid {s.pid} in {s.cgroup}" for s in now) or "no server"
            raise SystemExit(f"front door: refused -- {workspace.name}'s Bazel server did not start in {want} ({where}):"
                             f"\n{(started.stdout + started.stderr).strip()[-1200:]}")


def in_slice(cmd: list[str]) -> list[str]:
    """A command that is not a Bazel action, run inside the slice under "machine" (a transient scope of its own)."""
    if mode() != "machine":
        return cmd
    return ["systemd-run", "--user", "--scope", "--quiet", "--collect", f"--slice={SLICE}", "--", *cmd]


def in_router_slice(cmd: list[str]) -> list[str]:
    """The router's supervisor, under "machine" in a transient scope of `ROUTER_SLICE` holding the router's MemoryLow
    itself (no level protects what the level below it does not claim); refused, as a Bazel server's start is (`hold`),
    where the user manager does not answer."""
    if mode() != "machine":
        return cmd
    if not manager_up():
        rows = checks_text()
        raise SystemExit(f"router: refused -- host.build_limit is \"machine\" and systemd's user manager does not "
                         f"answer, so the router cannot start in {ROUTER_SLICE}:\n{rows}")
    return ["systemd-run", "--user", "--scope", "--quiet", "--collect", f"--slice={ROUTER_SLICE}",
            f"--property=MemoryLow={ROUTER_LOW_MB}M", "--", *cmd]


def _read(path: Path) -> str:
    try:
        return path.read_text().strip()
    except OSError:
        return ""


def _router_pid(state: Path | None) -> int | None:
    """The running router's supervisor, from its state file (fsla_devtools.graph.router), or None."""
    if state is None:
        from fsla_devtools.graph import router

        state = router.state_dir() / "state.json"
    try:
        import json

        pid = int(json.loads(state.read_text()).get("supervisor") or 0)
    except (OSError, ValueError, TypeError):
        return None
    return pid or None


def checks(*, sys_cgroup: Path = Path("/sys/fs/cgroup"), run_systemd: Path = Path("/run/systemd/system"),
           proc: Path = Path("/proc"), unit: Path | None = None, up: bool | None = None,
           b: Budget | None = None, router_state: Path | None = None,
           parts: Split | None = None) -> list[tuple[bool, str, str]]:
    """The machine check's rows for the build's limit, `(ok, what, fix)`: the machine's memory budget and its split
    (`split`), the mode, and under "machine" what the slice needs (the module docstring). The paths are the machine's
    unless a test hands its own."""
    parts = parts or split()
    red = parts.red()
    rows = [(not red, parts.text() + (f": {'; '.join(red)}" if red else ""),
             f"a smaller host.memory_headroom_gb, or smaller desk workers (host.router.desk memory_gb, gpu_memory_gb) "
             f"in {config.directory() / 'host.json'}")]
    if red:
        return rows
    b = b or budget(parts=parts)
    which = mode()
    rows.append((True, f"build limit \"{which}\": each server --local_resources cpu={b.cpus} memory={b.memory_mb}M"
                 + (f", every server in {SLICE} (MemoryHigh {b.memory_mb}M, MemoryMax {b.max_mb}M, MemorySwapMax "
                    f"{b.swap_mb}M, CPUQuota "
                    f"{b.cpus * 100}%)" if which == "machine" else ", one server building at a time"), ""))
    if which == "server":
        return rows
    unit = unit or unit_path()
    systemd = run_systemd.is_dir()
    rows.append((systemd, "systemd runs this machine (PID 1)",
                 f"the owner's one-time step: {WSL_CONF}, then `wsl.exe --shutdown` and a new shell (docs: fsla's "
                 "docs/setup.md#the-build-limit)"))
    if not systemd:
        return rows
    up = manager_up() if up is None else up
    rows.append((up, "the user's systemd manager answers (`systemctl --user`)",
                 "open a new login shell (WSL starts the user manager with the first one after its restart)"))
    manager = sys_cgroup / manager_cgroup().lstrip("/")
    delegated = _read(manager / "cgroup.controllers").split()
    missing = [c for c in CONTROLLERS if c not in delegated]
    rows.append((not missing, f"the {' and '.join(CONTROLLERS)} controllers are delegated to the user manager "
                 f"({manager}/cgroup.controllers: {' '.join(delegated) or 'absent'})",
                 f"the owner's one-time step: {DELEGATE} holding {DELEGATE_TEXT!r}, then `wsl.exe --shutdown`"))
    rows.append((parts.headroom_mb >= ROUTER_LOW_MB, f"the headroom outside the memory budget ({parts.headroom_mb}M) "
                 f"covers the router's MemoryLow ({ROUTER_LOW_MB}M)", f"host.memory_headroom_gb at least "
                 f"{ROUTER_LOW_MB / 1024:g} in {config.directory() / 'host.json'}"))
    current = _read(unit) == slice_unit(b).strip()
    rows.append((current, f"{SLICE} is installed and sized from this machine ({unit})", "bazel run //:dev_slice"))
    for name, text in router_units().items():
        path = unit.parent / name
        rows.append((_read(path) == text.strip(), f"{name} is installed with the router's MemoryLow ({path})",
                     "bazel run //:dev_slice"))
    group = sys_cgroup / slice_cgroup().lstrip("/")
    limits = {"memory.high": str(b.memory_mb * 1024 * 1024), "memory.max": str(b.max_mb * 1024 * 1024),
              "memory.swap.max": str(b.swap_mb * 1024 * 1024),
              "cpu.max": f"{b.cpus * 100000} 100000"}
    held = {name: _read(group / name) for name in limits}
    rows.append((held == limits, f"{SLICE} holds its limits ({group}: "
                 + ", ".join(f"{k} {v or 'absent'}" for k, v in held.items()) + ")", "bazel run //:dev_slice"))
    low = ROUTER_LOW_MB * 1024 * 1024

    def protects(cgroup: str) -> tuple[bool, str]:
        value = _read(sys_cgroup / cgroup.lstrip("/") / "memory.low")
        return value.isdigit() and int(value) >= low, value or "absent"

    above = [(unit_name, *protects(cgroup)) for unit_name, cgroup in ancestors()]
    rows.append((all(ok for _, ok, _ in above), "the system's levels above the user manager hold the router's MemoryLow "
                 f"({ROUTER_LOW_MB}M: " + ", ".join(f"{u} {v}" for u, _, v in above) + ")",
                 f"the owner's one-time step: {ancestor_steps()}"))
    for name in (PARENT, ROUTER_SLICE):
        ok, value = protects(slice_cgroup(name=name))
        rows.append((ok, f"{name} holds the router's MemoryLow ({ROUTER_LOW_MB}M: {value})", "bazel run //:dev_slice"))
    pid = _router_pid(router_state)
    if pid is not None:
        try:
            group_of = next((line[3:] for line in (proc / str(pid) / "cgroup").read_text().splitlines()
                             if line.startswith("0::")), "")
        except OSError:
            group_of = None
        if group_of is not None:
            inside = group_of.startswith(slice_cgroup(name=ROUTER_SLICE) + "/")
            rows.append((inside, f"the router's supervisor (pid {pid}) runs in {ROUTER_SLICE}: {group_of or 'no cgroup'}",
                         "its next start runs it there (`bazel --router stop`, then any command; or a moved owner pin)"))
    for s in servers(proc):
        inside = s.cgroup == server_cgroup(s.workspace)
        rows.append((inside, f"the Bazel server of {s.workspace} (pid {s.pid}) runs "
                     + ("in its scope of " if inside else "outside its scope of ") + f"{SLICE}: {s.cgroup or 'no cgroup'}",
                     f"its next command through the front door restarts it there, or `bazel shutdown` in {s.workspace}"))
    return rows


def install(b: Budget | None = None) -> int:
    """`bazel run //:dev_slice`: the slice's unit written from the machine's budget where it differs, the user manager
    reloaded and the slice started -- refused under "server", which uses none."""
    if mode() != "machine":
        print(f"host.build_limit is \"{mode()}\": no slice is used; set \"build_limit\": \"machine\" in "
              f"{config.directory() / 'host.json'} first", file=sys.stderr)
        return 1
    b = b or budget()
    for name, text in units(b).items():
        path = unit_path(name)
        if not path.is_file() or path.read_text() != text:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
            print(f"wrote {path}: " + (f"MemoryHigh {b.memory_mb}M, MemoryMax {b.max_mb}M, MemorySwapMax {b.swap_mb}M, "
                                       f"CPUQuota {b.cpus * 100}%"
                                       if name == SLICE else f"MemoryLow {ROUTER_LOW_MB}M"))
    if not manager_up():
        print(f"systemd's user manager does not answer: {SLICE} starts when this runs again after systemd does "
              f"({WSL_CONF})", file=sys.stderr)
        return 1
    for step in (("daemon-reload",), ("start", SLICE, ROUTER_SLICE)):
        done = _systemctl(*step)
        if done.returncode:
            print(f"systemctl --user {' '.join(step)}: {done.stderr.strip()}", file=sys.stderr)
            return 1
    print(f"{SLICE} and {ROUTER_SLICE} reloaded and started")
    red = [(what, fix) for ok, what, fix in checks(b=b) if not ok]
    for what, fix in red:
        print(f"RED  {what}  -- {fix}")
    return 1 if red else 0


#: a word of a startup option that names a cgroup parent: the front door writes its own
CGROUP_PARENT = re.compile(r"^--experimental_cgroup_parent(=|$)")


if __name__ == "__main__":
    raise SystemExit(install())
