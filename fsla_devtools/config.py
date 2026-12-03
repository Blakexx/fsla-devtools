"""THE DEV CONFIG READER: every value that depends on the machine, read from one directory of JSON files.

The directory is `~/.config/fsla/`, or the directory `FSLA_DEV_CONFIG` names (a container, a test). It holds one file a
section. A SCHEMA declares each section's keys with their type, default and meaning: a key a file holds that its
section does not declare is refused, so a typo fails loudly instead of silently taking a default, and a missing file or
key takes the declared default.

`MACHINE` is the part every FSLA repository shares, ONE FILE A READER (T406; `OWNERS`, in `readers/`): `machine` (the
coordinates the router and the front door share), `agent` (the host agent and its lock clients), `front_door` and
`router`, the clock's levels (`clock`) and the measurements store (`store`) -- and `machine(key)` reads the one file its
key names, and no other. The legacy `host.json` every pre-split reader read whole is still read, key by key, where a
section has no file of its own, until `python -m fsla_devtools.config migrate` has written them. A repository with
sections of its own reads its whole schema with `read(schema, owns_directory=True)`, which also refuses a file no
section declares (fsla's `tools/dev_config.py`).

A setting is never read from the process environment; `POINTER` is the one variable read here, and it names a
directory, never a value.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass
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


_HOST: dict[str, Key] = {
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
    "build_cache": Key("path", "~/.cache/fsla/build", "the build graph's caches: the machine rc and workspaces' rc "
                       "files (`bazel/`; Bazel's own caches are placed by their own keys), the bundles by content and the "
                       "commits they are built from (`bundles/`), the "
                       "fsla-devtools commits the repositories pin, each checked out once for its front door "
                       "(`devtools/`, bazel/bazel), the hermetic sandbox's shell layers by digest (`shell/`), the results "
                       "index (`results/`), the machine's execution "
                       "platforms' repository the front door writes (`platforms/`, fsla_devtools.graph.platforms); "
                       "wipeable"),
    #: BAZEL'S CACHES (Blake, 2026-12-02: "we make our own unified bazelrc only we read, then its fine to have the
    #: cache settings in our global config, since we develop multiple repos"; the code never couples to a machine): each
    #: cache's location and bound, named for Bazel's own flag, written into the machine's rc (fsla_devtools.graph.
    #: front_door) that only our repositories read; where a cache lives is this machine's choice, honoured as given
    "disk_cache": Key("path", "~/.cache/fsla/build/bazel/disk", "where Bazel's shared disk cache lives (`--disk_cache`: "
                      "action results and outputs), in the machine's rc"),
    "disk_cache_gc_max_size": Key("int?", 8, "the bound of the disk cache in GiB "
                                  "(`--experimental_disk_cache_gc_max_size`): Bazel collects it once a server has "
                                  "idled; null: unbounded"),
    "repository_cache": Key("path", "~/.cache/fsla/build/bazel/repository",
                            "where Bazel's repository cache keeps the archives a repository rule downloads "
                            "(`--repository_cache`, its `content_addressable/`); the front door's download "
                            "trim (`downloads_max_age_days`) reads the same path"),
    "repo_contents_cache": Key("path", "~/.cache/fsla/build/bazel/repository/contents",
                               "where Bazel keeps the extracted repositories (`--repo_contents_cache`); the front "
                               "door's contents cap (`repo_contents_max_gb`) reads the same path"),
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
    "repo_contents_cache_gc_max_age": Key("int?", 3, "an extracted repository in `repo_contents_cache` unused this "
                                          "many days is collected by Bazel, `--repo_contents_cache_gc_max_age` "
                                          "(each move of a module's pin extracts its toolkits again); null: never"),
    "repo_contents_max_gb": Key("int?", 20, "the bound of `repo_contents_cache` in GiB: the front door "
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
}

#: THE FILES, ONE A READER (Blake, 2026-12-03: "more granular config files, scoped around what actually needs them"):
#: each program reads and strictly validates its own file and never another's, so a key added for one program never
#: breaks another at an older version. They live in `readers/` under the config directory (`SPLIT_DIR`), where a
#: pre-split reader's `*.json` glob and its refusal of an undeclared file never see them
#: (docs/specs/router/router.md#configuration). A key goes in the file of the one program that reads it; one that
#: several programs read goes in `machine` (the coordinates the router and the front door share) or `agent` (the host
#: agent and every client of its locks), whose keys are the few both sides already know -- a key added to either
#: is a change of every reader, the one case a pin bump follows
OWNERS: dict[str, tuple[str, ...]] = {
    "machine": ("devtools", "build_cache", "scratch", "devices", "device_grants", "tools_dir", "memory_headroom_gb",
                "build_limit"),
    "agent": ("agent_dir", "agent_idle_secs", "gpu_shared_slots", "nice", "locks_trace"),
    "front_door": ("build_reserve_gb", "build_swap_gb", "disk_cache", "disk_cache_gc_max_size",
                   "repository_cache", "repo_contents_cache", "server_idle_secs", "server_gc_interval_secs",
                   "server_heap_max_free_percent", "server_heap_min_free_percent", "repo_contents_cache_gc_max_age",
                   "repo_contents_max_gb", "bundles_max_gb", "bazel", "repositories", "worktree_cap",
                   "bazel_output_roots", "free_floor_gb", "downloads_max_age_days", "watched_filesystems",
                   "windows_system32", "wsl_lib"),
    "router": ("remote", "router", "container_runtime", "remote_jobs", "remote_upload", "remote_exec_properties",
               "gpu_platforms", "gpu_time_value_dph"),
}
#: a key that exists in a file alone (it was never in `host.json`)
_NEW = {"devtools": Key("commit?", None, "the fsla-devtools commit the machine's services run from (its 40 hex digits: "
                        "the router, and the host agent beside it), whatever commit a workspace pins "
                        "(fsla_devtools.services, fsla_devtools.graph.router.REMOTE); was the router's `devtools`. "
                        "Null: each service runs the code that starts it")}
assert sorted(k for keys in OWNERS.values() for k in keys) == sorted({*_HOST, *_NEW}), "every key has one owner"

#: the legacy file the split replaces (see `read`): readable by the new code while a pin before the split exists
LEGACY = "host"
#: the files the router's own code reads (`router`'s, the coordinates it shares and the agent's)
ROUTER_FILES = ("router", "machine", "agent")
SPLIT_DIR = "readers"

MACHINE: dict[str, dict[str, Key]] = {
    **{section: {name: {**_HOST, **_NEW}[name] for name in names} for section, names in OWNERS.items()},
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
    where = f"{file(section)}: {name}"
    if value is None:
        if optional:
            return None
        raise SystemExit(f"{where} may not be null ({key.doc})")
    strings = isinstance(value, list) and all(isinstance(x, str) for x in value)
    ok = {"path": isinstance(value, str), "str": isinstance(value, str), "int": isinstance(value, int)
          and not isinstance(value, bool), "float": isinstance(value, (int, float)) and not isinstance(value, bool),
          "bool": isinstance(value, bool),
          "commit": isinstance(value, str) and re.fullmatch(r"[0-9a-f]{40}", value) is not None,
          "argv": strings, "paths": strings, "devices": _devices(value),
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


def split_dir() -> Path:
    """The directory of the per-reader files (`readers/`)."""
    return directory() / SPLIT_DIR


def file(section: str) -> Path:
    """The file a section is read from now, for a message: its own under `readers/` where there is one, else the legacy
    `host.json` where that holds the section's keys (the pre-split layout), else the file it would be written to."""
    own, legacy = split_dir() / f"{section}.json", directory() / f"{LEGACY}.json"
    if section in OWNERS and not own.exists() and legacy.exists():
        return legacy
    return own if section in OWNERS else directory() / f"{section}.json"


