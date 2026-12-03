"""THE ROUTER: the one build path (Blake, 2026-11-29: one development path, the router every developer runs), NativeLink
on this machine as the one endpoint every Bazel command speaks to (docs/specs/router/router.md#the-router); the default machine
config is local-only, the desk's own workers alone (`config.ROUTER_DEFAULT`). The front door starts it when a command needs it
(`ensure`), configures it from the dev config's `router.router`, points Bazel at it (`--remote_cache`, and
`--remote_executor` where it serves an executor); once started it stays up (THE ROUTER STAYS UP, below).

- THE RELEASE is pinned (`pins/nativelink_pin.json`): our fork's (Blake, 2026-11-29), upstream v1.9.0 plus the
  `platform_router` scheduler, installed by `fsla_devtools.pinned` under `machine.tools_dir`.
- THE CONFIG is generated (`nativelink_config`): every store chain from THE REACH TABLE (fsla_devtools.graph.cache_reach:
  each entry -- the desk, BuildBuddy, each provider -- reads its tiers nearest first and writes some of them; each tier
  behind its health state); the executors, routed to by each action's platform (THE ROUTES, below). A credential is a key
  file's path: the supervisor reads a store's at start and hands NativeLink its config through a pipe (`/dev/fd/N`),
  and BuildBuddy's grpc scheduler reads its own (the fork's `header_files`), so no key is in a file but its own, a
  command line, the process list or a log, and Bazel holds none; NativeLink's output is scrubbed of the keys and of
  header values before it is logged.
- ONE PER MACHINE: a supervisor process (`serve`) owns NativeLink; the router's file lock serializes a start, a stop and
  a check of its state (`state.json` under `machine.build_cache`'s `router/`); a start waits for NativeLink's health
  (`/status`) answered by the NativeLink it started -- the process listening on its port, never another router's
  that holds the port (`listener`) -- and refuses naming the port's holder. What the supervisor runs is part of what a
  restart answers (`running_code`): a config that changed, a NativeLink release, the desk's image or workers'
  settings, or the code itself -- the commit of the router's owner (`machine.devtools`; the checkout's own HEAD commit,
  never its uncommitted edits, where no owner is named) -- restarts it
  at the next command's `ensure`, so a moved owner pin runs the new code there.
- THE ROUTER STAYS UP (Blake, 2026-11-30): no idle stop -- a command's first need starts it, a config that changed or a
  moved owner pin (`running_code`: the supervisor runs the new commit) restarts it, and otherwise only
  `bazel --router stop` or NativeLink's own exit ends it, so no build waits on a start's metadata scan but the first.

The forwarding follows the router test (NativeLink v1.9.0, 2026-11-29): BuildBuddy's AC behind a completeness check (a
bare grpc AC store cannot fill a faster tier); the Execute leg's key is the grpc scheduler's own (the fork's
`header_files`, v1.9.0-fsla.7: the BuildBuddy entry's key file, read by NativeLink), never Bazel's: a client's
`x-buildbuddy-api-key` is never forwarded.

THE ROUTES (Blake, 2026-11-29: NativeLink gets a platform-routing scheduler in our own fork; `routes`): the instance's
scheduler is the fork's `platform_router`, which sends each action, by its platform properties, to a named child:
- THE CPU ROUTE (Blake, 2026-11-29: every executor is a provider offering the platforms it runs), where more than one
  executor runs Bazel's host platform (`placed`: the desk executor, `desk_runs`; BuildBuddy; each provider naming
  "host"): its properties (`router.remote_exec_properties`) placed among them;
- THE DESK'S ONE WORKER (Blake, 2026-12-02: the desk runs one worker -- all its cores, one memory part, every card
  offered; amends 2026-11-29's worker a card), where the desk runs steps: one simple scheduler (`DESK_SCHEDULER`) and one
  worker in one long-lived container of the one image (`desk_workers`) holding every card of `machine.devices`
  (`desk_gpus`), every GPU route's candidate first and the CPU route's; a GPU step holds the host agent's GPU lock of
  a card that serves it and runs pinned to that card (fsla_devtools.graph.worker), so GPU steps serialize per card by
  the lock and CPU steps share the worker by their memory needs; each card kind's need sets no `router.gpu_platforms`
  entry declares are platforms too (`desk_platforms`);
- the BuildBuddy entry's grpc scheduler, the default: every action no route takes -- Bazel's host platform where
  BuildBuddy alone runs it, and a GPU platform the entry serves as a BuildBuddy pool; with no BuildBuddy entry the
  router refuses such an action, naming its properties;
- the provider entries' (`PROVIDERS`: modal, nebius) simple schedulers, whose workers are their boxes: each dials the
  router's server for it (`providers`: 127.0.0.1, the router's port + 10 + its index, through the tunnels the box's
  provider opens), its worker API and the router's own copy as its CAS and AC (THE PRESENCE RULE, below).
  PLACEMENT LIVES IN THE ROUTER (Blake, 2026-11-29): a platform is a need set, never a provider's, and any provider entries
  may serve it; its route is a PLACED one (`place`: the schedulers of every entry serving it, in the config's order),
  and for each action the fork asks THE PLACER (fsla_devtools.graph.placement, served by the supervisor on its socket)
  which takes it, by lowest expected cost, or hears its refusal naming each provider's reason. The route matches the
  properties the router gives such a platform (`routing_properties`, written into its `exec_properties` by
  `fsla_devtools.graph.platforms`): its architecture (`gpu_arch`: sm_90a), each capability it grants, the image its
  actions run in (`gpu_image`: the pinned devbox_base, every box's) and the card model where it names one
  (`gpu_card`), with the platform's own exec properties but its consumable one (`gpu_slots`, `SLOTS`); a box's worker
  declares the same (`worker_properties`). A provider's scheduler retries as little as NativeLink lets it
  (`PROVIDER_RETRIES`); an attempt that ends without a result (a lost worker, no worker for `NO_WORKER_SECS`, a box
  the placer finds gone) is placed again by the router, at most `placement.MAX_RETRIES` times; a result, whatever its
  exit code, is never retried.

THE PRESENCE RULE (Blake, 2026-11-29: one check over the reach table; on-demand copying is its BuildBuddy case): what
the router reports present to Bazel is what any live tier holds (a union), and before the platform router hands a step
to a scheduler every input of it sits in a tier that entry reads, else the router copies it there from a live copy
(`cache_reach.presence`, the fork's `reach`, 1.9.0-fsla.5). A box's outputs land on this machine's tiers alone; a
BuildBuddy action reading one gets exactly its own inputs copied into BuildBuddy first (T101's write-through, which
looped 197 times without it, is gone); a box reading BuildBuddy reads what only BuildBuddy holds itself (`direct`).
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

from fsla_devtools import config, needs, pinned
from fsla_devtools.graph import cache_reach, placement, platforms

PIN = "nativelink"
#: the header BuildBuddy reads its API key from, on every request of a store and of the grpc scheduler
HEADER = "x-buildbuddy-api-key"
BUILDBUDDY = "grpcs://remote.buildbuddy.io"
DEFAULT_PORT = 50051
#: the box providers an executor entry may name (`fsla_devtools.graph.boxes`' kinds): each served by a simple scheduler
#: whose workers are its boxes
PROVIDERS = ("modal", "nebius")
#: the executor kinds an entry may name: BuildBuddy's grpc scheduler (at most one entry, the default), then the providers
KINDS = ("buildbuddy", *PROVIDERS)
#: BuildBuddy's settings: the required keys, then the optional ones (a provider's are its own: `_provider_invalid`);
#: its plan's prices (`PLAN`) are numbers
SETTINGS = {"buildbuddy": (("key_file",), ("endpoint", "price_dph", "transfer_usd_per_gb"))}
#: BUILDBUDDY'S PLAN as the placement prices it (Blake, 2026-11-29: BuildBuddy runs CPU at 0 under its transfer cap): a
#: running hour of an action (`price_dph`) and a gigabyte of its cache's transfer (`transfer_usd_per_gb`: 0 under the
#: plan's monthly cap, the Team plan's price past it), each 0 unless the entry says otherwise
PLAN = ("price_dph", "transfer_usd_per_gb")
#: the BuildBuddy cache tier's: its key, and the providers' read-only one (THE PRESENCE RULE, above)
TIER_SETTINGS = {"buildbuddy": (("key_file",), ("endpoint", "providers_key_file"))}
#: Bazel's own host platform as an executor's `platforms` names it: every action that needs no GPU
HOST_PLATFORM = "host"
#: THE ROUTING PROPERTIES a provider's platform carries (`routing_properties`): its architecture by this key, each grant
#: (`fsla_devtools.graph.platforms.GRANTS`) by its own name with this value
ARCH_PROPERTY = platforms.ROUTING_ARCH
GRANTED = "granted"
#: THE GPU-SHARING PROPERTY, a platform's consumable exec property (a count): a box's worker holds a capacity of it, so
#: it is its simple scheduler's minimum property and no route's match -- a shared platform asks 1, an exclusive one the
#: whole capacity, so it runs alone. Never under Bazel's reserved `resources:` prefix, which Bazel reads as a request of
#: its own resource manager, also for a remote action, and refuses a resource it does not track
#: (`fsla_devtools.graph.platforms.invalid` refuses the prefix)
SLOTS = platforms.SLOTS
CONSUMABLE = (SLOTS,)
#: A DEVICE ACTION'S STATED TIMEOUT, seconds (bazel/private/build/device.bzl's `TIMEOUT`): an exec property of the action,
#: never of a platform, so a provider's scheduler takes it and matches no worker by it (`ignore`); placement by it is the
#: router's
TIMEOUT = "action_timeout_s"
#: A DEVICE ACTION'S STATED CLOCK LEVEL, MHz (device.bzl's `CLOCK_MHZ`, under `gpu_clock_lock`): an exec property of the
#: action like its timeout, matched by no worker (`ignore`); the worker's entrypoint locks the card's clock at it
#: (fsla_devtools.graph.worker.NEEDS_ENV), the card's default where the action states none
CLOCK_MHZ = "gpu_clock_mhz"
#: AN ACTION'S AFFINITY KEY (bazel/private/build/device.bzl's `AFFINITY`, ruled by Blake, 2026-12-03): an exec property of the
#: action, matched by no worker (`ignore`), part of its cache key; the placer runs every action of one key on one box
#: (fsla_devtools.graph.placement `Group`, docs/specs/router/router.md#affinity)
AFFINITY = "box_affinity"
#: AN ACTION'S MEMORY NEED (fsla_devtools.needs.MEMORY, BuildBuddy's own `EstimatedMemory`): an exec property of the
#: action, matched by no worker (`ignore`); the placer counts it against a desk worker's part of the machine's memory
#: budget and the worker's entrypoint holds it (fsla_devtools.graph.placement, fsla_devtools.graph.worker)
MEMORY = needs.MEMORY
#: THE ROUTING PROPERTIES of a need set beside its architecture and grants: the image its actions run in (a provider's
#: platform: the pinned devbox_base every box runs its actions in, `box_image`) and its card model, where a measurement
#: names one (a `router.gpu_platforms` entry's `card`; served only by a provider entry whose `card` is the same)
IMAGE_PROPERTY = platforms.ROUTING_IMAGE
CARD_PROPERTY = platforms.ROUTING_CARD
#: A PROVIDER'S SCHEDULER RETRIES AS LITTLE AS IT CAN: the router's placement places an attempt that ended without a result
#: again, on whichever provider is cheapest then. NativeLink's simple scheduler reads 0 job retries and 0 worker-loss
#: retries as its defaults (3 and 10, simple_scheduler.rs), so they are 1, its least; a command's timeout is the step's
#: own (0: never run again). A step whose box is lost waits re-queued on its provider only until the placer's check
#: finds the box gone (`placement.Placer.check`), and the router places it again
PROVIDER_RETRIES = {"max_job_retries": 1, "max_worker_loss_retries": 1, "max_timeout_retries": 0}
#: a step waits this long in a provider's queue with no worker connected before its attempt ends (the placer's check
#: ends it sooner where the provider's start failed): longer than any cold start
NO_WORKER_SECS = 1800
#: A CANCEL REACHES THE BOX (T402, 2026-12-03): an executor's scheduler judges an operation abandoned once no client has
#: refreshed it for this long (NativeLink's `client_action_timeout_s`; the router's watcher refreshes every 10 s while
#: Bazel's Execute stream is open): a queued action is then retired before any worker takes it, a running one killed
#: on its worker. NativeLink's default, 60 s, let a box start an action 8 s after its client was killed (T386 round 4,
#: 2026-12-02 22:24) and its sweep of the queue waits up to twice that; 20 s outlasts a Bazel retry's reconnect
CLIENT_GONE_SECS = 20
#: a provider's worker API: the router's port plus this plus the provider entry's index among the providers
WORKER_PORT_OFFSET = 10
#: the desk executor's worker API (`desk_worker`): the router's port plus this
DESK_PORT_OFFSET = 9
#: A PROVIDER'S OWN TIER AS THE ROUTER REACHES IT (`own_store`): its box's own disk, served by its worker's NativeLink on
#: the box and forwarded to this machine by its first tunnel, at the router's port plus this plus its index
OWN_PORT_OFFSET = 30
#: A BOX'S UPLOAD TO THE ROUTER (T379, T393): a worker's blobs cross its relays and one ssh tunnel's TCP flow into the
#: router's server. T393 measured the flow (the one diagnostic box run, 2026-12-02, fsla-scratch T393-progress.md): one
#: Nebius tunnel carried an upload at 0.30-0.36 MB/s at a 175 ms round trip -- ~60 KB in flight, the WAN flow's own limit,
#: not a window's -- whatever the window. T379's 8 MiB stream / 32 MiB connection windows let the worker queue ~7 MB in
#: the relays and the ssh buffers ahead of its own HTTP/2 ping, which then waited ~20 s for that queue to drain and the
#: worker's client killed a healthy connection (`KeepAliveTimedOut` in GrpcStore::write; the router answered in under
#: 0.25 s throughout, its sockets' receive queues empty). So the window bounds the queue a ping waits behind: a stream's
#: and the connection's are both this many MiB (2 MiB / 2.5 MB/s = 0.8 s), still past the bandwidth-delay product of a
#: flow up to ~10 MB/s at 0.2 s (Modal's ~10 MB/s at 77 ms is 0.8 MB)
UPLOAD_STREAM_WINDOW_MIB = 2
#: a box's server pings its worker this often and gives it this long to answer (a tunnel's flow may stall a while)
UPLOAD_PING_SECS, UPLOAD_PING_TIMEOUT_SECS = 15, 120
#: the rate a tunnel's one flow carries an upload at, MB/s (T393: 0.3 under CUBIC at 175 ms; T396, BBR: 50 MB >= 2.8,
#: 200 MB >= 5; the least)
UPLOAD_MB_S = 2.5


def largest_upload_mb(seconds: float) -> float:
    """The largest output a box's action can upload in `seconds` at `UPLOAD_MB_S` (one stream of one flow: a blob is one)."""
    return seconds * UPLOAD_MB_S


