"""THE GRAPH'S FRONT DOOR: bazelisk runs a repository's `bazel/bazel` -- the wrapper its `.bazeliskrc` names -- in place
of the Bazel it downloaded (`BAZEL_REAL`), and that stub runs `main` here, so every Bazel command in a checkout goes
through one implementation, typed or run by a tool.

It hands Bazel the machine's settings from the dev config (the shared disk and repository caches under
`front_door.disk_cache`, `front_door.repository_cache` and `front_door.repo_contents_cache` (each where the machine's
config places it) and their bounds `front_door.disk_cache_gc_max_size` and `front_door.repo_contents_cache_gc_max_age`,
build without the bytes, and the router's
endpoint as the remote cache and executor with its jobs and platform (`remote`), as an rc file read after the
workspace's), and, where the workspace depends on the `fsla_devtools` module, the fsla-devtools checkout this
front door runs from as that module's override (a second rc file, the
workspace's own): the stub (`bazel/bazel`) runs the commit the workspace pins,
from its checkout under the build cache, so the graph runs the module its lock was written against and nothing names a
machine path, or the dev config's `workspace.devtools`, so a change made there is the one the graph runs -- except in a
commit the `bundle` tag builds by its own pins (`OWN_PINS`). It links the dev config it ran with into the
checkout's `.bazel/` (`DEV_CONFIG_LINK`), where a test that takes the machine's locks finds it, so no test is keyed by
the machine's config path. It holds the build's limit (`fsla_devtools.graph.build_limit`, `machine.build_limit`): every
command's server is told the machine's budget (`--local_resources`, in the machine's rc file), and under "machine" the
server runs in its scope of the machine's slice (started there, or restarted into it), while under "server" a command is
refused while another server on the machine is building. It takes no lock of the machine's for a command (Blake,
2026-11-29: locks are per machine, and every worker takes, on its own machine, every lock its action needs -- the quiet
lock shared by every action, exclusive under `host_quiet`: fsla_devtools.graph.worker), so nothing locks a machine an
action does not run on.


It writes the machine's EXECUTION PLATFORMS (`fsla_devtools.graph.platforms`) into the workspace's rc, where the workspace
depends on this module or is it: Bazel's host platform first, then this machine's device (`machine.devices`), the remote GPU
platforms (`router.gpu_platforms`, while an executor is set), and the need sets they serve (`//platforms:served`), so a
device test routed by its needs runs on the first platform that has them and a machine with none skips it.

Every action runs on the router's workers (Blake, 2026-11-29: one development path): the desk's own, in the one image's
containers, and the providers' (fsla_devtools.graph.worker); the machine rc's spawn strategy is the remote one, and an
action a target is tagged out of the router for (an allowlist's `opt_outs`, named with why) runs here, unsandboxed.

It holds the machine's disk (`fsla_devtools.disk`): a build, test or run is refused before Bazel starts while a watched
filesystem is under the free-space floor (`disk.floor`), and `bazel --worktree ...` is the worktree tool (`disk.worktrees`:
the cap, the census, a removal that takes the output base with it), which starts no Bazel build; and every Bazel
command first trims the repository cache's downloads unused for `front_door.downloads_max_age_days`, at most once a day
(`disk.downloads`); a build first caps the repo contents cache at `front_door.repo_contents_max_gb` (`disk.contents`).

It runs THE ROUTER (`fsla_devtools.graph.router`), the one build path: before a command that may reach a remote,
NativeLink on this machine, started from the pinned release and configured from `router.router` where it is not running,
is the command's `--remote_cache` and, where it forwards to an executor, its `--remote_executor`; `bazel --router
status|start|stop` reads, starts or stops it. No key reaches Bazel: the router holds every key it sends (its stores'
and its BuildBuddy scheduler's), and Bazel speaks to it on localhost with none.

It runs THE HOST AGENT on every machine that builds, CI included (`fsla_devtools.agent`; Blake, 2026-11-29: one agent
serves every lock): started on demand where none answers, as the user where no sudoers rule offers its root copy, a
connection to it held for the command's whole run (the Bazel it execs inherits it), so it idles out only between
commands; `bazel --agent status|start|stop|rule` reads, starts or retires it, or prints its sudoers rule and install.

It runs HEAVY WORK THAT IS NO BAZEL ACTION (`heavy`): `bazel --heavy [-C DIR] -- <command...>` runs a command
-- a cargo build of the NativeLink fork, which builds outside Bazel -- as an action runs: the quiet lock shared,
niced, and under "machine" inside the build's slice, so its memory is the builds' budget's.

It records THE WORKSPACE'S PINNED ARCHIVES (`fsla_devtools.graph.warmup.record`): the
archives its locks and pins name, by URL and digest, in the build cache's `warm/` when its locks change, which a
provider's start fetches and unpacks on the provider itself (its warm-up).

It runs THE GPU BOX a router's provider serves (`fsla_devtools.graph.gpu`): `bazel --gpu start|boxes|status|stop|destroy|
image|prepare|ssh` starts, reads, stops and ends the provider's box, its worker on the provider's scheduler through
ssh's tunnel -- by THE ROUTER'S OWNER's code, as `bazel --router status|start|stop` is (`router.as_owner`): the router
and the workspace's fsla-devtools pin are independent (Blake, 2026-12-02, T337), so a front door at any commit runs no
router, placer or box code of its own where the machine config names the owner; it starts the router by the owner's
code and speaks to it by its endpoint, its headers and its placer's socket, refusing only another protocol
(`router.PROTOCOLS`).

It builds a workspace's BUNDLES (`fsla_devtools.graph.bundle`), which no repository rule builds: `bazel --bundle NAME
[PATH]` builds one in its own workspace into the bundle cache (`machine.build_cache`'s `bundles/`, bounded by
`front_door.bundles_max_gb`) and points the workspace at it, and before any command that reads repositories it builds the
checkout's bundle a command names (`--repo_env=<worktree_env>=PATH`) and a commit's bundle on its first miss.

It is the BOOTSTRAP's entry (`fsla_devtools.pinned`): `python3 bazel/bazel --bootstrap`, by the machine's own `python3`
before `bazel` exists, installs the pinned bazelisk and links `bazel` to it.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import threading
import uuid
from collections.abc import Callable
from pathlib import Path

from fsla_devtools import agent, config, pinned
from fsla_devtools.disk import contents, downloads, floor, worktrees
from fsla_devtools.graph import build_limit, bundle, devices, epochs, placement, platforms, router, warmup

#: the commands whose whole run is a build, and those whose build comes before a phase that holds no lock
BUILDS = ("build",)
TESTS = ("test",)
#: the commands that run actions without being a build or a test (their steps carry the command's id too, so a box
#: started for one is named for it, not `hand`)
RUNS = ("run",)
#: the module this checkout is, overriding a workspace's pin of it
MODULE = "fsla_devtools"
CHECKOUT = Path(__file__).resolve().parents[2]
#: THE GATE CONFIG (`--config=gate`), once for every repository: this checkout's `bazel/gate.bazelrc`
GATE_RC = CHECKOUT / "bazel" / "gate.bazelrc"


def _split(argv: list[str]) -> tuple[list[str], str | None, list[str]]:
    """(startup options, the command, its arguments): the command is the first word that is not an option, so a
    startup option is written `--name=value`."""
    for i, word in enumerate(argv):
        if not word.startswith("-"):
            return argv[:i], word, argv[i + 1:]
    return argv, None, []


def _cache() -> Path:
    return Path(config.machine("machine.build_cache")) / "bazel"


def bundles() -> Path:
    """The bundle cache (fsla_devtools.graph.bundle): the bundles by content, and the commits they are built from."""
    return Path(config.machine("machine.build_cache")) / "bundles"


#: the words the Bazel client answers itself (`bazel --help`, `bazel --version`): no server, no scope, no options added
CLIENT_ANSWERS = ("--help", "--version")
#: the commands that read no repository, so no bundle is built before them
NO_BUNDLES = (None, "shutdown", "clean", "version", "help", "info", "license")
#: the commands that reach no remote, so the router is not started for them
ROUTERLESS = (None, "shutdown", "clean", "version", "help", "license", "query")


def _write(path: Path, text: str) -> Path:
    """`text` at `path`, replaced through a rename only when it differs, so a concurrent reader sees a whole file."""
    if not path.is_file() or path.read_text() != text:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
        with os.fdopen(fd, "w") as out:
            out.write(text)
        os.replace(tmp, path)
    return path


#: BUILD WITHOUT THE BYTES, under the router: a build downloads the
#: outputs of the targets it was asked for and what a local action or test reads, never the intermediates, so an output
#: base holds what the checkout runs; an output the cache evicted mid-build is rebuilt, the build retried. Bazel 9's
#: defaults, written here so a user rc read before this one cannot widen them; without a remote they change nothing
#: THE RETRY THAT OUTLASTS A ROUTER RESTART (T313, 2026-12-02: nine merge-queue gates and twenty-five agent logs failed with
#: `Exit 34: UNAVAILABLE: io exception`, each within seconds of the router's restart -- a devtools landing moves
#: `router.devtools`, the next front door restarts NativeLink under every other workspace's running build, and the start
#: takes 13 to 107 s with the endpoint closed). Bazel's default (5 retries, backoff capped at 5 s) gives up after about 10 s;
#: 25 retries capped at 10 s keep one call retrying for about 3 minutes, past the longest start seen, and an action the
#: restart killed runs again. It covers a transient loss of the router's endpoint; a router that stays down longer, and an
#: action that fails (its exit code is no RPC error), still fail -- and a refusal the router gives at dispatch (no executor
#: covers the step, a tier's budget) takes as long to surface.
REMOTE_RETRIES = ("--remote_retries=25", "--remote_retry_max_delay=10s")
REMOTE_ALWAYS = ("--remote_download_outputs=toplevel", "--experimental_remote_cache_eviction_retries=5",
                 *REMOTE_RETRIES)
#: THE BUILD WITHOUT RUNFILE LINKS: `bazel build` writes each target's runfiles manifest and no tree of links in `bazel-bin`
NO_RUNFILE_LINKS = "--nobuild_runfile_links"
#: THE SPAWN STRATEGIES under the router: its workers, and here only an action tagged `local`, `no-remote` or
#: `no-remote-exec` (an allowlist's `opt_outs`, each named with why: fsla_devtools.hermetic); no plain sandbox
REMOTE_STRATEGY = "--spawn_strategy=remote,local"


def remote() -> list[str]:
    """The machine rc's remote lines: build without the bytes always; the router's endpoint as the cache
    (`fsla_devtools.graph.router`); the executor, its jobs and its platform where it serves one (its desk's worker or
    its executors: `router.executor`, its platform `router.host_properties`). No key: the router holds them."""
    lines = [f"common {flag}" for flag in REMOTE_ALWAYS] + router.rc_lines()
    executor = router.executor()
    if executor:
        lines += [f"build {shlex.quote('--remote_executor=' + executor)}",
                  f"build --jobs={config.machine('router.remote_jobs')}", f"build {REMOTE_STRATEGY}"]
        lines += [f"build {shlex.quote(f'--remote_default_exec_properties={key}={value}')}"
                  for key, value in sorted(router.host_properties().items())]
    return lines


def server_jvm_flags() -> list[str]:
    """The JVM flags that make a Bazel server give back its free heap, from the machine's `front_door.server_gc_interval_secs`,
    `front_door.server_heap_max_free_percent` and `front_door.server_heap_min_free_percent` (a null key adds none)."""
    interval = config.machine("front_door.server_gc_interval_secs")
    high = config.machine("front_door.server_heap_max_free_percent")
    low = config.machine("front_door.server_heap_min_free_percent")
    if low is not None and high is not None:
        low = min(low, high)  # the JVM refuses a minimum above the maximum
    return ([f"-XX:G1PeriodicGCInterval={interval * 1000}"] if interval is not None else []) + (
        [f"-XX:MaxHeapFreeRatio={high}"] if high is not None else []) + (
        [f"-XX:MinHeapFreeRatio={low}"] if low is not None else [])


def machine_rc() -> Path:
    """The machine's settings as an rc file, regenerated from the dev config on every run."""
    cache = _cache()
    text = (
        "# written by fsla_devtools.graph.front_door from the dev config; regenerated every run\n"
        #: Bazel's caches, each where `front_door.json` places it (`front_door.disk_cache`, `front_door.repository_cache`,
        #: `front_door.repo_contents_cache`): honoured as given, no notion of a disk
        f"common --disk_cache={config.machine('front_door.disk_cache')}\n"
        f"common --repository_cache={config.repository_cache()}\n"
        f"common --repo_contents_cache={config.repo_contents_cache()}\n"
        #: the bundle cache the `bundle` tag's repositories read (fsla_devtools.graph.bundle)
        + f"common --repo_env=FSLA_GRAPH_BUNDLES={bundles()}\n"
        #: an idle server exits sooner than Bazel's three hours (`front_door.server_idle_secs`)
        + (f"startup --max_idle_secs={secs}\n" if (secs := config.machine('front_door.server_idle_secs')) is not None else "")
        #: its JVM returns free heap (`front_door.server_gc_interval_secs` and the free-share keys): startup flags, so a server
        #: running without them restarts once at its next command
        + "".join(f"startup --host_jvm_args={flag}\n" for flag in server_jvm_flags())
        #: the caches' bounds: the disk cache's size, the extracted repositories' age
        + (f"common --experimental_disk_cache_gc_max_size={gb}G\n"
           if (gb := config.machine('front_door.disk_cache_gc_max_size')) is not None else "")
        + (f"common --repo_contents_cache_gc_max_age={days}d\n"
           if (days := config.machine('front_door.repo_contents_cache_gc_max_age')) is not None else "")
        #: the machine's devices, as the config names them (fsla_devtools.graph.devices): the `host_gpu` repository's input
        + devices.rc_line(devices.configured())
        #: the build's limit: each server's share of the machine (fsla_devtools.graph.build_limit)
        + "".join(f"build {flag}\n" for flag in build_limit.resources(build_limit.budget()))
        + "".join(f"{line}\n" for line in remote())
        #: a build writes the runfiles' manifests and no tree of links (a run or a test creates the tree it runs)
        + f"build {NO_RUNFILE_LINKS}\n"
        #: `router.remote_upload` false, or the router's BuildBuddy tier: a local build reads the remote cache and does not
        #: upload its results
        + ("" if router.uploads() else "build --noremote_upload_local_results\n"))
    # named by its content: checkouts pinned to different versions of this module write different text, and each keeps its own
    # file instead of overwriting the other's mid-run (the write itself is a rename, and skipped when unchanged)
    return _write(cache / f"machine-{hashlib.sha256(text.encode()).hexdigest()[:12]}.bazelrc", text)


