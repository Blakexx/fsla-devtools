"""The timing session program (`fsla_devtools.timing.session`) on stub entries, no device: a runfiles tree laid out as
`bazel/defs.bzl` lays one out -- the session's manifest, each entry's description and bundle manifest, each cell's
description, and the bundle the entries import from -- and the program run on it.

- The session takes no lock (its worker holds what its needs name): with no clock locked it runs at the card's own and
  the record says so; a session claiming `locked` is refused where its worker locked none; on the level its worker
  locked (`FSLA_GPU_CLOCK_MHZ`) it proves the clock before and after, the level recorded.
- No member set up: the session fails, naming the first refusal, and keeps its file.
- A bound module loaded from outside its entry's bundle, or a worker drawing with other code than its cell's
  description, is that member's failure.
- The order's seed is the run's, stored; two runs walk different orders.
- The session holds no lock of its own, and its workers run at its own priority.
- At `processes_per_bundle` N each entry's calls are spread over N processes of its bundle, an equal share each, and
  pooled: the record holds each member's pooled time, each process's median and their spread (none at one process); a
  member that cannot set up in one of its processes is that member's failure, the process named.
- The record splits its wall time (start, cell, warm-up, timed calls, resets, other); a reset runs once between two calls
  of its entry and never before the first, its seconds the reset share.
- As its device action runs it (`--action DIR`), it writes its output and its sample directory into DIR -- semantics
  naming what ran, provenance each bundle's commit -- and stores nothing; the store step stores that sample at the
  session's label, once.
- The primitive is one action of rounds x reps (a one-action session's record has no assembly and no `per_action`); a
  session split over k actions (`actions = k`: each a manifest of its rounds from its `first_round`) is assembled into
  the session's one sample (`fsla_devtools.timing.rounds`): the samples' rounds are the actions' order and pool across
  them (k = 2 pools 8 rounds of 4 each), each action names its run, box, clock and seed, a member's `pooled` is over every
  round and `by_round` holds each round's, a member failing in an action fails in the session, and an action of another
  session or another card, or rounds with a gap, is refused. An action rerun gives the same assembled record in
  everything but its own run, box and times.
`python -m unittest tests.test_session`"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import fake_agent

from fsla_devtools import agent, config
from fsla_devtools.cells import draw_digest
from fsla_devtools.timing import session

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
STAMP = {"checkout": "tip", "branch": "main", "git_sha": "a" * 40, "diff_sha256": None}


class SessionCase(unittest.TestCase):
    """The fixtures the session's tests share: a runfiles tree and the stub entries."""
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        #: reached through a link, as a run target's runfiles are reached through Bazel's output links
        (self.tmp / "out" / "session.runfiles").mkdir(parents=True)
        (self.tmp / "bin").symlink_to(self.tmp / "out")
        self.runfiles = self.tmp / "bin" / "session.runfiles"
        bundle = self.runfiles / "_main"
        (bundle / "measure").mkdir(parents=True)
        #: the bundle: the stub entries, their provider and the package a worker imports, by link as runfiles are
        for name in ("fake_entries.py", "fake_provider.py"):
            (bundle / name).symlink_to(HERE / name)
        (bundle / "fsla_devtools").symlink_to(ROOT / "fsla_devtools")
        #: the bundle's environment, this one, as an environment repository links it: its mark resolves to the venv
        (self.runfiles / "env").mkdir()
        (self.runfiles / "env" / "venv").symlink_to(sys.prefix)
        cells = self.runfiles / "cells"
        cells.mkdir()
        for tokens in (8, 16):
            (cells / f"t{tokens}.json").write_text(json.dumps(
                {"name": f"t{tokens}", "data": "fake_provider:tokens", "params": {"tokens": tokens}, "draw": draw_digest()}))
        (bundle / "measure" / "tip.bundle.json").write_text(json.dumps(
            {"stamp": STAMP, "digest": "d" * 64, "files": 3, "environment": "env0"}))
        (self.tmp / "config").mkdir()
        #: the machine's host agent, unprivileged, with no clock backend (a test locking the clock starts its own)
        self.short = fake_agent.short_dir(self)
        self.agent = fake_agent.Agent(self, self.short, clock="none")
        self.config({"agent_dir": str(self.agent.dir),
                     "scratch": str(self.tmp / "scratch")})
        self.saved = {k: os.environ.get(k) for k in (config.POINTER, "FAKE_CLOCK_GHZ")}
        os.environ[config.POINTER] = str(self.tmp / "config")
        config.reload()

    def tearDown(self):
        for k, v in self.saved.items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
        config.reload()

    def config(self, host: dict, clock: dict | None = None) -> None:
        config.write(host, self.tmp / "config")
        if clock is not None:
            (self.tmp / "config" / "clock.json").write_text(json.dumps(clock))
        config.reload()

    def entry(self, name: str, executor: str, cells=("t8",), params=None, binds=("fake_entries",), kind="timed") -> str:
        path = f"_main/measure/{name}.entry.json"
        (self.runfiles / path).write_text(json.dumps({
            "owner": f"//measure:{name}", "kind": kind, "executor": f"fake_entries:{executor}", "params": params or {},
            "binds": list(binds), "cells": [f"cells/{c}.json" for c in cells],
            "bundle": {"root": "_main", "manifest": "_main/measure/tip.bundle.json", "venv": "env/venv/.complete"}}))
        return path

    def manifest(self, entries, claim="unlocked", clock=None, processes=1) -> dict:
        return {"session": "//measure:session", "claim": claim, "rounds": 2, "reps": 3, "warmup": 10,
                "processes_per_bundle": processes, "label": "@fsla//measure:session", "entries": entries, "clock": clock}

    def measure(self, manifest: dict, run: str = "run-1"):
        return session.measure(manifest, self.runfiles, run=run, scratch=self.tmp / "scratch" / run,
                               read_devices=lambda: [{"name": "stub", "driver": "0", "compute_cap": "0.0"}])


