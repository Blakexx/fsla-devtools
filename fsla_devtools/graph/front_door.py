"""THE GRAPH'S FRONT DOOR: bazelisk runs a repository's `bazel/bazel` -- the wrapper its `.bazeliskrc` names -- in place
of the Bazel it downloaded (`BAZEL_REAL`), and that stub runs `main` here, so every Bazel command in a checkout goes
through one implementation, typed or run by a tool.

It hands Bazel the machine's settings from the dev config (the shared disk and repository caches under
`host.build_cache` and their bounds `host.disk_cache_max_gb` and `host.repo_contents_max_age_days`, build without the
bytes, and the remote executor `host.remote_executor` names with its jobs and platform (`remote`), as an rc file
read after the workspace's), and, where
the workspace depends on the `fsla_devtools` module, the fsla-devtools checkout this front door runs from as that
module's override (a second rc file, the workspace's own): the stub (`bazel/bazel`) runs the commit the workspace pins,
from its checkout under the build cache, so the graph runs the module its lock was written against and nothing names a
machine path, or the dev config's `workspace.devtools`, so a change made there is the one the graph runs -- except in a
commit the `bundle` tag builds by its own pins (`OWN_PINS`). It links the dev config it ran with into the
checkout's `.bazel/` (`DEV_CONFIG_LINK`), where a test that takes the machine's locks finds it, so no test is keyed by
the machine's config path. It holds the build's limit (`fsla_devtools.graph.build_limit`, `host.build_limit`): every
command's server is told the machine's budget (`--local_resources`, in the machine's rc file), and under "machine" the
server runs in its scope of the machine's slice (started there, or restarted into it), while under "server" a command is
refused while another server on the machine is building. A command's build phase holds the quiet lock shared (the host
agent's, `fsla_devtools.locks.host`), so no build runs beside a measurement; its test or run phase holds none, so a test or a
measurement takes its own locks as it does outside the graph -- a GPU test under a held quiet lock is the deadlock the
lock order (the GPU first) exists to prevent.

It writes the machine's EXECUTION PLATFORMS (`fsla_devtools.graph.platforms`) into the workspace's rc, where the workspace
depends on this module or is it: Bazel's host platform first, then this machine's device (`host.devices`), the remote GPU
platforms (`host.gpu_platforms`, while an executor is set), and the need sets they serve (`//platforms:served`), so a
device test routed by its needs runs on the first platform that has them and a machine with none skips it; and what its
hermetic sandbox mounts of the host (the host agent's directory, and on a machine with a device the driver: each a
declared `host:` mount, `platforms.sandbox_lines`).

It makes THE SHELL LAYER (`fsla_devtools.shell_layer`) before a build, test or run: every set the workspace's
`.bazelrc` mounts into its hermetic sandbox -- the pinned dev box base's shell, coreutils and the libraries they load, at
the fixed path `/var/tmp/fsla-shell/<key>` -- composed in the build cache's `shell/` once per machine and linked there (a
stat when it is); and it puts the rc's mount set into every action's cache key (`sandbox_key`).

It holds the machine's disk (`fsla_devtools.disk`): a build, test or run is refused before Bazel starts while a watched
filesystem is under the free-space floor (`disk.floor`), and `bazel --worktree ...` is the worktree tool (`disk.worktrees`:
the cap, the census, a removal that takes the output base with it), which starts no Bazel build; and every Bazel
command first trims the repository cache's downloads unused for `host.downloads_max_age_days`, at most once a day
(`disk.downloads`); a build first caps the repo contents cache at `host.repo_contents_max_gb` (`disk.contents`).

It runs THE ROUTER (`fsla_devtools.graph.router`) under `host.remote` "router": before a command that may reach a remote,
NativeLink on this machine, started from the pinned release and configured from `host.router` where it is not running,
is the command's `--remote_cache` and, where it forwards to an executor, its `--remote_executor`; `bazel --router
status|start|stop` reads, starts or stops it. A key reaches Bazel only through the credential helper
(`fsla_devtools.graph.credentials`), whose `--credential_helper` lines the machine rc writes.

It runs THE HOST AGENT on every machine that builds, CI included (`fsla_devtools.agent`; Blake, 2026-11-29: one agent
serves every lock): started on demand where none answers, as the user where no sudoers rule offers its root copy, a
connection to it held for the command's whole run (the Bazel it execs inherits it), so it idles out only between
commands; `bazel --agent status|start|stop|rule` reads, starts or retires it, or prints its sudoers rule and install.

It records THE WORKSPACE'S PINNED ARCHIVES under `host.remote` "router" (`fsla_devtools.graph.warmup.record`): the
archives its locks and pins name, by URL and digest, in the build cache's `warm/` when its locks change, which a
provider's start fetches and unpacks on the provider itself (its warm-up).

It runs THE GPU BOX a router's provider serves (`fsla_devtools.graph.gpu`): `bazel --gpu start|status|stop|destroy|
image|prepare|ssh` starts, reads, stops and ends the provider's box, its worker on the provider's scheduler through
ssh's tunnel.

It builds a workspace's BUNDLES (`fsla_devtools.graph.bundle`), which no repository rule builds: `bazel --bundle NAME
[PATH]` builds one in its own workspace into the bundle cache (`host.build_cache`'s `bundles/`, bounded by
`host.bundles_max_gb`) and points the workspace at it, and before any command that reads repositories it builds the
checkout's bundle a command names (`--repo_env=<worktree_env>=PATH`) and a commit's bundle on its first miss.

It is the BOOTSTRAP's entry (`fsla_devtools.pinned`): `python3 bazel/bazel --bootstrap`, by the machine's own `python3`
before `bazel` exists, installs the pinned bazelisk and links `bazel` to it.
"""
from __future__ import annotations

