"""THE ROUTER: the build path that is not the default (`host.remote` "router"), NativeLink on this machine as the one
endpoint every Bazel command speaks to (README.md#the-router). The front door starts it when a command needs it
(`ensure`), configures it from the dev config's `host.router`, points Bazel at it (`--remote_cache`, and
`--remote_executor` where it serves an executor) and stops it under the idle rule.

- THE RELEASE is pinned (`pins/nativelink_pin.json`), installed by `fsla_devtools.pinned` under `host.tools_dir`.
- THE CONFIG is generated (`nativelink_config`): the cache tiers fastest first, each a filesystem store, and BuildBuddy's
  last, written through; the executor the router forwards to. A credential is a key file's path: the supervisor reads
  it at start and hands NativeLink its config through a pipe (`/dev/fd/N`), so no key is in a file, a command line, the
  process list or a log; NativeLink's output is scrubbed of the keys and of header values before it is logged.
- ONE PER MACHINE: a supervisor process (`serve`) owns NativeLink; the router's file lock serializes a start, a stop and
  a check of its state (`state.json` under `host.build_cache`'s `router/`); a start waits for NativeLink's health
  (`/status`). A config that changed restarts it.
- THE IDLE RULE: every command through it touches `used`; the supervisor stops NativeLink once `host.server_idle_secs`
  passed since and no Bazel server on the machine is alive -- the router outlives the last server it served by a poll.

The forwarding and tier stores follow the router test (NativeLink v1.9.0, 2026-11-29): the CAS write-through to
BuildBuddy behind the local tiers, the AC a local tier over a completeness check of BuildBuddy's (a bare grpc AC store
cannot fill a faster tier), the Execute leg's key sent by Bazel (the credential helper, `fsla_devtools.graph.credentials`)
and forwarded, since NativeLink's grpc scheduler holds no header of its own. THE SEAM (`SERVED`, `served`): NativeLink
maps an instance to one scheduler and routes no action between upstreams by its platform, so the router forwards to one
executor, BuildBuddy; an executors list naming more, or a Nebius box, is refused until Blake rules how routing is done
(an upstream NativeLink patch, a routing proxy of our own, or the boxes as BuildBuddy self-hosted pools).
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import signal
import stat
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from fsla_devtools import config, pinned

PIN = "nativelink"
#: the header BuildBuddy reads its API key from, on every request of a store and of Bazel's Execute
HEADER = "x-buildbuddy-api-key"
BUILDBUDDY = "grpcs://remote.buildbuddy.io"
DEFAULT_PORT = 50051
#: the executor kinds an entry may name, and the ones the router serves today (THE SEAM, the module docstring)
KINDS = ("buildbuddy", "nebius")
SERVED = ("buildbuddy",)
#: a kind's settings: the required keys, then the optional ones
SETTINGS = {"buildbuddy": (("key_file",), ("endpoint",)), "nebius": (("key_file", "image", "policy"), ())}
#: Bazel's own host platform as an executor's `platforms` names it: every action that needs no GPU
HOST_PLATFORM = "host"
#: the AC's local tier, on the slowest filesystem tier, in GiB (an action result is a few hundred bytes)
AC_GB = 1
GIB = 1024**3
#: how often the supervisor reads the idle rule, and how long a start waits for NativeLink's health
POLL_SECS = 30
START_SECS = 60
#: Bazel's own idle default, the rule's when `host.server_idle_secs` is null
BAZEL_IDLE_SECS = 3 * 3600
LOCK = "router"
_NAME = re.compile(r"[a-z][a-z0-9_]*")
_PLACEHOLDER = re.compile(r'"@@KEY:([^"@]+)@@"')
_ANSI = re.compile(r"\x1b\[[0-9;]*m")
_HEADER_VALUE = re.compile(rf"({re.escape(HEADER)}[\"']?\s*[:=]\s*[\[\"']*)[^\s\"',\]}}]+", re.IGNORECASE)


# -- the schema ------------------------------------------------------------------------------------------------------


def _kind_invalid(kind: str, value: Any) -> str | None:
    required, optional = SETTINGS[kind]
    if not isinstance(value, dict):
        return f"{kind} is an object of its settings, got {value!r}"
    missing, unknown = [k for k in required if k not in value], sorted(set(value) - set(required + optional))
    if missing or unknown:
        return f"{kind} takes {list(required)} (and {list(optional)}): missing {missing}, unknown {unknown}"
    if not all(isinstance(v, str) and v for v in value.values()):
        return f"{kind}'s settings are strings, got {value!r}"
    return None


def invalid(value: Any) -> str | None:
    """Why a `host.router` value is refused, or None: {"cache": [tiers], "executors": [entries], "port"} -- the tiers
    fastest first, each {"path", "size_gb"}, and at most one {"buildbuddy": {"key_file"}}, last; each executor one kind
    of `KINDS` with its settings and the platforms it serves, no platform served twice; a BuildBuddy executor reads its
    inputs from BuildBuddy's CAS, so it needs the BuildBuddy tier."""
    if not isinstance(value, dict):
        return "the router is an object {\"cache\", \"executors\", \"port\"}"
    unknown = sorted(set(value) - {"cache", "executors", "port"})
    if unknown or "cache" not in value:
        return f"the router takes \"cache\" (and \"executors\", \"port\"): unknown {unknown}"
    port = value.get("port", DEFAULT_PORT)
    if not isinstance(port, int) or isinstance(port, bool) or not 0 < port < 65536:
        return f"port is a TCP port, got {port!r}"
    cache = value["cache"]
    if not isinstance(cache, list) or not cache:
        return "cache is a list of tiers, fastest first"
    paths = []
    for i, tier in enumerate(cache):
        if isinstance(tier, dict) and sorted(tier) == ["buildbuddy"]:
            if i != len(cache) - 1:
                return "the BuildBuddy tier is the last, the slowest"
            why = _kind_invalid("buildbuddy", tier["buildbuddy"])
            if why:
                return f"cache tier {i}: {why}"
        elif isinstance(tier, dict) and sorted(tier) == ["path", "size_gb"]:
            size = tier["size_gb"]
            if not isinstance(tier["path"], str) or not tier["path"] or not isinstance(size, int) \
                    or isinstance(size, bool) or size < 1:
                return f"cache tier {i}: a path and a whole size_gb of at least 1, got {tier!r}"
            paths.append(str(Path(tier["path"]).expanduser()))
        else:
            return f"cache tier {i} is {{\"path\", \"size_gb\"}} or {{\"buildbuddy\": {{\"key_file\"}}}}, got {tier!r}"
    if not paths:
        return "the cache holds at least one tier on this machine (a path), the router's own copy"
    if len(set(paths)) != len(paths):
        return f"two cache tiers share a path: {paths}"
    slowest = [t for t in cache if "path" in t][-1]
    if slowest["size_gb"] <= AC_GB:
        return f"the slowest tier on this machine ({slowest['path']}) also holds the AC's {AC_GB} GiB: its size_gb " \
               f"is more than {AC_GB}"
    executors = value.get("executors", [])
    if not isinstance(executors, list):
        return "executors is a list of entries"
    served: dict[str, int] = {}
    for i, entry in enumerate(executors):
        kinds = [k for k in KINDS if isinstance(entry, dict) and k in entry]
        if len(kinds) != 1 or sorted(entry) != sorted([kinds[0], "platforms"]):
            return f"executor {i} is one of {list(KINDS)} with its \"platforms\", got {entry!r}"
        why = _kind_invalid(kinds[0], entry[kinds[0]])
        if why:
            return f"executor {i}: {why}"
        platforms = entry["platforms"]
        if not isinstance(platforms, list) or not platforms or not all(
                isinstance(p, str) and _NAME.fullmatch(p) for p in platforms):
            return f"executor {i}: platforms is a list of platform names (\"{HOST_PLATFORM}\" or a gpu_platforms " \
                   f"name), got {platforms!r}"
        for p in platforms:
            if p in served:
                return f"platform {p!r} is served by executors {served[p]} and {i}"
            served[p] = i
        if kinds[0] == "buildbuddy" and "buildbuddy" not in cache[-1]:
            return f"executor {i} (buildbuddy) needs the BuildBuddy cache tier last: its actions read their inputs " \
                   "from BuildBuddy's CAS, which the router writes through"
    return None