class Session(SessionCase):
    def test_with_no_clock_locked_it_runs_at_the_card_s_own_and_a_locked_claim_is_refused(self):
        fast = self.entry("fast", "fixed", params={"ms": 0.5})
        doc, semantics, _provenance = self.measure(self.manifest([fast], claim=""))
        self.assertEqual((doc["clock"]["locked"], doc["clock"]["mhz"], semantics["clock"], semantics["clock_mhz"]),
                         (False, None, "unlocked", None))
        self.assertEqual(len(doc["samples"]), 2 * 3)
        with self.assertRaisesRegex(session.Refused, "claims a locked clock and its worker locked none"):
            self.measure(self.manifest([fast], claim="locked"))

    def test_on_the_level_its_worker_locked_it_proves_its_clock_before_and_after(self):
        fast = self.entry("fast", "fixed", params={"ms": 0.5})
        clock = self.entry("clock", "clock", cells=(), binds=(), kind="clock")
        saved = os.environ.get("FSLA_GPU_CLOCK_MHZ")
        os.environ["FSLA_GPU_CLOCK_MHZ"] = "1500"
        self.addCleanup(lambda: os.environ.pop("FSLA_GPU_CLOCK_MHZ") if saved is None else
                        os.environ.__setitem__("FSLA_GPU_CLOCK_MHZ", saved))
        with self.assertRaisesRegex(session.Refused, "locked at 1500 MHz and .* names no clock reader"):
            self.measure(self.manifest([fast], claim=""))
        os.environ["FAKE_CLOCK_GHZ"] = "1.2"
        with self.assertRaisesRegex(session.Refused, "CLOCK: .* before the session"):
            self.measure(self.manifest([fast], claim="", clock=clock))
        os.environ["FAKE_CLOCK_GHZ"] = "1.5"
        doc, semantics, _provenance = self.measure(self.manifest([fast], claim="locked", clock=clock))
        self.assertEqual((doc["clock"]["locked"], doc["clock"]["mhz"], doc["clock"]["before"], doc["clock"]["after"],
                          semantics["clock"], semantics["clock_mhz"]), (True, 1500, 1.5, 1.5, "locked", 1500))

    def test_a_session_in_which_nothing_set_up_fails_naming_the_first_refusal_and_keeps_its_file(self):
        unbuilt = self.entry("unbuilt", "unbuilt", cells=("t8", "t16"))
        with self.assertRaisesRegex(session.Refused, r"no member .* set up(.|\n)*//measure:unbuilt on t8(.|\n)*no kernel"):
            self.measure(self.manifest([unbuilt]))
        kept = json.loads((self.tmp / "scratch" / "run-1" / "session.json").read_text())
        self.assertEqual([m["status"] for m in kept["members"]], ["failed", "failed"])

    def test_a_bound_module_from_outside_the_bundle_and_a_foreign_draw_are_the_members_failures(self):
        fast = self.entry("fast", "fixed", params={"ms": 0.5})
        outside = self.entry("outside", "fixed", cells=("t16",), params={"ms": 0.5}, binds=("fake_entries", "json"))
        doc, _semantics, _provenance = self.measure(self.manifest([fast, outside]))
        members = {m["owner"]: m for m in doc["members"]}
        self.assertEqual(members["//measure:fast"]["status"], "ok")
        self.assertEqual(members["//measure:fast"]["loaded"], {"fake_entries": "fake_entries.py"})
        self.assertEqual(members["//measure:outside"]["status"], "failed")
        self.assertIn("json from", members["//measure:outside"]["error"])
        (self.runfiles / "cells" / "t16.json").write_text(json.dumps(
            {"name": "t16", "data": "fake_provider:tokens", "params": {"tokens": 16}, "draw": "other"}))
        foreign = self.entry("foreign", "fixed", cells=("t16",), params={"ms": 0.5})
        doc, _semantics, _provenance = self.measure(self.manifest([fast, foreign]))
        self.assertIn("draws cells with other code", {m["owner"]: m for m in doc["members"]}["//measure:foreign"]["error"])

    def test_the_order_is_seeded_from_the_run_and_two_runs_walk_different_orders(self):
        entries = [self.entry(f"e{i}", "fixed", params={"ms": float(i)}) for i in range(4)]
        orders = []
        for run in ("run-a", "run-b"):
            doc, _semantics, _provenance = self.measure(self.manifest(entries), run=run)
            self.assertEqual(doc["seed"], session.seed_of(run))
            orders.append([s["member"] for s in doc["samples"]])
        self.assertNotEqual(*orders)

    def test_the_session_holds_no_lock_of_its_own_and_its_workers_run_at_its_priority(self):
        probe = self.entry("probe", "probe")
        doc, _semantics, _provenance = self.measure(self.manifest([probe]))
        built = doc["members"][0]["built"]
        self.assertEqual((built["gpu"], built["host"]), (None, None))
        self.assertEqual(built["nice"], os.nice(0))
        conn = agent.connect(self.agent.dir / "agent.sock")
        self.addCleanup(conn.close)
        self.assertEqual(conn.call("status")["connections"], 1, "the session asked the host agent for a lock")

    def test_two_stopwatches_fail_the_session(self):
        with self.assertRaisesRegex(session.Refused, "one stopwatch"):
            self.measure(self.manifest([self.entry("fast", "fixed", params={"ms": 0.5}),
                                        self.entry("other", "other_clock", cells=("t16",))]))

    def test_each_entrys_calls_are_spread_over_the_processes_of_its_bundle_and_pooled_with_their_spread(self):
        os.environ["FAKE_BIAS_DIR"] = str(self.tmp)
        self.addCleanup(os.environ.pop, "FAKE_BIAS_DIR", None)
        fair, biased, pid = (self.entry("fair", "fixed", params={"ms": 0.125}), self.entry("biased", "biased"),
                             self.entry("pid", "pid"))
        doc, semantics, _provenance = self.measure(self.manifest([fair, biased, pid], processes=2))
        self.assertEqual((doc["processes_per_bundle"], semantics["processes_per_bundle"]), (2, 2))
        members = {m["owner"]: m for m in doc["members"]}
        self.assertEqual(members["//measure:fair"]["pooled"],
                         {"ms": 1.0, "gpu_ms": 0.5, "processes": [1.0, 1.0], "calls": [3, 3], "spread_ms": 0.0,
                          "breakdown": {"host_us": 1000.0, "kernels": [{"name": "k", "start_us": 500.0, "end_us": 1000.0}],
                                        "calls": 6, "others": 0, "overlap_us": 0.0, "idle_us": 500.0,
                                        "ops": []}})
        self.assertEqual(members["//measure:biased"]["pooled"]["processes"], [1.0, 2.0])
        self.assertEqual(members["//measure:biased"]["pooled"]["spread_ms"], 1.0)
        #: each process its own: the two medians are two process ids
        first, second = members["//measure:pid"]["pooled"]["processes"]
        self.assertNotEqual(first, second)
        self.assertEqual(sorted({s["process"] for s in doc["samples"]}), [0, 1])
        self.assertEqual(len(doc["samples"]), 3 * 2 * 3)
        doc, _semantics, _provenance = self.measure(self.manifest([fair]), run="run-2")
        kernel = {"name": "k", "start_us": 500.0, "end_us": 1000.0}
        self.assertEqual(doc["members"][0]["pooled"], {
            "ms": 1.0, "gpu_ms": 0.5, "processes": [1.0], "calls": [6], "spread_ms": None,
            "breakdown": {"host_us": 1000.0, "kernels": [kernel], "calls": 6, "others": 0, "overlap_us": 0.0,
                          "idle_us": 500.0, "ops": []}})

    def test_a_member_that_cannot_set_up_in_one_of_its_processes_is_its_failure_the_process_named(self):
        os.environ["FAKE_BIAS_DIR"] = str(self.tmp)
        self.addCleanup(os.environ.pop, "FAKE_BIAS_DIR", None)
        doc, _semantics, _provenance = self.measure(self.manifest(
            [self.entry("fast", "fixed", params={"ms": 1.0}), self.entry("once", "once")], processes=2))
        members = {m["owner"]: m for m in doc["members"]}
        self.assertEqual(members["//measure:once"]["status"], "failed")
        self.assertIn("in process 1 of 2", members["//measure:once"]["error"])
        self.assertNotIn("pooled", members["//measure:once"])
        self.assertEqual({s["member"] for s in doc["samples"]}, {members["//measure:fast"]["id"]})

    def test_the_record_splits_its_wall_time_and_a_reset_runs_once_between_two_calls_never_before_the_first(self):
        counted = self.entry("counted", "counted_reset", params={"sleep_s": 0.01})
        doc, _semantics, _provenance = self.measure(self.manifest([counted, self.entry("fast", "fixed",
                                                                                       params={"ms": 0.5})]))
        counted_id = {m["owner"]: m["id"] for m in doc["members"]}["//measure:counted"]
        self.assertEqual({s["ms"] for s in doc["samples"] if s["member"] == counted_id}, {0.0})
        split = doc["split"]
        self.assertEqual(sorted(split), sorted(f"{share}_s" for share in (*session.SPLIT, "wall")))
        self.assertAlmostEqual(sum(v for k, v in split.items() if k != "wall_s"), split["wall_s"], places=6)
        #: 10 warm-up calls and 6 timed: 15 resets of 10 ms, every one after a call
        self.assertGreaterEqual(split["reset_s"], 15 * 0.01)
        self.assertGreater(split["start_s"], 0.0)
        member = {m["owner"]: m for m in doc["members"]}["//measure:counted"]
        self.assertGreaterEqual(member["reset_s"], 15 * 0.01)
        self.assertGreater(member["cell_s"], 0.0)

    def run_program(self, *args: str, env: dict | None = None) -> subprocess.CompletedProcess:
        path = "_main/measure/session.session.json"
        (self.runfiles / path).write_text(json.dumps(self.manifest([self.entry("fast", "fixed", params={"ms": 0.5})])))
        return subprocess.run([sys.executable, "-m", "fsla_devtools.timing.session", "--runfiles", str(self.runfiles),
                               "--manifest", path, *args], capture_output=True, text=True, timeout=300,
                              env={**os.environ, **(env or {}), "PYTHONPATH": os.pathsep.join(
                                  p for p in (str(ROOT), os.environ.get("PYTHONPATH")) if p)})