#: THE MACHINE'S DEV CONFIG AS A TEST FINDS IT: a link in the checkout's output-link directory (`.bazel/`, ignored) to the
#: directory the front door was run with, which a test that takes the machine's locks (a tier, a check of the commit,
#: bazel/defs.bzl) reads from the checkout it resolves -- never a test environment variable, whose value would key every
#: test by the machine's path
DEV_CONFIG_LINK = Path(".bazel") / "dev-config"


def dev_config_link(workspace: Path) -> Path:
    """`DEV_CONFIG_LINK` in `workspace`, pointing at this run's dev config; replaced through a rename only when it moved."""
    link, target = workspace / DEV_CONFIG_LINK, str(config.directory())
    if not link.is_symlink() or os.readlink(link) != target:
        link.parent.mkdir(parents=True, exist_ok=True)
        tmp = link.with_name(f".{link.name}.{os.getpid()}")
        tmp.unlink(missing_ok=True)
        tmp.symlink_to(target)
        os.replace(tmp, link)
    return link


def _module_text(workspace: Path) -> str:
    return (workspace / "MODULE.bazel").read_text() if (workspace / "MODULE.bazel").is_file() else ""


def depends_on_module(workspace: Path) -> bool:
    """Whether the workspace's module file depends on this module (`bazel_dep(name = "fsla_devtools", ...)`)."""
    return re.search(rf'bazel_dep\(\s*name\s*=\s*"{MODULE}"', _module_text(workspace)) is not None


