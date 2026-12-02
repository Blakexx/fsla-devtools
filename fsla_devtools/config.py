"""THE DEV CONFIG READER: every value that depends on the machine, read from one directory of JSON files.

The directory is `~/.config/fsla/`, or the directory `FSLA_DEV_CONFIG` names (a container, a test). It holds one file a
section. A SCHEMA declares each section's keys with their type, default and meaning: a key a file holds that its
section does not declare is refused, so a typo fails loudly instead of silently taking a default, and a missing file or
key takes the declared default.

`MACHINE` is the part every FSLA repository shares -- the host's locks and build limit (`host`), its clock's levels
(`clock`) and the measurements store (`store`) -- and `machine(key)` reads it; the locks read nothing else. A repository with
sections of its own reads its whole schema with `read(schema, owns_directory=True)`, which also refuses a file no
section declares (fsla's `tools/dev_config.py`).

A setting is never read from the process environment; `POINTER` is the one variable read here, and it names a
directory, never a value.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any

POINTER = "FSLA_DEV_CONFIG"


@dataclass(frozen=True)
class Key:
    kind: str  #: path, paths (a list of them), str, int, float, bool, argv, devices, properties (an object of
    #: strings), levels (an object of MHz), gpu_platforms (fsla_devtools.graph.platforms.invalid), grants
    #: (`grants_invalid`, the same module) or router (fsla_devtools.graph.router.invalid);
    #: a trailing ? admits null
    default: Any
    doc: str


#: THE CARDS' DEFAULT LEVELS (`clock.levels`' default): the desk's RTX 3080 Ti at the 1665 MHz it holds under the carry's
#: power (fsla's docs/internals/common/sm_clock.md), the H100 SXM at its 1980 MHz maximum (to be proven on a box)
LEVELS = {"NVIDIA GeForce RTX 3080 Ti": 1665, "NVIDIA H100 80GB HBM3": 1980}

#: THE LOCAL-ONLY ROUTER (Blake, 2026-11-29: the default machine config is local-only, the desk's worker alone, no
#: accounts): one cache tier on this machine and the desk running Bazel's host platform's actions (and its cards' steps)
ROUTER_DEFAULT = {"cache": [{"name": "ssd", "path": "~/.cache/fsla/nativelink", "size_gb": 10}],
                  "desk": {"reads": ["ssd"], "writes": ["ssd"], "platforms": ["host"]}, "executors": []}


MACHINE: dict[str, dict[str, Key]] = {
    "host": {
        "nvcc_threads": Key("int", 2, "the nvcc -t the front door hands an older commit a `bundle` builds by its own "
                            "pins (FSLA_NVCC_THREADS); today's graph compiles with a unit's architecture count"),
        #: THE MACHINE'S DEVICES (fsla_devtools.graph.devices), chosen here and never detected: what every device test
        #: run here (this machine's platform's `gpu_devices`) and every instrument on the device (the `host_gpu`
        #: repository) is keyed on, held to the driver's by the machine check
        "devices": Key("devices?", None, "the machine's GPUs, each {\"name\", \"uuid\", \"driver\", \"compute_cap\", "
                       "\"memory_mib\"} as nvidia-smi names them (`bazel run //:check` prints the line); the identity "
                       "every device test is keyed on. Null or []: no device"),
        #: THE GRANTS OF THE MACHINE'S OWN PLATFORM (Blake, 2026-11-29): declared here and trusted, never verified, as any
        #: provider's are; a wrong declaration fails where a test uses it (fsla_devtools.graph.platforms.local)
        "device_grants": Key("grants?", None, "the grants this machine's own platform (`local`) offers a device test, of "
                             "gpu_counters, gpu_exclusive: declared and trusted, never probed, so a grant the machine "
                             "lacks fails where a test uses it; gpu_clock_lock is never declared, it is granted exactly "
                             "when the host agent offers its clock lock. Null: [\"gpu_exclusive\"] with a device in "
                             "`devices`, [] without; a list with no device is refused"),
        #: THE BUILD'S LIMIT (fsla_devtools.graph.build_limit), chosen here and never detected
        "build_limit": Key("str", "server", "how the machine's builds are limited: \"server\", each Bazel server "
                           "sized to the machine (`--local_resources`), one building at a time, no setup; "
                           "\"machine\", every server inside the systemd user slice fsla-build.slice, sized from the "
                           "machine (`bazel run //:dev_slice`), for a machine where several servers build at once"),
        #: ONE MACHINE MEMORY BUDGET (Blake, 2026-12-02; fsla_devtools.graph.build_limit.split): the machine's memory
        #: less this headroom, split into the desk's one part (`router`'s desk `memory_gb`: Blake, 2026-12-02, the desk
        #: runs one worker, one memory part) and the builds (the rest), so the parts' ceilings sum under the machine's memory
        "memory_headroom_gb": Key("float?", None, "GiB of the machine's memory outside its memory budget: the router and "
                                  "its supervisor (their slice's MemoryLow, fsla_devtools.graph.build_limit."
                                  "ROUTER_LOW_MB, which it must cover), the host agent, the shells and agents driving "
                                  "the builds and the kernel. The budget -- the machine's memory less it -- is split "
                                  "into the desk's one worker's container (`router`'s desk `memory_gb`, by default a "
                                  "third of the budget) and the builds, the rest (fsla-build.slice's "
                                  "MemoryMax under \"machine\", MemoryHigh `MAX_ABOVE_MB` below it, each server's "
                                  "`--local_resources=memory`); the machine check refuses a part below its floor. "
                                  "Null: an eighth of the machine's memory, at least 2 GiB"),
        #: read by fsla-devtools before the one budget (T262) only: what the builds left beside them, now the headroom and
        #: the desk's part; kept so one dev config serves a checkout pinned before it
        "build_reserve_gb": Key("float?", None, "read by fsla-devtools before the one memory budget only (an older pin): "
                                "GiB the builds left beside them; now `memory_headroom_gb` and the desk's part"),
        "build_swap_gb": Key("float?", None, "GiB of the machine's swap the builds may take (fsla-build.slice's "
                             "MemorySwapMax under \"machine\"): the router's MemoryLow holds only while a reclaim can "
                             "still swap the builds' pages, and the kernel breaks it once swap is full, so the builds "
                             "never take all of it -- past MemoryHigh they are throttled, and only a build is killed, "
                             "past MemoryMax with its swap full. Null: a third of the machine's swap"),
        #: THE HOST AGENT (fsla_devtools.agent, Blake 2026-11-29: one agent serves every lock): the GPU lock, the quiet
        #: lock, the clock lock and the named file locks are its, over the one socket in this directory, a sandboxed
        #: action's one lock input
        "agent_dir": Key("path", "/var/tmp/fsla-agent", "the host agent's directory, its socket inside: one path on every "
                         "machine, mounted at itself into this machine's sandbox and a box's actions; as root the agent "
                         "serves the default alone"),
        "agent_idle_secs": Key("int", 600, "seconds the desk's host agent runs with no connection before it exits (the "
                               "front door starts it again on demand, and holds a connection for each command's run)"),
        "gpu_shared_slots": Key("int", 2, "correctness runs that may hold the GPU lock shared at once (the host agent's "
                                "`--gpu-slots`)"),
        "nice": Key("bool", True, "a shared GPU holder (a correctness run) and a command under the quiet lock's CLI "
                    "lower their own CPU and IO priority; a measurement never does"),
        "locks_trace": Key("bool", False, "print every lock acquire and release to stderr"),
        "scratch": Key("path", "/tmp/fsla", "the tools' scratch root; never read back as a record"),
        "build_cache": Key("path", "~/.cache/fsla/build", "the build graph's caches: Bazel's disk and repository caches "
                           "(`bazel/`), the bundles by content and the commits they are built from (`bundles/`), the "
                           "fsla-devtools commits the repositories pin, each checked out once for its front door "
                           "(`devtools/`, bazel/bazel), the hermetic sandbox's shell layers by digest (`shell/`), the results "
                           "index (`results/`), the machine's execution "
                           "platforms' repository the front door writes (`platforms/`, fsla_devtools.graph.platforms); "
                           "wipeable"),
        #: BAZEL'S CACHES ARE BOUNDED (Blake, 2026-11-28): the front door hands both to every command (the machine's rc)
        "disk_cache_max_gb": Key("int?", 8, "the bound of Bazel's shared disk cache "
                                 "(`build_cache`'s `bazel/disk`) in GiB, `--experimental_disk_cache_gc_max_size`: "
                                 "Bazel collects it once a server has idled; part of the warm tier "
                                 "(`warm_cache_max_gb`); null: unbounded"),
        #: THE CACHE TIERS (Blake, 2026-11-29 and 2026-12-02): a small bounded warm tier on the fast disk and the large cold
        #: tier on the cache disk (fsla_devtools.disk.tiers); the warm tier's parts are bounded one by one, and the machine
        #: check fails where they add up past this or a cold cache stands on the fast disk
        "cold_cache": Key("path?", None, "THE COLD TIER: the mount point of the machine's cache disk "
                          "(E:\\wsl\\fsla-cache.vhdx at /mnt/wsl/fslacache): Bazel's download cache and its "
                          "extracted repositories (`repository_cache`'s `contents/`) and the router's slowest local "
                          "tier live there. A build "
                          "through the front door is refused, naming the disk, while it is not mounted (never a silent "
                          "fall-back to the fast disk). Null: no cold tier, every cache under `build_cache`"),
        "warm_cache_max_gb": Key("int", 20, "THE WARM TIER'S LIMIT in GiB: Bazel's disk cache (`disk_cache_max_gb`), the desk "
                                 "worker's store (`router.desk.work_gb`) and the router's local tiers on the fast disk "
                                 "(`router.cache` entries outside `cold_cache`) together; with a `cold_cache`, the "
                                 "machine check fails where their bounds add up past it or their size on disk does"),
        #: THE DOWNLOAD ARCHIVES MAY LIVE ON A SLOWER DISK (Blake, 2026-11-29: fast C:, slow E:): they are cold, the
        #: extracted repositories (`bazel/repository/contents`, capped by `repo_contents_max_gb`) are hot and stay under
        #: `build_cache`
        "repository_cache": Key("path?", None, "where Bazel's repository cache keeps the archives a repository rule "
                                "downloads (`--repository_cache`, its `content_addressable/`); null: `cold_cache`'s "
                                "`repository`, else `build_cache`'s `bazel/repository`. The extracted repositories "
                                "(`contents/`) are its `contents/`, one copy of the downloads' cache"),
        #: FEWER IDLE BAZEL SERVERS (Blake, 2026-11-30; three minutes 2026-12-01): a checkout's server exits after three
        #: idle minutes (a command may name its own: the merge queue's lanes name five)
        "server_idle_secs": Key("int?", 180, "seconds a Bazel server idles before it exits, `startup --max_idle_secs` in the "
                                "machine's rc (Bazel's own default is three hours, each idle server holding gigabytes); "
                                "null: Bazel's default"),
        #: A SERVER RETURNS ITS FREE HEAP (Blake, 2026-12-01): a server's heap stays committed at its high water mark
        #: (measured: 137-205 MB live of 532-729 MB committed, a process of 1.6-2.4 GB), so the build slice fills with
        #: free heap. G1 gives it back when asked: a periodic collection of an idle JVM and a ceiling on the free share.
        #: These are startup flags (`--host_jvm_args`): a running server restarts once on its next command
        "server_gc_interval_secs": Key("int?", 60, "seconds between the periodic collections an idle Bazel server's JVM "
                                       "runs, which return its free heap to the machine "
                                       "(`-XX:G1PeriodicGCInterval`, in the machine's rc); null: none"),
        "server_heap_max_free_percent": Key("int?", 30, "the share of a Bazel server's heap that may stay committed free "
                                            "after a collection, in percent (`-XX:MaxHeapFreeRatio`; the JVM's own is 70); "
                                            "null: the JVM's"),
        "server_heap_min_free_percent": Key("int?", 10, "the share of a Bazel server's heap kept free after a collection "
                                            "before it grows, in percent (`-XX:MinHeapFreeRatio`, never above the "
                                            "maximum; the JVM's own is 40); null: the JVM's"),
        "repo_contents_max_age_days": Key("int?", 3, "an extracted repository in the repository cache's `contents/` "
                                          "unused this many days is collected by Bazel, `--repo_contents_cache_gc_max_age` "
                                          "(each move of a module's pin extracts its toolkits again); null: never"),
        "repo_contents_max_gb": Key("int?", 20, "the bound of the repository cache's `contents/` in GiB: the front door "
                                    "deletes the least recently used extracted repositories no live Bazel server's "
                                    "output base links to until it is under, before a build; null: none"),
        #: TWO BUILD PATHS (Blake, 2026-11-29): the default, plain local Bazel, and the router, NativeLink on this machine
        #: (fsla_devtools.graph.router), the one endpoint every command speaks to, which the front door starts, configures
        #: from `router` and stops. A credential is a key file's path, handed to Bazel by the credential helper
        #: (fsla_devtools.graph.credentials) and to NativeLink through a pipe: never a value of this config
        "remote": Key("str", "router", "the build path: \"router\", the only one (Blake, 2026-11-29: one development "
                      "path), every command through NativeLink on this machine, configured from `router` "
                      "(docs/specs/router/router.md#the-router); its default the desk's own worker alone, no account"),
        "router": Key("router", ROUTER_DEFAULT, "the router's tiers, the desk and its executors "
                      "(fsla_devtools.graph.router.invalid): {\"cache\": [{\"name\", \"path\", \"size_gb\"}..., "
                      "{\"name\", \"buildbuddy\": {\"key_file\", \"providers_key_file\"}}], \"desk\": "
                      "{\"reads\", \"writes\", \"platforms\"?, \"slots\"?, \"work_gb\"?, \"sandbox\"?, "
                      "\"cpus\"?, \"memory_gb\"?} (its one worker's cores and memory, its part of the machine's "
                      "memory budget, `memory_headroom_gb`), \"executors\": "
                      "[{\"buildbuddy\": {\"key_file\"}, \"platforms\": [...], \"reads\", \"writes\"}, "
                      "{\"nebius\": {\"key_file\", \"sandbox\"?, ...}, \"platforms\": [...], "
                      "\"reads\", \"writes\"}], \"port\"}: the cache tiers fastest first, each named, BuildBuddy's "
                      "last; the desk's and each executor's tiers it reads, nearest first, and writes (the reach table, "
                      "fsla_devtools.graph.cache_reach; docs/specs/router/router.md#the-reach-table); each executor with the "
                      "execution "
                      "platforms it serves (\"host\", Bazel's own, or a `gpu_platforms` name), routed to by platform and "
                      "placed among the executors serving it (the desk's worker where it names \"platforms\": "
                      "[\"host\"], BuildBuddy, the providers; fsla_devtools.graph.placement); \"copy_mb_s\": a tier's "
                      "name to its copy rate; \"devtools\": the fsla-devtools commit whose code runs the router, "
                      "whatever commit a workspace pins (fsla_devtools.graph.router.REMOTE). Its default is local-only: "
                      "one tier under the build cache's folder and the desk's worker"),
        #: THE CONTAINER RUNTIME (Blake, 2026-11-29: a container-runtime interface with Docker first): what starts every
        #: worker's container on this machine and on a box (fsla_devtools.graph.container)
        "container_runtime": Key("str", "docker", "the container runtime the workers' containers run under "
                                 "(fsla_devtools.graph.container.RUNTIMES): \"docker\""),
        "remote_jobs": Key("int", 80, "the actions in flight under an executor (`remote_executor`, or the router's) "
                           "(`--jobs`): the executor's cores, not this machine's, whose own actions stay within the "
                           "build's limit"),
        "remote_upload": Key("bool", True, "whether a local build uploads its results to the remote cache; "
                             "false: `--noremote_upload_local_results` (the cache is still read, and a remote execution "
                             "still writes its own results), for a cache whose monthly transfer is bounded"),
        "remote_exec_properties": Key("properties?", None, "the executor's platform under an executor "
                                      "(`--remote_default_exec_properties`, one a property), e.g. {\"OSFamily\": \"Linux\", "
                                      "\"container-image\": \"docker://<image>@sha256:<digest>\"}: an image with glibc >= "
                                      "2.28, the pinned host toolchain's floor. Null: the executor's default"),
        #: THE MACHINE'S REMOTE GPU PLATFORMS (Blake, 2026-11-29: GPU work is routed by execution platforms): the front
        #: door registers each after this machine's own (fsla_devtools.graph.platforms); no repository names a provider
        "gpu_platforms": Key("gpu_platforms?", None, "the remote GPU pools a device test may run on, each one more "
                             "execution platform: {\"name\", \"arch\" (sm_86, sm_90a or sm_100a), \"backend\" "
                             "(\"executor\"), \"grants\" (of gpu_counters, gpu_clock_lock, gpu_exclusive), "
                             "\"exec_properties\" (the pool's: e.g. Pool, container-image, gpu_slots)}, "
                             "registered while Bazel has an executor (`remote_executor`, or the router's). Null or "
                             "[]: this machine's own platform alone"),
        #: THE TIME VALUE (Blake, 2026-11-29: "we are always billing for my time rate, and then sometimes billing the
        #: providers rate, and just pick the smallest"): the router places a step, CPU or GPU, where its waiting at this
        #: rate plus the executor's money is least (fsla_devtools.graph.placement); one command's by `--gpu_urgency`
        "gpu_time_value_dph": Key("float", 30.0, "dollars an hour of waiting for a step's result, which the router's "
                                  "placement weighs against a provider's price (a placeholder: set it to what your "
                                  "time is worth); one command's by the front door's `--gpu_urgency=batch` (0: the "
                                  "cheapest money alone) or `--gpu_urgency=<dollars an hour>`"),
        #: THE BUNDLE CACHE IS BOUNDED like the disk cache (fsla_devtools.graph.bundle): it sits outside Bazel
        "bundles_max_gb": Key("int", 30, "the bound of the bundle cache (`build_cache`'s `bundles/`, the commits' "
                              "checkouts aside) in GiB: each bundle build sweeps the least recently built or reused first"),
        "tools_dir": Key("path", "~/.local/share/fsla/tools", "where the pinned releases a machine runs outside the graph "
                         "are installed, each in its own versioned folder (fsla_devtools.pinned: the bootstrap's "
                         "bazelisk, a repository's developer tools)"),
        "bazel": Key("path", "~/.local/bin/bazel", "where the bootstrap (`python3 bazel/bazel --bootstrap`, "
                     "fsla_devtools.pinned) links `bazel`, the command the docs name, to the pinned bazelisk; its "
                     "directory on PATH"),
        #: THE MACHINE'S DISK (fsla_devtools.disk): a cap on live worktrees, and a free-space floor under every build
        "repositories": Key("paths?", None, "the main checkouts of the machine's FSLA repositories, whose linked "
                            "worktrees the worktree cap counts together; null: every git checkout beside the main checkout "
                            "of the workspace the front door runs for whose `origin` is an FSLA repository "
                            "(fsla_devtools.disk.worktrees.NAMES)"),
        "worktree_cap": Key("int", 16, "the live linked worktrees the machine holds across `repositories`: creating one "
                            "past it is refused, naming the clean, merged ones to remove"),
        "bazel_output_roots": Key("paths?", None, "the Bazel output user roots the machine's checkouts build under, where "
                                  "a worktree's output base is found (its `DO_NOT_BUILD_HERE` names the workspace); "
                                  "null: Bazel's default, `~/.cache/bazel/_bazel_<user>`"),
        "free_floor_gb": Key("int", 30, "the free space in GiB each watched filesystem keeps: a build, test or run "
                             "through the front door is refused, before Bazel starts, while one has less"),
        "downloads_max_age_days": Key("int?", 30, "a download in Bazel's repository cache (`host.repository_cache`'s "
                                      "`content_addressable/`) unused this many days is deleted by the "
                                      "front door, at most once a day; each is refetched by its pinned sha256 when a "
                                      "fetch needs it. Null: none is deleted"),
        "watched_filesystems": Key("paths?", None, "paths whose filesystems the free-space floor watches; null: the root "
                                   "and, under WSL, the Windows drive its virtual disk lives on (the mount that holds "
                                   "`windows_system32`)"),
        "windows_system32": Key("path?", None, "WSL only: the Windows System32 directory as mounted in Linux"),
        "wsl_lib": Key("path?", None, "WSL only: the Windows driver's Linux libraries (libdxcore, libcuda); a device "
                       "test's sandbox mounts them and the driver store beside them at their own paths (libcuda there "
                       "opens the store's own), without which CUDA finds no driver"),
    },
    "clock": {
        #: THE CARD'S DEFAULT LEVEL (the host agent's `lock_clock` with no level asked): a clock the card holds under a
        #: kernel's power, by its model as nvidia-smi names it
        "levels": Key("levels", LEVELS, "each card model's default SM clock lock in MHz, {\"<nvidia-smi's name>\": MHz}: "
                      "the level a step that asks none locks at (the host agent's --level); a card it names no level for "
                      "locks only at a level a step asks"),
        #: an earlier fsla-devtools' keys, read by none here: the commits before the host agent ran these commands
        #: themselves; kept so one dev config serves a checkout pinned before it (the host agent's backends replace them)
        "ghz": Key("float?", None, "read by fsla-devtools before the host agent only (an older pin): the level it locked"),
        "lock": Key("argv?", None, "read by fsla-devtools before the host agent only: the command that locked the clock"),
        "unlock": Key("argv?", None, "read by fsla-devtools before the host agent only: the command that released it"),
    },
    "store": {
        "root": Key("path?", None, "the measurements store: a checkout of the data repository (fsla-results), its "
                    "`records/` the store's backend (fsla_devtools.results), shared by every worktree on the machine; "
                    "null means no store, and a store opened without a directory of its own refuses"),
    },
}


def directory() -> Path:
    pointer = os.environ.get(POINTER)
    return Path(pointer).expanduser() if pointer else Path.home() / ".config" / "fsla"


#: one device of `host.devices` (fsla_devtools.graph.devices.FIELDS): its strings, and its memory in MiB
_DEVICE_STRINGS = ("name", "uuid", "driver", "compute_cap")


def _devices(value: Any) -> bool:
    """A `host.devices` value: a list of devices, each exactly its fields."""
    return isinstance(value, list) and all(
        isinstance(d, dict) and sorted(d) == sorted((*_DEVICE_STRINGS, "memory_mib"))
        and all(isinstance(d[f], str) and "'" not in d[f] for f in _DEVICE_STRINGS)
        and isinstance(d["memory_mib"], int) and not isinstance(d["memory_mib"], bool) for d in value)


def _check(section: str, name: str, key: Key, value: Any) -> Any:
    kind, optional = key.kind.rstrip("?"), key.kind.endswith("?")
    where = f"{directory() / (section + '.json')}: {name}"
    if value is None:
        if optional:
            return None
        raise SystemExit(f"{where} may not be null ({key.doc})")
    strings = isinstance(value, list) and all(isinstance(x, str) for x in value)
    ok = {"path": isinstance(value, str), "str": isinstance(value, str), "int": isinstance(value, int)
          and not isinstance(value, bool), "float": isinstance(value, (int, float)) and not isinstance(value, bool),
          "bool": isinstance(value, bool), "argv": strings, "paths": strings, "devices": _devices(value),
          "properties": isinstance(value, dict) and all(isinstance(k, str) and "=" not in k and isinstance(v, str)
                                                        for k, v in value.items()),
          "levels": isinstance(value, dict) and all(isinstance(k, str) and "=" not in k and isinstance(v, int)
                                                    and not isinstance(v, bool) and 100 <= v <= 5000
                                                    for k, v in value.items())}
    if kind == "gpu_platforms":
        from fsla_devtools.graph import platforms  # the vocabulary is the platforms' (it reads this module)

        why = platforms.invalid(value)
        if why:
            raise SystemExit(f"{where}: {why} ({key.doc})")
        return value
    if kind == "grants":
        from fsla_devtools.graph import platforms  # the vocabulary is the platforms' (it reads this module)

        why = platforms.grants_invalid(value)
        if why:
            raise SystemExit(f"{where}: {why} ({key.doc})")
        return value
    if kind == "router":
        from fsla_devtools.graph import router  # the router's schema is its own (it reads this module)

        why = router.invalid(value)
        if why:
            raise SystemExit(f"{where}: {why} ({key.doc})")
        return router.expanded(value)
    if not ok[kind]:
        raise SystemExit(f"{where} must be {kind}, got {value!r} ({key.doc})")
    if kind == "paths":
        return [str(Path(v).expanduser()) for v in value]
    return str(Path(value).expanduser()) if kind == "path" else value


def read(schema: dict[str, dict[str, Key]], *, owns_directory: bool) -> dict[str, dict[str, tuple[Any, str]]]:
    """Every section's every key as `(value, source)`: the file it was read from, or "default". `owns_directory`: the
    schema declares every file the directory may hold, so an undeclared one is refused."""
    root = directory()
    if owns_directory and root.exists():
        stray = sorted(p.name for p in root.glob("*.json") if p.stem not in schema)
        if stray:
            raise SystemExit(f"{root}: undeclared config file(s) {stray}; declared: {sorted(schema)}")
    out: dict[str, dict[str, tuple[Any, str]]] = {}
    for section, keys in schema.items():
        path = root / f"{section}.json"
        doc = json.loads(path.read_text()) if path.exists() else {}
        unknown = sorted(set(doc) - set(keys))
        if unknown:
            raise SystemExit(f"{path}: undeclared key(s) {unknown}; declared: {sorted(keys)}")
        out[section] = {name: (_check(section, name, key, doc[name]), str(path)) if name in doc
                        else (_check(section, name, key, key.default), "default") for name, key in keys.items()}
    host = out.get("host", {})
    if "device_grants" in host and "devices" in host:
        from fsla_devtools.graph import platforms  # the grants' rule beside the devices is the platforms'

        why = platforms.grants_without_device(host["device_grants"][0], host["devices"][0] or [])
        if why:
            raise SystemExit(f"{root / 'host.json'}: {why}")
    return out


@cache
def _machine() -> dict[str, dict[str, tuple[Any, str]]]:
    return read(MACHINE, owns_directory=False)


def machine(dotted: str) -> Any:
    """One value of the shared machine sections (`host.agent_dir`, `clock.levels`)."""
    section, name = dotted.split(".", 1)
    return _machine()[section][name][0]


def repository_cache() -> Path:
    """Bazel's repository cache, the archives' directory (`host.repository_cache`, else `host.cold_cache`'s
    `repository`, else `host.build_cache`'s `bazel/repository`)."""
    own, cold = machine("host.repository_cache"), machine("host.cold_cache")
    if own:
        return Path(own)
    return Path(cold) / "repository" if cold else Path(machine("host.build_cache")) / "bazel" / "repository"


def repo_contents_cache() -> Path:
    """Bazel's repo contents cache, the extracted repositories: the repository cache's `contents/`, one place."""
    return repository_cache() / "contents"


def reload() -> None:
    """Forget what was read: a process that repoints `FSLA_DEV_CONFIG` reads the new directory next."""
    _machine.cache_clear()


__all__ = ["MACHINE", "POINTER", "Key", "directory", "machine", "read", "reload", "repo_contents_cache", "repository_cache"]
