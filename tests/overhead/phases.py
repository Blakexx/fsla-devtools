"""THE OVERHEAD PROBE'S PHASES (T404; probe.bzl): one run of `//tests/overhead:probe` split into where its wall time
went, from Bazel's execution log (`--execution_log_json_file`: the remote spawn's queue, input staging, execution,
output upload and download, as the worker reported them), the probe's record (`probe.py`'s stamps on the box) and the
router's placements (`placements.jsonl`: the placer's decision, a box started for it).

    python3 tests/overhead/phases.py --log EXEC.json --record RECORD.json [--placements PLACEMENTS.jsonl]
"""
from __future__ import annotations

import argparse
import ast
import json
import re
import sys


def _secs(text: str | None) -> float:
    return float(text.rstrip("s")) if text else 0.0


def spawns(text: str) -> list[dict]:
    """Every spawn of a JSON execution log (objects one after another)."""
    out, at, decoder = [], 0, json.JSONDecoder()
    while True:
        while at < len(text) and text[at].isspace():
            at += 1
        if at >= len(text):
            return out
        obj, at = decoder.raw_decode(text, at)
        out.append(obj)


def phases(spawn: dict, record: dict) -> list[tuple[str, float]]:
    """The probe's phases, seconds, in order: Bazel's (the worker's report) around the box's own stamps."""
    m = spawn.get("metrics", {})
    workers = [w for w in record.get("workers", []) if "stamps" in w]
    t0, py = record["t0"], record["python"]
    first = min(w["spawned"] for w in record["workers"])
    last = max(w["ready"] for w in record["workers"])
    on_box = record["written"] - t0
    rows = [
        ("queue: placement, box start/resume, worker pick-up", _secs(m.get("queueTime"))),
        ("input staging (worker: fetch + lay out)", _secs(m.get("setupTime"))),
        ("entrypoint: locks, sandbox, until the launcher", max(0.0, _secs(m.get("executionWallTime")) - on_box)),
        ("program python start", py - t0),
        ("program until first worker spawned", first - py),
    ]
    if workers:
        def span(a: str, b: str) -> float:
            return max(w["stamps"][b] - (w["stamps"][a] if a != "spawned" else w["spawned"]) for w in workers)
        rows += [
            ("workers: python start (slowest)", span("spawned", "python")),
            ("workers: import torch (slowest)", max(w["stamps"]["torch"] - w["stamps"]["python"] for w in workers)),
            ("workers: CUDA context + one launch (slowest)", max(w["stamps"]["cuda"] - w["stamps"]["torch"]
                                                                for w in workers)),
            ("workers: bundle read + compile (slowest)", max(w["stamps"]["bundle"] - w["stamps"]["cuda"]
                                                             for w in workers)),
        ]
    rows += [
        ("workers: all four, spawn to last ready", last - first),
        ("record written", record["written"] - last),
        ("output upload (worker)", _secs(m.get("processOutputsTime"))),
        ("output download to the desk", _secs(m.get("fetchTime"))),
    ]
    return rows


def modal_start(text: str, before: float) -> dict | None:
    """The Modal provider's cold start the minder logged last before `before` (epoch seconds): the line
    `the modal box's cold start {...}` of minder-modal.log (T416). None where the run began on a sandbox already up."""
    found = None
    for line in text.splitlines():
        m = re.search(r"cold start (\{.*\})", line)
        if not m:
            continue
        try:
            cold = ast.literal_eval(m.group(1))
        except (ValueError, SyntaxError):
            continue
        if cold.get("asked", 0) <= before:
            found = cold
    return found


def modal_phases(cold: dict) -> list[tuple[str, float]]:
    """Modal's own phases of a cold start, seconds, from its stamps: the ask to billing (the sandbox create, and the
    Volume's warm-up of `warm_secs` inside it), billing to the worker registered, the registered worker to the first
    step begun (its input staging from the Volume into the sandbox's disk, the action's queue)."""
    return [
        ("modal: ask -> sandbox billing (create; warm-up sandbox if archives missing)",
         cold["billing_begins"] - cold["asked"]),
        ("  of which the Volume warm-up (markers read, or the warm-up sandbox)", cold.get("warm_secs", 0.0)),
        ("modal: billing -> worker registered (boot, sshd, setup script, tunnel)",
         cold["worker_ready"] - cold["billing_begins"]),
        ("modal: worker registered -> first step begun", cold["first_step"] - cold["worker_ready"]),
    ]


def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--log", required=True)
    p.add_argument("--record", required=True)
    p.add_argument("--placements")
    p.add_argument("--modal-log", help="minder-modal.log: adds Modal's own cold-start phases (T416)")
    a = p.parse_args(argv)
    with open(a.log) as f:
        found = [s for s in spawns(f.read()) if s.get("mnemonic") == "OverheadProbe"]
    if not found:
        raise SystemExit(f"{a.log}: no OverheadProbe spawn")
    spawn = found[-1]
    with open(a.record) as f:
        record = json.load(f)
    m = spawn.get("metrics", {})
    print(f"probe: runner {spawn.get('runner')}, cache hit {spawn.get('cacheHit')}, started {m.get('startTime')}, "
          f"total {_secs(m.get('totalTime')):.1f} s; box {record.get('host')} up {record.get('uptime_s', 0):.0f} s, "
          f"page cache {record['mem_before'].get('Cached', 0) / 1e9:.1f} -> "
          f"{record['mem_after'].get('Cached', 0) / 1e9:.1f} GB")
    birth = [d["birth"] for d in record.get("dirs", []) if d.get("birth")]
    if birth:
        print(f"action directory born {record['t0'] - min(birth):.1f} s before the launcher")
    for name, secs in phases(spawn, record):
        print(f"  {secs:8.1f} s  {name}")
    for w in record["workers"]:
        if "error" in w:
            print(f"  worker failed (exit {w['exit']}): {w['error'][-400:]}")
    if a.modal_log:
        with open(a.modal_log) as f:
            cold = modal_start(f.read(), record["t0"])
        # only a start inside this run's window is this run's
        if cold and record["t0"] - cold["asked"] < _secs(m.get("totalTime")) + 60:
            for name, secs in modal_phases(cold):
                print(f"  {secs:8.1f} s  {name}")
            print(f"  modal start: {cold.get('secs')} s, billed {cold.get('billed_secs')} s, "
                  f"new environment {cold.get('new_environment')}")
        else:
            print("  modal: no cold start in this run's window (a sandbox already up)")
    if a.placements:
        began = record["t0"] - _secs(m.get("totalTime")) - 600
        with open(a.placements) as f:
            for line in f:
                if '"OverheadProbe"' not in line and '"box"' not in line and '"start"' not in line:
                    continue
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if r.get("t", 0) >= began and (r.get("op") in ("box", "start") or "overhead" in str(r.get("program"))):
                    print("  router:", {k: r[k] for k in ("t", "op", "event", "provider", "chosen", "outcome",
                                                          "duration_s") if k in r})
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
