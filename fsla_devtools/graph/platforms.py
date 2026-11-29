"""THE MACHINE'S EXECUTION PLATFORMS, written by the front door from the dev config: a device test declares what it
needs (`pytest_tier(..., needs = ["sm_90a"])`, `bazel/private/build/gpu.bzl`), the machine declares what it offers, and
Bazel resolves (README.md#gpu-routing). No repository names a GPU provider; switching one is a dev config change.

The front door writes `@host_platforms` (`--inject_repository`, a directory named by its content under the build cache)
and registers its platforms in order (`--extra_execution_platforms`), each the first a test can take when the ones
before it cannot serve it:
- Bazel's own host platform first, as every build has it: every action that needs no GPU stays on it, so its
  execution configuration, its cache keys and the remote executor's default platform are what they were;
- `local`, this machine's device (`host.devices`: its architecture from the compute capability; its grants are
  `host.device_grants`, declared in the config and trusted, never probed -- by default `gpu_exclusive`, since the GPU
  lock admits one exclusive holder, and not the counters or the clock lock, which here an action takes itself);
- each entry of `host.gpu_platforms`, a remote GPU pool's platform with its `exec_properties` (the pool, the image, the
  executor's resources) -- only while Bazel has an executor (`host.remote_executor`, or the router's), since with none
  Bazel would run its test on this machine's device; one a router's provider serves is registered only while its box
  is up (fsla_devtools.graph.gpu), a provider of a lower rank's first (`fsla_devtools.graph.boxes.RANKS`: Modal's
  before a rented box's).

EVERY GPU PLATFORM'S EXEC PROPERTIES ARE ITS PASS'S KEY: the Command of an action on it carries them, and the action's
digest (and this machine's action cache) holds the Command. So each carries its architecture and grants
(`fsla_devtools.graph.router.routing_properties`, by which the router also routes a provider's platform to its boxes)
beside its own, and `local` also this machine's devices (`DEVICES_PROPERTY`, `host.devices` as the config names them):
a test run here is keyed on this machine's cards, one run on a pool on that pool's. Bazel's host platform carries
none of them, so no action without a GPU moves.

THE NEED SETS SERVED (`served`): every set of needs one of the registered GPU platforms satisfies, which the front door
sets as `//platforms:served`; a device test whose needs are not among them is incompatible (gpu.bzl's
`needs_compatibility`): a suite skips it and a run naming it is refused by Bazel naming
`//platforms:no_platform_serves_<its need set>`.

The backend toolchains (`//platforms:local`, `//platforms:executor`) are registered with them (`--extra_toolchains`).
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from fsla_devtools import config
from fsla_devtools.graph import devices

#: THE VOCABULARY, `//platforms`' constraint values (gpu.bzl's `NEEDS`): a device's compute capability to its
#: architecture, the capabilities a platform may grant, and the backend kinds a dev config may name
ARCHS = {"8.6": "sm_86", "9.0": "sm_90a", "10.0": "sm_100a"}
GRANTS = ("gpu_counters", "gpu_clock_lock", "gpu_exclusive")
#: the router's routing property of a platform's architecture (`fsla_devtools.graph.router.ARCH_PROPERTY`), and the
#: property of this machine's devices on `local`: they and the grants' names are no entry's own exec properties
ROUTING_ARCH = "gpu_arch"
DEVICES_PROPERTY = "gpu_devices"
BACKENDS = ("executor",)
#: a `host.gpu_platforms` entry's keys: the required ones, then the optional ones
REQUIRED = ("name", "arch", "backend")
OPTIONAL = ("grants", "exec_properties")
#: the platforms' repository, as the root module sees it, and the name of this machine's own platform
REPO = "host_platforms"
LOCAL = "local"
#: the module whose `//platforms` the written platforms name
MODULE = "@fsla_devtools//platforms"
#: Bazel's own host platform (an alias of `@platforms//host`, the default every build runs its actions on), visible to
#: every root module
HOST = "@bazel_tools//tools:host_platform"
#: the platform HOST resolves to, by its canonical name, as a flag names it in every workspace whether or not the root
#: module sees `@platforms` (Bazel 9.3.1 names the module's repository `platforms`, not `platforms+`: `bazel mod
#: dump_repo_mapping ""` in fsla and here)
HOST_RESOLVED = "@@platforms//host:host"
#: THE STRATEGIES OF BAZEL'S HOST PLATFORM under a router of boxes alone (no default route): the workspace's hermetic
#: sandbox, then local for an action tagged out of it, never the router, which serves its GPU platforms alone (checked
#: on Bazel 9.3.1: the alias HOST names no resolved platform and keeps nothing here)
HOST_STRATEGIES = "linux-sandbox,local"
_NAME = re.compile(r"[a-z][a-z0-9_]*")


def invalid(value: object) -> str | None:
    """Why a `host.gpu_platforms` value is refused, or None: a list of entries, each a name, an architecture of
    `ARCHS`, a backend of `BACKENDS`, its grants of `GRANTS` and its exec properties (strings)."""
    if not isinstance(value, list):
        return "a list of platforms"
    names = []
    for entry in value:
        if not isinstance(entry, dict):
            return f"an entry is an object, got {entry!r}"
        missing, unknown = [k for k in REQUIRED if k not in entry], sorted(set(entry) - set(REQUIRED + OPTIONAL))
        if missing or unknown:
            return f"an entry holds {list(REQUIRED)} and may hold {list(OPTIONAL)}; {entry!r} " + (
                f"lacks {missing}" if missing else f"holds {unknown}")
        name = entry["name"]
        if not isinstance(name, str) or not _NAME.fullmatch(name) or name == LOCAL:
            return f"a name is lowercase letters, digits and _, never {LOCAL!r}: got {name!r}"
        names.append(name)
        if entry["arch"] not in ARCHS.values():
            return f"{name}: arch is one of {sorted(ARCHS.values())}, got {entry['arch']!r}"
        if entry["backend"] not in BACKENDS:
            return (f"{name}: backend is one of {list(BACKENDS)} (a serverless shim has no backend yet), got "
                    f"{entry['backend']!r}")
        grants = entry.get("grants", [])
        if not isinstance(grants, list) or not set(grants) <= set(GRANTS) or len(set(grants)) != len(grants):
            return f"{name}: grants are distinct ones of {list(GRANTS)}, got {grants!r}"
        props = entry.get("exec_properties", {})
        if not isinstance(props, dict) or not all(isinstance(k, str) and "=" not in k and isinstance(v, str)
                                                  for k, v in props.items()):
            return f"{name}: exec_properties is an object of strings, got {props!r}"
        reserved = sorted(set(props) & {ROUTING_ARCH, DEVICES_PROPERTY, *GRANTS})
        if reserved:
            return (f"{name}: exec_properties {reserved} are the routing properties and the devices', written from arch, "
                    "grants and host.devices")
    if len(set(names)) != len(names):
        return f"the names are distinct, got {names}"
    return None


def grants_invalid(value: object) -> str | None:
    """Why a `host.device_grants` value is refused, or None: a list of distinct grants of `GRANTS`."""
    if not isinstance(value, list) or not set(value) <= set(GRANTS) or len(set(value)) != len(value):
        return f"distinct grants of {list(GRANTS)} expected, got {value!r}"
    return None


def grants_without_device(grants: list | None, found: list[dict]) -> str | None:
    """Why `host.device_grants` is refused beside `host.devices`, or None: a platform with no device grants nothing."""
    if grants and not found:
        return f"host.device_grants {grants} grants a device's capabilities, and host.devices names no device"
    return None


def local(found: list[dict], grants: list[str] | None = None) -> dict:
    """This machine's platform from its devices: their one architecture (none where it names no device, or a compute
    capability `ARCHS` lacks) and its grants, which are `host.device_grants` as the config declares them (`grants`
    stands in for it in a test): trusted, never verified; by default `gpu_exclusive` with a device and none without."""
    declared = config.machine("host.device_grants") if grants is None else grants
    why = grants_without_device(declared, found)
    if why:
        raise SystemExit(why)
    caps = sorted({d["compute_cap"] for d in found})
    if len(caps) > 1:
        raise SystemExit(f"host.devices names devices of compute capabilities {caps}: one platform holds one "
                         "architecture; name the devices of one")
    cap = caps[0] if caps else None
    own = {"name": LOCAL, "arch": ARCHS.get(cap) if cap else None, "cap": cap,
           "grants": list(declared) if declared is not None else (["gpu_exclusive"] if found else []), "backend": "local"}
    return own | {"exec_properties": _keyed(own, {DEVICES_PROPERTY: devices.encoded(found)} if found else {})}


def _keyed(p: dict, own: dict) -> dict[str, str]:
    """A GPU platform's exec properties: its own, then its architecture and grants (the routing properties)."""
    from fsla_devtools.graph import router

    return {**own, **router.routing_properties(p)}


