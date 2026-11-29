"""THE ROUTER: the build path that is not the default (`host.remote` "router"), NativeLink on this machine as the one
endpoint every Bazel command speaks to (README.md#the-router). The front door starts it when a command needs it
(`ensure`), configures it from the dev config's `host.router`, points Bazel at it (`--remote_cache`, and
`--remote_executor` where it serves an executor) and stops it under the idle rule.

- THE RELEASE is pinned (`pins/nativelink_pin.json`): our fork's (Blake, 2026-11-29), upstream v1.9.0 plus the
  `platform_router` scheduler, installed by `fsla_devtools.pinned` under `host.tools_dir`.
- THE CONFIG is generated (`nativelink_config`): the cache tiers fastest first, each a filesystem store, and BuildBuddy's
  last, written through; the executors, routed to by each action's platform (THE ROUTES, below). A credential is a key
  file's path: the supervisor reads
  it at start and hands NativeLink its config through a pipe (`/dev/fd/N`), so no key is in a file, a command line, the
  process list or a log; NativeLink's output is scrubbed of the keys and of header values before it is logged.
- ONE PER MACHINE: a supervisor process (`serve`) owns NativeLink; the router's file lock serializes a start, a stop and
  a check of its state (`state.json` under `host.build_cache`'s `router/`); a start waits for NativeLink's health
  (`/status`) answered by the NativeLink it started -- the process listening on its port, never another router's
  that holds the port (`listener`) -- and refuses naming the port's holder. A config that changed restarts it.
- THE IDLE RULE: every command through it touches `used`; the supervisor stops NativeLink once `host.server_idle_secs`
  passed since and no Bazel server on the machine is alive -- the router outlives the last server it served by a poll.

The forwarding and tier stores follow the router test (NativeLink v1.9.0, 2026-11-29): the CAS write-through to
BuildBuddy behind the local tiers, the AC a local tier over a completeness check of BuildBuddy's (a bare grpc AC store
cannot fill a faster tier), the Execute leg's key sent by Bazel (the credential helper, `fsla_devtools.graph.credentials`)
and forwarded, since NativeLink's grpc scheduler holds no header of its own.

THE ROUTES (Blake, 2026-11-29: NativeLink gets a platform-routing scheduler in our own fork; `routes`): the instance's
scheduler is the fork's `platform_router`, which sends each action, by its platform properties, to a named child:
- the BuildBuddy entry's grpc scheduler, the default: every action no route takes, so Bazel's host platform (the CPU
  work, its properties `host.remote_exec_properties`) and a GPU platform the entry serves as a BuildBuddy pool; with
  no BuildBuddy entry the router refuses such an action, naming its properties;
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

THE PRESENCE RULE, below). Its route
  takes the actions of the platforms the entry serves, by the properties the router gives such a platform
  (`routing_properties`, written into its `exec_properties` by `fsla_devtools.graph.platforms`): its architecture
  (`gpu_arch`: sm_90a) and each capability it grants, with the platform's own exec properties but its consumable
  one (`gpu_slots`, `SLOTS`); a box's worker declares the same (`worker_properties`).

THE PRESENCE RULE (Blake, 2026-11-29; the lab: fsla-scratch workflows/c7074ef4/cold-inputs-progress.md): what the router
reports present -- its CAS's FindMissingBlobs, whose BuildBuddy tier alone answers it (NativeLink's fast_slow never asks
the fast tier beside a writable slow one) -- every executor it dispatches to reaches. So with the BuildBuddy tier a box
reads, after the router's copy, BuildBuddy itself (read-only, on the tier's `providers_key_file`: `direct`, written into
the box's worker by fsla_devtools.graph.gpu); and a box's outputs are written through to BuildBuddy
(`PROVIDER_CAS`), since a BuildBuddy action reading one would find it neither there nor in Bazel's hands (built
without the bytes, Bazel rewinds the box's action without end). A box's read never reaches BuildBuddy through the router.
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
from fsla_devtools.graph import placement, platforms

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
#: BuildBuddy's settings: the required keys, then the optional ones (a provider's are its own: `_provider_invalid`)
SETTINGS = {"buildbuddy": (("key_file",), ("endpoint",))}
#: the BuildBuddy cache tier's: its key, and the providers' read-only one (THE PRESENCE RULE, below)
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
#: the router's own copy of the CAS (its local tiers) and its AC's local tier, served to a provider's boxes
LOCAL_CAS = "LOCAL_CAS"
LOCAL_AC = "LOCAL_AC"
#: what a provider's boxes read and write under THE PRESENCE RULE with the BuildBuddy tier: reads the router's copy
#: alone, writes it and BuildBuddy (`nativelink_config`)
PROVIDER_CAS = "PROVIDER_CAS"
#: the named schedulers (the fork's platform_router takes named top-level children)
ROUTER = "ROUTER"
#: how long a child scheduler may take to answer the platform router (the fork's `child_timeout_s`, 1.9.0-fsla.2): past
#: it an unreachable BuildBuddy is skipped at the router's start (else NativeLink never listens: its capabilities wait
#: for every child) and an action for it refused UNAVAILABLE, which Bazel retries, then runs here (`FALLBACK`)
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
    if not all(isinstance(v, str) and v for v in value.values()):
        return f"{kind}'s settings are strings, got {value!r}"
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
            why = _kind_invalid("buildbuddy", tier["buildbuddy"], TIER_SETTINGS)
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
    served: dict[str, list[tuple[int, str]]] = {}
    for i, entry in enumerate(executors):
        kinds = [k for k in KINDS if isinstance(entry, dict) and k in entry]
        if len(kinds) != 1 or sorted(entry) != sorted([kinds[0], "platforms"]):
            return f"executor {i} is one of {list(KINDS)} with its \"platforms\", got {entry!r}"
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
            #: a need set any providers may serve (the router places each step); BuildBuddy's pool serves its own alone
            if p in served and (kinds[0] not in PROVIDERS or any(k not in PROVIDERS for _, k in served[p])):
                return f"platform {p!r} is served by executors {[j for j, _ in served[p]]} and {i}: a platform the " \
                       "BuildBuddy entry serves is its pool's alone"
            served.setdefault(p, []).append((i, kinds[0]))
        if kinds[0] in PROVIDERS and HOST_PLATFORM in names:
            return f"executor {i} ({kinds[0]}) serves GPU platforms, never \"{HOST_PLATFORM}\": Bazel's host platform's " \
                   "actions are the BuildBuddy entry's, the routes' default"
        if kinds[0] == "buildbuddy" and "buildbuddy" not in cache[-1]:
            return f"executor {i} (buildbuddy) needs the BuildBuddy cache tier last: its actions read their inputs " \
                   "from BuildBuddy's CAS, which the router writes through"
    kinds = [next(k for k in KINDS if k in e) for e in executors]
    twice = sorted({k for k in kinds if k in PROVIDERS and kinds.count(k) > 1})
    if twice:
        return f"executors name {twice} twice: a provider kind is one entry (its box's state is the kind's)"
    if kinds.count("buildbuddy") > 1:
        return f"executors name {kinds.count('buildbuddy')} BuildBuddy entries: one, the routes' default, serves its " \
               "platforms"
    if "buildbuddy" in cache[-1] and any(k in PROVIDERS for k in kinds) \
            and "providers_key_file" not in cache[-1]["buildbuddy"]:
        return "the BuildBuddy tier serves a router with box providers, so it names providers_key_file: a read-only " \
               "BuildBuddy key the providers' workers read what only BuildBuddy holds with (README.md#the-presence-rule)"
    if port + WORKER_PORT_OFFSET + sum(k in PROVIDERS for k in kinds) > 65536:
        return f"port {port} leaves no room for the providers' worker APIs (port + {WORKER_PORT_OFFSET} + index)"
    return None


def expanded(value: dict) -> dict:
    """A valid router value with its paths and key files' `~` expanded, its port and executors filled in."""
    def kind(entry: dict) -> dict:
        return {k: (str(Path(v).expanduser()) if k.endswith("key_file") else v) for k, v in entry.items()}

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
    """Each platform provider entries serve, to their kinds in the config's order (none off the router)."""
    if router is None:
        router = settings() if config.machine("host.remote") == "router" else None
    if not router:
        return {}
    out: dict[str, list[str]] = {}
    for e in router["executors"]:
        if kind_of(e) in PROVIDERS:
            for p in e["platforms"]:
                out.setdefault(p, []).append(kind_of(e))
    return out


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
    declared = {p["name"]: p for p in (config.machine("host.gpu_platforms") if gpu_platforms is None
                                       else gpu_platforms) or []}
    out = []
    for e in router["executors"]:
        kind = kind_of(e)
        if kind not in PROVIDERS:
            continue
        index = len(out)
        served = []
        for name in e["platforms"]:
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
                    "worker_port": router["port"] + WORKER_PORT_OFFSET + index, "buildbuddy": direct(router)})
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