def expanded(value: dict) -> dict:
    """A valid router value with its paths and key files' `~` expanded, its port and executors filled in."""
    def kind(entry: dict) -> dict:
        return {k: (str(Path(v).expanduser()) if k == "key_file" else v) for k, v in entry.items()}

    cache = [{"buildbuddy": kind(t["buildbuddy"])} if "buildbuddy" in t
             else {"path": str(Path(t["path"]).expanduser()), "size_gb": t["size_gb"]} for t in value["cache"]]
    executors = [{**{k: kind(v) for k, v in e.items() if k != "platforms"}, "platforms": list(e["platforms"])}
                 for e in value.get("executors", [])]
    return {"cache": cache, "executors": executors, "port": value.get("port", DEFAULT_PORT)}


def mode() -> str:
    """The build path, `host.remote`: "local" or "router", refused when it names neither, when the router is chosen
    with no `host.router`, or beside the direct executor (two paths, one chosen)."""
    path, where = config.machine("host.remote"), config.directory() / "host.json"
    if path not in ("local", "router"):
        raise SystemExit(f"{where}: remote is \"local\" or \"router\", got {path!r}")
    if path == "router" and config.machine("host.router") is None:
        raise SystemExit(f"{where}: remote is \"router\" but router is null: name its cache tiers (README.md#the-router)")
    if path == "router" and config.machine("host.remote_executor"):
        raise SystemExit(f"{where}: remote is \"router\" and remote_executor names the direct executor: the router "
                         "forwards to its executors, so set remote_executor null")
    return path