def remote() -> list[dict]:
    """The remote GPU platforms registered: `host.gpu_platforms`' entries while Bazel has an executor (the direct
    `host.remote_executor`, or the router's: `fsla_devtools.graph.router.executor`), a router's provider's only while its
    box is up; each with its routing properties."""
    from fsla_devtools.graph import router

    if not router.executor():
        return []
    from fsla_devtools.graph import boxes, gpu

    routed = router.provider_platforms()
    live = gpu.up_platforms() if routed else set()
    out = []
    for entry in config.machine("host.gpu_platforms") or []:
        p = {"grants": [], "exec_properties": {}} | entry
        if p["name"] in routed and p["name"] not in live:
            continue
        out.append(p | {"exec_properties": _keyed(p, p["exec_properties"])})
    #: THE PROVIDERS' RANK: a platform of a provider of a lower rank first (Modal's before a rented box's), so Bazel
    #: takes it for every need it meets; the others keep the config's order, beside the boxes'
    last = max(boxes.RANKS.values())
    return sorted(out, key=lambda p: boxes.rank(routed[p["name"]]) if p["name"] in routed else last)


def need_set(needs: list[str]) -> str:
    """A need set's name, as gpu.bzl's `need_set` writes it: its architecture, then its grants in `GRANTS`' order, joined
    by `+`."""
    return "+".join([n for n in needs if n in ARCHS.values()] + [g for g in GRANTS if g in needs])