def is_module(workspace: Path) -> bool:
    """Whether the workspace is this module itself (`module(name = "fsla_devtools", ...)`)."""
    return re.search(rf'(^|\n)module\(\s*name\s*=\s*"{MODULE}"', _module_text(workspace)) is not None


#: set by the environment extension's `bundle` tag for a commit it builds: the workspace builds by ITS OWN pins, so no
#: module is overridden with the checkout this front door runs from (an old commit would build against today's rules)
OWN_PINS = "FSLA_GRAPH_OWN_PINS"


STATUS = CHECKOUT / "bazel" / "status.sh"


def workspace_rc(workspace: Path) -> Path | None:
    """The workspace's own settings, where it depends on this module: the build's stamp, this checkout's `bazel/status.sh`
    as its `--workspace_status_command` (the one stamp script of every repository), and, where the build is not one by the
    workspace's own pins (`OWN_PINS`), this checkout as the override of its `fsla_devtools` pin and the machine's
    execution platforms (`fsla_devtools.graph.platforms`, whose `//platforms` an older pin lacks) -- which this module's
    own workspace takes too."""
    depends, own_pins = depends_on_module(workspace), os.environ.get(OWN_PINS)
    if not depends and not is_module(workspace):
        return None
    return _write(_cache() / "workspaces" / f"{_workspace_key(workspace)}.bazelrc", (
        f"# written by fsla_devtools.graph.front_door for {workspace.name}: the fsla-devtools checkout it ran from\n"
        + (f"build --workspace_status_command={STATUS}\n" if depends else "")
        + ("" if own_pins or not depends else f"common --override_module={MODULE}={CHECKOUT}\n")
        + ("" if own_pins else "".join(f"{line}\n" for line in platforms.rc_lines(_cache().parent / "platforms")))
        #: the epochs of the sessions a lost box refused (`fsla_devtools.graph.epochs`), the workspace's own
        + epochs.rc_line(epochs.read(epochs_file(workspace)))))