def ping_wait_secs() -> float:
    """The longest a worker's ping waits behind its own queued upload: the connection's window drained at `UPLOAD_MB_S`."""
    return UPLOAD_STREAM_WINDOW_MIB * 1024 * 1024 / (UPLOAD_MB_S * 1e6)


def upload_listener(address: str) -> dict:
    """A listener a box's worker uploads to through its tunnels (`UPLOAD_STREAM_WINDOW_MIB`)."""
    window = UPLOAD_STREAM_WINDOW_MIB * 1024 * 1024
    return {"http": {"socket_address": address, "advanced_http": {
        "http2_keep_alive_interval": UPLOAD_PING_SECS, "experimental_http2_keep_alive_timeout": UPLOAD_PING_TIMEOUT_SECS,
        "experimental_http2_initial_stream_window_size": window,
        "experimental_http2_initial_connection_window_size": window}}}


#: the AC's local tier (on the slowest tier of this machine, behind its health state), and BuildBuddy's AC behind a
#: completeness check and its health state
LOCAL_AC = "LOCAL_AC"
BUILDBUDDY_AC = "AC_BUILDBUDDY"
#: the named schedulers (the fork's platform_router takes named top-level children)
ROUTER = "ROUTER"
#: how long a child scheduler may take to answer the platform router (the fork's `child_timeout_s`, 1.9.0-fsla.2): past
#: it an unreachable BuildBuddy is skipped at the router's start (else NativeLink never listens: its capabilities wait
#: for every child) and an action for it refused UNAVAILABLE, which Bazel retries (never run here: `NO_FALLBACK`)
CHILD_TIMEOUT_SECS = 10
BUILDBUDDY_SCHEDULER = "BUILDBUDDY"
#: the AC's local tier, on the slowest filesystem tier, in GiB (an action result is a few hundred bytes)
AC_GB = 1
GIB = 1024**3
#: A START WAITS AS LONG AS NATIVELINK WORKS (no fixed window): its filesystem stores read every file's metadata before
#: it listens, which is seconds with the metadata cached and a minute or more where the machine's memory pressure has
#: evicted it (the start's own syscalls and reads, `StartWatch`); a start whose NativeLink does no work for
#: `START_STALL_SECS` is the one refused, and none waits past `START_CAP_SECS`
START_STALL_SECS = 60
START_CAP_SECS = 1800


def _progress(pid: int) -> tuple[int, ...] | None:
    """A process's work so far, or None where it is gone: its read and write syscalls and bytes (`/proc/<pid>/io`), its
    CPU ticks (`/proc/<pid>/stat`) and its threads' context switches (`task/*/status`: a thread that waits on the disk
    for a file's metadata -- a store's scan, whose `statx` calls no I/O counter counts -- switches out each time) --
    each only grows while it does anything."""
    try:
        io = dict(line.split(": ") for line in Path(f"/proc/{pid}/io").read_text().splitlines())
        ticks = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[11:13]
        switches = 0
        for status in Path(f"/proc/{pid}/task").glob("*/status"):
            for line in status.read_text().splitlines():
                if "ctxt_switches:" in line:
                    switches += int(line.split()[-1])
    except (OSError, ValueError, IndexError):
        return None
    return (*(int(io[k]) for k in ("syscr", "syscw", "rchar", "wchar")), *(int(t) for t in ticks), switches)


class StartWatch:
    """A NativeLink start's progress (`_progress`, read through `read`): `stalled()` once it has done nothing for
    `stall` seconds or `cap` have passed; `said()` what it has done, for the log."""

    def __init__(self, pid: int, stall: float = START_STALL_SECS, cap: float = START_CAP_SECS,
                 read=_progress, now=time.time):
        self.pid, self.stall, self.cap, self.read, self.now = pid, stall, cap, read, now
        self.began = self.moved = now()
        self.first = self.last = read(pid)

    def stalled(self) -> str | None:
        """Why the start is given up, or None while it works: it stopped working, or the cap passed."""
        seen, at = self.read(self.pid), self.now()
        if seen is not None and seen != self.last:
            self.last, self.moved = seen, at
        if at - self.began > self.cap:
            return f"NativeLink had not started after {self.cap:.0f} s"
        if at - self.moved > self.stall:
            return f"NativeLink did no work for {self.stall:.0f} s ({self.said()})"
        return None

    def said(self) -> str:
        """The start so far: its seconds, its syscalls and the megabytes it read."""
        if self.first is None or self.last is None:
            return f"{self.now() - self.began:.1f} s"
        return (f"{self.now() - self.began:.1f} s, {self.last[6] - self.first[6]} context switches, "
                f"{self.last[0] - self.first[0]} read syscalls, {(self.last[2] - self.first[2]) / 1e6:.1f} MB read")


LOCK = "router"
_NAME = re.compile(r"[a-z][a-z0-9_]*")
_COMMIT = re.compile(r"[0-9a-f]{40}")
#: THE ROUTER'S OWNER (`machine.devtools`; T52, 2026-11-29: one router config for every repository): the router is
#: one process a machine that every workspace's front door shares, and its config, supervisor, placer and desk scripts
#: are generated by fsla-devtools code -- so a front door running another commit than the one that started it would
#: generate another config and restart it under the other's builds. Where the machine config names a commit, every
#: front door, whatever commit its workspace pins (or a devtools worktree's own), starts the router from that commit's
#: checkout under the build cache (`owner_checkout`, the stub's `checkout`: fetched once, read-only) and never from its
#: own: NativeLink's config is then the machine config's alone. Moving the router to newer code is a machine config edit;
#: a front door whose own code is the owner's runs it in-process. Unset (a test's or a scratch dev config), each front
#: door runs its own, as before
REMOTE = "https://github.com/fsla-org/fsla-devtools.git"
#: THE HAND-OFF'S MARK: set by `ensure` in the one child it hands the start to (the owner's `router start`), naming the
#: owner it handed to, and taken out of the environment by that child's own `ensure` as it reads it -- so nothing the
#: router starts (its supervisor, the placer, a box's start, the minder) ever inherits it (T337, 2026-12-02: it leaked
#: into the supervisor, and every box start the placer made refused once the owner pin moved)
OWNER_RUN = "FSLA_ROUTER_OWNER_RUN"
#: THE FRONT DOOR'S PROTOCOL WITH THE ROUTER (T337; Blake, 2026-12-02: "THEY SHOULD BE COMPLETELY INDEPENDENT"): what a
#: front door at any fsla-devtools commit and the router at its owner's speak -- the endpoint at `router.router.port`
#: (REAPI over gRPC), the headers a command's flags send (`placement.TIME_VALUE_HEADER`, `placement.COMMAND_HEADER`,
#: `placement.PID_HEADER`, `placement.IDLE_HOLD_HEADER`), the placer's socket and log records (`placement.ask`,
#: `placements.jsonl`), and the router's `state.json`. The router writes it in its state; a front door refuses only a
#: router whose protocol is not one of `PROTOCOLS`, by name -- never because the two run different commits. A router
#: that predates the number speaks 1
PROTOCOL = 1
PROTOCOLS = (1,)
_PLACEHOLDER = re.compile(r'"@@KEY:([^"@]+)@@"')
_ANSI = re.compile(r"\x1b\[[0-9;]*m")
_HEADER_VALUE = re.compile(rf"({re.escape(HEADER)}[\"']?\s*[:=]\s*[\[\"']*)[^\s\"',\]}}]+", re.IGNORECASE)


# -- the schema ------------------------------------------------------------------------------------------------------


def _kind_invalid(kind: str, value: Any, settings: dict = SETTINGS) -> str | None:
    required, optional = settings[kind]
    if not isinstance(value, dict):
        return f"{kind} is an object of its settings, got {value!r}"
    missing, unknown = [k for k in required if k not in value], sorted(set(value) - set(required + optional))
    if missing or unknown:
        return f"{kind} takes {list(required)} (and {list(optional)}): missing {missing}, unknown {unknown}"
    prices = {k: v for k, v in value.items() if k in PLAN}
    if not all(isinstance(v, str) and v for k, v in value.items() if k not in PLAN):
        return f"{kind}'s settings are strings, got {value!r}"
    if not all(isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0 for v in prices.values()):
        return f"{kind}'s plan prices {list(PLAN)} are numbers of at least 0, got {prices!r}"
    return None


def _provider_invalid(kind: str, value: Any) -> str | None:
    """Why a provider entry's settings are refused here, or None: an object holding its `key_file` (the provider's
    credentials, checked by existence and mode, never read) and its other settings, each a string or a number, then
    held to the provider's own schema (`fsla_devtools.graph.boxes.schemas`: the box provider's settings)."""
    if not isinstance(value, dict):
        return f"{kind} is an object of its settings, got {value!r}"
    if not isinstance(value.get("key_file"), str) or not value["key_file"]:
        return f"{kind} names its credentials' key_file (a path), got {value!r}"
    from fsla_devtools.graph import worker

    why = worker.invalid_sandbox(value["sandbox"]) if "sandbox" in value else None
    if why:
        return f"{kind}: {why}"
    from fsla_devtools.graph import boxes as box_kinds

    held = box_kinds.sandbox_holds(kind)
    false = [f for f in value.get("sandbox", []) if f not in held]
    if false:
        return (f"{kind}: sandbox names {false}, which its actions cannot hold (it holds {list(held) or 'none'}): a "
                "declared feature is a guarantee")
    value = {k: v for k, v in value.items() if k != "sandbox"}
    loose = sorted(k for k, v in value.items() if isinstance(v, bool) or not isinstance(v, (str, int, float))
                   or v == "")
    if loose:
        return f"{kind}'s settings are strings or numbers: {loose} are not"
    from fsla_devtools.graph import boxes

    why = boxes.invalid_settings(boxes.schemas()[kind], value)
    return f"{kind} {why}" if why else None