def served(platforms: list[dict]) -> list[str]:
    """Every need set one of `platforms` satisfies: each non-empty subset of a platform's architecture and grants."""
    out = set()
    for p in platforms:
        values = ([p["arch"]] if p["arch"] else []) + list(p["grants"])
        for bits in range(1, 1 << len(values)):
            out.add(need_set([v for i, v in enumerate(values) if bits & (1 << i)]))
    return sorted(out)


#: Bazel's refusal of a test that no registered platform serves: the constraint it names holds the test's need set
UNSERVED = re.compile(r"no_platform_serves_([A-Za-z0-9_+]+)")


def _offer(p: dict) -> str:
    return f"{p['name']} ({'+'.join(([p['arch']] if p['arch'] else []) + list(p['grants'])) or 'no architecture, no grants'})"


def unserved_hint(output: str) -> str | None:
    """THE HINT FOR AN UNSERVED NEED: where Bazel's output refuses a directly requested device test as incompatible with
    `//platforms:no_platform_serves_<needs>` (the bare message says nothing of what to do), the longer message the front
    door prints after it -- this machine's platforms, the config keys that add one (`host.gpu_platforms`, the router's
    executors) and `bazel --gpu start` for a provider's box -- or None where the output holds no such refusal. Reads
    the dev config's platforms and executors only, never a credential."""
    from fsla_devtools.graph import router

    found = UNSERVED.findall(output)
    if not found or "incompatible" not in output:
        return None
    needs = sorted(dict.fromkeys(found))
    own = local(devices.configured())
    offered = ([own] if own["arch"] or own["grants"] else []) + remote()
    named = [e["name"] for e in config.machine("host.gpu_platforms") or []]
    executors = []
    if router.mode() == "router":
        executors = [f"{router.kind_of(e)} -> {', '.join(e['platforms']) or 'none'}"
                     for e in router.settings()["executors"]]
    return "\n".join([
        f"front door: no platform on this machine serves {', '.join(needs)}, so a test that needs it is refused when "
        "named (a suite skips it).",
        "  this machine's platforms: " + (", ".join(_offer(p) for p in offered) or "none (host.devices names no device and "
                                          "no remote platform is registered)"),
        "  host.gpu_platforms names: " + (", ".join(named) or "none") + (
            "; they register only while Bazel has an executor (host.remote_executor, or the router's)"
            if named and not router.executor() else ""),
        "  router executors (host.router.executors): " + ("; ".join(executors) or "none"),
        "  A platform that has the needs is added by a host.gpu_platforms entry (README.md#gpu-routing), served by an "
        "executor key of the router; a provider's registers only while its box is up: `bazel --gpu start` (the "
        "configured provider's), then run again."])