def epochs_file(workspace: Path) -> Path:
    """The workspace's epoch file (`fsla_devtools.graph.epochs`), beside its rc file in the build cache."""
    return _cache() / "workspaces" / f"{_workspace_key(workspace)}.epochs.json"


def _workspace_key(workspace: Path) -> str:
    text = f"{workspace.resolve()}:{os.environ.get(OWN_PINS) or ''}:{config.directory()}"
    return hashlib.sha256(text.encode()).hexdigest()[:16]


#: how much of Bazel's stderr the front door keeps to read for the refusals it explains
SCAN_BYTES = 1 << 20


def _pump(fd: int, out, keep: bytearray) -> None:
    """Pass what Bazel writes on `fd` through to `out` as it comes, keeping the last `SCAN_BYTES` of it."""
    while True:
        try:
            chunk = os.read(fd, 65536)
        except InterruptedError:
            continue
        except OSError:  #: a pty's master reads EIO once its slave is closed
            return
        except KeyboardInterrupt:
            continue
        if not chunk:
            return
        out.write(chunk)
        out.flush()
        keep += chunk
        del keep[:-SCAN_BYTES]


def announcement(record: dict) -> str:
    """The line a step's start of a box on demand is announced by (a "start" of the placer's log)."""
    step = record.get("program") or record.get("step") or "a step"
    return (f"gpu: starting a {record.get('provider')} box on demand for {step} (step {str(record.get('step'))[:12]}): "
            f"it needs {', '.join(record.get('needs') or [])}; named {record.get('box')}\n")


