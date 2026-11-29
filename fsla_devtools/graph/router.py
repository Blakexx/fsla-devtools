"""THE ROUTER: the build path that is not the default (`host.remote` "router"), NativeLink on this machine as the one
endpoint every Bazel command speaks to (README.md#the-router). The front door starts it when a command needs it
(`ensure`), configures it from the dev config's `host.router`, points Bazel at it (`--remote_cache`, and
`--remote_executor` where it serves an executor) and stops it under the idle rule.

- THE RELEASE is pinned (`pins/nativelink_pin.json`): our fork's (Blake, 2026-11-29), upstream v1.9.0 plus the
  `platform_router` scheduler, installed by `fsla_devtools.pinned` under `host.tools_dir`.
- THE CONFIG is generated (`nativelink_config`): every store chain from THE REACH TABLE (fsla_devtools.graph.cache_reach:
  each entry -- the desk, BuildBuddy, each provider -- reads its tiers nearest first and writes some of them; each tier
  behind its health state); the executors, routed to by each action's platform (THE ROUTES, below). A credential is a key
  file's path: the supervisor reads
  it at start and hands NativeLink its config through a pipe (`/dev/fd/N`), so no key is in a file, a command line, the
  process list or a log; NativeLink's output is scrubbed of the keys and of header values before it is logged.
- ONE PER MACHINE: a supervisor process (`serve`) owns NativeLink; the router's file lock serializes a start, a stop and
  a check of its state (`state.json` under `host.build_cache`'s `router/`); a start waits for NativeLink's health
  (`/status`) answered by the NativeLink it started -- the process listening on its port, never another router's
  that holds the port (`listener`) -- and refuses naming the port's holder. A config that changed restarts it.
- THE IDLE RULE: every command through it touches `used`; the supervisor stops NativeLink once `host.server_idle_secs`
  passed since and no Bazel server on the machine is alive -- the router outlives the last server it served by a poll.

The forwarding follows the router test (NativeLink v1.9.0, 2026-11-29): BuildBuddy's AC behind a completeness check (a
bare grpc AC store cannot fill a faster tier), the Execute leg's key sent by Bazel (the credential helper,
`fsla_devtools.graph.credentials`) and forwarded, since NativeLink's grpc scheduler holds no header of its own.

THE ROUTES (Blake, 2026-11-29: NativeLink gets a platform-routing scheduler in our own fork; `routes`): the instance's
scheduler is the fork's `platform_router`, which sends each action, by its platform properties, to a named child:
- THE CPU ROUTE (Blake, 2026-11-29: every executor is a provider offering the platforms it runs), where more than one
  executor runs Bazel's host platform (`placed`: the desk executor, `desk_runs`; BuildBuddy; each provider naming
  "host"): its properties (`host.remote_exec_properties`) placed among them;
- THE DESK'S CARDS (Blake, 2026-11-29: under the router the desk is one more provider), where the desk runs steps: each
  card of `host.devices` a simple scheduler and NativeLink's worker in this process (`desk_gpus`), every GPU route's
  candidate first, its steps in the box image under docker with that card alone and under the host agent's GPU lock
  (`desk_gpu_action`); each card kind's need sets no `host.gpu_platforms` entry declares are platforms too
  (`desk_platforms`);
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

from fsla_devtools import config, pinned
from fsla_devtools.graph import cache_reach, placement, platforms

PIN = "nativelink"
#: the header BuildBuddy reads its API key from, on every request of a store and of Bazel's Execute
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
#: THE ROUTING PROPERTIES of a need set beside its architecture and grants: the image its actions run in (a provider's
#: platform: the pinned devbox_base every box runs its actions in, `box_image`) and its card model, where a measurement
#: names one (a `host.gpu_platforms` entry's `card`; served only by a provider entry whose `card` is the same)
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
#: a provider's worker API: the router's port plus this plus the provider entry's index among the providers
WORKER_PORT_OFFSET = 10
#: the desk executor's worker API (`desk_worker`): the router's port plus this
DESK_PORT_OFFSET = 9
#: A PROVIDER'S OWN TIER AS THE ROUTER REACHES IT (`own_store`): its box's own disk, served by its worker's NativeLink on
#: the box and forwarded to this machine by its first tunnel, at the router's port plus this plus its index
OWN_PORT_OFFSET = 30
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
#: how often the supervisor reads the idle rule, and how long a start waits for NativeLink's health
POLL_SECS = 30
START_SECS = 60
#: Bazel's own idle default, the rule's when `host.server_idle_secs` is null
BAZEL_IDLE_SECS = 3 * 3600
LOCK = "router"
_NAME = re.compile(r"[a-z][a-z0-9_]*")
_COMMIT = re.compile(r"[0-9a-f]{40}")
#: THE ROUTER'S OWNER (`host.router.devtools`; T52, 2026-11-29: one router config for every repository): the router is
#: one process a machine that every workspace's front door shares, and its config, supervisor, placer and desk scripts
#: are generated by fsla-devtools code -- so a front door running another commit than the one that started it would
#: generate another config and restart it under the other's builds. Where the machine config names a commit, every
#: front door, whatever commit its workspace pins (or a devtools worktree's own), starts the router from that commit's
#: checkout under the build cache (`owner_checkout`, the stub's `checkout`: fetched once, read-only) and never from its
#: own: NativeLink's config is then the machine config's alone. Moving the router to newer code is a machine config edit;
#: a front door whose own code is the owner's runs it in-process. Unset (a test's or a scratch dev config), each front
#: door runs its own, as before
REMOTE = "https://github.com/Blakexx/fsla-devtools.git"
#: set in the owner's own start, so a start there that would hand it on again refuses instead
OWNER_RUN = "FSLA_ROUTER_OWNER_RUN"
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
    loose = sorted(k for k, v in value.items() if isinstance(v, bool) or not isinstance(v, (str, int, float))
                   or v == "")
    if loose:
        return f"{kind}'s settings are strings or numbers: {loose} are not"
    from fsla_devtools.graph import boxes

    why = boxes.invalid_settings(boxes.schemas()[kind], value)
    return f"{kind} {why}" if why else None


def invalid(value: Any) -> str | None:
    """Why a `host.router` value is refused, or None: {"cache": [tiers], "executors": [entries], "port"} -- the tiers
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
            "\"writes\": [...]} (README.md#the-reach-table)")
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
                   f"\"writes\" (README.md#the-reach-table), got {entry!r}"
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
    if port + OWN_PORT_OFFSET + sum(k in PROVIDERS for k in kinds) > 65536:
        return f"port {port} leaves no room for the providers' worker APIs (port + {WORKER_PORT_OFFSET} + index)"
    return None


