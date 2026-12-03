"""THE REACH TABLE (Blake, 2026-11-29: each provider entry declares the cache tiers it READS, nearest first, and WRITES;
the router derives every store chain from them, nothing wired per provider; health replaces best-effort): which cache
tiers each place a step can run reads and writes, the one source every store chain of the router and of a box's worker
is derived from (`fsla_devtools.graph.router`, `fsla_devtools.graph.gpu`), the presence rule's (the NativeLink fork's
`platform_router` `reach`), and placement's data-movement term (T118) reads.

THE TIERS have names (`router.router`):
- SHARED tiers, the router's: each `cache` tier's `name` -- a directory on this machine (`{"name", "path", "size_gb"}`,
  fastest first) or BuildBuddy's cache (`{"name", "buildbuddy": {...}}`, last). The router reaches every one;
- OWN tiers, an entry's alone (`OWN`): the desk's `disk` (Bazel's disk cache, which Bazel keeps itself), a Nebius
  box's `disk` (its worker's CAS, kept across a stop), a Modal sandbox's `volume` (the Modal Volume; its `disk`, the
  sandbox's own, goes with the sandbox). Only its entry reads or writes one, so no entry's reach counts it present;
  but a box's disk is A LIVE COPY while the box is up (T114's open finding, ruled by the presence rule): its worker serves
  it on the box and its first tunnel brings it here (`router.own_store`, down from the start, `start_down`), and it is
  the last, read-only tier of Bazel's CAS and of the presence rule's source, as the desk executor's working store is --
  so an output whose every tier of this machine was down when it was written is served by copying it from where it
  was made, never "Missing digest" while a live copy exists.

THE ENTRIES, each `{"reads": [names], "writes": [names]}` (`router.router.desk`, and each executor entry beside its
`platforms`): `desk`, what Bazel on this machine reads and where its uploads land (the router's CAS and AC as Bazel
sees them); `buildbuddy`, the BuildBuddy executor's (BuildBuddy's own cache alone); each provider kind's, its boxes'.
Its reads are nearest first, its own tiers before the shared ones; it writes only tiers it reads. A provider writes a
tier of this machine the desk reads (Bazel reads its outputs there) and never BuildBuddy's (its BuildBuddy key is
read-only); the BuildBuddy executor reaches BuildBuddy's cache alone. The desk entry may run steps itself
(`router.desk_runs`: NativeLink's worker in the router's process), reading what Bazel reads.

THE DATA-MOVEMENT TERM (Blake, 2026-11-29: placement's data-movement cost reads the same table): what a step's inputs
lack of an entry's reads is copied before it goes there (THE PRESENCE RULE, below), so placement weighs it -- the fork
surveys each candidate's reach (its place request's `absent`: blobs and bytes) and the placer prices the copy at
`copy_rate` (megabytes a second, `COPY_MB_S` unless `router.router.copy_mb_s` names a tier's) and BuildBuddy's transfer
price (fsla_devtools.graph.placement).

THE SHAPE (`table`), for every reader of it:
    {"tiers": {name: {"kind": "local", "path", "size_gb"} | {"kind": "buildbuddy", "endpoint"}},
     "own": {entry: [names]},
     "entries": {entry: {"reads": [names], "writes": [names]}}}
`entries` keys: "desk", "buildbuddy" (where the router has the BuildBuddy executor) and each provider kind.

HEALTH (Blake, 2026-11-29): every shared tier, in every chain that reaches it, sits behind its health state (the fork's
`health` store, `HEALTH`): a tier that fails or answers nothing for `timeout_s` is down and absent, at once to every
call -- nothing present in it, nothing read from it, a write to it skipped and never replayed -- while a probe in the
background asks it every `recheck_s`; when it answers it rejoins as it is (no resync: content addressing means it can
only lack blobs). Every chain is a union (`fast_slow_union`): a blob any live
tier holds is present. A down tier's state is the router's at run time: its log (`health: the tier is down`) and its
metrics, not this table.

THE PRESENCE RULE (`presence`): before the router hands a step to an entry's scheduler, every input of it sits in a tier
the entry reads that the router reaches, else the router copies it from any live copy (`SOURCE`, every shared tier) into
the nearest live tier the entry reads; an input in no live tier refuses the step. So a box's output, on this machine's
tiers alone, reaches BuildBuddy only when a BuildBuddy action reads it, and only that action's inputs go
(2026-11-29-p93-provider-outputs-reach-buildbuddy-only-on-demand); a box that reads BuildBuddy reads what only
BuildBuddy holds itself.
"""
from __future__ import annotations

import re
from typing import Any