def settings() -> dict | None:
    """The router's settings under `host.remote` "router", else None."""
    return config.machine("host.router") if mode() == "router" else None


def endpoint(router: dict) -> str:
    """Where Bazel reaches the router: localhost, the scope its credential helper answers."""
    return f"grpc://localhost:{router['port']}"


def tier(router: dict) -> dict | None:
    """The BuildBuddy cache tier's settings, or None."""
    return router["cache"][-1].get("buildbuddy")


def served(router: dict) -> tuple[str, dict] | None:
    """The executor the router forwards to, `(kind, settings)`, or None for a cache-only router; refused past THE SEAM
    (the module docstring): more than one executor, or one of a kind not `SERVED`."""
    executors = router["executors"]
    if not executors:
        return None
    kinds = [next(k for k in KINDS if k in e) for e in executors]
    if len(executors) > 1:
        raise SystemExit(f"the router forwards to one executor; host.router names {len(executors)} ({kinds}): NativeLink "
                         "v1.9.0 routes no action between upstreams by its platform, and how it will (an upstream patch, "
                         "a routing proxy, or the boxes as BuildBuddy pools) is Blake's to rule (README.md#the-router)")
    if kinds[0] not in SERVED:
        raise SystemExit(f"the router does not serve a {kinds[0]} executor yet (its box executor is the router's next "
                         f"part); it serves {list(SERVED)} (README.md#the-router)")
    return kinds[0], executors[0][kinds[0]]


def executor() -> str | None:
    """The executor Bazel hands its actions to: the router's endpoint where it forwards to one, else the direct
    executor under "local" (`host.remote_executor`), else None."""
    if mode() == "router":
        router = settings()
        return endpoint(router) if served(router) else None
    return config.machine("host.remote_executor")


def uploads() -> bool:
    """Whether a local build uploads its results: `host.remote_upload`, and never through a router with the BuildBuddy
    tier, which writes every upload through to BuildBuddy (the router test: only a forwarded action's missing inputs
    cross)."""
    router = settings()
    return config.machine("host.remote_upload") and not (router and tier(router))


def rc_lines() -> list[str]:
    """The machine rc's lines for the router's cache (the executor's are the front door's, `executor`)."""
    router = settings()
    return [f"common --remote_cache={endpoint(router)}"] if router else []


# -- NativeLink's config ---------------------------------------------------------------------------------------------


def _key(path: str) -> str:
    """A key's place in the config: the key file's path, filled by the supervisor alone (`filled`)."""
    return f"@@KEY:{path}@@"


def _endpoint(address: str) -> dict:
    return {"address": address, **({"tls_config": {"use_native_roots": True}} if address.startswith("grpcs://") else {})}