import contextlib
import hashlib
import os
import re
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

from fsla_devtools import agent, config, pinned, shell_layer
from fsla_devtools.disk import contents, downloads, floor, worktrees
from fsla_devtools.graph import build_limit, bundle, credentials, devices, placement, platforms, router, warmup
from fsla_devtools.locks import host

#: the commands whose whole run is a build, and those whose build comes before a phase that holds no lock
BUILDS = ("build",)
TESTS = ("test",)
#: the test command's options the build command refuses: they shape only the test summary
TEST_SUMMARY_ONLY = ("--test_verbose_timeout_warnings", "--notest_verbose_timeout_warnings",
                     "--print_relative_test_log_paths", "--noprint_relative_test_log_paths")
#: the module this checkout is, overriding a workspace's pin of it
MODULE = "fsla_devtools"
CHECKOUT = Path(__file__).resolve().parents[2]


def _split(argv: list[str]) -> tuple[list[str], str | None, list[str]]:
    """(startup options, the command, its arguments): the command is the first word that is not an option, so a
    startup option is written `--name=value`."""
    for i, word in enumerate(argv):
        if not word.startswith("-"):
            return argv[:i], word, argv[i + 1:]
    return argv, None, []


def _cache() -> Path:
    return Path(config.machine("host.build_cache")) / "bazel"


def bundles() -> Path:
    """The bundle cache (fsla_devtools.graph.bundle): the bundles by content, and the commits they are built from."""
    return Path(config.machine("host.build_cache")) / "bundles"


def shell_store() -> Path:
    """The shell layers, unpacked by digest (fsla_devtools.shell_layer), each linked at its fixed path."""
    return Path(config.machine("host.build_cache")) / "shell"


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