#: each entry's own tiers: only it reaches them (the desk's is Bazel's disk cache, Bazel's own)
OWN = {"desk": ("disk",), "buildbuddy": (), "nebius": ("disk",), "modal": ("disk", "volume")}
#: the entry Bazel on this machine is
DESK = "desk"
_NAME = re.compile(r"[a-z][a-z0-9_]*")
#: every shared tier's health in every chain (the fork's `health` store): down after `timeout_s` with no answer or
#: no byte moved, then absent at once to every call while a probe in the background asks it every `recheck_s`
HEALTH = {"timeout_s": 10, "recheck_s": 30}
#: the store every live copy the router reaches is read from: the presence rule's source
SOURCE = "REACH_SOURCE"
#: a directory whose whole tree was in an entry's reach is taken as still there this long (the fork's
#: `verified_ttl_s`): steps sharing an environment's tree check it once in that time
VERIFIED_TTL_SECS = 300
LOCAL, BUILDBUDDY = "local", "buildbuddy"


# -- the table -------------------------------------------------------------------------------------------------------


def _shared(cache: list[dict]) -> dict[str, dict]:
    out = {}
    for t in cache:
        if "buildbuddy" in t:
            out[t["name"]] = {"kind": BUILDBUDDY, "endpoint": t["buildbuddy"].get("endpoint", "")}
        else:
            out[t["name"]] = {"kind": LOCAL, "path": t["path"], "size_gb": t["size_gb"]}
    return out


def entry_name(entry: dict) -> str:
    """An executor entry's name in the table: its kind."""
    return next(k for k in entry if k not in ("platforms", "reads", "writes"))


def table(router: dict) -> dict[str, Any]:
    """THE REACH TABLE of a valid router value (the module docstring's shape)."""
    entries = {DESK: {"reads": list(router["desk"]["reads"]), "writes": list(router["desk"]["writes"])}}
    for e in router.get("executors", []):
        entries[entry_name(e)] = {"reads": list(e["reads"]), "writes": list(e["writes"])}
    return {"tiers": _shared(router["cache"]), "own": {name: list(OWN[name]) for name in entries},
            "entries": entries}


def _names_invalid(what: str, value: Any, own: tuple[str, ...], shared: dict[str, dict]) -> str | None:
    """Why an entry's `reads`/`writes` are refused, or None."""
    if not isinstance(value, dict) or "reads" not in value or "writes" not in value:
        return f"{what} declares the tiers it reads (nearest first) and writes: {{\"reads\": [...], \"writes\": " \
               f"[...]}} (docs/specs/router/router.md#the-reach-table)"
    reads, writes = value["reads"], value["writes"]
    for key, names in (("reads", reads), ("writes", writes)):
        if not isinstance(names, list) or not all(isinstance(n, str) for n in names) or len(set(names)) != len(names):
            return f"{what}'s {key} is a list of tier names, each once, got {names!r}"
        unknown = [n for n in names if n not in shared and n not in own]
        if unknown:
            return f"{what}'s {key} names {unknown}: neither a cache tier's name ({list(shared)}) nor its own " \
                   f"({list(own)})"
    if not reads:
        return f"{what} reads at least one tier"
    if [n for n in reads if n in own] != reads[:sum(n in own for n in reads)]:
        return f"{what} reads its own tiers ({list(own)}) first, nearest first, then the shared ones: got {reads}"
    if [n for n in reads if n in own] != [n for n in own if n in reads]:
        return f"{what}'s own tiers go in the order {list(own)}: got {reads}"
    if not set(writes) <= set(reads):
        return f"{what} writes {sorted(set(writes) - set(reads))}, which it does not read"
    return None