def invalid(value: Any) -> str | None:
    """Why a `router.router` value is refused, or None: {"cache": [tiers], "executors": [entries], "port"} -- the tiers
    fastest first, each {"path", "size_gb"}, and at most one {"buildbuddy": {"key_file"}}, last; each executor one kind
    of `KINDS` with its settings and the platforms it serves, no platform served twice; at most one BuildBuddy entry,
    the routes' default (with none, the router refuses an action no route takes, naming its properties); a provider
    serves GPU platforms, never the host's; a BuildBuddy executor reads its inputs from BuildBuddy's CAS, so it needs
    the BuildBuddy tier."""
    if not isinstance(value, dict):
        return "the router is an object {\"cache\", \"executors\", \"port\"}"
    unknown = sorted(set(value) - {"cache", "desk", "executors", "port", "copy_mb_s", "devtools"})
    if unknown or "cache" not in value or "desk" not in value:
        return f"the router takes \"cache\" and \"desk\" (and \"executors\", \"port\", \"copy_mb_s\", " \
               f"\"devtools\"): unknown " \
               f"{unknown}" + (
            "" if "desk" in value else ", and no \"desk\": what Bazel here reads and writes, {\"reads\": [...], "
            "\"writes\": [...]} (docs/specs/router/router.md#the-reach-table)")
    owner = value.get("devtools")
    if owner is not None and not (isinstance(owner, str) and _COMMIT.fullmatch(owner)):
        return f"devtools is the fsla-devtools commit the router runs (its 40 hex digits), got {owner!r}"
    port = value.get("port", DEFAULT_PORT)
    if not isinstance(port, int) or isinstance(port, bool) or not 0 < port < 65536:
        return f"port is a TCP port, got {port!r}"
    cache = value["cache"]
    if not isinstance(cache, list) or not cache:
        return "cache is a list of tiers, fastest first"
    paths = []
    for i, tier in enumerate(cache):
        if isinstance(tier, dict) and sorted(tier) == ["buildbuddy", "name"]:
            if i != len(cache) - 1:
                return "the BuildBuddy tier is the last, the slowest"
            why = _kind_invalid("buildbuddy", tier["buildbuddy"], TIER_SETTINGS)
            if why:
                return f"cache tier {i}: {why}"
        elif isinstance(tier, dict) and sorted(tier) == ["name", "path", "size_gb"]:
            size = tier["size_gb"]
            if not isinstance(tier["path"], str) or not tier["path"] or not isinstance(size, int) \
                    or isinstance(size, bool) or size < 1:
                return f"cache tier {i}: a path and a whole size_gb of at least 1, got {tier!r}"
            paths.append(str(Path(tier["path"]).expanduser()))
        else:
            return f"cache tier {i} is {{\"name\", \"path\", \"size_gb\"}} or {{\"name\", \"buildbuddy\": " \
                   f"{{\"key_file\"}}}}, got {tier!r}"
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
    served: dict[str, list[tuple[int, str]]] = {}
    for i, entry in enumerate(executors):
        kinds = [k for k in KINDS if isinstance(entry, dict) and k in entry]
        if len(kinds) != 1 or sorted(entry) != sorted([kinds[0], "platforms", "reads", "writes"]):
            return f"executor {i} is one of {list(KINDS)} with its \"platforms\" and the tiers it \"reads\" and " \
                   f"\"writes\" (docs/specs/router/router.md#the-reach-table), got {entry!r}"
        why = (_provider_invalid if kinds[0] in PROVIDERS else _kind_invalid)(kinds[0], entry[kinds[0]])
        if why:
            return f"executor {i}: {why}"
        names = entry["platforms"]
        if not isinstance(names, list) or not names or not all(
                isinstance(p, str) and _NAME.fullmatch(p) for p in names):
            return f"executor {i}: platforms is a list of platform names (\"{HOST_PLATFORM}\" or a gpu_platforms " \
                   f"name), got {names!r}"
        if len(set(names)) != len(names):
            return f"executor {i}: platforms names a platform twice: {names}"
        for p in names:
            #: a need set any providers may serve (the router places each step), and Bazel's host platform every
            #: executor (THE CPU ROUTE); BuildBuddy's pool serves its own alone
            if p in served and p != HOST_PLATFORM and (kinds[0] not in PROVIDERS
                                                       or any(k not in PROVIDERS for _, k in served[p])):
                return f"platform {p!r} is served by executors {[j for j, _ in served[p]]} and {i}: a platform the " \
                       "BuildBuddy entry serves is its pool's alone"
            served.setdefault(p, []).append((i, kinds[0]))
    kinds = [next(k for k in KINDS if k in e) for e in executors]
    twice = sorted({k for k in kinds if k in PROVIDERS and kinds.count(k) > 1})
    if twice:
        return f"executors name {twice} twice: a provider kind is one entry (its box's state is the kind's)"
    if kinds.count("buildbuddy") > 1:
        return f"executors name {kinds.count('buildbuddy')} BuildBuddy entries: one, the routes' default, serves its " \
               "platforms"
    why = _desk_invalid(value["desk"]) or cache_reach.invalid(value, kinds)
    if why:
        return why
    rates = value.get("copy_mb_s", {})
    names = {t.get("name") for t in cache if isinstance(t, dict)}
    if not isinstance(rates, dict) or not all(k in names and isinstance(v, (int, float)) and not isinstance(v, bool)
                                              and v > 0 for k, v in rates.items()):
        return f"copy_mb_s maps a cache tier's name to the megabytes a second a copy into or out of it moves, got {rates!r}"
    if port + DESK_OWN_OFFSET + 1 + MAX_CARDS > 65536:
        return f"port {port} leaves no room for the providers' worker APIs (port + {WORKER_PORT_OFFSET} + index)"
    return None


#: THE DESK AS AN EXECUTOR (Blake, 2026-11-29: every executor is a provider; the desk runs CPU at 0): `router.router.desk`
#: beside its reach may name the platforms it runs (`DESK_PLATFORMS`: Bazel's host platform), its slots (CPU actions at
#: once), its working store's size, its sandbox and its one worker's cores and memory part (`cpus`, `memory_gb`); the
#: router then runs its one worker (`desk_workers`), each action in the pinned devbox_base under docker as a box runs
#: it, and places CPU and GPU work on it like on any executor. `gpu_cpus` and `gpu_memory_gb`, a worker a card's before
#: the one worker (2026-12-02), are an older pin's (fsla_devtools.graph.build_limit.OLD_DESK_KEYS): taken, never read
DESK_KEYS = ("reads", "writes", "platforms", "slots", "work_gb", "sandbox", "cpus", "memory_gb", "gpu_cpus",
             "gpu_memory_gb")