def nativelink_config(router: dict) -> dict:
    """NativeLink's config for the router, its keys' places holding their files' paths.

    SEAM (the router test, router-test/router-ac.json5, NativeLink v1.9.0): CAS = the filesystem tiers fastest first
    (nested fast_slow), then BuildBuddy's grpc CAS, written through; AC = a filesystem tier on the slowest local tier
    over completeness_checking(BuildBuddy's grpc AC, CAS) -- a bare grpc AC store answers no size and fails every fill;
    the scheduler forwards to the one served executor (`served`) with Bazel's key header (`forward_headers`)."""
    local = [t for t in router["cache"] if "path" in t]
    stores: list[dict] = []
    for i, t in enumerate(local):
        gb = t["size_gb"] - (AC_GB if i == len(local) - 1 else 0)
        stores.append({"name": f"TIER{i}", "filesystem": {"content_path": f"{t['path']}/cas",
                                                          "temp_path": f"{t['path']}/tmp-cas",
                                                          "eviction_policy": {"max_bytes": gb * GIB}}})
    slow = f"TIER{len(local) - 1}"
    for i in reversed(range(len(local) - 1)):
        stores.append({"name": f"LOCAL{i}", "fast_slow": {"fast": {"ref_store": {"name": f"TIER{i}"}},
                                                         "slow": {"ref_store": {"name": slow}}}})
        slow = f"LOCAL{i}"
    ac_local = {"filesystem": {"content_path": f"{local[-1]['path']}/ac", "temp_path": f"{local[-1]['path']}/tmp-ac",
                               "eviction_policy": {"max_bytes": AC_GB * GIB}}}
    bb = tier(router)
    if bb:
        address, headers = bb.get("endpoint", BUILDBUDDY), {HEADER: _key(bb["key_file"])}
        for name, kind in (("BB_CAS", "cas"), ("BB_AC", "ac")):
            stores.append({"name": name, "grpc": {"instance_name": "", "endpoints": [_endpoint(address)],
                                                  "store_type": kind, "headers": headers}})
        stores.append({"name": "CAS", "fast_slow": {"fast": {"ref_store": {"name": slow}},
                                                    "slow": {"ref_store": {"name": "BB_CAS"}}}})
        stores.append({"name": "AC", "fast_slow": {"fast": ac_local, "slow": {"completeness_checking": {
            "backend": {"ref_store": {"name": "BB_AC"}}, "cas_store": {"ref_store": {"name": "CAS"}}}}}})
    else:
        stores.append({"name": "CAS", "ref_store": {"name": slow}})
        stores.append({"name": "AC", **ac_local})
    services: dict[str, Any] = {"cas": [{"instance_name": "", "cas_store": "CAS"}],
                                "ac": [{"instance_name": "", "ac_store": "AC"}],
                                "bytestream": [{"instance_name": "", "cas_store": "CAS"}],
                                "capabilities": [{"instance_name": ""}], "health": {}}
    out: dict[str, Any] = {"stores": stores}
    forwarded = served(router)
    if forwarded:
        _, settings_ = forwarded
        out["schedulers"] = [{"name": "EXECUTOR", "grpc": {"endpoint": _endpoint(settings_.get("endpoint", BUILDBUDDY)),
                                                           "forward_headers": [HEADER]}}]
        services["execution"] = [{"instance_name": "", "cas_store": "CAS", "scheduler": "EXECUTOR"}]
        services["capabilities"] = [{"instance_name": "", "remote_execution": {"scheduler": "EXECUTOR"}}]
    out["servers"] = [{"name": "bazel", "listener": {"http": {"socket_address": f"127.0.0.1:{router['port']}"}},
                       "services": services}]
    return out


def key_files(router: dict) -> list[tuple[str, str]]:
    """Every key file the router's settings name, `(what, path)`."""
    out = [(f"cache tier {i} (buildbuddy)", t["buildbuddy"]["key_file"]) for i, t in enumerate(router["cache"])
           if "buildbuddy" in t]
    for i, e in enumerate(router["executors"]):
        kind = next(k for k in KINDS if k in e)
        out.append((f"executor {i} ({kind})", e[kind]["key_file"]))
    return out


def filled(text: str) -> tuple[str, list[str]]:
    """The config with each key's place filled from its file, and the keys (for the scrub): the supervisor's alone."""
    keys: dict[str, str] = {}

    def fill(match: re.Match) -> str:
        path = match.group(1)
        if path not in keys:
            keys[path] = Path(path).read_text().strip()
        return json.dumps(keys[path])

    return _PLACEHOLDER.sub(fill, text), [k for k in keys.values() if k]