def _platform(p: dict) -> str:
    values = ([f'"{MODULE}:{p["arch"]}"'] if p["arch"] else []) + [f'"{MODULE}:{g}"' for g in p["grants"]] + [
        f'"{MODULE}:backend_{p["backend"]}"']
    props = "".join(f"        {json.dumps(k)}: {json.dumps(v)},\n" for k, v in sorted(p["exec_properties"].items()))
    return (f'platform(\n    name = "{p["name"]}",\n    constraint_values = [\n'
            + "".join(f"        {v},\n" for v in values) + "    ],\n"
            + (f"    exec_properties = {{\n{props}    }},\n" if props else "")
            + f'    parents = ["{MODULE}:host"],\n)\n')


def build_file(own: dict, remotes: list[dict]) -> str:
    """The `@host_platforms` BUILD file: this machine's platform and the remote ones."""
    return ("# written by fsla_devtools.graph.platforms from the dev config (host.devices, host.gpu_platforms); never edited\n"
            'package(default_visibility = ["//visibility:public"])\n\n'
            + "\n".join(_platform(p) for p in [own, *remotes]))


def repository(root: Path) -> Path:
    """The `@host_platforms` directory under `root`, named by its content (written once, through a rename)."""
    text = build_file(local(devices.configured()), remote())
    where = root / hashlib.sha256(text.encode()).hexdigest()[:16]
    if not (where / "BUILD.bazel").is_file():
        where.mkdir(parents=True, exist_ok=True)
        (where / "REPO.bazel").write_text("")
        tmp = where / f".BUILD.bazel.{hashlib.sha256(str(where).encode()).hexdigest()[:8]}"
        tmp.write_text(text)
        tmp.replace(where / "BUILD.bazel")
    return where


def rc_lines(root: Path) -> list[str]:
    """The workspace rc's lines: the repository injected, its platforms registered in order and the backends' toolchains."""
    where = repository(root)
    own, remotes = local(devices.configured()), remote()
    platforms = [HOST, *(f"@{REPO}//:{p['name']}" for p in [own, *remotes])]
    toolchains = [f"{MODULE}:local", f"{MODULE}:executor"]
    sets = served([own, *remotes])
    from fsla_devtools.graph import router

    routing = router.settings() if config.machine("host.remote") == "router" else None
    #: Bazel's host platform's alone: a line for this machine's own (`local`) would keep a remote test here too, since
    #: Bazel filters a test's strategies by its target's platform, not its test exec group's
    kept = ([f"build --allowed_strategies_by_exec_platform={HOST_RESOLVED}={HOST_STRATEGIES}"]
            if routing and router.provider_platforms(routing) and not router.buildbuddy(routing) else [])
    return [f"common --inject_repository={REPO}={where}",
            f"common --extra_execution_platforms={','.join(platforms)}",
            f"common --extra_toolchains={','.join(toolchains)}",
            *([f"common --{MODULE}:served={','.join(sets)}"] if sets else []), *kept]


__all__ = ["ARCHS", "BACKENDS", "DEVICES_PROPERTY", "GRANTS", "HOST", "LOCAL", "REPO", "build_file", "invalid", "local",
           "need_set", "rc_lines", "remote", "repository", "served"]