class Rounds(SessionCase):
    def one_round(self, name: str, entries: list, at: int, host: str = "box-a", processes: int = 2,
                  box: str | None = "GPU-a", rounds: int = 1) -> Path:
        """An action's sample directory: the session program on a manifest of `rounds` rounds from round `at`, as its
        action runs it."""
        path = f"_main/measure/{name}.session.json"
        manifest = {**self.manifest(entries, processes=processes), "rounds": rounds, "first_round": at}
        (self.runfiles / path).write_text(json.dumps(manifest))
        out = self.tmp / "rounds" / name
        done = subprocess.run([sys.executable, "-m", "fsla_devtools.timing.session", "--runfiles", str(self.runfiles),
                               "--manifest", path, "--action", str(out)], capture_output=True, text=True, timeout=300,
                              env={**os.environ, "PYTHONPATH": os.pathsep.join(
                                  p for p in (str(ROOT), os.environ.get("PYTHONPATH")) if p)})
        self.assertEqual(done.returncode, 0, done.stderr)
        sample = json.loads((out / "sample.json").read_text())
        sample["provenance"]["host"] = host
        sample["provenance"]["box"] = box
        (out / "sample.json").write_text(json.dumps(sample))
        #: the box it ran on: the test machine has no card to name, so the round is told which one it was
        doc = json.loads((out / "session.json").read_text())
        doc["box"] = box
        (out / "session.json").write_text(json.dumps(doc))
        return out

    def test_the_rounds_assemble_into_one_session_naming_each_round_s_box_clock_and_seed(self):
        from fsla_devtools.timing import rounds

        entries = [self.entry("fast", "fixed", params={"ms": 0.5}), self.entry("slow", "fixed", params={"ms": 2.0})]
        parts = [self.one_round(f"r{i}", entries, i, host=f"box-{i % 2}") for i in range(3)]
        out = self.tmp / "assembled"
        doc = rounds.assemble(parts, out, run="run-all")
        self.assertEqual((doc["rounds"], doc["reps"], doc["processes_per_bundle"], doc["run"]), (3, 3, 2, "run-all"))
        self.assertEqual(sorted({s["round"] for s in doc["samples"]}), [0, 1, 2])
        self.assertEqual(len(doc["samples"]), 3 * 2 * 3)
        self.assertEqual([r["host"] for r in doc["per_action"]], ["box-0", "box-1", "box-0"])
        self.assertEqual(len({r["run"] for r in doc["per_action"]}), 3)
        self.assertEqual(len({r["seed"] for r in doc["per_action"]}), 3, "each round draws its own order")
        self.assertEqual(doc["clock"]["before"], doc["per_action"][0]["clock"]["before"])
        self.assertAlmostEqual(doc["split"]["wall_s"], sum(r["split"]["wall_s"] for r in doc["per_action"]), places=6)
        fast = {m["owner"]: m for m in doc["members"]}["//measure:fast"]
        self.assertEqual(fast["pooled"], {"ms": 4.0, "gpu_ms": 2.0, "processes": [4.0, 4.0], "calls": [5, 4], "spread_ms": 0.0,
                                          "breakdown": {"host_us": 4000.0, "kernels": [{"name": "k", "start_us": 2000.0,
                                                                                         "end_us": 4000.0}],
                                                        "calls": 9, "others": 0, "overlap_us": 0.0, "idle_us": 2000.0,
                                                        "ops": []}})
        self.assertEqual([b["ms"] for b in fast["by_round"]], [4.0, 4.0, 4.0])
        self.assertEqual([sum(b["calls"]) for b in fast["by_round"]], [3, 3, 3])
        sample = json.loads((out / "sample.json").read_text())
        self.assertEqual((sample["semantics"]["rounds"], sample["run"], sample["output"], sample["timing"]),
                         (3, "run-all", "session.json", True))
        self.assertEqual((sample["provenance"]["host"], sample["provenance"]["hosts"]),
                         ("box-0+box-1", ["box-0", "box-1", "box-0"]))
        self.assertEqual((sample["provenance"]["box"], doc["box"], [r["box"] for r in doc["per_action"]]),
                         ("GPU-a", "GPU-a", ["GPU-a"] * 3))

    def test_a_session_split_over_two_actions_pools_eight_rounds_and_one_action_is_the_primitive_s_record(self):
        from fsla_devtools.timing import rounds

        entries = [self.entry("fast", "fixed", params={"ms": 0.5}), self.entry("slow", "fixed", params={"ms": 2.0})]
        halves = [self.one_round(f"k{i}", entries, 4 * i, rounds=4) for i in range(2)]
        doc = rounds.assemble(halves, self.tmp / "k2", run="run-k2")
        self.assertEqual((doc["rounds"], doc["reps"]), (8, 3))
        self.assertEqual(sorted({s["round"] for s in doc["samples"]}), list(range(8)))
        self.assertEqual(len(doc["samples"]), 8 * 2 * 3)
        self.assertEqual([(r["first_round"], r["rounds"]) for r in doc["per_action"]], [(0, 4), (4, 4)])
        fast = {m["owner"]: m for m in doc["members"]}["//measure:fast"]
        self.assertEqual(len(fast["by_round"]), 8)
        self.assertEqual(sum(sum(b["calls"]) for b in fast["by_round"]), sum(fast["pooled"]["calls"]))
        #: k = 1 is the primitive's one action: 8 rounds in it, no assembly, no per-action list
        whole = self.one_round("k1", entries, 0, rounds=8)
        record = json.loads((whole / "session.json").read_text())
        self.assertEqual((record["rounds"], sorted({s["round"] for s in record["samples"]})), (8, list(range(8))))
        self.assertNotIn("per_action", record)
        self.assertNotIn("by_round", record["members"][0])

    def test_an_action_rerun_gives_the_same_assembled_record_but_for_its_own_run_box_and_times(self):
        from fsla_devtools.timing import rounds

        entries = [self.entry("fast", "fixed", params={"ms": 0.5})]
        parts = [self.one_round(f"a{i}", entries, i) for i in range(3)]
        again = self.one_round("a1-again", entries, 1, host="box-z")  # a rerun on the group's box
        first = rounds.assemble(parts, self.tmp / "first", run="s")
        second = rounds.assemble([parts[0], again, parts[2]], self.tmp / "second", run="s")

        def stable(doc):
            members = [{k: v for k, v in m.items() if k not in ("cell_s", "reset_s")} for m in doc["members"]]
            return members, sorted((s["round"], s["rep"], s["member"], s["process"], s["ms"]) for s in doc["samples"])

        self.assertEqual(stable(first), stable(second))
        self.assertEqual([r["host"] for r in second["per_action"]], ["box-a", "box-z", "box-a"])
        self.assertEqual(second["per_action"][1]["run"], json.loads((again / "sample.json").read_text())["run"])
        self.assertNotEqual(second["per_action"][1]["run"], first["per_action"][1]["run"])

    def test_a_member_that_failed_in_a_round_fails_the_session_naming_the_round(self):
        from fsla_devtools.timing import rounds

        os.environ["FAKE_BIAS_DIR"] = str(self.tmp)
        self.addCleanup(os.environ.pop, "FAKE_BIAS_DIR", None)
        entries = [self.entry("fast", "fixed", params={"ms": 1.0})]
        good = self.one_round("g0", entries, 0)
        bad = self.one_round("g1", entries, 1)
        broken = json.loads((bad / "session.json").read_text())
        broken["members"][0].update(status="failed", error="no kernel")
        (bad / "session.json").write_text(json.dumps(broken))
        made = rounds.assemble([good, bad], self.tmp / "failed")
        (member,) = made["members"]
        self.assertEqual((member["status"], member["error"]), ("failed", "action 1: no kernel"))
        self.assertNotIn("pooled", member)

    def test_rounds_of_another_session_another_card_or_more_than_one_round_are_refused(self):
        from fsla_devtools.timing import rounds

        entries = [self.entry("fast", "fixed", params={"ms": 1.0})]
        good = self.one_round("d0", entries, 0)
        blob = json.loads((good / "sample.json").read_text())
        blob["semantics"]["machine"]["devices"] = [{"name": "H100", "driver": "1", "compute_cap": "9.0"}]
        (good / "sample.json").write_text(json.dumps(blob))

        def copy(name: str, edit) -> Path:
            out = self.tmp / "rounds" / name
            out.mkdir(parents=True)
            for f in ("sample.json", "session.json"):
                (out / f).write_text((good / f).read_text())
            second = json.loads((out / "session.json").read_text())
            second["first_round"] = 1
            for x in second["samples"]:
                x["round"] = 1
            (out / "session.json").write_text(json.dumps(second))
            edit(out)
            return out

        def edit(field, change):
            def go(out: Path) -> None:
                blob = json.loads((out / field).read_text())
                change(blob)
                (out / field).write_text(json.dumps(blob))
            return go

        other_card = copy("card", edit("sample.json", lambda b: b["semantics"]["machine"]["devices"][0].update(name="H200")))
        other_entry = copy("entry", edit("sample.json", lambda b: b["semantics"]["entries"][0].update(params={"ms": 9})))
        gap = copy("gap", edit("session.json", lambda b: b.update(first_round=2)))
        with self.assertRaisesRegex(rounds.Disagree, "action 1 is not of the session action 0 is"):
            rounds.assemble([good, other_card], self.tmp / "o1")
        with self.assertRaisesRegex(rounds.Disagree, "action 1 is not of the session action 0 is"):
            rounds.assemble([good, other_entry], self.tmp / "o2")
        with self.assertRaisesRegex(rounds.Disagree, "action 1 .* times 1 rounds from round 2, .* from round 1"):
            rounds.assemble([good, gap], self.tmp / "o3")
        #: another driver on the same card is the same session, and the round names it
        driver = copy("driver", edit("sample.json", lambda b: b["semantics"]["machine"]["devices"][0].update(driver="999")))
        rounds.assemble([good, driver], self.tmp / "o4")

    def test_rounds_from_more_than_one_box_are_refused_naming_each_round_s_box(self):
        from fsla_devtools.timing import rounds

        entries = [self.entry("fast", "fixed", params={"ms": 1.0})]
        parts = [self.one_round("m0", entries, 0, box="GPU-old"), self.one_round("m1", entries, 1, box="GPU-old"),
                 self.one_round("m2", entries, 2, box="GPU-new")]
        with self.assertRaisesRegex(rounds.Disagree, "action 0 on GPU-old, action 1 on GPU-old, action 2 on GPU-new"):
            rounds.assemble(parts, self.tmp / "mixed")
        self.assertFalse((self.tmp / "mixed" / "sample.json").exists(), "nothing is assembled")
        #: the refusal names the session by the marker the front door reads (T394), the CLI printing it on stderr
        with self.assertRaises(rounds.MixedBoxes) as caught:
            rounds.assemble(parts, self.tmp / "mixed2")
        self.assertEqual(caught.exception.key, "@fsla//measure:session")
        done = subprocess.run([sys.executable, "-m", "fsla_devtools.timing.rounds", "--action", str(self.tmp / "mixed3"),
                               *map(str, parts)], capture_output=True, text=True, timeout=120,
                              env={**os.environ, "PYTHONPATH": os.pathsep.join(
                                  p for p in (str(ROOT), os.environ.get("PYTHONPATH")) if p)})
        from fsla_devtools.graph import epochs
        self.assertEqual((done.returncode, epochs.stale_keys(done.stderr)), (1, ["@fsla//measure:session"]))
        #: the lost box's rounds redone on the new box assemble, the record naming the one box
        redone = [self.one_round(f"n{i}", entries, i, box="GPU-new") for i in range(3)]
        self.assertEqual(rounds.assemble(redone, self.tmp / "redone")["box"], "GPU-new")

    def test_a_round_that_names_no_box_is_refused(self):
        from fsla_devtools.timing import rounds

        entries = [self.entry("fast", "fixed", params={"ms": 1.0})]
        parts = [self.one_round("u0", entries, 0, box=None), self.one_round("u1", entries, 1, box=None)]
        with self.assertRaisesRegex(rounds.Disagree, "action 0 on no named box") as caught:
            rounds.assemble(parts, self.tmp / "unnamed")
        self.assertNotIsInstance(caught.exception, rounds.MixedBoxes, "a round naming no box is no lost box: no rerun")

    def test_the_box_is_the_machine_s_cards_sorted(self):
        from fsla_devtools.timing import session

        fake = self.tmp / "smi"
        fake.mkdir()
        (fake / "nvidia-smi").write_text("#!/bin/sh\nprintf 'GPU-b\\nGPU-a\\n'\n")
        (fake / "nvidia-smi").chmod(0o755)
        with mock.patch.dict(os.environ, {"PATH": f"{fake}{os.pathsep}{os.environ['PATH']}"}):
            os.environ.pop("CUDA_VISIBLE_DEVICES", None)
            self.assertEqual(session.box_identity(), "GPU-a+GPU-b")
        with mock.patch.dict(os.environ, {"CUDA_VISIBLE_DEVICES": ""}):
            self.assertIsNone(session.box_identity())


