"""THE CAPABILITY MATCH, one function every layer that matches a step's declared needs against what a destination offers
uses (Blake, 2026-11-29): the router's placement (a desk card's grants, fsla_devtools.graph.router.card_serves; a box's
platforms, fsla_devtools.graph.placement), the gate over each `runs` entry (fsla_devtools.hermetic: the terminal's
capabilities, none, `TERMINAL`), and the machine scheduler's validation of a task (T168). A need is a word of
`@fsla_devtools//platforms` (bazel/private/build/gpu.bzl's `NEEDS`): an architecture, a device of any architecture, or a
grant -- a lock or a capability only a worker of ours grants. Standard library only: the hermetic check runs it on a
workspace's own interpreter.
"""
from __future__ import annotations

import re
from collections.abc import Iterable

#: THE VOCABULARY, gpu.bzl's `NEEDS` (its order): the architectures, a device of any of them, and the grants
#: (fsla_devtools.graph.platforms.ARCHS, GRANTS; a test holds the three to one list)
VOCABULARY = ("sm_86", "sm_90a", "sm_100a", "gpu_device", "gpu_counters", "gpu_clock_lock", "gpu_exclusive", "host_quiet")
#: THE PACKAGE WHOSE CONSTRAINT VALUES ARE NEEDS, as a label names it from this module's workspace or another's
_PACKAGE = re.compile(r"^@{0,2}(?:fsla_devtools[+~]*)?//platforms:([A-Za-z0-9_]+)$")
#: A DEVICE OF ANY ARCHITECTURE: every executor with an architecture offers it
DEVICE = "gpu_device"
#: WHAT A PROGRAM `bazel run` STARTS IS OFFERED: nothing -- it runs on the terminal, with no worker to take a lock or
#: hold a device for it
TERMINAL: tuple[str, ...] = ()


def need_of(label: str) -> str | None:
    """A constraint's need word (`@fsla_devtools//platforms:sm_90a` -> `sm_90a`), or None where it is no need."""
    found = _PACKAGE.match(label.strip())
    return found.group(1) if found and found.group(1) in VOCABULARY else None


def needs_of(labels: Iterable[str]) -> list[str]:
    """The need words among constraint labels, each once, in their order."""
    return list(dict.fromkeys(n for n in (need_of(label) for label in labels) if n))


def unmet(needs: Iterable[str], offers: Iterable[str]) -> list[str]:
    """THE MATCH: the needs `offers` does not meet, in their order -- an architecture, `gpu_device` (met by any
    architecture offered) and each grant, each by its own word; [] where every need is met."""
    offered = set(offers)
    device = any(o.startswith("sm_") for o in offered)
    return [n for n in dict.fromkeys(needs) if n not in offered and not (n == DEVICE and device)]


#: A STEP'S MEMORY NEED (Blake, 2026-12-02: actions declare a memory need that the router places on and the worker
#: enforces): BuildBuddy's own exec property, which its executors size an action by (`<n>MB`, `<n>GB`, or bytes), so one
#: declaration sizes a step on every executor -- a compile's (fsla's `bazel/cuda.bzl`) and a test's (the `memory_gb` of
#: fsla-devtools' `pytest_tier`, `device_lane` and `device_routing`)
MEMORY = "EstimatedMemory"
#: its units, binary: a megabyte here is Bazel's `--local_resources=memory` one (MiB), as a desk worker's part is
_UNITS = {"": 1, "b": 1, "k": 2**10, "kb": 2**10, "kib": 2**10, "m": 2**20, "mb": 2**20, "mib": 2**20, "g": 2**30,
          "gb": 2**30, "gib": 2**30, "t": 2**40, "tb": 2**40, "tib": 2**40}
_SIZE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([A-Za-z]*)\s*$")


def memory_mb(value: object) -> int | None:
    """A memory need's whole MB (rounded up) from its property's value (`MEMORY`: `3400MB`, `8GB`, a number of bytes),
    or None where it states none or no size."""
    found = _SIZE.match(str(value)) if value not in (None, "") else None
    if not found or found.group(2).lower() not in _UNITS:
        return None
    size = float(found.group(1)) * _UNITS[found.group(2).lower()]
    return -(-int(size) // 2**20) if size > 0 else None