def invalid(router: dict, kinds: list[str]) -> str | None:
    """Why the router value's reach is refused, or None: every cache tier named, each name once; the desk's entry and
    each executor's (`kinds`, the entries' kinds in order) declaring reads and writes of known tiers; the BuildBuddy
    executor reaching BuildBuddy's cache alone; a provider writing a tier of this machine and never BuildBuddy's, and
    reading BuildBuddy only with the tier's read-only `providers_key_file`."""
    names = [t.get("name") for t in router["cache"]]
    for i, name in enumerate(names):
        if not isinstance(name, str) or not _NAME.fullmatch(name):
            return f"cache tier {i} names itself (`name`: lowercase letters, digits, _), got {name!r}"
        if name in {n for own in OWN.values() for n in own}:
            return f"cache tier {i}'s name {name!r} is an entry's own tier's ({sorted({n for o in OWN.values() for n in o})})"
    if len(set(names)) != len(names):
        return f"two cache tiers share a name: {names}"
    shared = _shared(router["cache"])
    local = [n for n, t in shared.items() if t["kind"] == LOCAL]
    bb = next((n for n, t in shared.items() if t["kind"] == BUILDBUDDY), None)
    why = _names_invalid("the desk", router.get("desk"), OWN[DESK], shared)
    if why:
        return why
    if not set(router["desk"]["writes"]) & set(shared):
        return "the desk writes a cache tier (Bazel's uploads land there)"
    for i, (e, kind) in enumerate(zip(router.get("executors", []), kinds, strict=True)):
        what = f"executor {i} ({kind})"
        if kind == BUILDBUDDY and not bb:
            return f"{what} needs the BuildBuddy cache tier last: its actions read their inputs from BuildBuddy's CAS"
        why = _names_invalid(what, e, OWN[kind], shared)
        if why:
            return why
        reads, writes = e["reads"], e["writes"]
        if kind == BUILDBUDDY:
            if reads != [bb] or writes != [bb]:
                return f"{what} reaches BuildBuddy's cache alone: reads [{bb!r}], writes [{bb!r}]"
            continue
        if not set(writes) & set(local):
            return f"{what} writes a tier of this machine ({local}): Bazel reads its outputs there"
        if not set(writes) & set(local) & set(router["desk"]["reads"]):
            return f"{what} writes {writes}, none of which the desk reads ({router['desk']['reads']}): a step's outputs " \
                   "the client reads land in a tier the desk reads"
        if bb in writes:
            return f"{what} never writes BuildBuddy's cache: its BuildBuddy key is read-only"
        if bb in reads and "providers_key_file" not in router["cache"][-1]["buildbuddy"]:
            return f"{what} reads BuildBuddy's cache, so the BuildBuddy tier names providers_key_file: the read-only " \
                   "key its workers read BuildBuddy with (docs/specs/router/router.md#the-reach-table)"
    return None


# -- the store chains ------------------------------------------------------------------------------------------------


def tier_store(name: str) -> str:
    """A shared tier's CAS store in the router's config: behind its health state."""
    return f"TIER_{name.upper()}"


def _direction(write: bool, fill: bool) -> str:
    return {(True, True): "both", (True, False): "update", (False, True): "get", (False, False): "read_only"}[
        (write, fill)]


def chain(tiers: list[tuple[dict, bool, bool]]) -> dict:
    """A store over `tiers`, nearest first, each `(store spec, written, filled)`: a write goes to every written tier, a
    read to the nearest holding the blob, filling the nearer tiers marked filled; presence is any tier's (a union, so
    a tier that lacks what another holds -- a skipped write -- counts nothing against it). With no tier written a write
    is drained."""
    if len(tiers) == 1 and not tiers[0][1]:
        return {"fast_slow_union": {"fast": tiers[0][0], "fast_direction": "read_only", "slow": {"noop": {}},
                                    "slow_direction": "read_only"}}
    return _chain(tiers)


def _chain(tiers: list[tuple[dict, bool, bool]]) -> dict:
    (spec, write, fill), rest = tiers[0], tiers[1:]
    if not rest:
        return spec
    return {"fast_slow_union": {"fast": spec, "fast_direction": _direction(write, fill), "slow": _chain(rest),
                                "slow_direction": "both" if any(w for _, w, _ in rest) else "read_only"}}


def _ref(name: str) -> dict:
    return {"ref_store": {"name": name}}


def router_chain(router: dict, entry: str, own: list[str] = ()) -> dict | None:
    """The router's CAS over the shared tiers `entry` reads, as the router serves them: Bazel's (the desk's: its local
    tiers and BuildBuddy, a read filling the local tiers it writes, then the OWN TIERS the router reaches, `own`, by their
    store names, read-only and last) or a provider's boxes' server (this machine's tiers it reads, a read filling the
    nearer of them). None where it reads none."""
    t = table(router)
    e, shared = t["entries"][entry], t["tiers"]
    names = [n for n in e["reads"] if n in shared and (entry == DESK or shared[n]["kind"] == LOCAL)]
    if not names:
        return None
    return chain([*((_ref(tier_store(n)), n in e["writes"], shared[n]["kind"] == LOCAL) for n in names),
                  *((_ref(name), False, False) for name in own)])


def source(router: dict, own: list[str] = ()) -> dict:
    """THE PRESENCE RULE's source, every live copy: every shared tier, read-only, the nearest first, then the own tiers
    the router reaches (`own`, by their store names: a provider's box's disk through its box, the desk executor's working
    store)."""
    shared = table(router)["tiers"]
    return chain([*((_ref(tier_store(n)), False, False) for n in shared), *((_ref(name), False, False) for name in own)])