#: THE DESK AS AN EXECUTOR (Blake, 2026-11-29: every executor is a provider; the desk runs CPU at 0): `host.router.desk`
#: beside its reach may name the platforms it runs (`DESK_PLATFORMS`: Bazel's host platform), its slots (actions at once)
#: and its working store's size; the router then runs NativeLink's worker in its own process (`desk_worker`), each action
#: in the pinned devbox_base under docker as a box runs it, and places CPU work on it like on any executor
DESK_KEYS = ("reads", "writes", "platforms", "slots", "work_gb")
DESK_PLATFORMS = (HOST_PLATFORM,)
DESK_SLOTS = max(1, (os.cpu_count() or 2) // 2)
DESK_WORK_GB = 10


def _desk_invalid(desk: Any) -> str | None:
    if not isinstance(desk, dict) or sorted(set(desk) - set(DESK_KEYS)):
        return f"the desk takes {list(DESK_KEYS)}, got {desk!r}"
    names = desk.get("platforms", [])
    if not isinstance(names, list) or not set(names) <= set(DESK_PLATFORMS) or len(set(names)) != len(names):
        return f"the desk runs the platforms {list(DESK_PLATFORMS)} (its CPU work) or none, got {names!r}"
    for key in ("slots", "work_gb"):
        n = desk.get(key, 1)
        if not isinstance(n, int) or isinstance(n, bool) or n < 1:
            return f"the desk's {key} is a whole number of at least 1, got {n!r}"
    return None


def desk_runs(router: dict) -> bool:
    """Whether the desk is an executor of the router (`DESK_KEYS`: it names platforms)."""
    return bool(router["desk"].get("platforms"))


#: THE DESK'S GPUS UNDER THE ROUTER (Blake, 2026-11-29: under the router the desk is one more provider -- a local worker
#: per listed GPU, pinned by CUDA_VISIBLE_DEVICES, offering that card's architecture and capabilities, placed by cost
#: like any provider; a machine may list GPUs of different kinds): each card of `host.devices` a scheduler of its own
#: (`DESK_GPU_SCHEDULER` and its index) and NativeLink's worker in the router's process, its worker API at the router's
#: port plus this plus its index
DESK_GPU_PORT_OFFSET = 40
DESK_GPU_SCHEDULER = "DESK_GPU"
#: a desk card's kind among the placed executors (`placed`)
DESK_GPU_KIND = "desk_gpu"


def card_name(device: dict) -> str:
    """A card's model as a platform's `card` names it (`platforms.invalid`: lowercase letters, digits and _): its
    nvidia-smi name without the vendor's and the product line's words, `NVIDIA GeForce RTX 3080 Ti` -> `rtx_3080_ti`."""
    words = re.sub(r"[^a-z0-9]+", " ", device["name"].lower()).split()
    return "_".join(w for w in words if w not in ("nvidia", "geforce", "tesla", "quadro")) or "gpu"


def desk_gpus(router: dict, offered: list[str] | None = None) -> list[dict]:
    """The desk's GPU workers (`DESK_GPU_PORT_OFFSET`), where the desk runs steps: one a card of `host.devices`, in its
    order -- `index`, `scheduler`, `worker_port`, `device` (the config's), `uuid` (its CUDA_VISIBLE_DEVICES and docker's
    `--gpus device=`), `arch` (`platforms.ARCHS` of its compute capability; None for one the vocabulary lacks: it
    serves no need set), `card` (`card_name`), `grants` (`host.device_grants`, by default `gpu_exclusive`, and
    `gpu_clock_lock` exactly where this machine's host agent offers its clock lock: `offered` stands in for its offer;
    never `host_quiet`, every build here holding the quiet lock shared) and `slots` (the GPU lock's shared holders,
    `host.gpu_shared_slots`: an exclusive step asks every one)."""
    from fsla_devtools.graph import devices

    found = devices.configured()
    if not desk_runs(router) or not found:
        return []
    if offered is None:
        from fsla_devtools import agent

        offered = agent.offers()
    declared = config.machine("host.device_grants")
    grants = list(declared) if declared is not None else ["gpu_exclusive"]
    if "lock_clock" in offered:
        grants.append(platforms.AGENT_GRANT)
    slots = int(config.machine("host.gpu_shared_slots"))
    return [{"index": i, "scheduler": f"{DESK_GPU_SCHEDULER}_{i}", "worker_port": router["port"] + DESK_GPU_PORT_OFFSET + i,
             "device": d, "uuid": d["uuid"], "arch": platforms.ARCHS.get(d["compute_cap"]), "card": card_name(d),
             "grants": grants, "slots": slots} for i, d in enumerate(found)]


def card_serves(card: dict, platform: dict) -> str | None:
    """Why a desk card (`desk_gpus`' entry) does not serve a need set (a `host.gpu_platforms` entry, or the properties of
    a step on one: `routing_properties`'), or None: its architecture is the need set's, it grants every grant asked, and
    it is the card the need set names, if one."""
    props = platform.get("properties")
    if props is None:
        arch, asked, named = platform.get("arch"), list(platform.get("grants", [])), platform.get("card")
    else:
        arch, named = props.get(ARCH_PROPERTY), props.get(CARD_PROPERTY)
        asked = [g for g in platforms.GRANTS if props.get(g) == GRANTED]
    if arch != card["arch"]:
        return f"its card ({card['device']['name']}) is {card['arch'] or 'of no architecture of the vocabulary'}, the " \
               f"step needs {arch}"
    lacking = [g for g in asked if g not in card["grants"]]
    if lacking:
        return f"its card offers no {', '.join(lacking)} (it grants {', '.join(card['grants']) or 'nothing'})"
    if named and named != card["card"]:
        return f"the step names the card {named}, and this one is {card['card']}"
    return None


def desk_platforms(router: dict, cards: list[dict] | None = None, gpu_platforms: list[dict] | None = None) -> list[dict]:
    """THE NEED SETS THE DESK'S CARDS SERVE that no `host.gpu_platforms` entry declares (`desk_gpus`), each a platform
    of its own beside the declared ones, so a machine whose cards are the router's still has a platform for every device
    test: for each card kind (its architecture and grants) the shared need set (its architecture and its grants but
    `gpu_exclusive` and what needs it, `platforms.REQUIRES`) and, where it grants `gpu_exclusive`, the exclusive one
    (every grant) -- one action at a time on the card, a step there taking the GPU lock exclusive. A need set, never the
    desk's: named by its needs (`platforms.need_set`, `+` as `_`), served by any provider whose entry names it."""
    cards = desk_gpus(router) if cards is None else cards
    declared = config.machine("host.gpu_platforms") if gpu_platforms is None else gpu_platforms
    have = {(p["arch"], frozenset(p.get("grants", []))) for p in declared or []
            if not p.get("card") and not p.get("exec_properties")}
    names = {p["name"] for p in declared or []}
    out: list[dict] = []
    for card in cards:
        if not card["arch"]:
            continue
        exclusive = [g for g in card["grants"] if g == "gpu_exclusive" or platforms.REQUIRES.get(g) == "gpu_exclusive"]
        sets = [[g for g in card["grants"] if g not in exclusive]]
        if "gpu_exclusive" in card["grants"]:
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
    """Every GPU platform Bazel registers under `router`: the declared ones (`host.gpu_platforms`), then the desk's cards'
    need sets they lack (`desk_platforms`)."""
    declared = list(config.machine("host.gpu_platforms") or [])
    return declared + (desk_platforms(router) if router else [])


def desk_served(router: dict) -> dict[str, list[str]]:
    """Each GPU platform (`gpu_platforms_of`) a desk card serves (`card_serves`), to those cards' schedulers -- but a
    BuildBuddy pool's, which is its pool's alone."""
    cards = desk_gpus(router)
    if not cards:
        return {}
    pools = {p for e in router["executors"] if kind_of(e) == "buildbuddy" for p in e["platforms"]}
    out: dict[str, list[str]] = {}
    for p in gpu_platforms_of(router):
        if p["name"] in pools:
            continue
        serving = [c["scheduler"] for c in cards if card_serves(c, p) is None]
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
    desk = {"reads": list(value["desk"]["reads"]), "writes": list(value["desk"]["writes"]),
            **({"platforms": list(value["desk"]["platforms"]), "slots": value["desk"].get("slots", DESK_SLOTS),
                "work_gb": value["desk"].get("work_gb", DESK_WORK_GB)} if value["desk"].get("platforms") else {})}
    return {"cache": cache, "desk": desk, "executors": executors, "port": value.get("port", DEFAULT_PORT),
            "copy_mb_s": dict(value.get("copy_mb_s", {})), **({"devtools": value["devtools"]}
                                                               if value.get("devtools") else {})}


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
    """The executor Bazel hands its actions to: the router's endpoint where it names an executor, else the direct
    executor under "local" (`host.remote_executor`), else None."""
    if mode() == "router":
        router = settings()
        return endpoint(router) if router["executors"] else None
    return config.machine("host.remote_executor")


# -- the routes ------------------------------------------------------------------------------------------------------


def provider_platforms(router: dict | None = None) -> dict[str, list[str]]:
    """Each GPU platform the router places (provider entries serve it, or a desk card: `desk_served`), to their kinds in
    the config's order, the desk's ("desk") last (none off the router)."""
    if router is None:
        router = settings() if config.machine("host.remote") == "router" else None
    if not router:
        return {}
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
    """Bazel's host platform's exec properties as an executor sees them (`host.remote_exec_properties`)."""
    return dict(config.machine("host.remote_exec_properties") or {})


def host_image_refused(what: str) -> None:
    """Refuse `what` running Bazel's host platform's actions unless their image is the box image: a CPU action runs in
    `host.remote_exec_properties`' container-image on BuildBuddy, and in the box image on a box or the desk, so a
    result is one cache entry wherever it ran only where the two are one image."""
    image = host_properties().get("container-image", "")
    if image.removeprefix("docker://") != box_image():
        raise SystemExit(f"{what} runs the \"{HOST_PLATFORM}\" platform's actions in the box image {box_image()}, "
                         f"and host.remote_exec_properties' container-image is {image or 'unset'}: name the box image "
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


def providers(router: dict, gpu_platforms: list[dict] | None = None) -> list[dict]:
    """Each provider entry as the router serves it, in the entries' order: `kind`, `settings`, `platforms` (the
    `host.gpu_platforms` entries it serves, each with `properties`: its exec properties and the routing ones),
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
        index = len(out)
        served = []
        cpu = HOST_PLATFORM in e["platforms"]
        if cpu:
            host_image_refused(f"the {kind} executor")
        for name in e["platforms"]:
            if name == HOST_PLATFORM:
                continue
            if name not in declared:
                raise SystemExit(f"the {kind} executor serves platform {name!r}, which host.gpu_platforms does not "
                                 "declare (README.md#gpu-routing)")
            platform = declared[name]
            from fsla_devtools.graph import boxes

            withheld = sorted(set(platform.get("grants", [])) & set(boxes.withheld(kind)))
            if withheld:
                raise SystemExit(f"the {kind} executor serves platform {name!r}, which grants {withheld}: a {kind} box "
                                 "cannot offer it (README.md#gpu-boxes)")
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
        out.append({"kind": kind, "settings": e[kind], "platforms": served, "scheduler": f"{kind.upper()}_{index}",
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
    runs), in the routes' tie order -- the desk where it runs steps and each of its cards (`desk_gpus`: kind
    `DESK_GPU_KIND`, its `card`), BuildBuddy where it runs Bazel's host platform, then each provider (`providers`'
    entries): `kind` ("desk", "buildbuddy" or the provider's), `scheduler`, `cpu` (whether it runs Bazel's host
    platform's actions, CPU work) and `settings`; a provider's every `providers` field."""
    out: list[dict] = []
    if desk_runs(router):
        host_image_refused("the desk")
        out.append({"kind": "desk", "scheduler": DESK_SCHEDULER, "cpu": True, "settings": router["desk"],
                    "platforms": []})
        out += [{"kind": DESK_GPU_KIND, "scheduler": c["scheduler"], "cpu": False, "settings": router["desk"],
                 "platforms": [], "card": c} for c in desk_gpus(router)]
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
    cards = desk_gpus(router)
    for name in desk_served(router):
        if name not in served:
            platform = next(p for p in gpu_platforms_of(router) if p["name"] == name)
            served[name] = []
            found[name] = _match({**platform.get("exec_properties", {}),
                                  **routing_properties({**platform, "image": box_image()})})
    #: EVERY DESK CARD IS EVERY GPU ROUTE'S CANDIDATE, the placer refusing one that lacks a need and naming why
    #: (`card_serves`); and A TEST'S XML SPAWN (T108's finding) runs on its test's platform and needs no GPU: the desk,
    #: where it runs steps, is every GPU route's candidate too, for CPU work alone (fsla_devtools.graph.placement)
    gpus = [c["scheduler"] for c in cards]
    desk = [DESK_SCHEDULER] if desk_runs(router) else []
    for name, schedulers in served.items():
        route = {"match": found[name], "place": [*gpus, *schedulers, *desk]}
        if route not in out:
            out.append(route)
    #: THE CPU ROUTE: Bazel's host platform's actions placed among every executor running them, where more than one does
    #: (one alone, BuildBuddy, is the default, unplaced as before)
    cpu = [e["scheduler"] for e in placed(router) if e["cpu"]]
    if len(cpu) > 1:
        match = host_properties()
        pools = {p["name"]: {**p.get("exec_properties", {}), **routing_properties(p)}
                 for p in gpu_platforms_of(router) if p["name"] not in served}
        taken = sorted(n for n, props in pools.items() if match.items() <= props.items())
        if taken:
            raise SystemExit(f"the CPU route's match {match} (host.remote_exec_properties) would take the actions of "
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


#: THE DESK EXECUTOR'S WORKING STORE (its worker's own disk: it links an action's inputs from it) and its worker's CAS
DESK_WORK = "DESK_WORK"
DESK_WORKER_CAS = "DESK_WORKER_CAS"
#: the desk executor's longest step, seconds (each step's own timeout enforced within it)
DESK_MAX_STEP_SECS = 6 * 3600


def desk_dir() -> Path:
    """The desk executor's directory: its working store and its actions' directories, one filesystem (the worker links
    between them), and its entrypoint (`desk_action`)."""
    return state_dir() / "desk"


def uploads() -> bool:
    """Whether a local build uploads its results: `host.remote_upload`, and never where the desk writes BuildBuddy's
    cache (its monthly transfer is bounded: only a forwarded action's own inputs cross, by the presence rule)."""
    router = settings()
    return config.machine("host.remote_upload") and not (router and tier_name(router) in router["desk"]["writes"])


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
    if not router:
        return []
    return [f"common --remote_cache={endpoint(router)}", *([f"build {NO_FALLBACK}"] if router["executors"] else [])]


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
    providers' platforms (`routes`), its default the BuildBuddy entry's grpc scheduler, forwarding Bazel's key header
    (`forward_headers`), where there is one, and its `reach` THE PRESENCE RULE (`cache_reach.presence`); each provider a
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
    own = [own_store(b["kind"]) for b in boxes]
    for b in boxes:
        stores.append({"name": own_store(b["kind"]), **cache_reach.health(f"{b['kind']} own", {"grpc": {
            "instance_name": "", "endpoints": [{"address": f"grpc://127.0.0.1:{b['own_port']}"}], "store_type": "cas"}},
            start_down=True)})
    if desk_runs(router):
        stores.append({"name": DESK_WORK, "filesystem": {
            "content_path": str(desk_dir() / "cas"), "temp_path": str(desk_dir() / "tmp-cas"),
            "eviction_policy": {"max_bytes": router["desk"]["work_gb"] * GIB}}})
        own.insert(0, DESK_WORK)
    stores.append({"name": cache_reach.SOURCE, **cache_reach.source(router, own)})
    desk = t["entries"][cache_reach.DESK]
    stores.append({"name": "CAS", **cache_reach.router_chain(router, cache_reach.DESK, own)})
    #: Bazel's AC: the local tier where the desk reads a tier of this machine, BuildBuddy's where it reads BuildBuddy
    ac_tiers = []
    if any(t["tiers"].get(n, {}).get("kind") == cache_reach.LOCAL for n in desk["reads"]):
        ac_tiers.append(({"ref_store": {"name": LOCAL_AC}},
                         any(t["tiers"].get(n, {}).get("kind") == cache_reach.LOCAL for n in desk["writes"]), True))
    if bb and bb_name in desk["reads"]:
        ac_tiers.append(({"ref_store": {"name": BUILDBUDDY_AC}}, bb_name in desk["writes"], False))
    stores.append({"name": "AC", **cache_reach.chain(ac_tiers)})
    for box in boxes:
        stores.append({"name": served_cas(box["kind"]), **cache_reach.router_chain(router, box["kind"])})
    services: dict[str, Any] = {"cas": [{"instance_name": "", "cas_store": "CAS"}],
                                "ac": [{"instance_name": "", "ac_store": "AC"}],
                                "bytestream": [{"instance_name": "", "cas_store": "CAS"}],
                                "capabilities": [{"instance_name": ""}], "health": {}}
    out: dict[str, Any] = {"stores": stores}
    servers = [{"name": "bazel", "listener": {"http": {"socket_address": f"127.0.0.1:{router['port']}"}},
                "services": services}]
    if router["executors"]:
        bb = buildbuddy(router)
        placed = routes(router)
        schedulers = {**({"buildbuddy": BUILDBUDDY_SCHEDULER} if bb else {}),
                      **({cache_reach.DESK: DESK_SCHEDULER} if desk_runs(router) else {}),
                      **{box["kind"]: box["scheduler"] for box in boxes}}
        reach = cache_reach.presence(router, schedulers)
        #: a desk card reads what the desk reads: its worker's store is the desk executor's
        for card in desk_gpus(router):
            if DESK_SCHEDULER in reach["children"]:
                reach["children"][card["scheduler"]] = reach["children"][DESK_SCHEDULER]
        out["schedulers"] = [{"name": ROUTER, "platform_router": {
            "routes": placed, **({"default_scheduler": BUILDBUDDY_SCHEDULER} if bb else {}),
            "child_timeout_s": CHILD_TIMEOUT_SECS, "reach": reach,
            **({"placer": {"socket": str(placer_socket()), "max_retries": placement.MAX_RETRIES,
                           "headers": list(placement.HEADERS)}} if placed else {})}}]
        if bb:
            out["schedulers"].append({"name": BUILDBUDDY_SCHEDULER, "grpc": {
                "endpoint": _endpoint(bb.get("endpoint", BUILDBUDDY)), "forward_headers": [HEADER]}})
        for box in boxes:
            box_cas = served_cas(box["kind"])
            keys = {k for p in box["platforms"] for k in p["properties"]}
            host = dict.fromkeys(host_properties(), "ignore") if box.get("cpu") else {}
            out["schedulers"].append({"name": box["scheduler"], "simple": {"supported_platform_properties": {
                **host, **{k: "minimum" if k in CONSUMABLE else "exact" for k in sorted(keys)}, TIMEOUT: "ignore"},
                **PROVIDER_RETRIES, "no_worker_action_timeout_s": NO_WORKER_SECS}})
            servers.append({"name": f"worker_api_{box['scheduler'].lower()}",
                            "listener": {"http": {"socket_address": f"127.0.0.1:{box['worker_port']}"}},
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
    """THE DESK EXECUTOR in the router's config (`desk_runs`): its scheduler (every property an action may carry
    ignored: the placer sends it CPU work alone, a host platform's action or a GPU test's XML spawn), its worker API on
    127.0.0.1, and NativeLink's worker in this same process -- its working store before the router's own CAS (the desk's
    reach), its results in the router's AC, `max_inflight_tasks` its slots, each action through the desk's entrypoint
    (`desk_action`: the pinned devbox_base under docker, holding this machine's quiet lock)."""
    keys = set(host_properties()) | {TIMEOUT, QUIET}
    for box in boxes:
        for p in box["platforms"]:
            keys |= set(p["properties"])
    for p in gpu_platforms_of(router):
        keys |= {*p.get("exec_properties", {}), *routing_properties({**p, "image": box_image()})}
    keys |= {SLOTS, *platforms.GRANTS}
    out["stores"].append({"name": DESK_WORKER_CAS, "fast_slow": {
        "fast": {"ref_store": {"name": DESK_WORK}}, "slow": {"ref_store": {"name": "CAS"}}}})
    out["schedulers"].append({"name": DESK_SCHEDULER, "simple": {
        "supported_platform_properties": dict.fromkeys(sorted(keys), "ignore"), **PROVIDER_RETRIES,
        "no_worker_action_timeout_s": NO_WORKER_SECS}})
    port = router["port"] + DESK_PORT_OFFSET
    servers.append({"name": "worker_api_desk", "listener": {"http": {"socket_address": f"127.0.0.1:{port}"}},
                    "services": {"worker_api": {"scheduler": DESK_SCHEDULER}}})
    from fsla_devtools.graph import boxes as box_kinds

    out["workers"] = [{"local": {
        "name": "desk-",
        "worker_api_endpoint": {"uri": f"grpc://127.0.0.1:{port}"},
        "cas_fast_slow_store": DESK_WORKER_CAS,
        "upload_action_result": {"ac_store": "AC"},
        "work_directory": str(desk_dir() / "work"),
        "entrypoint": str(desk_dir() / "action.sh"),
        "max_action_timeout_s": DESK_MAX_STEP_SECS,
        "max_inflight_tasks": router["desk"]["slots"],
        "additional_environment": dict(box_kinds.STEP_ENV),
        "platform_properties": {},
    }}]
    #: EACH CARD (`desk_gpus`): its scheduler (every property ignored, as the desk's: the placer sends it the steps its
    #: card serves, `card_serves`), its worker API, and its worker -- the desk's working store, its slots the GPU lock's
    #: shared holders, each action through the card's entrypoint (`desk_gpu_action`), told the step's GPU mode by the
    #: properties that set it (`GPU_MODE_ENV`)
    for card in desk_gpus(router):
        out["schedulers"].append({"name": card["scheduler"], "simple": {
            "supported_platform_properties": dict.fromkeys(sorted(keys), "ignore"), **PROVIDER_RETRIES,
            "no_worker_action_timeout_s": NO_WORKER_SECS}})
        servers.append({"name": f"worker_api_{card['scheduler'].lower()}",
                        "listener": {"http": {"socket_address": f"127.0.0.1:{card['worker_port']}"}},
                        "services": {"worker_api": {"scheduler": card["scheduler"]}}})
        out["workers"].append({"local": {
            "name": f"desk-gpu{card['index']}-",
            "worker_api_endpoint": {"uri": f"grpc://127.0.0.1:{card['worker_port']}"},
            "cas_fast_slow_store": DESK_WORKER_CAS,
            "upload_action_result": {"ac_store": "AC"},
            "work_directory": str(desk_dir() / "work"),
            "entrypoint": str(desk_dir() / f"gpu{card['index']}.sh"),
            "max_action_timeout_s": DESK_MAX_STEP_SECS,
            "max_inflight_tasks": card["slots"],
            "additional_environment": {**box_kinds.STEP_ENV, **GPU_MODE_ENV},
            "platform_properties": {},
        }})


#: THE STEP'S GPU MODE as a desk card's entrypoint reads it (`desk_gpu_action`): the properties that ask the card to
#: itself -- its platform's `gpu_exclusive` grant (one action at a time on the device) or `gpu_slots` of every slot
GPU_MODE_ENV = {"FSLA_GPU_EXCLUSIVE": {"property": "gpu_exclusive"}, "FSLA_GPU_SLOTS": {"property": SLOTS}}


#: A QUIET HOST, a need (fsla_devtools.graph.platforms.QUIET): its exec property, by which the placer drains the executor
#: for the step and holds it full while it runs; never the desk's (every build here holds the quiet lock shared, so a
#: quiet step here is no action: README.md#the-host-agent)
QUIET = platforms.QUIET


#: AN EXECUTOR NEVER OVERRIDES THE IMAGE'S USER (T52, 2026-11-29): an action runs as the user its image names -- the
#: pinned devbox_base names none, so root -- here as on a box and on BuildBuddy, never `--user`: the image's own user is
#: part of the action's environment, and the image's digest, in every action's key (`container-image`), carries it. The
#: container is the isolation (no network, the box's seccomp profile, only the action's directory mounted), so an action
#: behaves the same on every executor (a test that rewrites a copy of a read-only input: the paper's vale lint failed
#: here under `--user` 1000, "Permission denied", and passed on BuildBuddy). NativeLink's worker here is this user, who
#: must upload and remove what the action wrote: the container hands the action's directory back (`chown -R` to this
#: user) as its last step, whatever the action's exit code, and an action the step's timeout or a signal ended (its
#: container gone before that step) is handed back by one more container (`_GIVE_BACK`). `$1` the owner, `$2` the
#: action's directory
AS_ROOT = ("bash -c 'o=$1; r=$2; shift 2; rc=0; \"$@\" || rc=$?; chown -R \"$o\" \"$r\" 2>/dev/null || true; exit $rc' "
           "fsla-desk-action \"$(id -u):$(id -g)\" \"$action_root\" \"$@\"")
#: the action's directory: the worker's work directory's entry the action's working directory is in
_ACTION_ROOT = ('work={work}; rel="${{PWD#"$work"/}}"; action_root="$work/${{rel%%/*}}"\n'
                'case "$PWD" in "$work"/*) ;; *) echo "desk executor: $PWD is outside $work" >&2; exit 125 ;; esac\n')
_GIVE_BACK = ('if [ "$rc" -ge 124 ] && [ -n "$(find "$action_root" ! -user "$(id -u)" -print -quit 2>/dev/null)" ]; then\n'
              '  {docker} run --rm --network none -v {work}:{work} {image} chown -R "$(id -u):$(id -g)" "$action_root" '
              '|| true\nfi\n')


def desk_action(router: dict) -> str:
    """THE DESK EXECUTOR'S ENTRYPOINT (bash; `desk_dir()/action.sh`, written at each start): the action's command in the
    pinned devbox_base under docker as a box runs it -- its directory at the same path, its environment (NativeLink
    clears the worker's), no network, the image's own user (never overridden: `AS_ROOT`), the box's
    seccomp profile -- under the step's
    own timeout (`boxes.STEP_TIMEOUT`), holding this machine's quiet lock shared as every build step does, so a
    measurement here (the lock exclusive) has the desk to itself, and inside the build's limit (`host.build_limit`) as
    a build is."""
    import shlex
    import shutil

    from fsla_devtools.graph import boxes as box_kinds
    from fsla_devtools.graph import front_door

    docker = shutil.which("docker") or "/usr/bin/docker"
    lock = [sys.executable, "-m", "fsla_devtools.locks.host", "--label", "desk executor"]
    work = str(desk_dir() / "work")
    run = (f"{shlex.quote(docker)} run --rm --init --network none "
           f"--security-opt seccomp={shlex.quote(str(desk_dir() / 'seccomp.json'))} "
           f"-v {shlex.quote(work)}:{shlex.quote(work)} -w \"$PWD\" \"${{env_args[@]}}\" "
           f"{shlex.quote(box_image())} {AS_ROOT}")
    return ("#!/bin/bash\n"
            "# THE DESK EXECUTOR'S ACTION (fsla_devtools.graph.router.desk_action): the pinned devbox_base under docker, "
            "the quiet lock held\nset -euo pipefail\nenv_args=()\n"
            "while IFS= read -r -d '' kv; do\n"
            "  case ${kv%%=*} in PWD|OLDPWD|SHLVL|_|FSLA_STEP_TIMEOUT_S|FSLA_SIDE_CHANNEL|FSLA_HOST_QUIET) ;; "
            "*) env_args+=(--env \"${kv%%=*}\") ;; esac\n"
            "done < <(env -0)\n"
            + box_kinds.STEP_TIMEOUT
            + f"export PYTHONPATH={shlex.quote(str(front_door.CHECKOUT))} "
              f"{config.POINTER}={shlex.quote(str(config.directory()))}\n"
            #: the build's slice (`host.build_limit`) is the user's systemd manager's, found by its runtime directory,
            #: which NativeLink's cleared environment does not hold
            "export XDG_RUNTIME_DIR=\"${XDG_RUNTIME_DIR:-/run/user/$(id -u)}\"\n"
            + _ACTION_ROOT.format(work=shlex.quote(work))
            + box_kinds.step_run(run, f"{shlex.join(lock)} -- ", after=_GIVE_BACK.format(docker=shlex.quote(docker),
                                 work=shlex.quote(work), image=shlex.quote(box_image()))))


def desk_gpu_action(router: dict, card: dict) -> str:
    """A DESK CARD'S ENTRYPOINT (bash; `desk_dir()/gpu<index>.sh`, written at each start): the action's command in the
    pinned devbox_base under docker as a box runs it (`desk_action`'s environment, no network, the image's own user
    (`AS_ROOT`), the box's seccomp profile) with this card alone -- docker's `--gpus device=<uuid>` and
    `CUDA_VISIBLE_DEVICES=<uuid>`, so no step lands on another card -- and the host agent's directory at its own path
    (its socket: the clock lock a step takes itself); under the host agent's GPU lock OF THIS CARD (`--card <uuid>`: the
    agent's lock is one a card, so a step on one card waits on no other card's), exclusive where the step asks the card
    to itself (`GPU_MODE_ENV`) and shared else, and the quiet lock shared after it either way (`fsla_devtools.locks.gpu
    --step`): a measurement here (the GPU lock and the quiet lock exclusive) has the card and the desk to itself, and a
    step here waits for it."""
    import shlex
    import shutil

    from fsla_devtools.graph import boxes as box_kinds
    from fsla_devtools.graph import front_door

    docker = shutil.which("docker") or "/usr/bin/docker"
    lock = [sys.executable, "-m", "fsla_devtools.locks.gpu", "--step", "--card", card["uuid"], "--label",
            f"desk card {card['index']}"]
    work, agent_dir = str(desk_dir() / "work"), str(config.machine("host.agent_dir"))
    uuid = shlex.quote(card["uuid"])
    run = (f"{shlex.quote(docker)} run --rm --init --gpus '\"device={card['uuid']}\"' --ipc=host --network none "
           f"--security-opt seccomp={shlex.quote(str(desk_dir() / 'seccomp.json'))} "
           f"-v {shlex.quote(work)}:{shlex.quote(work)} -v {shlex.quote(agent_dir)}:{shlex.quote(agent_dir)}:ro "
           f"-w \"$PWD\" \"${{env_args[@]}}\" {shlex.quote(box_image())} {AS_ROOT}")
    return ("#!/bin/bash\n"
            f"# A DESK CARD'S ACTION (fsla_devtools.graph.router.desk_gpu_action): card {card['index']}, "
            f"{card['device']['name']} {card['uuid']}, under the host agent's GPU lock\nset -euo pipefail\n"
            f"export CUDA_VISIBLE_DEVICES={uuid}\nenv_args=()\n"
            "while IFS= read -r -d '' kv; do\n"
            "  case ${kv%%=*} in PWD|OLDPWD|SHLVL|_|FSLA_STEP_TIMEOUT_S|FSLA_SIDE_CHANNEL|FSLA_HOST_QUIET|"
            "FSLA_GPU_EXCLUSIVE|FSLA_GPU_SLOTS) ;; *) env_args+=(--env \"${kv%%=*}\") ;; esac\n"
            "done < <(env -0)\n"
            + box_kinds.STEP_TIMEOUT
            + f"mode=--shared\nif [ \"${{FSLA_GPU_EXCLUSIVE:-}}\" = {GRANTED} ] || "
              f"[ \"${{FSLA_GPU_SLOTS:-0}}\" -ge {card['slots']} ] 2>/dev/null; then mode=--exclusive; fi\n"
            + f"export PYTHONPATH={shlex.quote(str(front_door.CHECKOUT))} "
              f"{config.POINTER}={shlex.quote(str(config.directory()))}\n"
            + _ACTION_ROOT.format(work=shlex.quote(work))
            + box_kinds.step_run(run, f"{shlex.join(lock)} \"$mode\" -- ", after=_GIVE_BACK.format(
                docker=shlex.quote(docker), work=shlex.quote(work), image=shlex.quote(box_image()))))


def write_desk(router: dict) -> None:
    """The desk executor's directory made and its entrypoints -- the desk's (`desk_action`) and each card's
    (`desk_gpu_action`) -- and seccomp profile written."""
    from fsla_devtools.graph import box_sandbox

    folder = desk_dir()
    for sub in ("cas", "tmp-cas", "work"):
        (folder / sub).mkdir(parents=True, exist_ok=True)
    (folder / "seccomp.json").write_text(box_sandbox.seccomp_text())
    scripts = {"action.sh": desk_action(router),
               **{f"gpu{c['index']}.sh": desk_gpu_action(router, c) for c in desk_gpus(router)}}
    for name, text in scripts.items():
        script = folder / name
        script.write_text(text)
        script.chmod(0o755)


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
        rows.append((ok, f"cache tier {path} ({t['size_gb']} GiB)" + ("" if ok else ": not a writable directory -- an "
                     "unmounted disk, or not made; the router never makes it"), "" if ok else
                     f"mount its disk, or mkdir -p {path}"))
    rows += [key_file_row(what, path) for what, path in key_files(router, boxes)]
    return rows


def checks() -> list[tuple[bool, str, str]]:
    """The machine check's rows (`(ok, what, fix)`, fsla's `bazel run //:check`): the build path; under "local" the
    direct path's key file; under "router" each tier's directory, each key file by existence and mode, the executors
    and their routes against the machine's platforms, the pinned release and whether NativeLink runs."""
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
    if not router["executors"]:
        rows.append((True, "executors: none (a cache-only router)", ""))
    else:
        try:
            boxes = providers(router)
            rows.append((True, "executors: " + "; ".join(
                [*(["buildbuddy (the default)"] if buildbuddy(router) else []),
                 *(f"{b['kind']} ({', '.join(p['name'] for p in b['platforms'])}; its workers at 127.0.0.1:"
                   f"{b['worker_port']})" for b in boxes)]), ""))
        except SystemExit as refused:
            rows.append((False, f"executors: {refused}", f"edit {where}'s router or its gpu_platforms"))
    known = {HOST_PLATFORM, *(p["name"] for p in config.machine("host.gpu_platforms") or [])}
    for i, e in enumerate(router["executors"]):
        unknown = [p for p in e["platforms"] if p not in known]
        if unknown:
            rows.append((False, f"executor {i} serves platforms {unknown} this machine does not declare",
                         f"name \"{HOST_PLATFORM}\" or a host.gpu_platforms entry"))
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
    bad = [(what, fix) for ok, what, fix in _problems(router, boxes=False) if not ok]
    if bad:
        raise SystemExit("the router cannot start: " + "; ".join(f"{what} ({fix})" for what, fix in bad))


def owner_checkout(router: dict) -> Path | None:
    """The checkout of the router's owner (`host.router.devtools`, `REMOTE`), fetched under the build cache on its first
    use by the stub's own `checkout`; None where the config names no owner or the owner's code is this process's."""
    from fsla_devtools.graph import front_door

    commit = router.get("devtools")
    if not commit:
        return None
    tree = Path(config.machine("host.build_cache")) / "devtools" / commit
    if front_door.CHECKOUT.resolve() == tree.resolve():
        return None
    return _stub().checkout(commit, REMOTE)


def _stub():
    """This checkout's front door stub (`bazel/bazel`) as a module: its pin reader and its pinned checkouts."""
    import importlib.machinery
    import importlib.util

    from fsla_devtools.graph import front_door

    loader = importlib.machinery.SourceFileLoader("fsla_devtools_stub", str(front_door.CHECKOUT / "bazel" / "bazel"))
    stub = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(stub)
    return stub


#: THE DIRECT VIEW (T52, 2026-11-29): a commit built by ITS OWN pins (a bundle's, `fsla_devtools.graph.bundle`) runs an
#: fsla-devtools commit that may predate this machine config's keys and refuses a key it does not declare (an old pin
#: refuses `host.router`'s "desk"); such a build reads this view of the machine config instead -- every section as it
#: is, host's with the router's keys gone (`ROUTER_ONLY`) and the path before the router in their place: BuildBuddy's
#: executor direct where the router has its entry, else every action here, and no upload of a local result
#: (`remote_upload` false) -- so it builds as the machine built before the switch. In its own folder under the router's
#: state (`direct-config/`), written only where it changed
ROUTER_ONLY = ("remote", "router", "gpu_platforms")


def direct_view() -> Path:
    """The direct view's folder, written from the machine config (`ROUTER_ONLY`)."""
    folder = state_dir() / "direct-config"
    folder.mkdir(parents=True, exist_ok=True)
    source = config.directory()
    texts = {}
    for path in sorted(source.glob("*.json")):
        if path.name != "host.json":
            texts[path.name] = path.read_text()
    host_path = source / "host.json"
    host = json.loads(host_path.read_text()) if host_path.is_file() else {}
    router = settings()
    direct = buildbuddy(router) if router else None
    host = {k: v for k, v in host.items() if k not in ROUTER_ONLY}
    host.update({"remote_upload": False, **({"remote_executor": direct.get("endpoint", BUILDBUDDY)} if direct else {})})
    texts["host.json"] = json.dumps(host, indent=1, sort_keys=True) + "\n"
    for name, text in texts.items():
        target = folder / name
        if not target.is_file() or target.read_text() != text:
            tmp = folder / f".{name}.{os.getpid()}"
            tmp.write_text(text)
            os.replace(tmp, target)
    for stale in folder.glob("*.json"):
        if stale.name not in texts:
            stale.unlink(missing_ok=True)
    return folder


def config_for(checkout: Path) -> Path:
    """The dev config directory a build of `checkout` by its own pins reads: the machine config where the devtools it
    pins reads it (off the router, always), else the direct view (`direct_view`). The pinned devtools is asked by a
    read of the machine's host section in a process of its own, run from the checkout of its pin."""
    if mode() != "router":
        return config.directory()
    stub = _stub()
    try:
        tree = stub.checkout(*stub.pin(checkout))
    except SystemExit:
        return direct_view()
    env = {k: v for k, v in os.environ.items() if not k.startswith("FSLA_FILE_LOCK_HELD_")}
    env.update({"PYTHONPATH": str(tree), config.POINTER: str(config.directory())})
    done = subprocess.run([sys.executable, "-c", "from fsla_devtools import config; config.machine('host.build_cache')"],
                          env=env, cwd=tree, stdin=subprocess.DEVNULL, capture_output=True)
    return config.directory() if done.returncode == 0 else direct_view()


def ensure(router: dict | None = None) -> None:
    """The router running on this config, started where it is not (or restarted where its config changed), and this
    use touched; refused, before anything starts, where a tier's directory or a key file is missing. Where the config
    names the router's owner (`REMOTE`'s commit `host.router.devtools`) and this is other code, the owner's checkout
    does all of it (`bazel --router start` there, on this machine config)."""
    from fsla_devtools.locks import host

    router = router or settings()
    owner = owner_checkout(router)
    if owner is not None:
        if os.environ.get(OWNER_RUN):
            raise SystemExit(f"the router's owner ({owner}) is not the code it runs ({__file__}): its checkout under "
                             "the build cache is no fsla-devtools commit's own")
        env = {k: v for k, v in os.environ.items() if not k.startswith("FSLA_FILE_LOCK_HELD_")}
        env.update({"PYTHONPATH": str(owner), config.POINTER: str(config.directory()), OWNER_RUN: "1"})
        done = subprocess.run([sys.executable, "-m", "fsla_devtools.graph.router", "start"], env=env,
                              stdin=subprocess.DEVNULL, cwd=owner)
        if done.returncode:
            raise SystemExit(f"the router's owner (fsla-devtools {router['devtools'][:12]}, {owner}) did not start it "
                             f"(exit {done.returncode})")
        return
    providers(router)
    routes(router)
    _refuse_unready(router)
    pinned.ensure(PIN)
    if desk_runs(router):
        write_desk(router)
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
    refused = (folder / "refused").read_text().strip() if (folder / "refused").exists() else ""
    tail = "".join((folder / "nativelink.log").read_text(errors="replace").splitlines(True)[-15:]) \
        if (folder / "nativelink.log").exists() else ""
    raise SystemExit(f"the router did not start ({refused or f'NativeLink unhealthy at port {port}'}); "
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

    def stop(*_: Any) -> None:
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
    deadline = time.time() + START_SECS
    while not healthy(port) or listener(port) != proc.pid:
        if healthy(port) and listener(port) not in (None, proc.pid):
            #: another router answers on the port: this start's NativeLink never bound it
            (folder / "refused").write_text(f"port {port} is held by {_holder(listener(port))}, not this start's "
                                            f"NativeLink (pid {proc.pid}): stop that router, or give this one another "
                                            "port (host.router.port)\n")
            stop()
            return 1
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
