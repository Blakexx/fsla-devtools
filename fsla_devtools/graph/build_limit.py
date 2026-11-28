"""THE BUILD'S LIMIT: how much of the machine its Bazel servers may take, chosen by `host.build_limit` (never detected).

**THE BUDGET** (`budget`) is sized from the machine: every CPU but `HEADROOM_CPUS`, memory up to `HIGH` of the
machine's RAM before the kernel throttles and `MAX` of it before it kills, so the shells and agents driving the builds
keep the rest. A cicc of a unit that parses torch's extension header peaks near 2.9 GB, and each compile declares what
it takes (fsla's `bazel/cuda.bzl`, `resource_set`), so a server's own scheduler admits what fits.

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

A server joins the slice when its workspace's front door starts it (`hold`): the client that starts it runs in a
transient scope of the slice (`systemd-run --user --scope`, `SCOPE` a workspace), because a process in a login
session's scope cannot move itself into the user manager's tree (the kernel asks for write access to the two cgroups'
common ancestor, which is root's); and the server carries `--experimental_cgroup_parent` naming that scope, a leaf of
the slice (a slice with children holds no process of its own), so a server started without it is one Bazel restarts. A
server found running outside its scope -- started before the slice, or by a command whose startup options differ -- is
shut down and started again into it, which the front door says.

The machine check (fsla's `bazel run //:check`) runs `checks`: the mode, and under "machine" systemd, the user
manager, the slice, the memory and cpu controllers delegated to the user manager and every live server inside its
scope, each failure with its fix. The one-time privileged setup is the owner's: `/etc/wsl.conf` `[boot] systemd=true`
and `/etc/systemd/system/user@.service.d/delegate.conf` delegating the controllers (`DELEGATE`), both read at WSL's
next start.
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
#: the override of the "server" refusal, which says why (a person who knows the other server is about to stop)
OVERRIDE = "BUILD_LIMIT_OVERRIDE"
#: the CPUs and the share of memory the builds leave to the shells and agents driving them
HEADROOM_CPUS = 2
HIGH = 0.75
MAX = 0.875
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
    max_mb: int  #: MemoryMax


def _total_mb(meminfo: Path) -> int:
    with meminfo.open() as f:
        return int(next(line for line in f if line.startswith("MemTotal:")).split()[1]) // 1024


def budget(*, cpus: int | None = None, meminfo: Path = Path("/proc/meminfo")) -> Budget:
    """The machine's build budget: its CPUs less `HEADROOM_CPUS`, `HIGH` and `MAX` of its memory."""
    total = _total_mb(meminfo)
    return Budget(cpus=max(1, (cpus or os.cpu_count() or 4) - HEADROOM_CPUS), memory_mb=int(total * HIGH),
                  max_mb=int(total * MAX))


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
            f"CPUQuota={b.cpus * 100}%\n")


def unit_path() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "systemd" / "user" / SLICE


def manager_cgroup(uid: int | None = None) -> str:
    """The user manager's cgroup, under which its units live."""
    uid = os.getuid() if uid is None else uid
    return f"/user.slice/user-{uid}.slice/user@{uid}.service"


def slice_cgroup(uid: int | None = None) -> str:
    """The slice's cgroup: systemd nests a slice under the slice its name's prefix names (`a-b.slice` in `a.slice`)."""
    parts = SLICE.removesuffix(".slice").split("-")
    return manager_cgroup(uid) + "".join("/" + "-".join(parts[:i + 1]) + ".slice" for i in range(len(parts)))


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


def _ancestors(proc: Path = Path("/proc")) -> set[int]:
    """This process and every process above it: a server among them is waiting on this command (a bundle built from a
    repository rule), never building beside it."""
    seen, pid = set(), os.getpid()
    while pid > 1 and pid not in seen:
        seen.add(pid)
        try:
            stat = (proc / str(pid) / "stat").read_text()
        except OSError:
            break
        pid = int(stat.rsplit(")", 1)[1].split()[1])
    return seen


def refuse_busy(workspace: Path, *, proc: Path = Path("/proc"), locks: Path = Path("/proc/locks")) -> None:
    """Under "server": refused while another server of the machine is busy, naming "machine"."""
    mine, above = workspace.resolve(), _ancestors()
    others = [s for s in servers(proc) if s.workspace.resolve() != mine and s.pid not in above and busy(s, locks)]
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
            rows = "\n".join(f"  {'ok ' if ok else 'RED'}  {what}" + ("" if ok else f"  -- {fix}")
                             for ok, what, fix in checks())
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


def _read(path: Path) -> str:
    try:
        return path.read_text().strip()
    except OSError:
        return ""


def checks(*, sys_cgroup: Path = Path("/sys/fs/cgroup"), run_systemd: Path = Path("/run/systemd/system"),
           proc: Path = Path("/proc"), unit: Path | None = None, up: bool | None = None,
           b: Budget | None = None) -> list[tuple[bool, str, str]]:
    """The machine check's rows for the build's limit, `(ok, what, fix)`: the mode, and under "machine" what the slice
    needs (the module docstring). The paths are the machine's unless a test hands its own."""
    b = b or budget()
    which = mode()
    rows = [(True, f"build limit \"{which}\": each server --local_resources cpu={b.cpus} memory={b.memory_mb}M"
             + (f", every server in {SLICE} (MemoryHigh {b.memory_mb}M, MemoryMax {b.max_mb}M, CPUQuota "
                f"{b.cpus * 100}%)" if which == "machine" else ", one server building at a time"), "")]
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
    current = _read(unit) == slice_unit(b).strip()
    rows.append((current, f"{SLICE} is installed and sized from this machine ({unit})", "bazel run //:dev_slice"))
    group = sys_cgroup / slice_cgroup().lstrip("/")
    limits = {"memory.high": str(b.memory_mb * 1024 * 1024), "memory.max": str(b.max_mb * 1024 * 1024),
              "cpu.max": f"{b.cpus * 100000} 100000"}
    held = {name: _read(group / name) for name in limits}
    rows.append((held == limits, f"{SLICE} holds its limits ({group}: "
                 + ", ".join(f"{k} {v or 'absent'}" for k, v in held.items()) + ")", "bazel run //:dev_slice"))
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
    path, text = unit_path(), slice_unit(b)
    if not path.is_file() or path.read_text() != text:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        print(f"wrote {path}: MemoryHigh {b.memory_mb}M, MemoryMax {b.max_mb}M, CPUQuota {b.cpus * 100}%")
    if not manager_up():
        print(f"systemd's user manager does not answer: {SLICE} starts when this runs again after systemd does "
              f"({WSL_CONF})", file=sys.stderr)
        return 1
    for step in (("daemon-reload",), ("start", SLICE)):
        done = _systemctl(*step)
        if done.returncode:
            print(f"systemctl --user {' '.join(step)}: {done.stderr.strip()}", file=sys.stderr)
            return 1
    print(f"{SLICE} reloaded and started")
    red = [(what, fix) for ok, what, fix in checks(b=b) if not ok]
    for what, fix in red:
        print(f"RED  {what}  -- {fix}")
    return 1 if red else 0


#: a word of a startup option that names a cgroup parent: the front door writes its own
CGROUP_PARENT = re.compile(r"^--experimental_cgroup_parent(=|$)")


if __name__ == "__main__":
    raise SystemExit(install())