def presence(router: dict, schedulers: dict[str, str]) -> dict:
    """The fork's `platform_router` `reach`: each entry's scheduler (`schedulers`: entry -> scheduler name) reads the
    shared tiers its entry reads and takes a copy into them, nearest first (the router writes every shared tier)."""
    t = table(router)
    children = {}
    for entry, scheduler in schedulers.items():
        names = [tier_store(n) for n in t["entries"][entry]["reads"] if n in t["tiers"]]
        if names:
            children[scheduler] = {"reads": names, "copy_to": names}
    return {"source": SOURCE, "children": children, "verified_ttl_s": VERIFIED_TTL_SECS}


def health(name: str, backend: dict, start_down: bool = False) -> dict:
    """A tier behind its health state (the fork's `health` store); one usually away (a box's own disk) `start_down`,
    absent until its first probe answers, so no caller waits on it."""
    return {"health": {"name": name, "backend": backend, **HEALTH, **({"start_down": True} if start_down else {})}}


#: THE DATA-MOVEMENT TERM'S RATES (Blake, 2026-11-29: placement's data-movement cost reads the reach table): the megabytes
#: a second a copy into or out of a tier moves, by its kind, unless `router.router.copy_mb_s` names the tier's own -- a
#: tier of this machine a local disk's, BuildBuddy's the home link's (a placeholder, as the time value is: set the
#: machine's)
COPY_MB_S = {LOCAL: 500.0, BUILDBUDDY: 10.0}


def copy_rate(router: dict, entry: str) -> float:
    """The megabytes a second the presence rule's copy for `entry` moves: an input it lacks comes from a live copy into
    the nearest tier it reads, and one of them crosses the home link where BuildBuddy is either -- BuildBuddy's rate where
    the entry reads BuildBuddy alone or the router has a BuildBuddy tier (the other live copies of what a provider lacks
    are BuildBuddy's and the boxes'), a local disk's where no BuildBuddy tier exists."""
    t = table(router)
    rates = router.get("copy_mb_s", {})
    bb = next((n for n, v in t["tiers"].items() if v["kind"] == BUILDBUDDY), None)
    if bb is None:
        local = [n for n, v in t["tiers"].items() if v["kind"] == LOCAL]
        return min(float(rates.get(n, COPY_MB_S[LOCAL])) for n in local)
    return float(rates.get(bb, COPY_MB_S[BUILDBUDDY]))


def reads_buildbuddy(router: dict, entry: str) -> bool:
    """Whether `entry` reads BuildBuddy's cache."""
    t = table(router)
    return any(t["tiers"].get(n, {}).get("kind") == BUILDBUDDY for n in t["entries"][entry]["reads"])


def entry_reach(router: dict, entry: str) -> dict:
    """What a box's worker is given of the table: its entry's `reads` and `writes`, and each shared tier's kind."""
    t = table(router)
    return {**t["entries"][entry], "kinds": {n: v["kind"] for n, v in t["tiers"].items()}}


def worker_chain(entry: str, reach: dict, own: dict[str, dict], router_cas: dict, buildbuddy_cas: dict | None) -> dict:
    """A box's worker's CAS (`reach`: its `entry_reach`) behind its own working store (`own["disk"]`, always nearest:
    NativeLink's worker runs an action from a filesystem store's links): the entry's reads in order -- its own tiers
    (`own`: name -> store spec, filled and written as declared), the tiers of this machine it reads as one
    (`router_cas`, the router's server for it, through the tunnels: written where it writes them, never filled, so a
    read of BuildBuddy stays off the home link), BuildBuddy's cache directly (`buildbuddy_cas`, read-only, behind its
    health state in the box's own view). The router's server carries the box's results and its link to this machine,
    so it is no tier the box can do without: it has no health state there."""
    kinds = reach["kinds"]
    tiers: list[tuple[dict, bool, bool]] = [(own["disk"], True, True)]
    desk_seen = False
    for n in reach["reads"]:
        if n == "disk":
            continue
        if n in OWN[entry]:
            tiers.append((own[n], n in reach["writes"], True))
        elif kinds[n] == LOCAL:
            if not desk_seen:
                desk_seen = True
                written = any(kinds.get(m) == LOCAL for m in reach["writes"])
                tiers.append((router_cas, written, False))
        elif buildbuddy_cas is not None:
            tiers.append((health(n, buildbuddy_cas), False, False))
    return chain(tiers)


__all__ = ["BUILDBUDDY", "COPY_MB_S", "DESK", "HEALTH", "LOCAL", "OWN", "SOURCE", "VERIFIED_TTL_SECS", "chain",
           "copy_rate", "entry_name",
           "entry_reach", "health", "invalid", "presence", "reads_buildbuddy", "router_chain", "source", "table",
           "tier_store", "worker_chain"]