class Announcer(threading.Thread):
    """Prints, on the command's own output, each box the router starts on demand for a step of this command: the
    placer's log (`placements.jsonl`) read from where it was at the command's start, the "start" records naming
    `command` (the id the front door sent in `placement.COMMAND_HEADER`)."""

    def __init__(self, command: str, out, log: Path | None = None):
        super().__init__(daemon=True)
        self.command, self.out = command, out
        self.log = log if log is not None else router.state_dir() / "placements.jsonl"
        self.at = self.log.stat().st_size if self.log.exists() else 0
        self.stop = threading.Event()

    def poll(self) -> None:
        try:
            with open(self.log, "rb") as f:
                f.seek(self.at)
                data = f.read()
        except OSError:
            return
        whole = data.rfind(b"\n") + 1
        self.at += whole
        for line in data[:whole].splitlines():
            with contextlib.suppress(ValueError):
                record = json.loads(line)
                if record.get("op") == "start" and record.get("command") == self.command:
                    self.out.write(announcement(record).encode())
                    self.out.flush()

    def run(self) -> None:
        while not self.stop.wait(0.5):
            self.poll()

    def finish(self) -> None:
        self.stop.set()
        self.join(5)
        self.poll()


def _wait(argv: list[str], err=None, command: str | None = None) -> int:
    """`_run`'s exit code."""
    return _run(argv, err, command)[0]