def direct(router: dict) -> dict | None:
    """THE PRESENCE RULE's last tier for a provider's workers: BuildBuddy itself, read-only, `{"endpoint", "key_file"}`
    (the tier's `providers_key_file`), where the router's cache has the BuildBuddy tier; else None."""
    bb = tier(router)
    return {"endpoint": bb.get("endpoint", BUILDBUDDY), "key_file": bb["providers_key_file"]} \
        if bb and "providers_key_file" in bb else None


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
    for name, schedulers in served.items():
        route = {"match": found[name], "place": schedulers}
        if route not in out:
            out.append(route)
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
    return {k: {"values": [str(max(int(v) for v in vs))] if k in CONSUMABLE else vs}
            for k, vs in sorted(values.items())}


def uploads() -> bool:
    """Whether a local build uploads its results: `host.remote_upload`, and never through a router with the BuildBuddy
    tier, which writes every upload through to BuildBuddy (the router test: only a forwarded action's missing inputs
    cross)."""
    router = settings()
    return config.machine("host.remote_upload") and not (router and tier(router))


#: NO LOCK-IN (Blake, 2026-11-29): under a router of executors an action whose remote execution fails (BuildBuddy out,
#: the router down) runs on this machine instead, its output then in the router's own copy for the providers -- while no
#: provider serves a GPU platform: Bazel 9.3.1 runs a fallen-back action here whatever its platform (an H100 platform's
#: test on this machine's card, its result under the H100's key), and refusing local execution to that platform
#: (`--allowed_strategies_by_exec_platform`) crashes it ("A remote local fallback strategy must be set"; the lab,
#: fsla-scratch workflows/c7074ef4/cold-inputs-progress.md)
FALLBACK = "--remote_local_fallback"
#: NO LOCAL FALLBACK where the providers serve GPU platforms (T108's desk proof, 2026-11-29): a step the router refuses
#: at dispatch -- no provider covers it, has budget, is healthy -- must fail naming why, never run here; a user rc may set
#: `--remote_local_fallback` (a BuildBuddy rc does), so it is unset, written after the user rc
NO_FALLBACK = "--noremote_local_fallback"