#: BUILD WITHOUT THE BYTES, under any remote (the user's own rc's cache, `host.remote_executor`): a build downloads the
#: outputs of the targets it was asked for and what a local action or test reads, never the intermediates, so an output
#: base holds what the checkout runs; an output the cache evicted mid-build is rebuilt, the build retried. Bazel 9's
#: defaults, written here so a user rc read before this one cannot widen them; without a remote they change nothing
REMOTE_ALWAYS = ("--remote_download_outputs=toplevel", "--experimental_remote_cache_eviction_retries=5")
#: THE BUILD WITHOUT RUNFILE LINKS: `bazel build` writes each target's runfiles manifest and no tree of links in `bazel-bin`
NO_RUNFILE_LINKS = "--nobuild_runfile_links"
#: THE SPAWN STRATEGIES under an executor: remote first, then the workspace's own (its rc's hermetic sandbox, and local for
#: an action tagged out of it); an action tagged `local`, `no-remote` or `no-remote-exec` skips the executor
REMOTE_STRATEGY = "--spawn_strategy=remote,linux-sandbox,local"


def remote() -> list[str]:
    """The machine rc's remote lines: build without the bytes always; under the router its endpoint as the cache
    (`fsla_devtools.graph.router`); the executor, its jobs and its platform where there is one (the router's, or the
    direct `host.remote_executor`); and the credential helper for each host the dev config gives a key for
    (`fsla_devtools.graph.credentials`)."""
    lines = [f"common {flag}" for flag in REMOTE_ALWAYS] + router.rc_lines()
    executor = router.executor()
    if executor:
        lines += [f"build {shlex.quote('--remote_executor=' + executor)}",
                  f"build --jobs={config.machine('host.remote_jobs')}", f"build {REMOTE_STRATEGY}"]
        lines += [f"build {shlex.quote(f'--remote_default_exec_properties={key}={value}')}"
                  for key, value in sorted((config.machine("host.remote_exec_properties") or {}).items())]
    return lines + credentials.rc_lines()