def _run(argv: list[str], err=None, command: str | None = None) -> tuple[int, str]:
    """(the exit code, the last of its stderr) of Bazel's client run to its end:
    an interrupt reaches it too (one process group), and it stops its server's work.
    Its stderr passes through as it is written (a terminal gets a pseudo-terminal, so Bazel's progress is what it was)
    and, where it ends in a refusal of a device test no platform serves, the hint after it
    (`fsla_devtools.graph.platforms.unserved_hint`). `err` is where stderr goes, a binary stream (default the real one)."""
    import fcntl
    import termios

    out = err if err is not None else sys.stderr.buffer
    keep = bytearray()
    announcer = Announcer(command, out) if command else None
    if announcer:
        announcer.start()
    tty = err is None and sys.stderr.isatty()
    if tty:
        master, slave = os.openpty()
        with contextlib.suppress(OSError):
            fcntl.ioctl(slave, termios.TIOCSWINSZ, fcntl.ioctl(sys.stderr.fileno(), termios.TIOCGWINSZ, b"\0" * 8))
        proc = subprocess.Popen(argv, stderr=slave)
        os.close(slave)
        _pump(master, out, keep)
        os.close(master)
    else:
        proc = subprocess.Popen(argv, stderr=subprocess.PIPE)
        _pump(proc.stderr.fileno(), out, keep)
    while True:
        try:
            code = proc.wait()
            break
        except KeyboardInterrupt:
            continue
    if announcer:
        announcer.finish()
    if code:
        hint = platforms.unserved_hint(keep.decode(errors="replace"))
        if hint:
            out.write(f"{hint}\n".encode())
            out.flush()
    return code, keep.decode(errors="replace")


#: THE STORE STEP'S LINE for a sample it stored now (fsla_devtools.results.store_step), its label the first word after it
STORED = re.compile(r"^stored: (@\S+) sample ", re.M)


def stored_labels(text: str) -> list[str]:
    """The labels a build's output says the store step stored now, each once, in order."""
    return list(dict.fromkeys(STORED.findall(text)))


def after_store(labels: list[str]) -> None:
    """A STORE LANDS WHAT IT STORES (Blake, 2026-12-05): after a build that stored samples, the machine's landing
    (`front_door.after_store`, handed the labels) runs; with none configured, or nothing stored, nothing runs. Its failure
    is reported, never the build's: the samples stay in the store's checkout for the next landing."""
    command = config.machine("front_door.after_store") if labels else None
    if not command:
        return
    sys.stderr.write(f"front door: landing {len(labels)} stored sample(s): {' '.join(command)}\n")
    code = subprocess.run([*command, *labels], check=False).returncode
    if code:
        sys.stderr.write(f"front door: the landing exited {code}: the samples stay in the store's checkout\n")