def _legacy_doc(section: str) -> dict | None:
    """The part of the legacy `host.json` a split section owns, or None where there is no such file. The file is read
    by every section, tolerantly of the keys other sections own (a pre-split reader validated them) but refusing a key no
    section declares -- the same typo check -- and `devtools` is the owner commit it kept inside the router."""
    path = directory() / f"{LEGACY}.json"
    if not path.exists():
        return None
    host = json.loads(path.read_text())
    known = {k for names in OWNERS.values() for k in names} - set(_NEW)
    unknown = sorted(set(host) - known)
    if unknown:
        raise SystemExit(f"{path}: undeclared key(s) {unknown}; declared: {sorted(known)}")
    doc = {k: v for k, v in host.items() if k in OWNERS[section]}
    if section == "machine" and isinstance(host.get("router"), dict) and host["router"].get("devtools"):
        doc["devtools"] = host["router"]["devtools"]
    return doc


def _section_doc(section: str) -> tuple[dict, str, bool]:
    """`(the section's keys as its file holds them, the file's path or "default", whether it is the legacy file's)`."""
    if section not in OWNERS:
        path = directory() / f"{section}.json"
        return (json.loads(path.read_text()) if path.exists() else {}), str(path), False
    own = split_dir() / f"{section}.json"
    if own.exists():
        return json.loads(own.read_text()), str(own), False
    legacy = _legacy_doc(section)
    return (legacy, str(directory() / f"{LEGACY}.json"), True) if legacy is not None else ({}, str(own), False)