def scrub(line: str, keys: list[str]) -> str:
    """A line of NativeLink's output as it is logged: no colors, no key, no value of the key header."""
    line = _ANSI.sub("", line)
    for key in keys:
        line = line.replace(key, "<redacted>")
    return _HEADER_VALUE.sub(r"\1<redacted>", line)


# -- the machine check -----------------------------------------------------------------------------------------------


def key_file_row(what: str, path: str) -> tuple[bool, str, str]:
    """A key file's row by its existence and mode alone: it is never read here."""
    try:
        st = os.stat(path)
    except OSError:
        return False, f"{what}: key file {path} is missing", f"write the key to {path} (chmod 600)"
    if not stat.S_ISREG(st.st_mode):
        return False, f"{what}: key file {path} is not a file", f"write the key to {path} (chmod 600)"
    if st.st_mode & 0o077:
        return False, f"{what}: key file {path} is readable by others (mode {stat.S_IMODE(st.st_mode):o})", \
            f"chmod 600 {path}"
    return True, f"{what}: key file {path} (mode 600)", ""


def _problems(router: dict) -> list[tuple[bool, str, str]]:
    rows = []
    for t in router["cache"]:
        if "path" not in t:
            continue
        path = Path(t["path"])
        ok = path.is_dir() and os.access(path, os.W_OK)
        rows.append((ok, f"cache tier {path} ({t['size_gb']} GiB)" + ("" if ok else ": not a writable directory -- an "
                     "unmounted disk, or not made; the router never makes it"), "" if ok else
                     f"mount its disk, or mkdir -p {path}"))
    rows += [key_file_row(what, path) for what, path in key_files(router)]
    return rows


def checks() -> list[tuple[bool, str, str]]:
    """The machine check's rows (`(ok, what, fix)`, fsla's `bazel run //:check`): the build path; under "local" the
    direct path's key file; under "router" each tier's directory, each key file by existence and mode, the executors
    against THE SEAM and the machine's platforms, the pinned release and whether NativeLink runs."""
    where = config.directory() / "host.json"
    try:
        path = mode()
    except SystemExit as refused:
        return [(False, f"host.remote: {refused}", f"edit {where}")]
    key = config.machine("host.buildbuddy_key_file")
    if path == "local":
        direct = config.machine("host.remote_executor")
        rows = [(True, "build path \"local\"" + (f", the direct executor {direct}" if direct else ": every action on "
                 "this machine"), "")]
        return rows + ([key_file_row("host.buildbuddy_key_file", key)] if key else [])
    router = settings()
    rows = [(True, f"build path \"router\": NativeLink at {endpoint(router)}", "")]
    rows += _problems(router)
    try:
        forwarded = served(router)
        rows.append((True, f"executor: {forwarded[0] if forwarded else 'none (a cache-only router)'}", ""))
    except SystemExit as seam:
        rows.append((False, f"executors: {seam}", f"keep one buildbuddy executor in {where}'s router"))
    known = {HOST_PLATFORM, *(p["name"] for p in config.machine("host.gpu_platforms") or [])}
    for i, e in enumerate(router["executors"]):
        unknown = [p for p in e["platforms"] if p not in known]
        if unknown:
            rows.append((False, f"executor {i} serves platforms {unknown} this machine does not declare",
                         f"name \"{HOST_PLATFORM}\" or a host.gpu_platforms entry"))
    binary = pinned.installed(PIN)
    want = pinned.read_pin(PIN)["version_string"]
    rows.append((pinned.version(PIN, str(binary)) == want, f"{want} installed: {binary}",
                 "a command through the front door installs it (or `bazel --router start`)"))
    state = _state()
    rows.append((True, f"NativeLink {'runs, pid ' + str(state['nativelink']) if state else 'is stopped'}", ""))
    return rows


# -- the lifecycle ---------------------------------------------------------------------------------------------------


def state_dir() -> Path:
    return Path(config.machine("host.build_cache")) / "router"


def _alive(pid: int) -> bool:
    """A process that runs: one that exited and waits for its parent's reaping (a zombie: the front door's own child
    once it execs Bazel) does not."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] != "Z"
    except (OSError, IndexError):
        return True


def _state() -> dict | None:
    """The running router's state, when its supervisor lives."""
    path = state_dir() / "state.json"
    try:
        state = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    return state if _alive(state.get("supervisor", 0)) else None