DESK_PLATFORMS = (HOST_PLATFORM,)
DESK_SLOTS = max(1, (os.cpu_count() or 2) // 2)
DESK_WORK_GB = 6


def _desk_invalid(desk: Any) -> str | None:
    if not isinstance(desk, dict) or sorted(set(desk) - set(DESK_KEYS)):
        return f"the desk takes {list(DESK_KEYS)}, got {desk!r}"
    names = desk.get("platforms", [])
    if not isinstance(names, list) or not set(names) <= set(DESK_PLATFORMS) or len(set(names)) != len(names):
        return f"the desk runs the platforms {list(DESK_PLATFORMS)} (its CPU work) or none, got {names!r}"
    for key in ("slots", "work_gb", "cpus", "gpu_cpus"):
        n = desk.get(key, 1)
        if not isinstance(n, int) or isinstance(n, bool) or n < 1:
            return f"the desk's {key} is a whole number of at least 1, got {n!r}"
    for key in ("memory_gb", "gpu_memory_gb"):
        n = desk.get(key, 1)
        if not isinstance(n, (int, float)) or isinstance(n, bool) or n <= 0:
            return f"the desk's {key} is a number of GiB above 0, got {n!r}"
    from fsla_devtools.graph import worker

    return worker.invalid_sandbox(desk["sandbox"]) if "sandbox" in desk else None


def desk_runs(router: dict) -> bool:
    """Whether the desk is an executor of the router (`DESK_KEYS`: it names platforms)."""
    return bool(router["desk"].get("platforms"))


#: THE DESK'S CARDS UNDER THE ROUTER (Blake, 2026-11-29: under the router the desk is one more provider, offering each
#: listed card's architecture and capabilities, placed by cost like any provider; a machine may list GPUs of different
#: kinds; and 2026-12-02: the desk runs one worker, every card offered, GPU actions serialized per card by the GPU lock):
#: every card of `machine.devices` is the desk's one worker's (`desk_workers`), a GPU step pinned to one card that serves it


def card_name(device: dict) -> str:
    """A card's model as a platform's `card` names it (`platforms.invalid`: lowercase letters, digits and _): its
    nvidia-smi name without the vendor's and the product line's words, `NVIDIA GeForce RTX 3080 Ti` -> `rtx_3080_ti`."""
    words = re.sub(r"[^a-z0-9]+", " ", device["name"].lower()).split()
    return "_".join(w for w in words if w not in ("nvidia", "geforce", "tesla", "quadro")) or "gpu"


def desk_gpus(router: dict, offered: list[str] | None = None) -> list[dict]:
    """The desk's cards, where the desk runs steps: one a card of `machine.devices`, in its order, every one its one
    worker's (`desk_workers`) -- `index`, `device` (the config's), `uuid` (a step's CUDA_VISIBLE_DEVICES, the GPU
    lock's card and one of docker's `--gpus device=`), `arch` (`platforms.ARCHS` of its compute capability; None for one
    the vocabulary lacks: it serves no need set), `card` (`card_name`), `grants` (`machine.device_grants`, by default
    `gpu_exclusive`, then the locks this machine's host agent offers -- `gpu_clock_lock` where it offers its clock
    lock and `host_quiet` where it offers its quiet lock: `offered` stands in for its offer; Blake, 2026-11-29: locks
    are per machine, offered per provider through its platforms, and every worker takes each its action needs) and
    `slots` (the GPU lock's shared holders, `agent.gpu_shared_slots`: an exclusive step asks every one)."""
    from fsla_devtools.graph import devices

    found = devices.configured()
    if not desk_runs(router) or not found:
        return []
    if offered is None:
        from fsla_devtools import agent

        offered = agent.offers()
    declared = config.machine("machine.device_grants")
    grants = list(declared) if declared is not None else ["gpu_exclusive"]
    if "lock_clock" in offered and platforms.AGENT_GRANT not in grants:
        grants.append(platforms.AGENT_GRANT)
    if "quiet_lock" in offered and platforms.QUIET not in grants:
        grants.append(platforms.QUIET)
    slots = int(config.machine("agent.gpu_shared_slots"))
    return [{"index": i, "device": d, "uuid": d["uuid"], "arch": platforms.ARCHS.get(d["compute_cap"]), "card": card_name(d),
             "grants": grants, "slots": slots} for i, d in enumerate(found)]


def card_serves(card: dict, platform: dict) -> str | None:
    """Why a desk card (`desk_gpus`' entry) does not serve a need set (a `router.gpu_platforms` entry, or the properties of
    a step on one: `routing_properties`'), or None: its architecture is the need set's, it grants every grant asked (the
    one capability match, `fsla_devtools.needs.unmet`), and it is the card the need set names, if one."""
    props = platform.get("properties")
    if props is None:
        arch, asked, named = platform.get("arch"), list(platform.get("grants", [])), platform.get("card")
    else:
        arch, named = props.get(ARCH_PROPERTY), props.get(CARD_PROPERTY)
        asked = [g for g in platforms.GRANTS if props.get(g) == GRANTED]
    if arch != card["arch"]:
        return f"its card ({card['device']['name']}) is {card['arch'] or 'of no architecture of the vocabulary'}, the " \
               f"step needs {arch}"
    lacking = needs.unmet(asked, card["grants"])
    if lacking:
        return f"its card offers no {', '.join(lacking)} (it grants {', '.join(card['grants']) or 'nothing'})"
    if named and named != card["card"]:
        return f"the step names the card {named}, and this one is {card['card']}"
    return None


def desk_platforms(router: dict, cards: list[dict] | None = None, gpu_platforms: list[dict] | None = None) -> list[dict]:
    """THE NEED SETS THE DESK'S CARDS SERVE that no `router.gpu_platforms` entry declares (`desk_gpus`), each a platform
    of its own beside the declared ones, so a machine whose cards are the router's still has a platform for every device
    test: for each card kind (its architecture and grants) the shared need set (its architecture and its grants but
    `gpu_exclusive`, what needs it, `platforms.REQUIRES`, and a quiet host) and, where it grants `gpu_exclusive`, the
    exclusive one (every grant but a quiet host) -- one action at a time on the card, a step there taking the GPU lock
    exclusive -- and, where it grants `host_quiet`, the quiet one (every grant: the machine's quiet lock exclusive
    besides). A need set, never the desk's: named by its needs (`platforms.need_set`, `+` as `_`), served by any
    provider whose entry names it."""
    cards = desk_gpus(router) if cards is None else cards
    declared = config.machine("router.gpu_platforms") if gpu_platforms is None else gpu_platforms
    have = {(p["arch"], frozenset(p.get("grants", []))) for p in declared or []
            if not p.get("card") and not p.get("exec_properties")}
    names = {p["name"] for p in declared or []}
    out: list[dict] = []
    for card in cards:
        if not card["arch"]:
            continue
        exclusive = [g for g in card["grants"] if g == "gpu_exclusive" or platforms.REQUIRES.get(g) == "gpu_exclusive"]
        alone = [g for g in card["grants"] if g != platforms.QUIET]
        sets = [[g for g in alone if g not in exclusive]]
        if "gpu_exclusive" in card["grants"]:
            sets.append(alone)
        if platforms.QUIET in card["grants"]:
            sets.append(list(card["grants"]))
        for grants in sets:
            ordered = [g for g in platforms.GRANTS if g in grants]
            name = platforms.need_set([card["arch"], *ordered]).replace("+", "_")
            if (card["arch"], frozenset(ordered)) in have or name in names:
                continue
            have.add((card["arch"], frozenset(ordered)))
            names.add(name)
            out.append({"name": name, "arch": card["arch"], "backend": "executor", "grants": ordered,
                        "exec_properties": {}})
    return out


def gpu_platforms_of(router: dict | None) -> list[dict]:
    """Every GPU platform Bazel registers under `router`: the desk's cards' need sets the declared ones lack
    (`desk_platforms`), then the declared ones (`router.gpu_platforms`) -- the desk's first, so a test whose needs a desk
    card serves (`gpu_device`) resolves onto the card at 0, never onto a provider's box Bazel would ask to be started."""
    declared = list(config.machine("router.gpu_platforms") or [])
    return (desk_platforms(router) if router else []) + declared


def desk_served(router: dict) -> dict[str, list[dict]]:
    """Each GPU platform (`gpu_platforms_of`) a desk card serves (`card_serves`), to those cards (`desk_gpus`' entries)
    -- but a BuildBuddy pool's, which is its pool's alone."""
    cards = desk_gpus(router)
    if not cards:
        return {}
    pools = {p for e in router["executors"] if kind_of(e) == "buildbuddy" for p in e["platforms"]}
    out: dict[str, list[dict]] = {}
    for p in gpu_platforms_of(router):
        if p["name"] in pools:
            continue
        serving = [c for c in cards if card_serves(c, p) is None]
        if serving:
            out[p["name"]] = serving
    return out


def expanded(value: dict) -> dict:
    """A valid router value with its paths and key files' `~` expanded, its port and executors filled in."""
    def kind(entry: dict) -> dict:
        return {k: (str(Path(v).expanduser()) if k.endswith("key_file") else v) for k, v in entry.items()}

    cache = [{"name": t["name"], "buildbuddy": kind(t["buildbuddy"])} if "buildbuddy" in t
             else {"name": t["name"], "path": str(Path(t["path"]).expanduser()), "size_gb": t["size_gb"]}
             for t in value["cache"]]
    lists = ("platforms", "reads", "writes")
    executors = [{**{k: kind(v) for k, v in e.items() if k not in lists}, **{k: list(e[k]) for k in lists}}
                 for e in value.get("executors", [])]
    given = value["desk"]
    desk = {"reads": list(given["reads"]), "writes": list(given["writes"]),
            **({"platforms": list(given["platforms"]), "slots": given.get("slots", DESK_SLOTS),
                "work_gb": given.get("work_gb", DESK_WORK_GB), "sandbox": list(given.get("sandbox", DESK_SANDBOX)),
                **{k: given[k] for k in ("cpus", "memory_gb") if k in given}}
               if given.get("platforms") else {})}
    return {"cache": cache, "desk": desk, "executors": executors, "port": value.get("port", DEFAULT_PORT),
            "copy_mb_s": dict(value.get("copy_mb_s", {})), **({"devtools": value["devtools"]}
                                                               if value.get("devtools") else {})}


def mode() -> str:
    """The build path, `router.remote`: "router", the only one (Blake, 2026-11-29: one development path; the plain local
    path and the direct executor are gone), refused naming anything else."""
    path, where = config.machine("router.remote"), config.file("router")
    if path != "router":
        raise SystemExit(f"{where}: remote is \"router\", the one build path (the plain local path is gone: remove the "
                         f"key, and the default router is the desk's own workers alone), got {path!r}")
    return path


def settings() -> dict:
    """The router's settings (`router.router`, by default the local-only router)."""
    mode()
    return config.machine("router.router")


def endpoint(router: dict) -> str:
    """Where Bazel reaches the router: localhost, with no key (the router holds every key)."""
    return f"grpc://localhost:{router['port']}"


def tier(router: dict) -> dict | None:
    """The BuildBuddy cache tier's settings, or None."""
    return router["cache"][-1].get("buildbuddy")


def tier_name(router: dict) -> str | None:
    """The BuildBuddy cache tier's name, or None."""
    return router["cache"][-1]["name"] if tier(router) else None


def kind_of(entry: dict) -> str:
    """An executor entry's kind."""
    return next(k for k in KINDS if k in entry)


def buildbuddy(router: dict) -> dict | None:
    """The BuildBuddy executor entry's settings (the routes' default), or None."""
    return next((e["buildbuddy"] for e in router["executors"] if "buildbuddy" in e), None)


def executor() -> str | None:
    """The executor Bazel hands its actions to: the router's endpoint where it names an executor or the desk runs steps
    (the local-only default: the desk's worker), else None (a cache-only router)."""
    router = settings()
    return endpoint(router) if router["executors"] or desk_runs(router) else None


# -- the routes ------------------------------------------------------------------------------------------------------


def provider_platforms(router: dict | None = None) -> dict[str, list[str]]:
    """Each GPU platform the router places (provider entries serve it, or a desk card: `desk_served`), to their kinds in
    the config's order, the desk's ("desk") last (none off the router)."""
    if router is None:
        router = settings()
    out: dict[str, list[str]] = {}
    for e in router["executors"]:
        if kind_of(e) in PROVIDERS:
            for p in e["platforms"]:
                if p != HOST_PLATFORM:
                    out.setdefault(p, []).append(kind_of(e))
    for p in desk_served(router):
        out.setdefault(p, []).append(cache_reach.DESK)
    return out


def host_properties() -> dict[str, str]:
    """Bazel's host platform's exec properties as an executor sees them (`router.remote_exec_properties`), by default the
    action environment's image alone (the box image, `box_image`): a CPU action's key names its image's digest."""
    given = config.machine("router.remote_exec_properties")
    return dict(given) if given is not None else {"container-image": f"docker://{box_image()}"}


def host_image_refused(what: str) -> None:
    """Refuse `what` running Bazel's host platform's actions unless their image is the box image: a CPU action runs in
    `router.remote_exec_properties`' container-image on BuildBuddy, and in the box image on a box or the desk, so a
    result is one cache entry wherever it ran only where the two are one image."""
    image = host_properties().get("container-image", "")
    if image.removeprefix("docker://") != box_image():
        raise SystemExit(f"{what} runs the \"{HOST_PLATFORM}\" platform's actions in the box image {box_image()}, "
                         f"and router.remote_exec_properties' container-image is {image or 'unset'}: name the box image "
                         "there (docker://<image>@<digest>), so a CPU action's result is one wherever it runs")


def box_image() -> str:
    """The image every provider's box runs its actions in: the pinned devbox_base, by its digest."""
    base = pinned.read_pin("devbox_base")
    return f"{base['image']}@{base['digest']}"


def routing_properties(platform: dict) -> dict[str, str]:
    """THE ROUTING PROPERTIES every GPU platform carries beside its own exec properties: its architecture
    (`ARCH_PROPERTY`, where it has one) and each capability it grants (`GRANTED`); `fsla_devtools.graph.platforms`
    writes them into the platform, so every action on it carries them -- its pass's key -- and a provider's route
    takes it and only a box declaring them runs it."""
    return {**({ARCH_PROPERTY: platform["arch"]} if platform.get("arch") else {}),
            **dict.fromkeys(platform.get("grants", []), GRANTED),
            **({IMAGE_PROPERTY: platform["image"]} if platform.get("image") else {}),
            **({CARD_PROPERTY: platform["card"]} if platform.get("card") else {})}


def _match(props: dict[str, str]) -> dict[str, str]:
    """A route's match of a platform's properties: all but its consumable resources (a box holds a capacity of them)."""
    return {k: v for k, v in props.items() if k not in CONSUMABLE}


#: the boxes a provider entry runs at once where it names no `max_boxes`
MAX_BOXES = 1


def instance_name(kind: str, box_index: int) -> str:
    """A provider entry's box `box_index` (0 first): the kind itself, else `<kind>-<n>` (n from 2); its state's name."""
    return kind if box_index == 0 else f"{kind}-{box_index + 1}"


def kind_of_name(name: str) -> str:
    """The provider kind of a box's name (`instance_name`)."""
    return name.rsplit("-", 1)[0] if name.rsplit("-", 1)[-1].isdigit() else name


def providers(router: dict, gpu_platforms: list[dict] | None = None) -> list[dict]:
    """Each provider entry as the router serves it, in the entries' order: `kind`, `settings`, `platforms` (the
    `router.gpu_platforms` entries it serves, each with `properties`: its exec properties and the routing ones),
    `scheduler` (its simple scheduler's name), `worker_port` (its worker API's, on 127.0.0.1: what its boxes dial).
    Every provider's platform runs its actions in the box image (`box_image`, its `gpu_image`). Refused where a platform
    it names is not declared, where it names a card the entry's `card` is not, where a consumable resource is not a
    count, and where one route would take actions of another platform served by other schedulers, or of a pool's the
    default serves (two platforms of the same properties, or one's a subset of another's: a route matches by every
    property it lists). Two platforms of the same schedulers may differ by their resources alone (a shared and an
    exclusive platform of one box)."""
    declared = {p["name"]: p for p in (gpu_platforms_of(router) if gpu_platforms is None else gpu_platforms) or []}
    out = []
    for e in router["executors"]:
        kind = kind_of(e)
        if kind not in PROVIDERS:
            continue
        served = []
        cpu = HOST_PLATFORM in e["platforms"]
        if cpu:
            host_image_refused(f"the {kind} executor")
        for name in e["platforms"]:
            if name == HOST_PLATFORM:
                continue
            if name not in declared:
                raise SystemExit(f"the {kind} executor serves platform {name!r}, which router.gpu_platforms does not "
                                 "declare (docs/specs/router/gpu-routing.md#gpu-routing)")
            platform = declared[name]
            from fsla_devtools.graph import boxes

            withheld = sorted(set(platform.get("grants", [])) & set(boxes.withheld(kind)))
            if withheld:
                raise SystemExit(f"the {kind} executor serves platform {name!r}, which grants {withheld}: a {kind} box "
                                 "cannot offer it (docs/specs/router/gpu-boxes.md#gpu-boxes)")
            if platform.get("card") and e[kind].get("card") != platform["card"]:
                raise SystemExit(f"the {kind} executor serves platform {name!r}, whose card is {platform['card']!r}, "
                                 f"and its own card is {e[kind].get('card')!r}: name the card its boxes hold "
                                 "(its `card` setting)")
            props = {**platform.get("exec_properties", {}), **routing_properties({**platform, "image": box_image()})}
            counts = [k for k, v in props.items() if k in CONSUMABLE and not v.isdigit()]
            if counts:
                raise SystemExit(f"platform {name!r}: {counts} are consumable resources, each a count, got "
                                 f"{ {k: props[k] for k in counts} }")
            served.append({"name": name, "properties": props})
        #: UP TO `max_boxes` BOXES AT ONCE (T401): the entry is that many executors of one kind, each its own box --
        #: its state, tunnels and worker API port, its scheduler (the placer's candidates for each platform) -- the first
        #: named by the kind (its state file is the kind's, as before), the others `<kind>-2`, ...; they share the
        #: entry's settings, book and budget
        for box_index in range(int(e[kind].get("max_boxes", MAX_BOXES))):
            index = len(out)
            out.append({"kind": kind, "name": instance_name(kind, box_index),
                        "settings": {k: v for k, v in e[kind].items() if k != "sandbox"},
                        "sandbox": list(e[kind].get("sandbox", PROVIDER_SANDBOX[kind])), "platforms": served,
                        "scheduler": f"{kind.upper()}_{index}",
                        "worker_port": router["port"] + WORKER_PORT_OFFSET + index, "buildbuddy": direct(router, kind),
                        "reach": cache_reach.entry_reach(router, kind), "cpu": cpu,
                        "own_port": router["port"] + OWN_PORT_OFFSET + index})
    #: each provider's platform once, with every scheduler serving it (its placed route's candidates)
    every: dict[str, tuple[tuple[str, ...], dict]] = {}
    for e in out:
        for p in e["platforms"]:
            schedulers, props = every.get(p["name"], ((), p["properties"]))
            every[p["name"]] = ((*schedulers, e["scheduler"]), props)
    #: a platform no provider serves is the default's (a BuildBuddy pool), with its routing properties too: no route
    #: may take its actions either
    pools = {name: ((), {**p.get("exec_properties", {}), **routing_properties(p)})
             for name, p in declared.items() if name not in every}
    #: the routes go most specific first (`routes`), so a route takes another platform's actions only where its match
    #: is that platform's own (a larger match it holds is the other's route, tried before it)
    for name, (schedulers, props) in every.items():
        for other, (theirs_at, theirs) in {**every, **pools}.items():
            if other != name and theirs_at != schedulers and _match(props).items() <= theirs.items() \
                    and len(_match(props)) >= len(_match(theirs)):
                raise SystemExit(f"platform {name!r}'s route would take platform {other!r}'s actions too: its "
                                 f"properties {_match(props)} are all {other!r}'s; give one an exec property the other "
                                 "lacks")
    return out


#: EACH PROVIDER'S SANDBOX by default (amendment 6: `sandbox` in its entry): a box both features, as the desk; Modal
#: none (under its gVisor runtime neither holds: `box_modal.Provider.sandbox_holds`)
PROVIDER_SANDBOX = {"nebius": ["filesystem", "network"], "modal": []}


def direct(router: dict, kind: str) -> dict | None:
    """BuildBuddy itself as a provider's workers read it, read-only, `{"endpoint", "key_file"}` (the tier's
    `providers_key_file`), where the provider's entry reads the BuildBuddy tier (`cache_reach`); else None."""
    bb = tier(router)
    return {"endpoint": bb.get("endpoint", BUILDBUDDY), "key_file": bb["providers_key_file"]} \
        if bb and cache_reach.reads_buildbuddy(router, kind) else None


#: the desk executor's scheduler (`desk_runs`)
DESK_SCHEDULER = "DESK"


def placed(router: dict) -> list[dict]:
    """EVERY EXECUTOR THE ROUTER PLACES ON (Blake, 2026-11-29: every executor is a provider offering the platforms it
    runs), in the routes' tie order -- the desk where it runs steps (its one worker, 2026-12-02: its `cards`,
    `desk_gpus`, beside its CPU slots), BuildBuddy where it runs Bazel's host platform, then each provider (`providers`'
    entries): `kind` ("desk", "buildbuddy" or the provider's), `scheduler`, `cpu` (whether it runs Bazel's host
    platform's actions, CPU work) and `settings`; a provider's every `providers` field; the desk's `memory_mb` (its one
    part of the machine's memory budget, fsla_devtools.graph.build_limit.split: what the placer counts each step's
    memory need against, CPU and GPU steps alike)."""
    out: list[dict] = []
    if desk_runs(router):
        from fsla_devtools.graph import build_limit

        host_image_refused("the desk")
        parts = build_limit.split(router).workers
        out.append({"kind": "desk", "scheduler": DESK_SCHEDULER, "cpu": True, "settings": router["desk"],
                    "platforms": [], "cards": desk_gpus(router), "memory_mb": parts[build_limit.DESK]})
    for e in router["executors"]:
        if kind_of(e) == "buildbuddy" and HOST_PLATFORM in e["platforms"]:
            out.append({"kind": "buildbuddy", "scheduler": BUILDBUDDY_SCHEDULER, "cpu": True, "settings": e["buildbuddy"],
                        "platforms": []})
    return out + (providers(router) if router["executors"] else [])


def routes(router: dict) -> list[dict]:
    """The platform router's routes: one a need set the providers serve, PLACED (`place`) among the schedulers of every
    entry serving it, in the config's order, its match the platform's properties but the consumable ones (two platforms
    of one match and the same schedulers are one route), the most specific first -- the fork takes the first route
    whose every property an action carries, so a need set's actions go to its own route, never to one of a subset of
    its needs (an `sm_90a` route served by Modal never takes an `sm_90a+gpu_clock_lock` step); BuildBuddy is the
    default."""
    out: list[dict] = []
    served: dict[str, list[str]] = {}
    found: dict[str, dict] = {}
    for e in providers(router):
        for p in e["platforms"]:
            served.setdefault(p["name"], []).append(e["scheduler"])
            found[p["name"]] = _match(p["properties"])
    #: A NEED SET THE DESK'S CARDS ALONE SERVE (no provider names it): its route matches its properties as a provider's
    #: would (the box image its actions run in, under docker on the desk as on a box)
    for name in desk_served(router):
        if name not in served:
            platform = next(p for p in gpu_platforms_of(router) if p["name"] == name)
            served[name] = []
            found[name] = _match({**platform.get("exec_properties", {}),
                                  **routing_properties({**platform, "image": box_image()})})
    #: THE DESK, where it runs steps, IS EVERY GPU ROUTE'S FIRST CANDIDATE: its one worker holds every card, the
    #: placer refusing a step no card of it serves and naming why (`card_serves`) -- and A TEST'S XML SPAWN (T108's
    #: finding) runs on its test's platform and needs no GPU: CPU work the desk takes on any GPU route
    #: (fsla_devtools.graph.placement)
    desk = [DESK_SCHEDULER] if desk_runs(router) else []
    for name, schedulers in served.items():
        route = {"match": found[name], "place": [*desk, *schedulers]}
        if route not in out:
            out.append(route)
    #: THE CPU ROUTE: Bazel's host platform's actions placed among every executor running them, where more than one does
    #: or the one is not BuildBuddy (BuildBuddy alone is the default, unplaced as before; the desk alone, the local-only
    #: router's, takes them by this route)
    cpu = [e["scheduler"] for e in placed(router) if e["cpu"]]
    if len(cpu) > 1 or (cpu and cpu != [BUILDBUDDY_SCHEDULER]):
        match = host_properties()
        pools = {p["name"]: {**p.get("exec_properties", {}), **routing_properties(p)}
                 for p in gpu_platforms_of(router) if p["name"] not in served}
        taken = sorted(n for n, props in pools.items() if match.items() <= props.items())
        if taken:
            raise SystemExit(f"the CPU route's match {match} (router.remote_exec_properties) would take the actions of "
                             f"the pool platforms {taken}: give them an exec property it lacks")
        out.append({"match": match, "place": cpu})
    return sorted(out, key=lambda r: -len(r["match"]))


def worker_properties(provider: dict) -> dict[str, dict]:
    """A box's worker's `platform_properties` (NativeLink's worker config) for its provider (`providers`' entry): each
    property to the values its platforms carry, and each consumable resource to its capacity, the most any platform
    asks (an exclusive platform asking it all runs alone)."""
    values: dict[str, list[str]] = {}
    for p in provider["platforms"]:
        for k, v in p["properties"].items():
            if v not in values.setdefault(k, []):
                values[k].append(v)
    if provider.get("cpu"):
        #: a box running CPU work takes Bazel's host platform's actions too (their image is the box's: `placed`)
        for k, v in host_properties().items():
            if v not in values.setdefault(k, []):
                values[k].append(v)
    return {k: {"values": [str(max(int(v) for v in vs))] if k in CONSUMABLE else vs}
            for k, vs in sorted(values.items())}


def own_store(kind: str) -> str:
    """A provider's own tier as the router reaches it (`OWN_PORT_OFFSET`): read-only, behind its health state, down
    from the start (`start_down`) and joining while its box serves it."""
    return f"OWN_{kind.upper()}"


#: the desk executor's longest step, seconds (each step's own timeout enforced within it)
DESK_MAX_STEP_SECS = 6 * 3600


def desk_dir() -> Path:
    """The desk's folder: its seccomp profile and each worker's folder (`worker_folder`)."""
    return state_dir() / "desk"


def uploads() -> bool:
    """Whether a local build uploads its results: `router.remote_upload`, and never where the desk writes BuildBuddy's
    cache (its monthly transfer is bounded: only a forwarded action's own inputs cross, by the presence rule)."""
    router = settings()
    return config.machine("router.remote_upload") and not (router and tier_name(router) in router["desk"]["writes"])


#: NO LOCAL FALLBACK UNDER A ROUTER OF EXECUTORS (Blake, 2026-11-29: under the router the desk is one more provider, so a
#: BuildBuddy outage needs no Bazel fallback): a step the router refuses at dispatch -- no executor covers it, has budget,
#: is healthy -- fails naming why, never runs here outside the router's placement (Bazel 9.3.1 runs a fallen-back action
#: here whatever its platform: an H100 platform's test on this machine's card, its result under the H100's key; the lab,
#: fsla-scratch workflows/c7074ef4/cold-inputs-progress.md); BuildBuddy down, its CPU work goes to the desk executor by
#: the CPU route's health (`desk_runs`). A user rc may set `--remote_local_fallback` (a BuildBuddy rc does), so it is
#: unset, written after the user rc
NO_FALLBACK = "--noremote_local_fallback"


def rc_lines() -> list[str]:
    """The machine rc's lines for the router's cache, and no local fallback where it serves executors (`NO_FALLBACK`;
    the executor's own lines are the front door's, `executor`)."""
    router = settings()
    return [f"common --remote_cache={endpoint(router)}", *([f"build {NO_FALLBACK}"] if executor() else [])]


# -- NativeLink's config ---------------------------------------------------------------------------------------------


def _key(path: str) -> str:
    """A key's place in the config: the key file's path, filled by the supervisor alone (`filled`)."""
    return f"@@KEY:{path}@@"


def _endpoint(address: str) -> dict:
    return {"address": address, **({"tls_config": {"use_native_roots": True}} if address.startswith("grpcs://") else {})}


def nativelink_config(router: dict) -> dict:
    """NativeLink's config for the router, its keys' places holding their files' paths.

    THE STORES, every chain from the reach table (fsla_devtools.graph.cache_reach): each shared tier a store behind its
    health state (`cache_reach.tier_store`: a filesystem store a tier of this machine, BuildBuddy's grpc CAS with the
    router's key), the AC's local tier on the slowest of them (`LOCAL_AC`) and BuildBuddy's AC behind a completeness
    check (`BUILDBUDDY_AC`: a bare grpc AC store answers no size and fails every fill); Bazel's CAS and AC are the
    desk's entry's chains (`cache_reach.router_chain`), each provider's boxes' server its own entry's, and the presence
    rule's source every shared tier (`cache_reach.SOURCE`). The schedulers (THE ROUTES, the module docstring; the fork's
    proof, nativelink-fork/proof/router-gpu.json5): the instance's is `ROUTER`, the platform router, its routes the
    providers' platforms (`routes`), its default the BuildBuddy entry's grpc scheduler, holding its own key header
    (`header_files`: the entry's key file, read by NativeLink; nothing of Bazel's forwarded), where there is one, and its
    `reach` THE PRESENCE RULE (`cache_reach.presence`); each provider a
    simple scheduler (its properties exact, its resources minimum) and its boxes' server on 127.0.0.1: the worker API,
    its entry's CAS and the local AC."""
    t = cache_reach.table(router)
    local = [x for x in router["cache"] if "path" in x]
    stores: list[dict] = []
    for i, x in enumerate(local):
        gb = x["size_gb"] - (AC_GB if i == len(local) - 1 else 0)
        stores.append({"name": cache_reach.tier_store(x["name"]), **cache_reach.health(x["name"], {"filesystem": {
            "content_path": f"{x['path']}/cas", "temp_path": f"{x['path']}/tmp-cas",
            "eviction_policy": {"max_bytes": gb * GIB}}})})
    slowest = local[-1]
    stores.append({"name": LOCAL_AC, **cache_reach.health(f"{slowest['name']} ac", {"filesystem": {
        "content_path": f"{slowest['path']}/ac", "temp_path": f"{slowest['path']}/tmp-ac",
        "eviction_policy": {"max_bytes": AC_GB * GIB}}})})
    bb, bb_name = tier(router), tier_name(router)
    if bb:
        address, headers = bb.get("endpoint", BUILDBUDDY), {HEADER: _key(bb["key_file"])}
        grpc = {"instance_name": "", "endpoints": [_endpoint(address)], "headers": headers}
        stores.append({"name": cache_reach.tier_store(bb_name),
                       **cache_reach.health(bb_name, {"grpc": {**grpc, "store_type": "cas"}})})
        stores.append({"name": BUILDBUDDY_AC, **cache_reach.health(f"{bb_name} ac", {"completeness_checking": {
            "backend": {"grpc": {**grpc, "store_type": "ac"}},
            "cas_store": {"ref_store": {"name": cache_reach.tier_store(bb_name)}}}})})
    boxes = providers(router) if router["executors"] else []
    #: EVERY LIVE COPY, OWN TIERS TOO (T114's open finding, ruled by the presence rule): a provider's box's own disk,
    #: reached through its box while it is up, and the desk executor's working store, each read-only and last -- an
    #: output whose every tier of this machine was down when it was written is served from where it was made
    own = [own_store(b["name"]) for b in boxes]
    for b in boxes:
        stores.append({"name": own_store(b["name"]), **cache_reach.health(f"{b['name']} own", {"grpc": {
            "instance_name": "", "endpoints": [{"address": f"grpc://127.0.0.1:{b['own_port']}"}], "store_type": "cas"}},
            start_down=True)})
    #: each desk worker's own disk, served by its worker through its relay (`desk_workers`), joining once it is up
    desks = desk_workers(router)
    for w in desks:
        stores.append({"name": w["store"], **cache_reach.health(f"desk {w['name']} own", {"grpc": {
            "instance_name": "", "endpoints": [{"address": f"grpc://127.0.0.1:{w['own_port']}"}], "store_type": "cas"}},
            start_down=True)})
    own[:0] = [w["store"] for w in desks]
    stores.append({"name": cache_reach.SOURCE, **cache_reach.source(router, own)})
    desk = t["entries"][cache_reach.DESK]
    #: Bazel's CAS reads the desk's tiers and the boxes' own disks; the desk's worker's own disk is a live copy the
    #: presence rule reads (its source) and never what Bazel is told is present, so a blob a worker's disk alone holds
    #: is one Bazel uploads again or the router copies from that disk (`desks`)
    stores.append({"name": "CAS", **cache_reach.router_chain(router, cache_reach.DESK,
                                                            [o for o in own if o not in {w["store"] for w in desks}])})
    #: Bazel's AC: the local tier where the desk reads a tier of this machine, BuildBuddy's where it reads BuildBuddy
    ac_tiers = []
    if any(t["tiers"].get(n, {}).get("kind") == cache_reach.LOCAL for n in desk["reads"]):
        ac_tiers.append(({"ref_store": {"name": LOCAL_AC}},
                         any(t["tiers"].get(n, {}).get("kind") == cache_reach.LOCAL for n in desk["writes"]), True))
    if bb and bb_name in desk["reads"]:
        ac_tiers.append(({"ref_store": {"name": BUILDBUDDY_AC}}, bb_name in desk["writes"], False))
    stores.append({"name": "AC", **cache_reach.chain(ac_tiers)})
    #: one served CAS a provider kind, whatever the boxes (`max_boxes`) of its entry
    for box in {b["kind"]: b for b in reversed(boxes)}.values():
        stores.append({"name": served_cas(box["kind"]), **cache_reach.router_chain(router, box["kind"])})
    services: dict[str, Any] = {"cas": [{"instance_name": "", "cas_store": "CAS"}],
                                "ac": [{"instance_name": "", "ac_store": "AC"}],
                                "bytestream": [{"instance_name": "", "cas_store": "CAS"}],
                                "capabilities": [{"instance_name": ""}], "health": {}}
    out: dict[str, Any] = {"stores": stores}
    servers = [{"name": "bazel", "listener": {"http": {"socket_address": f"127.0.0.1:{router['port']}"}},
                "services": services}]
    if router["executors"] or desk_runs(router):
        bb = buildbuddy(router)
        placed = routes(router)
        schedulers = {**({"buildbuddy": BUILDBUDDY_SCHEDULER} if bb else {}),
                      **({cache_reach.DESK: DESK_SCHEDULER} if desk_runs(router) else {}),
                      **{box["kind"]: box["scheduler"] for box in reversed(boxes)}}
        reach = cache_reach.presence(router, schedulers)
        #: a provider entry's every box reads and copies as its entry does (`max_boxes`)
        by_kind = {box["kind"]: box["scheduler"] for box in reversed(boxes)}
        for box in boxes:
            if box["scheduler"] in by_kind.values() or by_kind[box["kind"]] not in reach["children"]:
                continue
            reach["children"][box["scheduler"]] = reach["children"][by_kind[box["kind"]]]
        out["schedulers"] = [{"name": ROUTER, "platform_router": {
            "routes": placed, **({"default_scheduler": BUILDBUDDY_SCHEDULER} if bb else {}),
            "child_timeout_s": CHILD_TIMEOUT_SECS, "reach": reach,
            **({"placer": {"socket": str(placer_socket()), "max_retries": placement.MAX_RETRIES,
                           "timeout_s": placement.PLACE_ANSWER_SECS,
                           "headers": list(placement.HEADERS)}} if placed else {})}}]
        if bb:
            out["schedulers"].append({"name": BUILDBUDDY_SCHEDULER, "grpc": {
                "endpoint": _endpoint(bb.get("endpoint", BUILDBUDDY)), "header_files": {HEADER: bb["key_file"]}}})
        for box in boxes:
            box_cas = served_cas(box["kind"])
            keys = {k for p in box["platforms"] for k in p["properties"]}
            host = dict.fromkeys(host_properties(), "ignore") if box.get("cpu") else {}
            out["schedulers"].append({"name": box["scheduler"], "simple": {"supported_platform_properties": {
                **host, **{k: "minimum" if k in CONSUMABLE else "exact" for k in sorted(keys)}, TIMEOUT: "ignore",
                CLOCK_MHZ: "ignore", MEMORY: "ignore", AFFINITY: "ignore"},
                **PROVIDER_RETRIES, "no_worker_action_timeout_s": NO_WORKER_SECS,
                "client_action_timeout_s": CLIENT_GONE_SECS}})
            servers.append({"name": f"worker_api_{box['scheduler'].lower()}",
                            "listener": upload_listener(f"127.0.0.1:{box['worker_port']}"),
                            "services": {"worker_api": {"scheduler": box["scheduler"]},
                                         "cas": [{"instance_name": "", "cas_store": box_cas}],
                                         "ac": [{"instance_name": "", "ac_store": LOCAL_AC}],
                                         "bytestream": [{"instance_name": "", "cas_store": box_cas}],
                                         "capabilities": [{"instance_name": ""}]}})
        if desk_runs(router):
            _desk_executor(router, out, servers, boxes)
        services["execution"] = [{"instance_name": "", "cas_store": "CAS", "scheduler": ROUTER}]
        services["capabilities"] = [{"instance_name": "", "remote_execution": {"scheduler": ROUTER}}]
    out["servers"] = servers
    return out


def _desk_executor(router: dict, out: dict, servers: list[dict], boxes: list[dict]) -> None:
    """THE DESK'S ONE WORKER in the router's config (`desk_runs`, `desk_workers`): its scheduler (every property an
    action may carry ignored: the placer sends it CPU work -- a host platform's action, a GPU test's XML spawn -- and the
    GPU steps a card of it serves, `card_serves`) and its server on 127.0.0.1 -- the worker API, the desk's CAS (its
    reach's chain), the router's AC -- which its worker, NativeLink in its container (fsla_devtools.graph.worker), dials
    through its relays."""
    keys = set(host_properties()) | {TIMEOUT, CLOCK_MHZ, QUIET, MEMORY, AFFINITY}
    for box in boxes:
        for p in box["platforms"]:
            keys |= set(p["properties"])
    for p in gpu_platforms_of(router):
        keys |= {*p.get("exec_properties", {}), *routing_properties({**p, "image": box_image()})}
    keys |= {SLOTS, *platforms.GRANTS}
    for w in desk_workers(router):
        out["schedulers"].append({"name": w["scheduler"], "simple": {
            "supported_platform_properties": dict.fromkeys(sorted(keys), "ignore"), **PROVIDER_RETRIES,
            "no_worker_action_timeout_s": NO_WORKER_SECS, "client_action_timeout_s": CLIENT_GONE_SECS}})
        servers.append({"name": f"worker_api_{w['scheduler'].lower()}",
                        "listener": {"http": {"socket_address": f"127.0.0.1:{w['worker_port']}"}},
                        "services": {"worker_api": {"scheduler": w["scheduler"]},
                                     "cas": [{"instance_name": "", "cas_store": "CAS"}],
                                     "ac": [{"instance_name": "", "ac_store": "AC"}],
                                     "bytestream": [{"instance_name": "", "cas_store": "CAS"}],
                                     "capabilities": [{"instance_name": ""}]}})


#: A QUIET HOST, a need (fsla_devtools.graph.platforms.QUIET): its exec property, by which the placer drains the executor
#: for the step and holds it full while it runs -- a desk card's, the whole desk -- and its worker's entrypoint holds
#: the machine's quiet lock exclusive (fsla_devtools.graph.worker)
QUIET = platforms.QUIET


#: AN EXECUTOR NEVER OVERRIDES THE IMAGE'S USER (T52, 2026-11-29): a worker and its actions run as the user the image
#: names -- the pinned devbox_base names none, so root -- in one container, here as on a box and on BuildBuddy, never
#: `--user`: the image's own user is part of the action's environment, and the image's digest, in every action's key
#: (`container-image`), carries it. Nothing hands an action's files back: the worker that wrote them removes them.

#: THE DESK'S ONE WORKER (Blake, 2026-11-29: the desk's workers out of the router's process; 2026-12-02: the desk runs
#: one worker -- all its cores, one memory part, every card offered): NativeLink's worker in one long-lived container of
#: the one image (fsla_devtools.graph.worker), supervised by the router's supervisor (`serve`), which restarts it where
#: it ended. It serves its own disk to the router at the router's port plus this (`OWN_DESK`, a live copy)
DESK_OWN_OFFSET = 60
#: the most cards a desk lists (the router once kept a port a card; its port range keeps the room)
MAX_CARDS = 16
#: the desk's one worker's name (its container `fsla-worker-<port>-desk`, its part of the machine's memory budget:
#: fsla_devtools.graph.build_limit.DESK), and the names of the workers before it (a CPU worker, one a card), whose
#: containers its supervisor removes where an older router left them
DESK_WORKER = "desk"
OLD_DESK_WORKERS = ("cpu", *(f"gpu{i}" for i in range(MAX_CARDS)))
#: THE DESK'S SANDBOX (amendment 6): linux-sandbox's mount namespace and its own network namespace, unless it names its own
DESK_SANDBOX = ["filesystem", "network"]
#: where a worker's container sees its state (its disk, work and relays' sockets)
WORKER_STATE = "/var/lib/fsla-worker"


def desk_workers(router: dict) -> list[dict]:
    """THE DESK'S ONE WORKER where the desk runs steps (Blake, 2026-12-02: all its cores, one memory part, every card
    offered; none where it runs no steps): `name`, `scheduler` (`DESK_SCHEDULER`), `worker_port` (its server's),
    `own_port` (its own disk as the router reaches it), `cards` (`desk_gpus`: every card, each a step's to hold by its
    GPU lock), `gpu` (its cards' uuids, comma-joined, docker's `--gpus device=`; None without one), `slots` (its CPU
    actions at once, the desk's), `gpu_slots` (each card's GPU-lock shared holders, summed), `inflight` (its actions at
    once, NativeLink's: the CPU slots and every card's), `cpus` (the desk's, else every core of the machine), `memory_mb`
    and `memory_gb` (its container's limit: its one part of the machine's memory budget,
    fsla_devtools.graph.build_limit.split), `sandbox` (the desk's features), `container` and `store`."""
    if not desk_runs(router):
        return []
    from fsla_devtools.graph import build_limit

    desk, port = router["desk"], router["port"]
    part = build_limit.split(router).workers[build_limit.DESK]
    cards = desk_gpus(router)
    gpu_slots = sum(c["slots"] for c in cards)
    return [{"name": DESK_WORKER, "scheduler": DESK_SCHEDULER, "worker_port": port + DESK_PORT_OFFSET,
             "own_port": port + DESK_OWN_OFFSET, "cards": cards, "gpu": ",".join(c["uuid"] for c in cards) or None,
             "slots": desk["slots"], "gpu_slots": gpu_slots, "inflight": desk["slots"] + gpu_slots,
             "cpus": desk.get("cpus") or os.cpu_count() or desk["slots"], "memory_mb": part, "memory_gb": part / 1024,
             "sandbox": list(desk.get("sandbox", DESK_SANDBOX)), "container": f"fsla-worker-{port}-{DESK_WORKER}",
             "store": "OWN_DESK"}]


def desk_worker_config(router: dict, w: dict) -> dict:
    """A desk worker's NativeLink config, in its container: its own disk first and the router's CAS behind it (the
    desk's reach, served on its worker API's port), its results to the router's AC, each action through the one
    entrypoint (fsla_devtools.graph.worker.ACTION), its own disk served read-only to the router (`own_port`)."""
    from fsla_devtools.graph import boxes as box_kinds
    from fsla_devtools.graph import worker

    grpc = {"instance_name": "", "endpoints": [{"address": f"grpc://127.0.0.1:{w['worker_port']}"}],
            "connections_per_endpoint": 4}
    return {
        "stores": [
            {"name": "WORKER_DISK", "filesystem": {"content_path": f"{WORKER_STATE}/cas",
                                                   "temp_path": f"{WORKER_STATE}/tmp-cas",
                                                   "eviction_policy": {"max_bytes": router["desk"]["work_gb"] * GIB}}},
            {"name": "ROUTER_CAS", "grpc": {**grpc, "store_type": "cas"}},
            {"name": "ROUTER_AC", "grpc": {**grpc, "store_type": "ac"}},
            {"name": "WORKER_CAS", "fast_slow": {"fast": {"ref_store": {"name": "WORKER_DISK"}},
                                                 "slow": {"ref_store": {"name": "ROUTER_CAS"}}}},
        ],
        "workers": [{"local": {
            "name": f"desk-{w['name']}-",
            "worker_api_endpoint": {"uri": f"grpc://127.0.0.1:{w['worker_port']}"},
            "cas_fast_slow_store": "WORKER_CAS",
            "upload_action_result": {"ac_store": "ROUTER_AC"},
            "work_directory": f"{WORKER_STATE}/work",
            #: the venv laid out once per digest: half the CAS's bound again, on the same disk (worker.directory_cache)
            "directory_cache": worker.directory_cache(WORKER_STATE, max(1, router["desk"]["work_gb"] // 2)),
            "entrypoint": f"{worker.LAYER}/bin/fsla-action",
            "max_action_timeout_s": DESK_MAX_STEP_SECS,
            "max_inflight_tasks": w["inflight"],
            "additional_environment": {**box_kinds.STEP_ENV, **worker.NEEDS_ENV},
            "platform_properties": {},
        }}],
        "servers": [{"name": "own", "listener": {"http": {"socket_address": f"127.0.0.1:{worker.OWN_PORT}"}},
                     "services": {"cas": [{"instance_name": "", "cas_store": "WORKER_DISK"}],
                                  "bytestream": [{"instance_name": "", "cas_store": "WORKER_DISK"}],
                                  "capabilities": [{"instance_name": ""}]}}],
    }


def card_text(card: dict) -> str:
    """A desk card as the machine check names it: its model, its index and its GPU lock's shared holders."""
    return f"{card['card']} #{card['index']} ({card['slots']} GPU slots)"


def worker_folder(w: dict) -> Path:
    """A desk worker's folder: its state (mounted as `WORKER_STATE`) and its settings (`etc`, mounted read-only)."""
    return desk_dir() / "workers" / w["name"]


def worker_spec(router: dict, w: dict, image: str):
    """A desk worker's container (fsla_devtools.graph.container.Spec)."""
    from fsla_devtools.graph import container, worker

    folder, agent_dir = worker_folder(w), str(config.machine("agent.agent_dir"))
    return container.Spec(
        name=w["container"], image=image,
        command=[f"{worker.LAYER}/bin/fsla-worker", "run", "--nativelink", f"{worker.LAYER}/bin/nativelink",
                 f"{worker.ETC}/worker.json", f"{worker.ETC}/relays.json"],
        mounts=[(str(folder / "state"), WORKER_STATE, False), (str(folder / "etc"), worker.ETC, True),
                (agent_dir, agent_dir, True)],
        gpu=w["gpu"], cpus=w["cpus"], memory_gb=w["memory_gb"], seccomp=str(desk_dir() / "seccomp.json"),
        ipc_host=bool(w["cards"]))


def write_desk(router: dict) -> None:
    """The desk's folder and each worker's: its state, its NativeLink config, its entrypoint's settings
    (fsla_devtools.graph.worker.action_env) and its relays, the container's side and this machine's."""
    from fsla_devtools.graph import box_sandbox, worker

    folder = desk_dir()
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "seccomp.json").write_text(box_sandbox.seccomp_text())
    agent_dir = str(config.machine("agent.agent_dir"))
    for w in desk_workers(router):
        root = worker_folder(w)
        for sub in ("state/cas", "state/tmp-cas", "state/work", "state/sock", "etc"):
            (root / sub).mkdir(parents=True, exist_ok=True)
        files = {
            "etc/worker.json": json.dumps(desk_worker_config(router, w), indent=1, sort_keys=True) + "\n",
            "etc/action.env": worker.action_env(f"{WORKER_STATE}/work", w["sandbox"], agent_dir, None,
                                                max([c["slots"] for c in w["cards"]], default=1),
                                                name="the desk's worker", memory_mb=w["memory_mb"],
                                                slots=w["inflight"], cards=w["cards"]),
            "etc/relays.json": worker.relays(f"{WORKER_STATE}/sock", [w["worker_port"]], {worker.OWN_PORT: w["own_port"]},
                                             agent_dir),
            "host-relays.json": worker.relays(str(root / "state" / "sock"), [w["worker_port"]],
                                              {worker.OWN_PORT: w["own_port"]}),
        }
        for name, text in files.items():
            path = root / name
            if not path.is_file() or path.read_text() != text:
                path.write_text(text)


def served_cas(kind: str) -> str:
    """The CAS a provider's boxes' server serves: its entry's tiers of this machine (`cache_reach.router_chain`)."""
    return f"CAS_{kind.upper()}"


def key_files(router: dict, boxes: bool = True) -> list[tuple[str, str]]:
    """Every key file the router's settings name, `(what, path)`; the providers' (their own credentials, which a rent
    reads and the router never does) only with `boxes`."""
    out = [(f"cache tier {i} (buildbuddy)", t["buildbuddy"]["key_file"]) for i, t in enumerate(router["cache"])
           if "buildbuddy" in t]
    out += [(f"cache tier {i} (buildbuddy, the providers' read-only key)", t["buildbuddy"]["providers_key_file"])
            for i, t in enumerate(router["cache"]) if boxes and "providers_key_file" in t.get("buildbuddy", {})]
    for i, e in enumerate(router["executors"]):
        kind = kind_of(e)
        if boxes or kind not in PROVIDERS:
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


def _problems(router: dict, boxes: bool = True) -> list[tuple[bool, str, str]]:
    """The rows of the tiers and the key files (the providers' with `boxes`: a start needs none of theirs)."""
    rows = []
    for t in router["cache"]:
        if "path" not in t:
            continue
        path = Path(t["path"])
        ok = path.is_dir() and os.access(path, os.W_OK)
        rows.append((ok, f"cache tier {path} ({t['size_gb']} GiB)" + ("" if ok else ": not a writable directory -- not "
                     "made or not mounted; the router never makes it"), "" if ok else f"mount its disk, or mkdir -p {path}"))
    rows += [key_file_row(what, path) for what, path in key_files(router, boxes)]
    return rows


def checks() -> list[tuple[bool, str, str]]:
    """The machine check's rows (`(ok, what, fix)`, fsla's `bazel run //:check`): the build path, each tier's directory,
    each key file by existence and mode, the executors and their routes against the machine's platforms, the desk's
    workers, the pinned release and whether NativeLink runs."""
    where = config.file("router")
    try:
        mode()
    except SystemExit as refused:
        return [(False, f"router.remote: {refused}", f"edit {where}")]
    router = settings()
    rows = [(True, f"build path \"router\": NativeLink at {endpoint(router)}", "")]
    rows += _problems(router)
    workers = desk_workers(router)
    rows.append((True, "the desk's worker: " + ("; ".join(
        f"{w['container']} (sandbox {w['sandbox'] or 'none'}, {w['cpus']} cores, {w['memory_mb']} MB, {w['slots']} CPU "
        f"slots, cards: {', '.join(card_text(c) for c in w['cards']) or 'none'})" for w in workers) or "none"), ""))
    if not router["executors"]:
        rows.append((True, "executors: none but the desk's" if workers else "executors: none (a cache-only router)",
                     ""))
    else:
        try:
            boxes = providers(router)
            rows.append((True, "executors: " + "; ".join(
                [*(["buildbuddy (the default)"] if buildbuddy(router) else []),
                 *(f"{b['kind']} ({', '.join(p['name'] for p in b['platforms'])}; its workers at 127.0.0.1:"
                   f"{b['worker_port']})" for b in boxes)]), ""))
        except SystemExit as refused:
            rows.append((False, f"executors: {refused}", f"edit {where}'s router or its gpu_platforms"))
    known = {HOST_PLATFORM, *(p["name"] for p in config.machine("router.gpu_platforms") or [])}
    for i, e in enumerate(router["executors"]):
        unknown = [p for p in e["platforms"] if p not in known]
        if unknown:
            rows.append((False, f"executor {i} serves platforms {unknown} this machine does not declare",
                         f"name \"{HOST_PLATFORM}\" or a router.gpu_platforms entry"))
    binary = pinned.installed(PIN)
    want = pinned.read_pin(PIN)["version_string"]
    rows.append((pinned.version(PIN, str(binary)) == want, f"NativeLink {pinned.read_pin(PIN)['version']} ({want}) "
                 f"installed: {binary}",
                 "a command through the front door installs it (or `bazel --router start`)"))
    state = _state()
    rows.append((True, f"NativeLink {'runs, pid ' + str(state['nativelink']) if state else 'is stopped'}", ""))
    return rows


# -- the lifecycle ---------------------------------------------------------------------------------------------------


def state_dir() -> Path:
    return Path(config.machine("machine.build_cache")) / "router"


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


def placer_socket() -> Path:
    """The placer's socket (fsla_devtools.graph.placement), in the router's state directory."""
    return placement.socket_path(state_dir())


def listener(port: int, proc: Path = Path("/proc")) -> int | None:
    """The process listening on 127.0.0.1:`port` (or every address), by its socket's inode in `/proc/net/tcp` and the
    process holding that inode, or None where no listener is found."""
    want = f"{port:04X}"
    inodes = set()
    for table in ("net/tcp", "net/tcp6"):
        try:
            lines = (proc / table).read_text().splitlines()[1:]
        except OSError:
            continue
        for line in lines:
            parts = line.split()
            if len(parts) > 9 and parts[3] == "0A" and parts[1].rsplit(":", 1)[1] == want and parts[1].split(":")[0] in (
                    "0100007F", "00000000", "00000000000000000000000000000000",
                    "0000000000000000FFFF00000100007F", "00000000000000000000000001000000"):
                inodes.add(parts[9])
    if not inodes:
        return None
    for fd_dir in proc.glob("[0-9]*/fd"):
        try:
            for fd in fd_dir.iterdir():
                target = os.readlink(fd)
                if target.startswith("socket:[") and target[8:-1] in inodes:
                    return int(fd_dir.parent.name)
        except OSError:
            continue
    return None


def _holder(pid: int | None) -> str:
    if pid is None:
        return "a process this user cannot see"
    try:
        command = Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace").strip()
    except OSError:
        command = "?"
    return f"pid {pid} ({command[:200]})"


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


def drain(folder: Path, bound: float | None = None, poll: float = 2.0) -> int:
    """THE DRAIN BEFORE A RESTART (T315; the desk worker's restart is this one: it stops with the router): the router
    stops admitting new steps (the placer holds their `place`) and waits until the steps placed and not ended have
    ended, at most `bound` seconds (`placement.DRAIN_SECS`, 10 minutes), each stage logged to stderr and
    `FOLDER/drain.log`; then the caller restarts. Where no placer answers the drain (a router older than it, or no
    placed route) there is nothing to wait on and it says so. Returns the steps still in flight when it gave up (0: drained).
    The router is restarted either way: a bound is a cap, never a hold. Steps no placer places (BuildBuddy's default
    route) are not counted."""
    bound = placement.DRAIN_SECS if bound is None else bound

    def say(text: str) -> None:
        line = f"router: drain: {text}"
        print(line, file=sys.stderr)
        with contextlib.suppress(OSError), open(folder / "drain.log", "a") as log:
            log.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} {text}\n")

    answer = placement.ask(folder, {"op": "drain", "on": True})
    if "in_flight" not in answer:
        say(f"no placer drains ({answer.get('refused', answer)}): restarting at once")
        return 0
    began = time.time()
    left = answer["in_flight"]
    if left:
        say(f"no new step admitted; waiting for {left} in flight to end (at most {bound:.0f} s)")
    said = began
    while left and time.time() - began < bound:
        time.sleep(poll)
        answer = placement.ask(folder, {"op": "drain", "on": True})
        if "in_flight" not in answer:
            break
        left = answer["in_flight"]
        if time.time() - said >= 30:
            said = time.time()
            say(f"{left} still in flight after {said - began:.0f} s")
    if left:
        say(f"bound reached after {time.time() - began:.0f} s with {left} still in flight: restarting")
    else:
        say(f"drained after {time.time() - began:.0f} s: restarting")
    return left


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
    bad = [(what, fix) for ok, what, fix in _problems(router, boxes=False) if not ok]
    if bad:
        raise SystemExit("the router cannot start: " + "; ".join(f"{what} ({fix})" for what, fix in bad))


def owner_checkout(router: dict | None = None) -> Path | None:
    """The checkout of the router's owner (`machine.devtools`, `REMOTE`), fetched under the build cache on its first
    use by the stub's own `checkout`; None where the config names no owner or the owner's code is this process's."""
    from fsla_devtools import services

    tree = services.checkout()
    return None if tree is None or tree == services.ROOT else tree


#: THE ROUTER'S OWN CODE (T315): the files of the checkout the router runs from that a restart is for -- the router and
#: its worker, placer, platforms and box providers, the modules they import, and the pins they read. A change to any of
#: them restarts the router (`running_code`); a landing of docs, tests, rules or kernels, or of the front door alone, does not
ROUTER_CODE = (
    "fsla_devtools/__init__.py", "fsla_devtools/config.py", "fsla_devtools/needs.py", "fsla_devtools/pinned.py",
    "fsla_devtools/services.py", "fsla_devtools/agent", "fsla_devtools/locks",
    *(f"fsla_devtools/graph/{name}" for name in (
        "__init__.py", "router.py", "worker.py", "worker_program.py", "placement.py", "platforms.py", "cache_reach.py",
        "boxes.py", "boxlog.py", "boxpoll.py", "box_modal.py", "box_modal_sdk.py", "box_nebius.py", "box_sandbox.py",
        "box_seccomp_default.json", "build_limit.py", "container.py", "devices.py", "gpu.py", "warmup.py")),
    "pins/nativelink_pin.json", "pins/devbox_base_pin.json", "pins/linux_sandbox_pin.json")


def code_digest(root: Path, paths: tuple[str, ...] = ROUTER_CODE) -> str:
    """The digest of the router's own code (`ROUTER_CODE`) under the checkout `root`: each file's path and bytes, a
    folder's files (but a `__pycache__`) in path order; a path that is absent counts as absent."""
    h = hashlib.sha256()
    for name in paths:
        base = root / name
        files = sorted(p for p in base.rglob("*") if p.is_file() and "__pycache__" not in p.parts) \
            if base.is_dir() else ([base] if base.is_file() else [])
        for path in files:
            h.update(f"{path.relative_to(root)}\0".encode())
            h.update(hashlib.sha256(path.read_bytes()).digest())
    return h.hexdigest()


def running_code(router: dict) -> str:
    """What code a supervisor started here runs: the digest of THE ROUTER'S OWN CODE (`ROUTER_CODE`) in the checkout
    this process runs from -- the owner's, by `ensure`'s hand-on where `machine.devtools` names one -- so a moved
    owner pin that changes no router file leaves the running router alone, and one that changes a router file
    restarts it (T315; it was the owner's whole commit). Part of the restart digest."""
    from fsla_devtools.graph import front_door

    return code_digest(front_door.CHECKOUT)


def _stub():
    """This checkout's front door stub (`bazel/bazel`) as a module: its pin reader and its pinned checkouts."""
    import importlib.machinery
    import importlib.util

    from fsla_devtools.graph import front_door

    loader = importlib.machinery.SourceFileLoader("fsla_devtools_stub", str(front_door.CHECKOUT / "bazel" / "bazel"))
    stub = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(stub)
    return stub


def service_env(checkout: Path) -> dict[str, str]:
    """The environment of a process the router's code starts (the supervisor, the placer, a box's start, the minder, a
    front door's run of the owner's code): this one's, without a held lock's marker (the child takes no lock under this
    one's) and without THE HAND-OFF'S MARK (`OWNER_RUN`: one child's alone), its code `checkout`'s, on this machine
    config."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("FSLA_FILE_LOCK_HELD_") and k != OWNER_RUN}
    env.update({"PYTHONPATH": str(checkout), config.POINTER: str(config.directory())})
    return env


#: a front door's run of a module of the owner's checkout: its `sys.path[0]` is the owner's checkout, never the caller's
#: directory (`python -m` puts the directory first, and a devtools worktree's own package would shadow the owner's)
_OWNER_MAIN = ("import runpy, sys; sys.path[0] = sys.argv[1]; module = sys.argv[2]; sys.argv = [module, *sys.argv[3:]]; "
               "runpy.run_module(module, run_name='__main__', alter_sys=True)")


def as_owner(module: str, argv: list[str]) -> int | None:
    """THE OWNER RUNS THE ROUTER'S AND THE BOXES' CODE (T337): a front door's `bazel --router ...` or `bazel --gpu ...`
    run as `python MODULE ARGV` in the owner's checkout (`owner_checkout`), in the caller's directory, and its exit
    code; None where the config names no owner or the owner's code is this process's (the caller runs it itself)."""
    owner = owner_checkout()
    if owner is None:
        return None
    return subprocess.run([sys.executable, "-c", _OWNER_MAIN, str(owner), module, *argv], env=service_env(owner)).returncode


def _owner_commit() -> str | None:
    """The router's owner as the machine config names it now (`machine.devtools`, read again)."""
    from fsla_devtools import services

    config.reload()
    return services.pinned()


def speaks(state: dict | None) -> None:
    """Refuse a running router whose protocol (its state's `protocol`; one that predates the number speaks 1) is none
    of this front door's (`PROTOCOLS`), by name -- the one check between a front door and the router; their commits
    are never compared (T337)."""
    spoken = (state or {}).get("protocol", 1)
    if state is not None and spoken not in PROTOCOLS:
        raise SystemExit(f"the router speaks protocol {spoken} and this front door {list(PROTOCOLS)}: the workspace's "
                         f"fsla-devtools pin moves to a release that speaks {spoken}")


def ensure(router: dict | None = None) -> None:
    """The router running on this config, started where it is not (or restarted where its config or the code it
    runs changed); refused, before anything starts, where a tier's directory or a key file is missing. Where the config
    names the router's owner (`REMOTE`'s commit `machine.devtools`) and this is other code, the owner's checkout
    does all of it (`bazel --router start` there, on this machine config), and this front door then checks only the
    router's protocol (`speaks`): THE FRONT DOOR AND THE ROUTER ARE INDEPENDENT (T337) -- a front door at any commit
    starts the router by the owner's code, never its own, and never compares its commit to the owner's."""
    from fsla_devtools import services
    from fsla_devtools.locks import host

    #: THE HAND-OFF'S MARK, taken out as it is read: nothing this process starts inherits it
    asked = os.environ.pop(OWNER_RUN, None)
    if router is None:
        #: THE CONFIG AS IT IS NOW, never as the command found it at its start: a front door reaches here after its
        #: bundles, and a router owner switched meanwhile would hand the start to the old owner, which the new config
        #: refuses (2026-11-29, T71's hook during the switch to daa5279)
        config.reload()
        router = settings()
    owner = owner_checkout(router)
    if owner is not None:
        commit = services.pinned()
        if asked == commit:
            #: handed to this owner's checkout, and that checkout is not the code that runs: handing on would loop
            raise SystemExit(f"the router's owner's checkout ({owner}) is not the code the hand-off to it ran "
                             f"({__file__}): its checkout under the build cache is no fsla-devtools commit's own")
        #: an owner the config moved to after the hand-off to the one before is handed the start in turn: each hop is a
        #: machine config edit, so it ends
        env = {**service_env(owner), OWNER_RUN: commit}
        done = subprocess.run([sys.executable, "-m", "fsla_devtools.graph.router", "start"], env=env,
                              stdin=subprocess.DEVNULL, cwd=owner)
        if done.returncode:
            raise SystemExit(f"the router's owner (fsla-devtools {commit[:12]}, {owner}) did not start it "
                             f"(exit {done.returncode})")
        speaks(_state())
        return
    providers(router)
    routes(router)
    _refuse_unready(router)
    pinned.ensure(PIN)
    image = ""
    if desk_runs(router):
        from fsla_devtools.graph import worker

        image = worker.ensure_image()
        write_desk(router)
    text = json.dumps(nativelink_config(router), indent=2, sort_keys=True) + "\n"
    #: the desk's worker's image and settings, and the code the supervisor runs, are the router's too: a change restarts it
    desk = "".join(sorted(str(p) + p.read_text() for p in desk_dir().glob("workers/*/etc/*") if p.is_file())) \
        if image else ""
    code = running_code(router)
    digest = hashlib.sha256(f"{pinned.installed(PIN)}\n{text}\n{image}\n{desk}\n{code}".encode()).hexdigest()
    with host.file_lock(LOCK, label="router"):
        state = _state()
        if state and state.get("digest") == digest and healthy(state["port"]):
            return
        if state:
            print(f"router: restarting NativeLink (pid {state.get('nativelink')}): its config or the code it runs changed",
                  file=sys.stderr)
            drain(state_dir())
            _stop(state)
        _start(text, digest, router["port"], image)


def _start(text: str, digest: str, port: int, image: str = "") -> None:
    """Start the supervisor on `text` (the config, its keys' places unfilled) and wait for NativeLink's health."""
    from fsla_devtools.graph import front_door

    folder = state_dir()
    folder.mkdir(parents=True, exist_ok=True)
    unfilled = folder / "nativelink.json"
    unfilled.write_text(text)
    #: the held lock's marker is not the child's: it takes no lock of its own under this one
    env = service_env(front_door.CHECKOUT)
    #: THE ROUTER'S PROTECTION: under "machine" the supervisor, and every process it starts, in a scope of the
    #: router's slice, whose MemoryLow keeps NativeLink's memory and its stores' metadata from the builds' reclaim
    #: (fsla_devtools.graph.build_limit.in_router_slice; systemd-run execs the command, so the child is the supervisor)
    from fsla_devtools.graph import build_limit

    serve_cmd = [sys.executable, "-m", "fsla_devtools.graph.router", "serve", str(unfilled), digest, str(port), image]
    with open(folder / "supervisor.log", "ab") as log:
        child = subprocess.Popen(build_limit.in_router_slice(serve_cmd), stdin=subprocess.DEVNULL, stdout=log,
                                 stderr=log, env=env, cwd=folder, start_new_session=True)
    #: the supervisor gives its NativeLink up once it stalls (`StartWatch`); this waits for the supervisor, at most the cap
    deadline = time.time() + START_CAP_SECS + START_STALL_SECS
    began = time.time()
    say_at = began + 15
    while time.time() < deadline:
        if time.time() >= say_at:
            print(f"router: NativeLink is still starting ({time.time() - began:.0f} s: its stores read their files' "
                  "metadata first)", file=sys.stderr)
            say_at += 15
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
    refused = (folder / "refused").read_text().strip() if (folder / "refused").exists() else ""
    tail = "".join((folder / "nativelink.log").read_text(errors="replace").splitlines(True)[-15:]) \
        if (folder / "nativelink.log").exists() else ""
    raise SystemExit(f"the router did not start ({refused or f'NativeLink unhealthy at port {port}'}); "
                     f"{folder / 'supervisor.log'}, the end of {folder / 'nativelink.log'}:\n{tail}")


def _environment() -> dict[str, str]:
    """NativeLink's environment: no key, no setting of this config."""
    keep = ("PATH", "HOME", "SSL_CERT_FILE", "SSL_CERT_DIR", "TMPDIR")
    return {**{k: os.environ[k] for k in keep if k in os.environ}, "RUST_LOG": "info", "NO_COLOR": "1"}


#: how often the supervisor looks at each desk worker (its container and its relays), seconds
WATCH_SECS = 3


class DeskWorkers:
    """THE DESK'S WORKER UNDER THE SUPERVISOR (Blake, 2026-11-29: supervised by the router's supervisor with its own
    resource limit, a crash restarting it alone; 2026-12-02: the desk runs one worker): each worker's relays on this machine
    (fsla_devtools.graph.worker_program `host`, a process of its own) and its container (fsla_devtools.graph.container),
    started once NativeLink is healthy, looked at every `WATCH_SECS` and started again alone where either ended, and
    stopped with the router. The host agent's connection the supervisor holds keeps the agent the actions lock through
    up while the router runs."""

    def __init__(self, router: dict, image: str, log):
        from fsla_devtools.graph import container

        self.router, self.image, self.log = router, image, log
        self.runtime = container.runtime()
        self.workers = desk_workers(router)
        self.relays: dict[str, subprocess.Popen] = {}
        self.stopped = threading.Event()
        self.agent = None

    def _say(self, text: str) -> None:
        self.log(f"desk worker: {text}")

    def _relay(self, w: dict) -> None:
        from fsla_devtools.graph import worker_program

        old = self.relays.get(w["name"])
        if old is not None and old.poll() is None:
            old.terminate()
        with open(worker_folder(w) / "relay.log", "ab") as out:
            self.relays[w["name"]] = subprocess.Popen(
                [sys.executable, "-I", worker_program.__file__, "host", str(worker_folder(w) / "host-relays.json")],
                stdin=subprocess.DEVNULL, stdout=out, stderr=out, start_new_session=True)

    def _container(self, w: dict) -> None:
        self.runtime.start(worker_spec(self.router, w, self.image))

    def start(self) -> None:
        from fsla_devtools import agent

        try:
            self.agent = agent.ensure()
        except (SystemExit, Exception) as why:  # the actions refuse without it; the workers still start
            self._say(f"no host agent ({why})")
        #: THE WORKERS BEFORE THE ONE WORKER (a CPU worker, one a card): their containers removed where an older router
        #: left them, so no step runs outside the one worker's limits
        for name in OLD_DESK_WORKERS[:1 + len(desk_gpus(self.router))]:
            self.runtime.remove(f"fsla-worker-{self.router['port']}-{name}")
        for w in self.workers:
            self._relay(w)
            self._container(w)
            self._say(f"{w['name']} started ({w['container']}, {self.image})")
        threading.Thread(target=self._watch, daemon=True).start()

    def _watch(self) -> None:
        while not self.stopped.wait(WATCH_SECS):
            for w in self.workers:
                if self.stopped.is_set():
                    return
                relay = self.relays.get(w["name"])
                if relay is None or relay.poll() is not None:
                    self._say(f"{w['name']}'s relays ended ({relay.returncode if relay else None}): started again")
                    self._relay(w)
                if not self.runtime.running(w["container"]):
                    self._say(f"{w['name']} ended; its last lines:\n{self.runtime.logs(w['container'])}\n"
                              "started again (that worker alone)")
                    try:
                        self._container(w)
                    except SystemExit as why:
                        self._say(f"{w['name']} did not start again: {why}")

    def stop(self) -> None:
        self.stopped.set()
        for w in self.workers:
            self.runtime.remove(w["container"])
            relay = self.relays.get(w["name"])
            if relay is not None and relay.poll() is None:
                relay.terminate()
        if self.agent is not None:
            with contextlib.suppress(Exception):
                self.agent.close()


def serve(unfilled: Path, digest: str, port: int, image: str = "") -> int:
    """THE SUPERVISOR (`python -m fsla_devtools.graph.router serve CONFIG DIGEST PORT [IMAGE]`, started by `ensure`):
    NativeLink on its config through a pipe, its output scrubbed into the log, the state written once it is healthy,
    then the desk's worker in the worker image `IMAGE` (`DeskWorkers`); it stops NativeLink and the workers on SIGTERM,
    and exits when NativeLink does -- never for idleness (THE ROUTER STAYS UP)."""
    folder = unfilled.parent
    (folder / "refused").unlink(missing_ok=True)
    routing = settings()
    #: THE PLACER first, on its socket, before NativeLink can ask it: a process of its own (`placement.spawn`), so this
    #: one's log pump never holds the interpreter a placement waits on
    placer = placement.spawn(folder) if routing and routes(routing) else None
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

    desk: list[DeskWorkers] = []

    def stop(*_: Any) -> None:
        for workers in desk:
            workers.stop()
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
        if placer is not None:
            placer.terminate()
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
    watch = StartWatch(proc.pid)
    while not healthy(port) or listener(port) != proc.pid:
        if healthy(port) and listener(port) not in (None, proc.pid):
            #: another router answers on the port: this start's NativeLink never bound it
            (folder / "refused").write_text(f"port {port} is held by {_holder(listener(port))}, not this start's "
                                            f"NativeLink (pid {proc.pid}): stop that router, or give this one another "
                                            "port (router.router.port)\n")
            stop()
            return 1
        why = watch.stalled()
        if proc.poll() is not None or why:
            if why:
                (folder / "refused").write_text(f"{why}\n")
            stop()
            return 1
        time.sleep(0.2)
    print(f"router: NativeLink ready ({watch.said()})", flush=True)
    if routing and desk_runs(routing) and image:
        def say(text: str) -> None:
            print(text, flush=True)

        workers = DeskWorkers(routing, image, say)
        desk.append(workers)
        try:
            workers.start()
        except SystemExit as why:
            (folder / "refused").write_text(f"the desk's worker did not start: {why}\n")
            stop()
            return 1
    state = {"supervisor": os.getpid(), "nativelink": proc.pid, "port": port, "digest": digest, "ready": True,
             "protocol": PROTOCOL,
             "started": time.time(), "workers": [w["container"] for w in desk[0].workers] if desk else []}
    tmp = folder / f".state.{os.getpid()}"
    tmp.write_text(json.dumps(state))
    os.replace(tmp, folder / "state.json")
    #: THE POLL of the providers' listings against the router's box log (fsla_devtools.graph.boxpoll): a box that ended
    #: on its own is recorded ended, a box the log never knew is recorded and flagged
    if routing and providers(routing):
        from fsla_devtools.graph import boxpoll

        boxpoll.BoxPoll().start()
    #: polled, never a blocking wait: SIGTERM's handler waits on NativeLink itself, which a wait it interrupted would
    #: hold the lock of
    while proc.poll() is None:
        time.sleep(1)
    print(f"router: NativeLink (pid {proc.pid}) exited {proc.returncode}", flush=True)
    stop()
    return 1


def main(argv: list[str]) -> int:
    """`bazel --router status|start|stop` (the front door's), and the supervisor's `serve`."""
    if argv[:1] == ["serve"] and len(argv) in (4, 5):
        return serve(Path(argv[1]), argv[2], int(argv[3]), argv[4] if len(argv) == 5 else "")
    if argv == ["status"]:
        for ok, what, fix in checks():
            print(f"{'ok  ' if ok else 'FAIL'} {what}" + (f"\n     -> {fix}" if fix and not ok else ""))
        return 0
    if argv == ["start"]:
        ensure(settings())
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