def machine_rc() -> Path:
    """The machine's settings as an rc file, regenerated from the dev config on every run."""
    cache = _cache()
    text = (
        "# written by fsla_devtools.graph.front_door from the dev config's host.build_cache; regenerated every run\n"
        f"common --disk_cache={cache / 'disk'}\n"
        f"common --repository_cache={cache / 'repository'}\n"
        #: the bundle cache the `bundle` tag's repositories read (fsla_devtools.graph.bundle)
        f"common --repo_env=FSLA_GRAPH_BUNDLES={bundles()}\n"
        #: read by no graph since the environment is composed in the graph; an older commit a bundle builds by its own
        #: pins still builds its store venv there, under this front door
        f"common --repo_env=FSLA_GRAPH_STORE={cache / 'store'}\n"
        #: read by no graph since a compile's `--threads` became its architecture count; an older commit a `bundle` builds
        #: by its own pins still writes its flags from it, under this front door
        f"common --repo_env=FSLA_NVCC_THREADS={config.machine('host.nvcc_threads')}\n"
        #: an idle server exits sooner than Bazel's three hours (`host.server_idle_secs`)
        + (f"startup --max_idle_secs={secs}\n" if (secs := config.machine('host.server_idle_secs')) is not None else "")
        #: the caches' bounds: the disk cache's size, the extracted repositories' age
        + (f"common --experimental_disk_cache_gc_max_size={gb}G\n" if (gb := config.machine('host.disk_cache_max_gb'))
           is not None else "")
        + (f"common --repo_contents_cache_gc_max_age={days}d\n"
           if (days := config.machine('host.repo_contents_max_age_days')) is not None else "")
        #: the machine's devices, as the config names them (fsla_devtools.graph.devices): the `host_gpu` repository's input
        + devices.rc_line(devices.configured())
        #: the build's limit: each server's share of the machine (fsla_devtools.graph.build_limit)
        + "".join(f"build {flag}\n" for flag in build_limit.resources(build_limit.budget()))
        + "".join(f"{line}\n" for line in remote())
        #: a build writes the runfiles' manifests and no tree of links (a run or a test creates the tree it runs)
        + f"build {NO_RUNFILE_LINKS}\n"
        #: `host.remote_upload` false, or the router's BuildBuddy tier: a local build reads the remote cache and does not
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


#: the execution property that carries the sandbox's mount set into every action's key (`sandbox_key`)
SANDBOX_PROPERTY = "fsla-sandbox"


def sandbox_key(workspace: Path) -> str:
    """THE MOUNT SET IN EVERY ACTION'S CACHE KEY: `--remote_default_exec_properties=fsla-sandbox=<digest>`, the digest of
    the workspace's rc's mount pairs (`shell_layer.mount_set`), so a change to what a sandbox sees misses every result
    made under the old set. An execution property is in the key of every action, a Starlark action without the default
    shell environment and a tool built for the exec configuration too (an `--action_env` reaches only the actions that
    take the default environment, a `--platform_suffix` no exec tool); empty for an rc that mounts nothing."""
    rc = workspace / ".bazelrc"
    digest = shell_layer.mount_set(rc.read_text()) if rc.is_file() else None
    return f"build --remote_default_exec_properties={SANDBOX_PROPERTY}={digest}\n" if digest else ""


def workspace_rc(workspace: Path) -> Path | None:
    """The workspace's own settings, where it depends on this module: the build's stamp, this checkout's `bazel/status.sh`
    as its `--workspace_status_command` (the one stamp script of every repository), and, where the build is not one by the
    workspace's own pins (`OWN_PINS`), this checkout as the override of its `fsla_devtools` pin and the machine's
    execution platforms (`fsla_devtools.graph.platforms`, whose `//platforms` an older pin lacks) -- which this module's
    own workspace takes too; and every workspace's sandbox mount set in every action's key (`sandbox_key`)."""
    depends, own_pins = depends_on_module(workspace), os.environ.get(OWN_PINS)
    if not depends and not is_module(workspace):
        return None
    key = hashlib.sha256(f"{workspace.resolve()}:{own_pins or ''}:{config.directory()}".encode()).hexdigest()[:16]
    return _write(_cache() / "workspaces" / f"{key}.bazelrc", (
        f"# written by fsla_devtools.graph.front_door for {workspace.name}: the fsla-devtools checkout it ran from\n"
        + (f"build --workspace_status_command={STATUS}\n" if depends else "")
        + sandbox_key(workspace)
        + ("" if own_pins or not depends else f"common --override_module={MODULE}={CHECKOUT}\n")
        + ("" if own_pins else "".join(f"{line}\n" for line in platforms.rc_lines(_cache().parent / "platforms")))))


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


def _wait(argv: list[str], err=None) -> int:
    """Run Bazel's client to its end: an interrupt reaches it too (one process group), and it stops its server's work.
    Its stderr passes through as it is written (a terminal gets a pseudo-terminal, so Bazel's progress is what it was)
    and, where it ends in a refusal of a device test no platform serves, the hint after it
    (`fsla_devtools.graph.platforms.unserved_hint`). `err` is where stderr goes, a binary stream (default the real one)."""
    import fcntl
    import termios

    out = err if err is not None else sys.stderr.buffer
    keep = bytearray()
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
    if code:
        hint = platforms.unserved_hint(keep.decode(errors="replace"))
        if hint:
            out.write(f"{hint}\n".encode())
            out.flush()
    return code


def building(head: list[str], command: str, rest: list[str]) -> int:
    """A command's build phase under the quiet lock shared: no build runs beside a measurement."""
    with host.quiet(label=f"bazel {command}"):
        return _wait([*head, command, *rest])


#: the gate's report lines a failing run prints: everything but Bazel's progress chatter
_CHATTER = re.compile(r"^(INFO: |Loading|Analyzing|Target |  bazel-bin)")


def commit_gate(workspace: Path) -> int:
    """THE COMMIT GATE, every FSLA repository's pre-commit hook: `bazel test //:gate` on the commit as git will write
    it -- the changes not staged for the commit set aside first (and put back after, nothing a check writes kept), and
    the tree the commit's index (`GIT_INDEX_FILE`, which the tree repository reads when the hook hands it in). It
    refuses with no `bazel` on PATH: an absent gate that says nothing is indistinguishable from one that passed."""
    import shutil

    if shutil.which("bazel") is None:
        print("pre-commit hook: refusing -- no `bazel` on PATH: `python3 bazel/bazel --bootstrap` links the pinned "
              "bazelisk", file=sys.stderr)
        return 1
    git = ["git", "-C", str(workspace)]
    common = subprocess.run([*git, "rev-parse", "--path-format=absolute", "--git-common-dir"], capture_output=True,
                            text=True, check=True).stdout.strip()
    patch = Path(common) / f"gate-unstaged.{os.getpid()}.patch"
    diff = subprocess.run([*git, "diff", "--binary", "--no-color", "--no-ext-diff", "--ignore-submodules"],
                          capture_output=True, check=True).stdout
    patch.write_bytes(diff)
    try:
        if diff:
            subprocess.run([*git, "checkout", "--", "."], check=True)
        run = subprocess.run(["bazel", "test", "--noshow_progress", "--test_output=errors", "--lockfile_mode=error",
                              "--repo_env=GIT_INDEX_FILE", "//:gate"], cwd=workspace, capture_output=True, text=True)
        lines = (run.stdout + run.stderr).splitlines()
        if run.returncode:
            print("\n".join(line for line in lines if not _CHATTER.match(line)))
        print("\n".join(line for line in lines if line.startswith("Executed ")) or "\n".join(lines[-5:]))
        return run.returncode
    finally:
        #: the working tree back to the index first -- nothing a check writes is the author's -- then the author's
        #: changes
        if diff:
            restored = (subprocess.run([*git, "checkout", "--", "."]).returncode == 0
                        and subprocess.run([*git, "apply", "--whitespace=nowarn", str(patch)]).returncode == 0)
            if not restored:
                print(f"pre-commit hook: the changes not staged could not be put back; they are in {patch} (git apply "
                      "it)", file=sys.stderr)
                raise SystemExit(1)
        patch.unlink(missing_ok=True)


def main(argv: list[str], workspace: Path) -> int:
    """The front door for the workspace at `workspace` (the stub's repository); `--commit-gate`, the commit hook's run
    of its gate (`commit_gate`); `--worktree ...`, the worktree tool (`fsla_devtools.disk.worktrees`); `--router ...`, the
    router's status, start and stop (`fsla_devtools.graph.router`); `--gpu ...`, the GPU box's
    (`fsla_devtools.graph.gpu`); `--agent ...`, the host agent's (`fsla_devtools.agent`); `--tripwire ...`, the hooks'
    content checks (`fsla_devtools.tripwire`) in the current repository; `--bootstrap ...`, the machine's one step
    before `bazel` exists (`fsla_devtools.pinned`), run by the machine's `python3`."""
    if argv[:1] == ["--bootstrap"]:
        return pinned.main(argv[1:])
    if argv[:1] == ["--tripwire"]:
        from fsla_devtools import tripwire

        return tripwire.main(argv[1:])
    if argv == ["--commit-gate"]:
        return commit_gate(workspace)
    if argv[:1] == ["--worktree"]:
        return worktrees.main(argv[1:], workspace)
    if argv[:1] == ["--router"]:
        return router.main(argv[1:])
    if argv[:1] == ["--gpu"]:
        from fsla_devtools.graph import gpu

        return gpu.main(argv[1:])
    if argv[:1] == ["--agent"]:
        return agent.main(argv[1:])
    if argv[:1] == ["--bundle"]:
        floor.hold("build", workspace)
        return bundle.main(argv[1:], workspace, bundles(), config.machine("host.bundles_max_gb"))
    real = os.environ.get("BAZEL_REAL")
    if not real:
        raise SystemExit("bazel/bazel is the graph's front door, which bazelisk runs in Bazel's place: run `bazel`, the "
                         "pinned bazelisk (`python3 bazel/bazel --bootstrap` links it)")
    downloads.trim_if_due()
    startup, command, rest = _split(argv)
    #: THE COMMAND'S TIME VALUE (`--gpu_urgency`, the front door's own): a header the router's placement reads, no part
    #: of any action's key (fsla_devtools.graph.placement.urgency_flags)
    rest, urgency = placement.urgency_flags(rest)
    #: THE COMMAND'S TASK (`FSLA_TASK`), the owner of a box its GPU step starts on demand
    rest = [*urgency, *(placement.task_flags() if command in BUILDS or command in TESTS or command == "run" else []),
            *rest]
    if command == "coverage":
        raise SystemExit("bazel coverage is refused: its instrumented build differs from the graph's and would run "
                         "outside the quiet lock, and the graph has no coverage target")
    if command in floor.FLOORED:
        worktrees.sweep(workspace)
        floor.hold(command, workspace)
        contents.trim_if_due()
        #: THE SHELL LAYER before the build: every one the workspace's rc mounts into its sandbox exists at its fixed path
        shell_layer.ensure_named(workspace / ".bazelrc", shell_store(), _cache() / "repository")
    dev_config_link(workspace)
    #: THE HOST AGENT before the rc, on every machine: the build phase's quiet lock is its, this machine's platform's
    #: clock grant is its offer, its sandbox mounts its directory, and the connection kept through the command (inherited
    #: by the Bazel it execs) keeps it from idling out under a build whose tests will ask it for their locks
    agent.keep()
    if command not in NO_BUNDLES:
        #: THE BUNDLES FIRST: a checkout's bundle the command names, and a commit's bundle on its first miss, each built
        #: by its own workspace's front door before this command starts its server
        bundle.first(workspace, rest, bundles(), config.machine("host.bundles_max_gb"))
    if command not in ROUTERLESS and router.mode() == "router":
        #: THE ROUTER before the server: NativeLink running on this config, this use touched (its idle rule)
        router.ensure()
        #: THE WORKSPACE'S PINNED ARCHIVES for a provider's warm-up (fsla_devtools.graph.warmup): recorded when its locks
        #: change, touched otherwise; a record that fails fails no command (a start then warms what was recorded)
        with contextlib.suppress(OSError, ValueError, KeyError, TypeError):
            warmup.record(workspace)
    own = workspace_rc(workspace)
    if any(build_limit.CGROUP_PARENT.match(word) for word in startup):
        raise SystemExit("front door: --experimental_cgroup_parent is the build limit's (host.build_limit), never typed")
    head = [real, *startup, *build_limit.startup(workspace), f"--bazelrc={machine_rc()}",
            *([f"--bazelrc={own}"] if own else [])]
    build_limit.hold(workspace, head, command)
    if command in BUILDS:
        return building(head, command, rest)
    if command in TESTS:
        built = building(head, "build", [w for w in rest if w.split("=")[0] not in TEST_SUMMARY_ONLY])
        if built:
            return built
    elif command == "run" and not any(w.startswith("--script_path") for w in rest):
        #: the run's build under the quiet lock writes the launch script, which then runs holding nothing
        scratch = Path(config.machine("host.scratch"))
        scratch.mkdir(parents=True, exist_ok=True)
        fd, script = tempfile.mkstemp(prefix="bazel_run_", suffix=".sh", dir=scratch)
        os.close(fd)
        built = building(head, command, [f"--script_path={script}", *rest])
        text = Path(script).read_text() if not built else ""
        os.unlink(script)
        if built:
            return built
        os.execv("/bin/bash", ["/bin/bash", "-c", text])
    elif command == "run":
        return building(head, command, rest)
    os.execv(real, [*head, *([command] if command else []), *rest])