def healthy(port: int, timeout: float = 2.0) -> bool:
    """NativeLink's health service answers `/status` with 200."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/status", timeout=timeout) as response:
            return response.status == 200
    except (urllib.error.URLError, OSError, ValueError):
        return False


def touch() -> None:
    """A use of the router, the idle rule's clock."""
    used = state_dir() / "used"
    used.parent.mkdir(parents=True, exist_ok=True)
    used.touch()


def idle(now: float | None = None) -> bool:
    """THE IDLE RULE: `host.server_idle_secs` (Bazel's three hours when null) since the last use, and no Bazel server
    on the machine alive."""
    from fsla_devtools.disk import contents, worktrees

    secs = config.machine("host.server_idle_secs") or BAZEL_IDLE_SECS
    try:
        used = (state_dir() / "used").stat().st_mtime
    except OSError:
        used = 0.0
    return (now or time.time()) - used > secs and not contents.live_bases(worktrees.output_roots())


def _stop(state: dict) -> None:
    """Stop a router by its supervisor (which stops NativeLink), then NativeLink itself if it outlived it."""
    for pid in (state.get("supervisor"), state.get("nativelink")):
        if pid and _alive(pid):
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, signal.SIGTERM)
            for _ in range(100):
                if not _alive(pid):
                    break
                time.sleep(0.1)
            else:
                os.kill(pid, signal.SIGKILL)
    (state_dir() / "state.json").unlink(missing_ok=True)


def _refuse_unready(router: dict) -> None:
    bad = [(what, fix) for ok, what, fix in _problems(router) if not ok]
    if bad:
        raise SystemExit("the router cannot start: " + "; ".join(f"{what} ({fix})" for what, fix in bad))


def ensure(router: dict | None = None) -> None:
    """The router running on this config, started where it is not (or restarted where its config changed), and this
    use touched; refused, before anything starts, where a tier's directory or a key file is missing."""
    from fsla_devtools.locks import host

    router = router or settings()
    served(router)
    _refuse_unready(router)
    pinned.ensure(PIN)
    text = json.dumps(nativelink_config(router), indent=2, sort_keys=True) + "\n"
    digest = hashlib.sha256(f"{pinned.installed(PIN)}\n{text}".encode()).hexdigest()
    with host.file_lock(LOCK, label="router"):
        touch()
        state = _state()
        if state and state.get("digest") == digest and healthy(state["port"]):
            return
        if state:
            print(f"router: restarting NativeLink (pid {state.get('nativelink')}): its config changed", file=sys.stderr)
            _stop(state)
        _start(text, digest, router["port"])


def _start(text: str, digest: str, port: int) -> None:
    """Start the supervisor on `text` (the config, its keys' places unfilled) and wait for NativeLink's health."""
    from fsla_devtools.graph import front_door

    folder = state_dir()
    folder.mkdir(parents=True, exist_ok=True)
    unfilled = folder / "nativelink.json"
    unfilled.write_text(text)
    #: the child takes the router's lock itself at an idle stop: the held lock's marker is not inherited
    env = {k: v for k, v in os.environ.items() if not k.startswith("FSLA_FILE_LOCK_HELD_")}
    env.update({"PYTHONPATH": str(front_door.CHECKOUT), config.POINTER: str(config.directory())})
    with open(folder / "supervisor.log", "ab") as log:
        child = subprocess.Popen([sys.executable, "-m", "fsla_devtools.graph.router", "serve", str(unfilled), digest,
                                  str(port)], stdin=subprocess.DEVNULL, stdout=log, stderr=log, env=env, cwd=folder,
                                 start_new_session=True)
    deadline = time.time() + START_SECS
    while time.time() < deadline:
        state = _state()
        if state and state.get("supervisor") == child.pid and state.get("ready"):
            print(f"router: NativeLink {pinned.read_pin(PIN)['version']} at grpc://localhost:{port} (pid "
                  f"{state['nativelink']}; log {folder / 'nativelink.log'})", file=sys.stderr)
            return
        if child.poll() is not None:
            break
        time.sleep(0.2)
    if child.poll() is None:
        _stop({"supervisor": child.pid})
    tail = "".join((folder / "nativelink.log").read_text(errors="replace").splitlines(True)[-15:]) \
        if (folder / "nativelink.log").exists() else ""
    raise SystemExit(f"the router did not start (NativeLink unhealthy at port {port}); "
                     f"{folder / 'supervisor.log'}, the end of {folder / 'nativelink.log'}:\n{tail}")