class NoCard(unittest.TestCase):
    def test_an_action_told_it_sees_no_card_names_no_device_and_asks_nvidia_smi_nothing(self):
        """T268's CPU action on the desk's one worker (`CUDA_VISIBLE_DEVICES` empty, a sandbox with no device mounted):
        nvidia-smi exits 255 there, so the session must not ask it."""
        from unittest import mock

        with tempfile.TemporaryDirectory() as tmp:
            smi = Path(tmp) / "nvidia-smi"
            smi.write_text("#!/bin/sh\nexit 255\n")
            smi.chmod(0o755)
            with mock.patch.dict(os.environ, {"PATH": tmp, "CUDA_VISIBLE_DEVICES": ""}):
                self.assertEqual(session.devices(), [])
            with mock.patch.dict(os.environ, {"PATH": tmp}), mock.patch.dict(os.environ, clear=False):
                os.environ.pop("CUDA_VISIBLE_DEVICES", None)
                with self.assertRaises(session.Refused):
                    session.devices()


class OlderWorker(unittest.TestCase):
    def test_a_worker_of_an_older_pin_that_knows_no_ping_is_started_all_the_same(self):
        """A bundle runs the entry worker of its own fsla-devtools pin: one from before the ping answers it with an
        error, which is an answer."""
        from fsla_devtools.timing.pool import Pool

        with tempfile.TemporaryDirectory() as tmp:
            timing = Path(tmp) / "fsla_devtools" / "timing"
            timing.mkdir(parents=True)
            for init in (timing.parent / "__init__.py", timing / "__init__.py"):
                init.write_text("")
            (timing / "entry_worker.py").write_text(
                "import json, sys\n"
                "for line in sys.stdin:\n"
                "    op = json.loads(line)['op']\n"
                "    if op == 'exit':\n"
                "        break\n"
                "    print(json.dumps({'error': f'unknown op {op!r}'}), flush=True)\n")
            pool = Pool()
            self.addCleanup(pool.close)
            worker = pool.worker({"python": sys.executable, "cwd": tmp, "pythonpath": tmp})
            self.assertTrue(worker.alive)
            self.assertGreater(pool.start_s(), 0.0)


