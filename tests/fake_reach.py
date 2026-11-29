"""The reach table declared for a test's router value that is not about it (fsla_devtools.graph.cache_reach): `declared`
names each cache tier (a tier of this machine by its folder's name, BuildBuddy's `buildbuddy`) and gives the desk and
each executor entry the reads and writes the samples give them -- the desk its disk then every shared tier, writing this
machine's; BuildBuddy's executor BuildBuddy alone; a provider its own tiers then every shared one, writing its own and
this machine's. A value already declaring them, or too malformed to, is returned as it is."""
from __future__ import annotations

import re
from pathlib import Path

_NAME = re.compile(r"[a-z][a-z0-9_]*")
OWN = {"nebius": ["disk"], "modal": ["volume"]}


def declared(value):
    if not isinstance(value, dict) or not isinstance(value.get("cache"), list):
        return value
    out, cache, taken = dict(value), [], set()
    for i, t in enumerate(value["cache"]):
        if isinstance(t, dict) and "name" not in t and ("path" in t or "buildbuddy" in t):
            name = "buildbuddy" if "buildbuddy" in t else Path(str(t["path"])).name
            if not _NAME.fullmatch(name) or name in taken or name in ("disk", "volume"):
                name = f"t{i}"
            t = {"name": name, **t}
        if isinstance(t, dict) and "name" in t:
            taken.add(t["name"])
        cache.append(t)
    out["cache"] = cache
    local = [t["name"] for t in cache if isinstance(t, dict) and "path" in t and "name" in t]
    bb = [t["name"] for t in cache if isinstance(t, dict) and "buildbuddy" in t and "name" in t]
    out.setdefault("desk", {"reads": ["disk", *local, *bb], "writes": local})
    if isinstance(value.get("executors"), list):
        executors = []
        for e in value["executors"]:
            if isinstance(e, dict) and "reads" not in e and "writes" not in e:
                kind = next((k for k in ("buildbuddy", "modal", "nebius") if k in e), None)
                if kind == "buildbuddy":
                    e = {**e, "reads": list(bb), "writes": list(bb)}
                elif kind:
                    e = {**e, "reads": [*OWN[kind], *local, *bb], "writes": [*OWN[kind], *local]}
            executors.append(e)
        out["executors"] = executors
    return out