def _environment() -> dict[str, str]:
    """NativeLink's environment: no key, no setting of this config."""
    keep = ("PATH", "HOME", "SSL_CERT_FILE", "SSL_CERT_DIR", "TMPDIR")
    return {**{k: os.environ[k] for k in keep if k in os.environ}, "RUST_LOG": "info", "NO_COLOR": "1"}


def serve(unfilled: Path, digest: str, port: int) -> int:
    """THE SUPERVISOR (`python -m fsla_devtools.graph.router serve CONFIG DIGEST PORT`, started by `ensure`): NativeLink
    on its config through a pipe, its output scrubbed into the log, the state written once it is healthy; it stops
    NativeLink under the idle rule, on SIGTERM, and exits when NativeLink does."""
    from fsla_devtools.locks import host

    folder = unfilled.parent
    text, keys = filled(unfilled.read_text())
    data = text.encode()
    if len(data) > 60000:
        raise SystemExit("the router's config outgrew a pipe's buffer")
    read, write = os.pipe()
    os.write(write, data)
    os.close(write)
    del text, data
    proc = subprocess.Popen([str(pinned.installed(PIN)), f"/dev/fd/{read}"], pass_fds=(read,), stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=_environment(), cwd=folder)
    os.close(read)

    def pump() -> None:
        with open(folder / "nativelink.log", "a") as log:
            for raw in proc.stdout:
                log.write(scrub(raw.decode(errors="replace"), keys))
                log.flush()

    threading.Thread(target=pump, daemon=True).start()

    def stop(*_: Any) -> None:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
        state = folder / "state.json"
        try:
            if json.loads(state.read_text()).get("supervisor") == os.getpid():
                state.unlink()
        except (OSError, ValueError):
            pass

    def terminated(*_: Any) -> None:
        stop()
        os._exit(0)

    signal.signal(signal.SIGTERM, terminated)
    deadline = time.time() + START_SECS
    while not healthy(port):
        if proc.poll() is not None or time.time() > deadline:
            stop()
            return 1
        time.sleep(0.2)
    state = {"supervisor": os.getpid(), "nativelink": proc.pid, "port": port, "digest": digest, "ready": True,
             "started": time.time()}
    tmp = folder / f".state.{os.getpid()}"
    tmp.write_text(json.dumps(state))
    os.replace(tmp, folder / "state.json")
    #: the rule is read at least four times over its span, never more often than five times a second
    poll = min(POLL_SECS, max((config.machine("host.server_idle_secs") or BAZEL_IDLE_SECS) / 4, 0.2))
    while True:
        time.sleep(poll)
        if proc.poll() is not None:
            stop()
            return 1
        if idle():
            with host.file_lock(LOCK, label="router idle stop"):
                if idle():
                    print(f"router: idle; stopping NativeLink (pid {proc.pid})", flush=True)
                    stop()
                    return 0


def main(argv: list[str]) -> int:
    """`bazel --router status|start|stop` (the front door's), and the supervisor's `serve`."""
    if argv[:1] == ["serve"] and len(argv) == 4:
        return serve(Path(argv[1]), argv[2], int(argv[3]))
    if argv == ["status"]:
        for ok, what, fix in checks():
            print(f"{'ok  ' if ok else 'FAIL'} {what}" + (f"\n     -> {fix}" if fix and not ok else ""))
        return 0
    if argv == ["start"]:
        router = settings()
        if router is None:
            raise SystemExit("bazel --router start: host.remote is \"local\"")
        ensure(router)
        return 0
    if argv == ["stop"]:
        from fsla_devtools.locks import host

        with host.file_lock(LOCK, label="router stop"):
            state = _state()
            if state:
                _stop(state)
                print(f"router: stopped NativeLink (pid {state.get('nativelink')})")
            else:
                print("router: not running")
        return 0
    raise SystemExit("usage: bazel --router status|start|stop")


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