def _read_section(section: str, keys: dict[str, Key]) -> dict[str, tuple[Any, str]]:
    doc, path, legacy = _section_doc(section)
    unknown = sorted(set(doc) - set(keys))
    if unknown:
        raise SystemExit(f"{path}: undeclared key(s) {unknown}; declared: {sorted(keys)}")
    if section == "router" and not legacy and isinstance(doc.get("router"), dict) and "devtools" in doc["router"]:
        raise SystemExit(f"{path}: router.devtools moved to machine.json's devtools (the commit every machine "
                         "service runs from)")
    out = {name: (_check(section, name, key, doc[name]), path) if name in doc
           else (_check(section, name, key, key.default), "default") for name, key in keys.items()}
    if section == "machine" and out["device_grants"][0] is not None:
        from fsla_devtools.graph import platforms  # the grants' rule beside the devices is the platforms'

        why = platforms.grants_without_device(out["device_grants"][0], out["devices"][0] or [])
        if why:
            raise SystemExit(f"{file('machine')}: {why}")
    return out


def read(schema: dict[str, dict[str, Key]], *, owns_directory: bool) -> dict[str, dict[str, tuple[Any, str]]]:
    """Every section's every key as `(value, source)`: the file it was read from, or "default". `owns_directory`: the
    schema declares every file the directory may hold, so an undeclared one is refused (the legacy `host.json` is
    allowed, and `readers/` is not looked into: each reader's file there is its own reader's)."""
    root = directory()
    if owns_directory and root.exists():
        #: `readers/` is no business of the directory's owner: a reader of a later commit has a file there that this one
        #: must not refuse
        stray = sorted(p.name for p in root.glob("*.json") if p.stem not in schema and p.stem != LEGACY)
        if stray:
            raise SystemExit(f"{root}: undeclared config file(s) {stray}; declared: {sorted(schema)}")
    return {section: _read_section(section, keys) for section, keys in schema.items()}


_cache: dict[str, dict[str, tuple[Any, str]]] = {}


def _router_facts() -> dict[str, Any] | None:
    """THE ROUTER'S FILE IS THE ROUTER'S OWNER'S TO READ (T406): the code of any other commit -- a front door, a
    repository's check -- may predate a key the file holds, so it never reads that file and asks the owner's code
    (`python -m fsla_devtools.config facts router` in the owner's checkout, `machine.devtools`) for the router's values.
    None where this process reads them itself: no `readers/router.json` yet (the legacy file, read by every reader), no
    owner named, or an owner whose code is this process's."""
    if not (split_dir() / "router.json").exists():
        return None
    from fsla_devtools import services

    tree = services.checkout(machine("machine.devtools"))
    if tree is None or tree == services.ROOT:
        return None
    run = subprocess.run(
        [sys.executable, "-c", _OWNER_MAIN, str(tree), "fsla_devtools.config", "facts", "router"],
        env={**{k: v for k, v in os.environ.items() if not k.startswith("FSLA_FILE_LOCK_HELD_")},
             "PYTHONPATH": str(tree), POINTER: str(directory())}, capture_output=True, text=True)
    try:
        return json.loads(run.stdout)
    except ValueError:
        raise SystemExit(f"the router's owner (fsla-devtools {tree.name[:12]}) did not answer `facts router` (exit "
                         f"{run.returncode}): its code predates the per-reader config files ({split_dir()}); move "
                         f"machine.json's devtools to a commit that has them.\n{run.stderr.strip()}") from None


#: a front door's run of a module of an owner's checkout (fsla_devtools.graph.router._OWNER_MAIN, the same)
_OWNER_MAIN = ("import runpy, sys; sys.path[0] = sys.argv[1]; module = sys.argv[2]; sys.argv = [module, *sys.argv[3:]]; "
               "runpy.run_module(module, run_name='__main__', alter_sys=True)")


def _section(section: str) -> dict[str, tuple[Any, str]]:
    """One section of the shared machine config, read alone: a program reads the files it names and no other."""
    if section not in _cache:
        facts = _router_facts() if section == "router" else None
        keys = MACHINE[section]
        _cache[section] = ({k: (facts[k], "the router's owner") for k in keys} if facts is not None
                           else _read_section(section, keys))
    return _cache[section]


