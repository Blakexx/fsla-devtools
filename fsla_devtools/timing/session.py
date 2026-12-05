"""THE TIMING SESSION PROGRAM: one interleaved session over timing entries, measured as a DEVICE ACTION and stored by
its store step (`device_session`, bazel/private/build/session.bzl: no session runs by hand, Blake 2026-11-29).

    bazel build //measure:session_entmax     # measured on the platform its needs route it to, stored by the store step
    python -m fsla_devtools.timing.session --runfiles DIR --manifest PATH --action DIR   # what the action runs

`device_session` builds everything a session needs -- each entry's BUNDLE (its code, its library, its build's facts, its
stamped commit), each cell's description, and the session's manifest -- and its action starts this program on them.
Nothing outlives the run: the program starts `processes_per_bundle` entry workers per bundle
(`fsla_devtools.timing.entry_worker`, each a process of its own on the bundle's interpreter, with the bundle's runfiles as
its whole import path), and stops every worker before it writes.

IT TAKES NO LOCK (Blake, 2026-11-29: the worker enforces each action's declared needs, in one place): its worker's
entrypoint holds what the session's needs name for the whole action -- its card to itself (`gpu_exclusive`), the
machine quiet (`host_quiet`), the clock locked (`gpu_clock_lock`, at the card's default or its stated level) --
before the program starts. THE CLOCK IT RAN AT IS RECORDED: the level the worker locked (`fsla_devtools.locks.clock
.locked`), or none -- the card's own clocks (Blake, 2026-11-27: real-world performance is measured at the card's own
clocks, a locked clock kept for isolation work) -- and the clock reader's readings before and after. A locked session
names a clock reader, which proves the lock (`clock.within`); a session claiming `locked` runs only where its worker
locked the clock.

In order, it: reads the machine's devices; sets every entry up on every cell it takes, in each process of its bundle,
BEHIND A BARRIER, each worker reporting the digest of the code it draws cells with and the file each bound module was
loaded from -- an entry drawing with other code than its cell's description names, or loading a bound module from
outside its bundle, in any process, is that member's failure; refuses two stopwatches; FAILS when no member set up,
naming the first refusal; reads the clock (and proves it on the lock where one is held); warms each member in each of its
processes past `WARMUP_FLOOR` calls; then times rounds x reps, every rep in a fresh random order SEEDED FROM THE RUN'S
ID (the seed is stored), each call after its first preceded by the entry's untimed reset (`fsla_devtools.timing.Timed`);
reads the clock again. It writes `session.json` and its sample directory into DIR, the action's output
(`fsla_devtools.results.store_step`'s `sample.json`: the label, semantics, provenance and run, a timing); the target's
store step stores it, once. The semantics are what ran -- every entry's description, its bundle's content digest and
environment, the cells, rounds, reps, warm-up and processes per bundle, the clock it ran at, and the machine's devices
-- and the provenance is each bundle's stamped commit. A refusal, a clock off the lock, two stopwatches, a worker lost
or nothing set up exits non-zero and writes no sample.

THE PRIMITIVE IS ONE ACTION OF `rounds` x `reps` (Blake, 2026-12-03): one set of processes, set up and warmed once, times
every member `rounds` times. A SPLIT SESSION (`device_session(actions = k)`, bazel/private/build/session.bzl; `rounds.py`)
runs the program on k manifests of `rounds / k` rounds, each with a `first_round` (its first round's index in the session:
every sample's `round` counts from it, and the process shares too); the actions' directories are assembled into the
session's sample by `fsla_devtools.timing.rounds`. With k = 1 the action's record is the session's.

PROCESSES PER BUNDLE (`device_session(processes_per_bundle = N)`, default 1; Blake, 2026-11-30): a member's timed calls
are SPREAD over the N processes of its bundle -- round r's rep k goes to process (r x reps + k) mod N, so each process
takes its share of every member's calls -- and POOLED: each member's record holds `pooled`, its median over every timed
call (`ms`), each process's median (`processes`) and their SPREAD, the largest less the smallest (`spread_ms`; none at
N = 1). A difference between two bundles' entries smaller than that spread is a difference between processes, and the
verdict refuses it (`fsla_devtools.results.verdict`); each sample names its `process`.

THE TIME SPLIT: the record's `split` holds where the run's wall seconds went, on the host's monotonic clock -- `start`
(the workers' starts, each to its first answer), `cell` (every member's set-up: its cell drawn and its entry built),
`warmup` (the warm-up calls, resets out), `timed` (the timed calls, resets out), `reset` (every reset, warm-up and timed)
and `other` (the devices, the clock reads and the drops), summing to `wall`; each member's record holds its own `cell_s`
and `reset_s`.

THE MEMORY PASS (`device_session(memory = True)`, `mode` `memory`, stored at its own label) takes each entry on each cell
alone: the caching allocator's peak over its calls and what it holds outside it, `memory.json`.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import random
import shutil
import statistics
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from ..locks import clock
from ..results.store import run_id
from . import interpreter, stopwatch
from .pool import EntryWorker, Pool
from .stopwatch import busy

#: launches of each entry discarded before any is recorded: the first build schedules and warm caches
WARMUP_FLOOR = 10
#: the clock a session ran at where its worker locked none: the card's own
UNLOCKED = "unlocked"
#: the claim of a session that runs only on a locked clock (its needs name `gpu_clock_lock`)
LOCKED = "locked"


class Refused(RuntimeError):
    """A session that cannot be measured or stored: the run fails, and nothing is stored."""


@dataclass
class Member:
    """One entry on one cell in a session. `record` is what the session keeps of it (`id`, `owner`, `cell`, `executor`,
    then `status` and its `error`, `built`, `instrument`, `loaded`, `cell_s`, `reset_s` and, once timed, `pooled`);
    `setup` the workers' set-up request; `draw` the draw digest its cell's description states; `bundle`, when given, the
    directory every module the set-up names in `binds` must be loaded from; `workers` its bundle's processes, one a
    process, each holding the member set up as `ident:<process>`."""

    record: dict
    workers: list[EntryWorker]
    setup: dict
    draw: str
    bundle: str | None = None
    ident: str = ""

    def at(self, process: int) -> str:
        return f"{self.ident}:{process}"


#: THE TIME SPLIT'S SHARES (the module's docstring), each in seconds
SPLIT = ("start", "cell", "warmup", "timed", "reset", "other")


def interleave(members: list[Member], *, rounds: int, reps: int, warmup: int, seed: int, env: dict | None = None,
               portable: Callable[[str], str] = str, split: dict | None = None,
               first_round: int = 0) -> tuple[list[dict], list[str]]:
    """Set every member up in each of its processes behind the barrier, warm each process of it, and time `rounds` x
    `reps`, each rep in a fresh order drawn from `seed`, a member's call in rep k of round r on its process
    (r x reps + k) mod N, r counting from `first_round` (an action of a split session: its first round's index, so the
    processes' shares balance across the session's rounds as they do in one action); returns the samples in the order
    taken and the stopwatches the live members time with, and adds the set-up's, warm-up's, timed calls' and
    resets' seconds to `split`. A member that cannot set up in a process or fails a call is recorded and dropped; two
    stopwatches, or a worker that dies, raise."""
    env = env if env is not None else {}
    split = split if split is not None else {}
    for share in ("cell", "warmup", "timed", "reset"):
        split.setdefault(share, 0.0)
    set_up: list[tuple[Member, int]] = []
    try:
        for member in members:
            member.record.update(cell_s=0.0, reset_s=0.0)
            first = None
            for process, worker in enumerate(member.workers):
                began = time.perf_counter()
                reply = worker.ask({"op": "setup", "id": member.at(process), "env": env, **member.setup},
                                   member.record["id"])
                took = time.perf_counter() - began
                member.record["cell_s"] += took
                split["cell"] += took
                where = f"in process {process} of {len(member.workers)}: " if len(member.workers) > 1 else ""
                if "failed" in reply:
                    member.record.update(status="failed", error=where + portable(reply["failed"]))
                    break
                set_up.append((member, process))
                ready = reply["ready"]
                outside = {name: path for name, path in ready.get("loaded", {}).items()
                           if member.bundle is not None and not path.startswith(member.bundle.rstrip("/") + "/")}
                if ready["draw"] != member.draw:
                    member.record.update(status="failed", error=where + "the entry's worker draws cells with other code "
                                                                        "than its cell's description names")
                    break
                if outside:
                    member.record.update(status="failed", error=where + "loaded from outside the entry's bundle: " +
                                         ", ".join(f"{name} from {portable(path)}" for name, path in sorted(outside.items())))
                    break
                first = first or ready
            else:
                #: set up in every process: the first process's build is the member's
                member.record.update(status="ok", built=first["built"], instrument=first["instrument"])
                if member.bundle is not None:
                    member.record["loaded"] = {name: os.path.relpath(path, member.bundle)
                                               for name, path in sorted(first.get("loaded", {}).items())}
        #: THE BARRIER: every entry has set up in every process before any timed call
        live = [m for m in members if m.record.get("status") == "ok"]
        instruments = sorted({m.record["instrument"] for m in live})
        if len(instruments) > 1:
            raise Refused(f"one session, one stopwatch: its entries time with {instruments}")

        def call(member: Member, process: int, what: str, share: str) -> float | None:
            """One call on one process, or None where the ENTRY failed it: that entry's domain failure, recorded and
            dropped from the session while the rest are timed (a worker that DIES is the session's)."""
            began = time.perf_counter()
            reply = member.workers[process].ask({"op": "call", "id": member.at(process), "env": env}, what)
            took = time.perf_counter() - began
            if "failed" in reply:
                split[share] += took
                member.record.update(status="failed", error=portable(reply["failed"]))
                live.remove(member)
                return None
            reset_s = reply.get("reset_s", 0.0)
            member.record["reset_s"] += reset_s
            split["reset"] += reset_s
            split[share] += took - reset_s
            return reply["ms"], reply["gpu_ms"], reply["kernels"], reply.get("ops", [])

        for _ in range(warmup):
            for member in list(live):
                for process in range(len(member.workers)):
                    if member in live:
                        call(member, process, "warmup", "warmup")
        rng, samples = random.Random(seed), []
        for rnd in range(first_round, first_round + rounds):
            for rep in range(reps):
                for position, member in enumerate(rng.sample(live, len(live))):
                    process = (rnd * reps + rep) % len(member.workers)
                    took = call(member, process, member.record["id"], "timed")
                    if took is not None:
                        samples.append({"member": member.record["id"], "round": rnd, "rep": rep, "position": position,
                                        "process": process, "ms": took[0], "gpu_ms": took[1], "kernels": took[2],
                                        "ops": took[3]})
    finally:
        for member, process in set_up:
            if member.workers[process].alive:
                try:
                    member.workers[process].ask({"op": "drop", "id": member.at(process)}, "drop")
                except RuntimeError as e:
                    #: a drop fails on a fault a call left behind (a device error is sticky): the members' own errors name it
                    failed = [f"{m.record['id']} ({m.record.get('owner')}): {m.record.get('error')}"
                              for m in members if m.record.get("error")]
                    raise RuntimeError(f"{e}\nthe members' errors before it:\n" + ("\n".join(failed) or "none")) from e
    for member in members:
        if member.record.get("status") == "ok":
            member.record["pooled"] = pooled([s for s in samples if s["member"] == member.record["id"]],
                                             len(member.workers))
    return samples, instruments


def pooled(samples: list[dict], processes: int) -> dict:
    """A MEMBER'S POOLED TIME: the median over its timed calls in every process of its host time (`ms`) and its GPU time
    (`gpu_ms`, the stopwatch's two), each process's median host time (`processes`, in process order) and their spread, the
    largest less the smallest (`spread_ms`), None where fewer than two processes timed it."""
    by = [[s["ms"] for s in samples if s["process"] == process] for process in range(processes)]
    medians = [statistics.median(ms) for ms in by if ms]
    out = {"breakdown": breakdown(samples)}
    return {"ms": statistics.median([s["ms"] for s in samples]) if samples else None,
            "gpu_ms": statistics.median(gpu) if (gpu := [s["gpu_ms"] for s in samples if s.get("gpu_ms") is not None])
            else None, "processes": medians,
            "calls": [len(ms) for ms in by], "spread_ms": max(medians) - min(medians) if len(medians) > 1 else None, **out}


def breakdown(samples: list[dict]) -> dict | None:
    """A MEMBER'S BREAKDOWN, the median call: the host window [0, `host_us`] and each kernel's window in it (`kernels`: name,
    `start_us`, `end_us`, each the median over the calls, the kernels in the order they start), over the calls that ran the
    most common number of kernels (`calls`; a call that ran another number is `others`); where the windows overlap
    (`overlap_us`, the time two or more ran at once) and where none ran (`idle_us`, the device waiting on the host); and,
    where the session traced the host, its top-level operations' windows the same way (`ops`, over those calls that ran
    their most common number of operations)."""
    if not samples or not all(s.get("kernels") for s in samples):
        return None
    counts = statistics.multimode(len(s["kernels"]) for s in samples)
    n = max(counts)
    kept = [s for s in samples if len(s["kernels"]) == n]
    kernels = [{"name": kept[0]["kernels"][i][0],
                "start_us": statistics.median(s["kernels"][i][1] for s in kept),
                "end_us": statistics.median(s["kernels"][i][2] for s in kept)} for i in range(n)]
    host_us = statistics.median(s["ms"] for s in kept) * 1000.0
    spans = sorted((k["start_us"], k["end_us"]) for k in kernels)
    union = busy(spans)
    return {"host_us": host_us, "kernels": kernels, "calls": len(kept), "others": len(samples) - len(kept),
            "overlap_us": sum(e - s for s, e in spans) - union, "idle_us": max(host_us - union, 0.0),
            "ops": _median_windows([s.get("ops") or [] for s in kept])}


def _median_windows(calls: list[list]) -> list[dict]:
    """Windows (name, start, end) of the calls that hold their most common number of windows, each the median over them."""
    if not any(calls):
        return []
    n = max(statistics.multimode(len(c) for c in calls))
    kept = [c for c in calls if len(c) == n]
    return [{"name": kept[0][i][0], "start_us": statistics.median(c[i][1] for c in kept),
             "end_us": statistics.median(c[i][2] for c in kept)} for i in range(n)]


def check_shape(rounds: int, reps: int, warmup: int, what: str, processes: int = 1) -> None:
    if warmup < WARMUP_FLOOR or reps % 2 == 0 or rounds < 1 or processes < 1:
        raise ValueError(f"{what}: warmup at least {WARMUP_FLOOR}, odd reps, a round and a process a bundle, got "
                         f"{warmup}, {reps}, {rounds}, {processes}")


def seed_of(run: str) -> int:
    """The order's seed, from the run's identity: two runs never walk the same order, and a run's is reproducible."""
    return int(hashlib.sha256(run.encode()).hexdigest()[:16], 16)


def devices() -> list[dict]:
    """The machine's devices as `nvidia-smi` names them; none where it is absent, and none to an action told it sees no
    card (`CUDA_VISIBLE_DEVICES` empty, a CPU action on the desk's one worker: its sandbox mounts no device, so the tool
    exits 255 there, T270)."""
    smi = shutil.which("nvidia-smi")
    if smi is None or os.environ.get("CUDA_VISIBLE_DEVICES") == "":
        return []
    done = subprocess.run([smi, "--query-gpu=name,driver_version,compute_cap", "--format=csv,noheader"],
                          capture_output=True, text=True, timeout=120)
    if done.returncode:
        raise Refused(f"nvidia-smi could not name the machine's devices (exit {done.returncode}): {done.stderr.strip()}")
    return [dict(zip(("name", "driver", "compute_cap"), (f.strip() for f in line.split(",")), strict=True))
            for line in done.stdout.splitlines() if line.strip()]


def box_identity() -> str | None:
    """THE BOX THE ACTION RAN ON, as its machine names it: the uuids of every card its `nvidia-smi` lists, sorted and
    joined by `+` -- the machine's cards, never only the one its action holds (the desk's one worker lists them all), so
    two actions of one machine agree; a resumed box keeps its cards and a replaced one has others. None where no card is
    named (the tool absent, or an action told it sees no card). A record names its box by it, and the assembly of a
    session's rounds (`fsla_devtools.timing.rounds`) refuses rounds of more than one."""
    smi = shutil.which("nvidia-smi")
    if smi is None or os.environ.get("CUDA_VISIBLE_DEVICES") == "":
        return None
    done = subprocess.run([smi, "--query-gpu=uuid", "--format=csv,noheader"], capture_output=True, text=True, timeout=120)
    if done.returncode:
        raise Refused(f"nvidia-smi could not name the machine's cards (exit {done.returncode}): {done.stderr.strip()}")
    uuids = sorted(line.strip() for line in done.stdout.splitlines() if line.strip())
    return "+".join(uuids) or None


def _read(runfiles: Path, path: str) -> dict:
    return json.loads((runfiles / path).read_text())


def _worker(pool: Pool, runfiles: Path, entry: dict, process: int = 0) -> EntryWorker:
    root = str(runfiles / entry["bundle"]["root"])
    return pool.worker({"python": interpreter(runfiles, entry["bundle"]["venv"]), "cwd": root, "pythonpath": root,
                        "instance": process})


def _portable(runfiles: Path) -> Callable[[str], str]:
    """A message with the runfiles' and the home's paths taken out: a record names no machine path."""
    home = str(Path.home())
    roots = sorted({str(runfiles) + "/", os.path.realpath(runfiles) + "/"}, key=len, reverse=True)

    def portable(text: str) -> str:
        for root in roots:
            text = text.replace(root, "")
        return text.replace(home + "/", "~/")

    return portable


def _members(entries: list[dict], runfiles: Path, pool: Pool, run: str, cells: dict, processes: int) -> list[Member]:
    """One member an entry and a cell, set up in each of its bundle's `processes` workers."""
    members = []
    for entry in entries:
        workers = [_worker(pool, runfiles, entry, process) for process in range(processes)]
        for cell_path in entry["cells"]:
            cell = cells.setdefault(cell_path, _read(runfiles, cell_path))
            i = len(members)
            members.append(Member(
                record={"id": f"m{i}", "owner": entry["owner"], "cell": cell["name"], "executor": entry["executor"]},
                workers=workers, draw=cell["draw"], bundle=os.path.realpath(runfiles / entry["bundle"]["root"]),
                ident=f"{run}:{i}",
                setup={"executor": entry["executor"], "cell": {k: cell[k] for k in ("name", "data", "params")},
                       "params": entry["params"], "binds": entry["binds"]}))
    return members


def _described(entry: dict, bundles: dict, cells: dict) -> dict:
    bundle = bundles[entry["owner"]]
    return {"owner": entry["owner"], "kind": entry["kind"], "executor": entry["executor"], "params": entry["params"],
            "binds": entry["binds"], "cells": [cells[c] for c in entry["cells"]],
            "bundle": {"digest": bundle["digest"], "environment": bundle["environment"]}}


def _nothing_set_up(name: str, records: list[dict]) -> Refused:
    first = next((r for r in records if r.get("error")), None)
    return Refused(f"no member of {name} set up, so nothing was measured; the first refusal, "
                   f"{first['owner']} on {first['cell']}:\n{first['error']}" if first else
                   f"{name} has no member: its entries take no cell")


def measure(manifest: dict, runfiles: Path, *, run: str, scratch: Path, read_devices=devices,
            read_box=box_identity) -> tuple[dict, dict, dict]:
    """What the manifest declares, measured: `(output, semantics, provenance)`, the output written into `scratch`
    (`session.json`; a memory pass's `memory.json`). A session, each member's calls spread over the
    `processes_per_bundle` processes of its bundle and pooled; or a memory pass (`memory`). Raises `Refused` for what
    fails the run. It takes no lock: the clock it runs at is the one its worker locked (`clock.locked`), or the card's
    own."""
    p = manifest
    if p.get("mode") == "memory":
        return memory(p, runfiles, run=run, scratch=scratch, read_devices=read_devices)
    first_round = p.get("first_round", 0)
    processes = p.get("processes_per_bundle", 1)
    check_shape(p["rounds"], p["reps"], p["warmup"], p["session"], processes)
    trace = p.get("trace", ["cuda"])
    if (trace and "cuda" not in trace) or set(trace) - set(stopwatch.TRACES):
        raise Refused(f"{p['session']} traces {trace}: a session traces nothing, `cuda`, or `cuda` and `cpu`")
    entries = [_read(runfiles, path) for path in p["entries"]]
    reader = _read(runfiles, p["clock"]) if p.get("clock") else None
    bundles = {e["owner"]: _read(runfiles, e["bundle"]["manifest"]) for e in [*entries, *([reader] if reader else [])]}
    portable = _portable(runfiles)

    cfg = clock.locked()
    if cfg is None and p["claim"] == LOCKED:
        raise Refused(f"{p['session']} claims a locked clock and its worker locked none: its needs name "
                      "`gpu_clock_lock`, which its worker's entrypoint takes")
    if cfg is not None and reader is None:
        raise Refused(f"the clock is locked at {cfg['mhz']} MHz and {p['session']} names no clock reader to prove it")
    seed, pool, split = seed_of(run), Pool(), {}
    began = time.perf_counter()
    try:
        facts = {"devices": read_devices()}
        box = read_box()

        def read_clock() -> float | None:
            if reader is None:
                return None
            return _worker(pool, runfiles, reader).ask({"op": "clock", "executor": reader["executor"]},
                                                       "the clock reader")["ghz"]

        cells: dict = {}
        members = _members(entries, runfiles, pool, run, cells, processes)
        before = read_clock()
        if not clock.within(before, cfg):
            raise Refused(f"CLOCK: the device reads {before} GHz before the session, off the lock at {cfg['ghz']} GHz")
        samples, instruments = interleave(members, rounds=p["rounds"], reps=p["reps"], warmup=p["warmup"], seed=seed,
                                          portable=portable, split=split, first_round=first_round,
                                          env={stopwatch.TRACE: ",".join(trace)})
        after = read_clock()
    finally:
        split["start"] = pool.start_s()
        pool.close()
    split["wall"] = time.perf_counter() - began
    split["other"] = split["wall"] - sum(split.get(share, 0.0) for share in SPLIT if share != "other")
    records = [m.record for m in members]
    session = {"session": p["session"], "run": run, "claim": p["claim"], "instrument": instruments[0] if instruments else None,
               "rounds": p["rounds"], "reps": p["reps"], "warmup": p["warmup"], "processes_per_bundle": processes,
               "first_round": first_round, "trace": trace,
               "seed": seed, "clock": {"declared": cfg["ghz"] if cfg else None, "locked": cfg is not None,
                                       "mhz": cfg["mhz"] if cfg else None, "before": before, "after": after},
               "split": {f"{share}_s": split.get(share, 0.0) for share in (*SPLIT, "wall")},
               "machine": facts, "box": box, "bundles": bundles, "members": records, "samples": samples}
    scratch.mkdir(parents=True, exist_ok=True)
    (scratch / "session.json").write_text(json.dumps(session, sort_keys=True))
    if not any("built" in r for r in records):
        raise _nothing_set_up(p["session"], records)
    if not clock.within(after, cfg):
        raise Refused(f"CLOCK: the device reads {after} GHz after the session, off the lock at {cfg['ghz']} GHz")
    semantics = {"session": p["session"], "claim": p["claim"], "rounds": p["rounds"], "reps": p["reps"],
                 "warmup": p["warmup"], "processes_per_bundle": processes,
                 "clock": LOCKED if cfg is not None else UNLOCKED, "clock_mhz": cfg["mhz"] if cfg else None,
                 "machine": facts, "entries": [_described(e, bundles, cells) for e in entries],
                 "clock_reader": _described(reader, bundles, cells) if reader else None}
    provenance = {"run": run, "box": box,
                  "checkouts": {owner: bundle["stamp"] for owner, bundle in sorted(bundles.items())}}
    return session, semantics, provenance


def memory(manifest: dict, runfiles: Path, *, run: str, scratch: Path, read_devices=devices) -> tuple[dict, dict, dict]:
    """THE MEMORY PASS: each entry on each cell alone (its worker holding what its needs name) -- the caching
    allocator's peak over its `calls` (each after the reset of the call before), what stayed allocated, and the bytes
    it holds outside the allocator. A member that cannot set up is that row's failure; none that ran fails the pass."""
    p = manifest
    entries = [_read(runfiles, path) for path in p["entries"]]
    bundles = {e["owner"]: _read(runfiles, e["bundle"]["manifest"]) for e in entries}
    portable, pool, cells, rows = _portable(runfiles), Pool(), {}, []
    try:
        facts = {"devices": read_devices()}
        for entry in entries:
            worker = _worker(pool, runfiles, entry)
            for cell_path in entry["cells"]:
                cell = cells.setdefault(cell_path, _read(runfiles, cell_path))
                reply = worker.ask({"op": "memory", "executor": entry["executor"], "params": entry["params"],
                                    "cell": {k: cell[k] for k in ("name", "data", "params")}, "calls": p["calls"]},
                                   f"{entry['owner']} on {cell['name']}")
                row = {"owner": entry["owner"], "cell": cell["name"], "executor": entry["executor"]}
                row.update({"status": "failed", "error": portable(reply["failed"])} if "failed" in reply
                           else {"status": "ok", **reply["memory"]})
                rows.append(row)
    finally:
        pool.close()
    out = {"session": p["session"], "run": run, "calls": p["calls"], "machine": facts, "bundles": bundles, "rows": rows}
    scratch.mkdir(parents=True, exist_ok=True)
    (scratch / "memory.json").write_text(json.dumps(out, sort_keys=True))
    if not any(r["status"] == "ok" for r in rows):
        raise _nothing_set_up(p["session"], rows)
    semantics = {"session": p["session"], "mode": "memory", "calls": p["calls"], "machine": facts,
                 "entries": [_described(e, bundles, cells) for e in entries]}
    provenance = {"run": run, "checkouts": {owner: bundle["stamp"] for owner, bundle in sorted(bundles.items())}}
    return out, semantics, provenance


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="python -m fsla_devtools.timing.session")
    ap.add_argument("--runfiles", required=True, help="the session program's runfiles directory")
    ap.add_argument("--manifest", required=True, help="the session's manifest, by its path in the runfiles")
    ap.add_argument("--action", metavar="DIR", required=True, help="the device action's output: the output and its "
                    "sample directory are written into DIR, which the target's store step stores")
    a = ap.parse_args(argv)
    runfiles = Path(a.runfiles).absolute()
    manifest = _read(runfiles, a.manifest)
    run = run_id()
    name = "memory.json" if manifest.get("mode") == "memory" else "session.json"
    scratch = Path(a.action)
    try:
        out, semantics, provenance = measure(manifest, runfiles, run=run, scratch=scratch)
    except RuntimeError as ex:  #: a refusal, or a worker lost (`pool.EntryWorker.ask`)
        kept = scratch / name
        print(f"SESSION FAILED: {ex}" + (f"\nits samples are kept in {kept} and stored by nothing" if kept.exists() else ""),
              file=sys.stderr)
        return 1
    if "rows" in out:
        statuses = [{k: r.get(k) for k in ("owner", "cell", "status", "error")} for r in out["rows"]]
        for r in out["rows"]:
            print(f"{r['owner']} on {r['cell']}: " + (f"peak {r['peak_allocated_bytes']} bytes" if r["status"] == "ok"
                                                      else f"failed -- {r['error'].splitlines()[-1]}"))
        summary = {"rows": statuses}
    else:
        statuses = [{k: m.get(k) for k in ("id", "owner", "cell", "status", "error")} for m in out["members"]]
        for m in statuses:
            print(f"{m['id']} {m['owner']} on {m['cell']}: {m['status']}" + (f" -- {m['error'].splitlines()[-1]}"
                                                                             if m.get("error") else ""))
        for m in out["members"]:
            if m.get("pooled", {}).get("spread_ms") is not None:
                print(f"{m['id']} pooled {m['pooled']['ms']:.6g} ms over {out['processes_per_bundle']} processes, "
                      f"spread {m['pooled']['spread_ms']:.6g} ms")
        mhz = out["clock"]["mhz"]
        ran_at = f"locked at {mhz} MHz" if mhz else "the card's own"
        print(f"{len(out['samples'])} samples, seed {out['seed']}, clock {ran_at}"
              f" ({out['clock']['before']} -> {out['clock']['after']} GHz)")
        print("split: " + ", ".join(f"{share} {seconds:.1f} s" for share, seconds in out["split"].items()))
        summary = {"members": statuses, "samples": len(out["samples"]), "split": out["split"]}
    from fsla_devtools.results.store_step import write_sample

    #: the host it ran on is the platform's, never the machine that stores it
    write_sample(scratch, label=manifest["label"], semantics=semantics, output=name, run=run, timing=True,
                 provenance={"host": platform.node(), **provenance}, extra={"summary": summary})
    print(f"measured on the platform: {manifest['label']} run {run}; its sample is stored only by a store target")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))


__all__ = ["LOCKED", "SPLIT", "UNLOCKED", "WARMUP_FLOOR", "Member", "Refused", "check_shape", "devices", "interleave",
           "measure", "memory", "pooled", "run_id", "seed_of"]