def building(head: list[str], command: str, rest: list[str], announce: str | None = None,
             restart: Callable[[list[str]], list[str]] | None = None) -> int:
    """A build or test command, to its end (`_run`: a device test no platform serves is refused with the hint, and a
    box the router starts on demand for one of its steps is announced, by the id `announce`).

    STRICT BOX AFFINITY, AUTOMATIC (T394): a build whose assembly of a session's rounds refused rounds from more than one
    box (a box was lost under the session; `fsla_devtools.timing.rounds`) names the session (`epochs.MARKER`); `restart`
    is given the named keys, bumps their epochs and returns the head of the same command with them, and the build runs
    again with that session's rounds keyed anew -- the whole group together, on the group's one box, no cache serving
    the lost box's rounds -- at most `epochs.RESTARTS` times (`fsla_devtools.graph.epochs`)."""
    for attempt in range(epochs.RESTARTS + 1):
        code, text = _run([*head, command, *rest], command=announce)
        after_store(stored_labels(text))
        keys = epochs.stale_keys(text) if code and restart else []
        if not keys or attempt == epochs.RESTARTS:
            return code
        sys.stderr.write(f"front door: {', '.join(keys)} ran on more than one box (one was lost): running it again, its "
                         f"rounds together ({attempt + 1} of {epochs.RESTARTS})\n")
        head = restart(keys)
    return code


def heavy(argv: list[str]) -> int:
    """`bazel --heavy [-C DIR] -- <command...>`: HEAVY WORK THAT IS NO BAZEL ACTION (on 2026-11-30 a cargo build of the
    NativeLink fork beside the machine's Bazel servers filled its memory) run as an action runs, in `DIR`
    (the caller's directory by default: an FSLA checkout, where `bazel` reaches this front door) -- under the quiet lock
    shared, niced, and under "machine" in a scope of the build's slice, whose MemoryHigh throttles it with the builds
    (`fsla_devtools.locks.host`'s runner, `fsla_devtools.graph.build_limit.in_slice`)."""
    from fsla_devtools.locks import host

    where = None
    if argv[:1] == ["-C"] and len(argv) > 1:
        where, argv = Path(argv[1]).expanduser(), argv[2:]
    if argv[:1] != ["--"] or len(argv) < 2:
        raise SystemExit("usage: bazel --heavy [-C DIR] -- <command...>")
    if where is not None:
        if not where.is_dir():
            raise SystemExit(f"bazel --heavy: -C {where}: no such directory")
        os.chdir(where)
    return host._main(["--label", "heavy", *argv])


def gpu_action(argv: list[str]) -> str | None:
    """The action of `bazel --gpu [--provider KIND] ACTION ...`: its first word that is neither an option nor
    `--provider`'s value."""
    words = iter(argv)
    for word in words:
        if word == "--provider":
            next(words, None)
        elif not word.startswith("-"):
            return word
    return None