def machine(dotted: str) -> Any:
    """One value of the shared machine sections (`machine.agent_dir`, `clock.levels`): the section's file is read, and
    no other."""
    section, name = dotted.split(".", 1)
    return _section(section)[name][0]


def repository_cache() -> Path:
    """Bazel's repository cache, the archives' directory (`front_door.repository_cache`)."""
    return Path(machine("front_door.repository_cache"))


def repo_contents_cache() -> Path:
    """Bazel's repo contents cache, the extracted repositories (`front_door.repo_contents_cache`)."""
    return Path(machine("front_door.repo_contents_cache"))


def reload() -> None:
    """Forget what was read: a process that repoints `FSLA_DEV_CONFIG` reads the new directory next."""
    _cache.clear()


# -- the migration and the owner's facts --------------------------------------------------------------------------------


def split_legacy(host: dict, *, devtools: str | None = None) -> dict[str, dict]:
    """The per-reader files' contents from a legacy `host.json`'s: each key to the file that owns it, and the router's
    owner commit out of the router's value and into `machine.devtools` (`devtools` where given)."""
    known = {k for names in OWNERS.values() for k in names} - set(_NEW)
    unknown = sorted(set(host) - known)
    if unknown:
        raise SystemExit(f"host.json: undeclared key(s) {unknown}; declared: {sorted(known)}")
    files = {section: {k: v for k, v in host.items() if k in names} for section, names in OWNERS.items()}
    router = files["router"].get("router")
    owner = router.pop("devtools", None) if isinstance(router, dict) else None
    commit = devtools or owner
    if commit:
        files["machine"]["devtools"] = commit
    return {section: doc for section, doc in files.items() if doc}


def migrate(*, devtools: str | None = None, dry_run: bool = False) -> list[str]:
    """THE ONE-SHOT MIGRATION (T406): writes `readers/<file>.json` for each reader from the legacy `host.json`, which
    is left as it is (a copy is kept beside it as `host.json.pre-split`; it is deleted afterwards, every repository
    being repinned by then). Refuses where `readers/` holds a file already, and checks what it wrote by
    reading it back through the strict readers. Returns what it did, a line each."""
    root, legacy = directory(), directory() / f"{LEGACY}.json"
    if not legacy.exists():
        raise SystemExit(f"{legacy} does not exist: nothing to migrate")
    held = sorted((root / SPLIT_DIR).glob("*.json"))
    if held:
        raise SystemExit(f"{root / SPLIT_DIR} holds {[p.name for p in held]} already: migrated once, edit them there")
    files = split_legacy(json.loads(legacy.read_text()), devtools=devtools)
    lines = [f"{SPLIT_DIR}/{section}.json: {sorted(doc)}" for section, doc in files.items()]
    if dry_run:
        return ["(dry run, nothing written)", *lines]
    backup = root / f"{LEGACY}.json.pre-split"
    if not backup.exists():
        backup.write_bytes(legacy.read_bytes())
    (root / SPLIT_DIR).mkdir(exist_ok=True)
    for section, doc in files.items():
        (root / SPLIT_DIR / f"{section}.json").write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n")
    reload()
    for section, keys in MACHINE.items():  # what was written reads back under every reader's strict schema
        _read_section(section, keys)
    return [f"backed up {legacy.name} as {backup.name}", *lines]


def main(argv: list[str]) -> int:
    """`facts router`: the router's keys as this checkout's code reads them, as JSON on stdout (a front door's question
    to the router's owner); `migrate [--devtools COMMIT] [--dry-run]`: the one-shot migration."""
    if argv[:2] == ["facts", "router"]:
        print(json.dumps({k: v[0] for k, v in _read_section("router", MACHINE["router"]).items()}, sort_keys=True))
        return 0
    if argv[:1] == ["migrate"]:
        rest = argv[1:]
        owner = rest[rest.index("--devtools") + 1] if "--devtools" in rest else None
        for line in migrate(devtools=owner, dry_run="--dry-run" in rest):
            print(line)
        return 0
    print(main.__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))


__all__ = ["LEGACY", "MACHINE", "OWNERS", "POINTER", "ROUTER_FILES", "SPLIT_DIR", "Key", "directory",
           "file", "machine", "migrate", "read", "reload", "repo_contents_cache", "repository_cache", "split_dir",
           "split_legacy"]