class DeviceAction(SessionCase):
    def run_program(self, *args: str, env: dict | None = None) -> subprocess.CompletedProcess:
        return Session.run_program(self, *args, env=env)

    def test_the_action_writes_its_sample_naming_what_ran_and_the_store_step_stores_it_once(self):
        from fsla_devtools.results import Store, store_step

        measured, records = self.tmp / "measured", self.tmp / "records"
        done = self.run_program("--action", str(measured))
        self.assertEqual(done.returncode, 0, done.stderr)
        sample = json.loads((measured / store_step.SAMPLE).read_text())
        semantics = sample["semantics"]
        self.assertEqual([e["owner"] for e in semantics["entries"]], ["//measure:fast"])
        self.assertEqual(semantics["entries"][0]["bundle"], {"digest": "d" * 64, "environment": "env0"})
        self.assertEqual((semantics["clock"], semantics["rounds"], semantics["reps"]), ("unlocked", 2, 3))
        self.assertEqual(sample["provenance"]["checkouts"], {"//measure:fast": STAMP})
        self.assertEqual((sample["label"], sample["output"], sample["timing"]),
                         ("@fsla//measure:session", "session.json", True))
        self.assertIn("host", sample["provenance"])
        self.assertEqual(len(json.loads((measured / "session.json").read_text())["samples"]), 2 * 3)
        records.mkdir()
        for _ in range(2):
            stored = subprocess.run([sys.executable, "-m", "fsla_devtools.results.store_step", "--records", str(records),
                                     "--receipt", str(self.tmp / "receipt.json"), str(measured)],
                                    capture_output=True, text=True, timeout=120, env={**os.environ, "PYTHONPATH": str(ROOT)})
            self.assertEqual(stored.returncode, 0, stored.stderr)
        (one,) = Store("@fsla//measure:session", records).samples()
        self.assertEqual((one["run"], one["semantics"]), (sample["run"], sample["semantics"]))
        self.assertIn("summary", one)
        self.assertIn("already stored", stored.stdout)