def rc_lines() -> list[str]:
    """The machine rc's lines for the router's cache, and its local fallback where it serves executors: on (`FALLBACK`)
    while no provider serves a GPU platform, off (`NO_FALLBACK`) where one does (the executor's own lines are the front
    door's, `executor`)."""
    router = settings()
    if not router:
        return []
    fallback = []
    if router["executors"]:
        fallback = [f"build {NO_FALLBACK if provider_platforms(router) else FALLBACK}"]
    return [f"common --remote_cache={endpoint(router)}", *fallback]


# -- NativeLink's config ---------------------------------------------------------------------------------------------


def _key(path: str) -> str:
    """A key's place in the config: the key file's path, filled by the supervisor alone (`filled`)."""
    return f"@@KEY:{path}@@"


def _endpoint(address: str) -> dict:
    return {"address": address, **({"tls_config": {"use_native_roots": True}} if address.startswith("grpcs://") else {})}


def nativelink_config(router: dict) -> dict:
    """NativeLink's config for the router, its keys' places holding their files' paths.

    The stores (the router test, router-test/router-ac.json5, NativeLink v1.9.0): CAS = the filesystem tiers fastest
    first (nested fast_slow), then BuildBuddy's grpc CAS, written through; AC = a filesystem tier on the slowest local
    tier over completeness_checking(BuildBuddy's grpc AC, CAS) -- a bare grpc AC store answers no size and fails every
    fill. The schedulers (THE ROUTES, the module docstring; the fork's proof, nativelink-fork/proof/router-gpu.json5):
    the instance's is `ROUTER`, the platform router, its routes the providers' platforms (`routes`), its default the
    BuildBuddy entry's grpc scheduler, forwarding Bazel's key header (`forward_headers`), where there is one; each
    provider a simple scheduler (its properties exact, its resources minimum) and its boxes' server on 127.0.0.1: the
    worker API, and the router's own copy as their CAS and AC (`LOCAL_CAS`, `LOCAL_AC`), so a box reads the inputs
    Bazel uploaded and writes its outputs and results here; with the BuildBuddy tier its outputs written through to
    BuildBuddy too (`PROVIDER_CAS`, THE PRESENCE RULE), its reads still the router's copy alone; Bazel reads them from
    the CAS and AC, whose fast tiers they are."""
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
    #: the router's own copy, never written through: what a provider's boxes read and write (`LOCAL_CAS`, `LOCAL_AC`)
    stores.append({"name": LOCAL_CAS, "ref_store": {"name": slow}})
    stores.append({"name": LOCAL_AC, "filesystem": {"content_path": f"{local[-1]['path']}/ac",
                                                    "temp_path": f"{local[-1]['path']}/tmp-ac",
                                                    "eviction_policy": {"max_bytes": AC_GB * GIB}}})
    bb = tier(router)
    if bb:
        address, headers = bb.get("endpoint", BUILDBUDDY), {HEADER: _key(bb["key_file"])}
        for name, kind in (("BB_CAS", "cas"), ("BB_AC", "ac")):
            stores.append({"name": name, "grpc": {"instance_name": "", "endpoints": [_endpoint(address)],
                                                  "store_type": kind, "headers": headers}})
        stores.append({"name": "CAS", "fast_slow": {"fast": {"ref_store": {"name": slow}},
                                                    "slow": {"ref_store": {"name": "BB_CAS"}}}})
        stores.append({"name": "AC", "fast_slow": {"fast": {"ref_store": {"name": LOCAL_AC}}, "slow": {
            "completeness_checking": {"backend": {"ref_store": {"name": "BB_AC"}},
                                      "cas_store": {"ref_store": {"name": "CAS"}}}}}})
        #: THE PRESENCE RULE's other direction: a box's output is written through to BuildBuddy, so a BuildBuddy action
        #: reading it finds it (Bazel, building without the bytes, cannot upload what it never downloaded: it rewinds
        #: the box's action without end); a box's read stays on the router's copy (BuildBuddy behind an update-only
        #: tier over nothing is never read), and presence is BuildBuddy's, which the boxes read directly
        stores.append({"name": PROVIDER_CAS, "fast_slow": {
            "fast": {"ref_store": {"name": LOCAL_CAS}},
            "slow": {"fast_slow": {"fast": {"ref_store": {"name": "BB_CAS"}}, "fast_direction": "update",
                                   "slow": {"noop": {}}}}}})
    else:
        stores.append({"name": "CAS", "ref_store": {"name": LOCAL_CAS}})
        stores.append({"name": "AC", "ref_store": {"name": LOCAL_AC}})
    services: dict[str, Any] = {"cas": [{"instance_name": "", "cas_store": "CAS"}],
                                "ac": [{"instance_name": "", "ac_store": "AC"}],
                                "bytestream": [{"instance_name": "", "cas_store": "CAS"}],
                                "capabilities": [{"instance_name": ""}], "health": {}}
    out: dict[str, Any] = {"stores": stores}
    servers = [{"name": "bazel", "listener": {"http": {"socket_address": f"127.0.0.1:{router['port']}"}},
                "services": services}]
    if router["executors"]:
        bb, boxes = buildbuddy(router), providers(router)
        placed = routes(router)
        out["schedulers"] = [{"name": ROUTER, "platform_router": {
            "routes": placed, **({"default_scheduler": BUILDBUDDY_SCHEDULER} if bb else {}),
            "child_timeout_s": CHILD_TIMEOUT_SECS,
            **({"placer": {"socket": str(placer_socket()), "max_retries": placement.MAX_RETRIES,
                           "headers": list(placement.HEADERS)}} if placed else {})}}]
        if bb:
            out["schedulers"].append({"name": BUILDBUDDY_SCHEDULER, "grpc": {
                "endpoint": _endpoint(bb.get("endpoint", BUILDBUDDY)), "forward_headers": [HEADER]}})
        box_cas = PROVIDER_CAS if tier(router) else LOCAL_CAS
        for box in boxes:
            keys = {k for p in box["platforms"] for k in p["properties"]}
            out["schedulers"].append({"name": box["scheduler"], "simple": {"supported_platform_properties": {
                **{k: "minimum" if k in CONSUMABLE else "exact" for k in sorted(keys)}, TIMEOUT: "ignore"},
                **PROVIDER_RETRIES, "no_worker_action_timeout_s": NO_WORKER_SECS}})
            servers.append({"name": f"worker_api_{box['scheduler'].lower()}",
                            "listener": {"http": {"socket_address": f"127.0.0.1:{box['worker_port']}"}},
                            "services": {"worker_api": {"scheduler": box["scheduler"]},
                                         "cas": [{"instance_name": "", "cas_store": box_cas}],
                                         "ac": [{"instance_name": "", "ac_store": LOCAL_AC}],
                                         "bytestream": [{"instance_name": "", "cas_store": box_cas}],
                                         "capabilities": [{"instance_name": ""}]}})
        services["execution"] = [{"instance_name": "", "cas_store": "CAS", "scheduler": ROUTER}]
        services["capabilities"] = [{"instance_name": "", "remote_execution": {"scheduler": ROUTER}}]
    out["servers"] = servers
    return out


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


def ensure(router: dict | None = None) -> None:
    """The router running on this config, started where it is not (or restarted where its config changed), and this
    use touched; refused, before anything starts, where a tier's directory or a key file is missing."""
    from fsla_devtools.locks import host

    router = router or settings()
    providers(router)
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
    #: THE PLACER first, on its socket, before NativeLink can ask it
    if routing and routes(routing):
        placement.serve(routing, folder)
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
