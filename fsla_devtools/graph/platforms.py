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
  Bazel would run its test on this machine's device; a platform a router's provider serves also carries the router's
  routing properties (its architecture and grants: `fsla_devtools.graph.router.routing_properties`), by which the
  router routes its actions to the provider's boxes, and is registered only while its box is up
  (fsla_devtools.graph.gpu);
- the `unmatched` platforms last, one an architecture with every grant, whose backend fails the analysis of a test
  that resolved onto it, naming its needs and this machine's platforms: Bazel's own failure names neither.

The backend toolchains (`//platforms:local`, `//platforms:executor`, and the generated `unmatched`) are registered with
them (`--extra_toolchains`).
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
#: the router's routing property of a platform's architecture (`fsla_devtools.graph.router.ARCH_PROPERTY`): it and the
#: grants' names are no entry's own exec properties
ROUTING_ARCH = "gpu_arch"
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
#: the platform HOST resolves to, as a flag names it in every workspace that depends on this module (whose `platforms`
#: is the registry's module, canonically `platforms+`, whether or not the root module sees it)
HOST_RESOLVED = "@@platforms+//host:host"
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
        if not isinstance(name, str) or not _NAME.fullmatch(name) or name == LOCAL or name.startswith("unmatched"):
            return f"a name is lowercase letters, digits and _, never {LOCAL!r} or unmatched*: got {name!r}"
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
        reserved = sorted(set(props) & {ROUTING_ARCH, *GRANTS})
        if reserved:
            return f"{name}: exec_properties {reserved} are the router's routing properties, written from arch and grants"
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
    return {"name": LOCAL, "arch": ARCHS.get(cap) if cap else None, "cap": cap,
            "grants": list(declared) if declared is not None else (["gpu_exclusive"] if found else []),
            "backend": "local", "exec_properties": {}}


def remote() -> list[dict]:
    """The remote GPU platforms registered: `host.gpu_platforms`' entries while Bazel has an executor (the direct
    `host.remote_executor`, or the router's: `fsla_devtools.graph.router.executor`), a router's provider's with its
    routing properties."""
    from fsla_devtools.graph import router

    if not router.executor():
        return []
    from fsla_devtools.graph import gpu

    routed = router.provider_platforms()
    live = gpu.up_platforms() if routed else set()
    out = []
    for entry in config.machine("host.gpu_platforms") or []:
        p = {"grants": [], "exec_properties": {}} | entry
        if p["name"] in routed:
            if p["name"] not in live:
                continue
            p["exec_properties"] = {**p["exec_properties"], **router.routing_properties(p)}
        out.append(p)
    return out


def described(own: dict, remotes: list[dict]) -> str:
    """This machine's platforms in one sentence, for the failure of a test none satisfies."""
    def one(p: dict) -> str:
        arch = p["arch"] or ("no GPU" if not p.get("cap") else f"compute capability {p['cap']}, which no architecture names")
        return f"{p['name']} ({arch}; grants {', '.join(p['grants']) or 'nothing'})"
    from fsla_devtools.graph import gpu, router

    declared = len(config.machine("host.gpu_platforms") or [])
    routed = router.provider_platforms()
    down = sorted(set(routed) - (gpu.up_platforms() if routed else set()))
    if down:
        rest = (f"; host.gpu_platforms {down}: served by a box that is not up (`bazel --gpu start` starts it)"
                + "".join(f"; {one(p)}" for p in remotes))
    elif remotes:
        rest = "; host.gpu_platforms: " + "; ".join(one(p) for p in remotes)
    elif declared:
        rest = (f"; host.gpu_platforms' {declared} entries are not registered while no executor is set "
                "(host.remote_executor, or the router's)")
    else:
        rest = "; host.gpu_platforms names none"
    return (f"This machine's execution platforms: {one(own)} from host.devices{rest}. A remote GPU platform is an entry "
            "of host.gpu_platforms in the dev config's host.json, registered while an executor is set (host.remote_executor, "
            "or the router's) (README.md#gpu-routing)")


def _platform(p: dict) -> str:
    values = ([f'"{MODULE}:{p["arch"]}"'] if p["arch"] else []) + [f'"{MODULE}:{g}"' for g in p["grants"]] + [
        f'"{MODULE}:backend_{p["backend"]}"']
    props = "".join(f"        {json.dumps(k)}: {json.dumps(v)},\n" for k, v in sorted(p["exec_properties"].items()))
    return (f'platform(\n    name = "{p["name"]}",\n    constraint_values = [\n'
            + "".join(f"        {v},\n" for v in values) + "    ],\n"
            + (f"    exec_properties = {{\n{props}    }},\n" if props else "")
            + f'    parents = ["{MODULE}:host"],\n)\n')


def unmatched_names() -> list[str]:
    return [f"unmatched_{arch}" for arch in ARCHS.values()]


def build_file(own: dict, remotes: list[dict]) -> str:
    """The `@host_platforms` BUILD file: this machine's platform, the remote ones, the `unmatched` ones and their backend."""
    last = [{"name": name, "arch": name.removeprefix("unmatched_"), "grants": list(GRANTS), "backend": "unmatched",
             "exec_properties": {}} for name in unmatched_names()]
    return ("# written by fsla_devtools.graph.platforms from the dev config (host.devices, host.gpu_platforms); never edited\n"
            'load("@fsla_devtools//bazel/private/build:gpu.bzl", "gpu_backend")\n\n'
            'package(default_visibility = ["//visibility:public"])\n\n'
            + "\n".join(_platform(p) for p in [own, *remotes, *last])
            + f'\ngpu_backend(\n    name = "unmatched_backend",\n    unmatched = {json.dumps(described(own, remotes))},\n)\n\n'
            'toolchain(\n    name = "unmatched",\n'
            f'    exec_compatible_with = ["{MODULE}:backend_unmatched"],\n'
            '    toolchain = ":unmatched_backend",\n'
            f'    toolchain_type = "{MODULE}:backend",\n)\n')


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
    names = [LOCAL, *(p["name"] for p in remote()), *unmatched_names()]
    platforms = [HOST, *(f"@{REPO}//:{name}" for name in names)]
    toolchains = [f"{MODULE}:local", f"{MODULE}:executor", f"@{REPO}//:unmatched"]
    from fsla_devtools.graph import router

    routing = router.settings() if config.machine("host.remote") == "router" else None
    kept = ([f"build --allowed_strategies_by_exec_platform={HOST_RESOLVED}={HOST_STRATEGIES}"]
            if routing and router.provider_platforms(routing) and not router.buildbuddy(routing) else [])
    return [f"common --inject_repository={REPO}={where}",
            f"common --extra_execution_platforms={','.join(platforms)}",
            f"common --extra_toolchains={','.join(toolchains)}", *kept]


__all__ = ["ARCHS", "BACKENDS", "GRANTS", "HOST", "LOCAL", "REPO", "build_file", "described", "invalid", "local",
           "rc_lines", "remote", "repository", "unmatched_names"]