class Show(unittest.TestCase):
    """THE ITERATIVE RUN'S TIMES (`fsla_devtools.timing.show`, `device_session(split_store = True)`'s printout): each member's
    median over its calls and its rounds' spread, a failed member named with its error, then the clock and the box."""

    def test_a_sessions_times_are_printed_member_by_member(self):
        from fsla_devtools.timing import show

        samples = [{"member": "m0", "round": r, "ms": ms} for r, ms in ((0, 0.010), (0, 0.012), (1, 0.011), (1, 0.013))]
        got = show.lines({"members": [{"id": "m0", "owner": "//m:k", "cell": "c", "status": "ok"},
                                      {"id": "m1", "owner": "//m:j", "cell": "c", "status": "failed", "error": "refused"}],
                          "samples": samples, "clock": {"before": 1.98, "after": 1.97, "locked": False},
                          "box": "GPU-1", "rounds": 2, "reps": 2})
        self.assertEqual(got[0], "//m:k on c: 11.50 us median of 4 calls; rounds 11.00-12.00 us (8.7% spread)")
        self.assertEqual(got[1], "//m:j on c: failed: refused")
        self.assertEqual(got[2], "clock 1.980-1.970 GHz, unlocked; box GPU-1; 2 rounds x 2 reps")


class Breakdown(unittest.TestCase):
    def test_the_median_call_its_kernels_their_overlap_and_the_devices_idle_time(self):
        call = lambda ms, ks: {"ms": ms, "kernels": ks}  # noqa: E731
        samples = [call(0.100, [["plan", 10.0, 30.0], ["carry", 25.0, 100.0]]),
                   call(0.102, [["plan", 12.0, 32.0], ["carry", 27.0, 102.0]]),
                   call(0.300, [["plan", 10.0, 30.0]])]                       # another count of kernels: left out
        b = session.breakdown(samples)
        self.assertEqual((b["calls"], b["others"], [k["name"] for k in b["kernels"]]), (2, 1, ["plan", "carry"]))
        self.assertEqual((b["kernels"][0]["start_us"], b["kernels"][1]["end_us"]), (11.0, 101.0))
        # plan 11-31 and carry 26-101: they overlap 5 us; the host window 0-101 has 11 us before plan starts, idle
        self.assertAlmostEqual(b["overlap_us"], 5.0)
        self.assertAlmostEqual(b["idle_us"], 11.0)
        self.assertIsNone(session.breakdown([call(0.1, [])]))


if __name__ == "__main__":
    unittest.main()