def main(argv: list[str], workspace: Path) -> int:
    """The front door for the workspace at `workspace` (the stub's repository); `--worktree ...`, the worktree tool
    (`fsla_devtools.disk.worktrees`); `--router ...`, the router's status, start and stop
    (`fsla_devtools.graph.router`); `--gpu ...`, the GPU box's (`fsla_devtools.graph.gpu`); `--agent ...`, the host
    agent's (`fsla_devtools.agent`); `--heavy ...`, a heavy command that is no Bazel action, in the build's slice
    (`heavy`); `--tripwire ...`, the hooks' content checks (`fsla_devtools.tripwire`) in the
    current repository; `--bootstrap ...`, the machine's one step before `bazel` exists (`fsla_devtools.pinned`), run by
    the machine's `python3`."""
    if argv[:1] == ["--bootstrap"]:
        return pinned.main(argv[1:])
    if argv[:1] == ["--tripwire"]:
        from fsla_devtools import tripwire

        return tripwire.main(argv[1:])
    if argv[:1] == ["--worktree"]:
        return worktrees.main(argv[1:], workspace)
    if argv[:1] == ["--router"]:
        #: THE OWNER'S CODE, never this front door's (`router.as_owner`, T337); this one's where it is the owner's
        ran = router.as_owner("fsla_devtools.graph.router", argv[1:])
        return router.main(argv[1:]) if ran is None else ran
    if argv[:1] == ["--gpu"]:
        from fsla_devtools.graph import gpu

        if gpu_action(argv[1:]) == "start":
            #: a box's worker registers with the router, so a start by hand starts it first, by the owner's code
            router.ensure()
        ran = router.as_owner("fsla_devtools.graph.gpu", argv[1:])
        return gpu.main(argv[1:]) if ran is None else ran
    if argv[:1] == ["--agent"]:
        return agent.main(argv[1:])
    if argv[:1] == ["--heavy"]:
        return heavy(argv[1:])
    if argv[:1] == ["--bundle"]:
        floor.hold("build", workspace)
        return bundle.main(argv[1:], workspace, bundles(), config.machine("front_door.bundles_max_gb"))
    real = os.environ.get("BAZEL_REAL")
    if not real:
        raise SystemExit("bazel/bazel is the graph's front door, which bazelisk runs in Bazel's place: run `bazel`, the "
                         "pinned bazelisk (`python3 bazel/bazel --bootstrap` links it)")
    downloads.trim_if_due()
    startup, command, rest = _split(argv)
    if any(word in CLIENT_ANSWERS for word in startup):
        #: the client answers these itself, starting no server: it reads the word as the command, so a startup option
        #: after it (the build limit's, the rcs') is an unrecognized option and one before `--version` an unknown one
        os.execv(real, [real, *argv])
    #: THE COMMAND'S TIME VALUE (`--gpu_urgency`, the front door's own): a header the router's placement reads, no part
    #: of any action's key (fsla_devtools.graph.placement.urgency_flags)
    rest, urgency = placement.urgency_flags(rest)
    #: ITS OWN IDLE HOLD (`--gpu_idle_hold=<minutes>`, 0: none): how long a box its steps ran on stays after its last
    rest, hold = placement.idle_hold_flags(rest)
    #: THE COMMAND'S ID and process, with which the router's log names a box it starts for this command's step and the
    #: actions it places for it (`Announcer`, `boxlog`)
    announce = uuid.uuid4().hex[:12] if command in BUILDS or command in TESTS else None
    #: a `run`'s actions carry its id as well, though its output announces nothing (the program's is its own)
    named = announce or (uuid.uuid4().hex[:12] if command in RUNS else None)
    rest = [*urgency, *hold, *(placement.command_flags(named, os.getpid()) if named else []), *rest]
    if command == "coverage":
        raise SystemExit("bazel coverage is refused: its instrumented build differs from the graph's, and the graph has "
                         "no coverage target")
    if command in floor.FLOORED:
        worktrees.sweep(workspace)
        floor.hold(command, workspace)
        contents.trim_if_due()
    dev_config_link(workspace)
    #: THE HOST AGENT before the rc, on every machine: this machine's platforms' lock grants are its offers, every
    #: worker's container mounts its directory, and the connection kept through the command (inherited by the Bazel it
    #: execs) keeps it from idling out under a build whose actions will ask it for their locks
    agent.keep()
    if command not in NO_BUNDLES:
        #: THE BUNDLES FIRST: a checkout's bundle the command names, and a commit's bundle on its first miss, each built
        #: by its own workspace's front door before this command starts its server
        bundle.first(workspace, rest, bundles(), config.machine("front_door.bundles_max_gb"))
    if command not in ROUTERLESS:
        #: THE ROUTER before the server: NativeLink running on this config (started on a first need, then it stays up)
        router.ensure()
        #: THE WORKSPACE'S PINNED ARCHIVES for a provider's warm-up (fsla_devtools.graph.warmup): recorded when its locks
        #: change, touched otherwise; a record that fails fails no command (a start then warms what was recorded)
        with contextlib.suppress(OSError, ValueError, KeyError, TypeError):
            warmup.record(workspace)
    own = workspace_rc(workspace)
    if any(build_limit.CGROUP_PARENT.match(word) for word in startup):
        raise SystemExit("front door: --experimental_cgroup_parent is the build limit's (machine.build_limit), never typed")
    head = [real, *startup, *build_limit.startup(workspace), f"--bazelrc={machine_rc()}", f"--bazelrc={GATE_RC}",
            *([f"--bazelrc={own}"] if own else [])]
    build_limit.hold(workspace, head, command)
    if command in BUILDS or command in TESTS:
        def restart(keys: list[str]) -> list[str]:
            """The head again, the workspace's rc rewritten with the keys' epochs one on."""
            epochs.bump(epochs_file(workspace), keys)
            workspace_rc(workspace)  #: the same file, rewritten: the client reads it again
            return head

        return building(head, command, rest, announce, restart if own else None)
    os.execv(real, [*head, *([command] if command else []), *rest])
