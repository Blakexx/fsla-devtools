"""The timing session program (`fsla_devtools.timing.session`) on stub entries, no device: a runfiles tree laid out as
`bazel/defs.bzl` lays one out -- the session's manifest, each entry's description and bundle manifest, each cell's
description, and the bundle the entries import from -- and the program run on it.

- A host whose agent offers no clock lock is refused unless the session claims `unlocked`, and the record says which; a
  locked host proves its clock before and after, each session locking and resetting it through the host agent.
- No member set up: the session fails, naming the first refusal, and keeps its file.
- A bound module loaded from outside its entry's bundle, or a worker drawing with other code than its cell's
  description, is that member's failure.
- The order's seed is the run's, stored; two runs walk different orders.
- The session holds the GPU and the quiet lock exclusive, and its workers run at its own priority.
- A null gate times each member against a copy of itself in a second worker and finds a worker's bias; a copy that
  could not run is no finding, named. The memory pass takes each member alone, a member that cannot set up its row's
  failure.
- Run as the launcher runs it, it stores ONE sample whose semantics name what ran and whose provenance names each
  bundle's commit, and deletes its scratch; `--no-store` keeps the file and stores nothing.
- As a device action (`--action DIR`) it is refused where the platform does not hold the device (this machine's own,
  whose build holds the quiet lock); where it does, it takes none of this machine's locks, writes its output and its
  sample directory into DIR and stores nothing; the store step stores that sample at the session's label, once.
`python -m unittest tests.test_session`"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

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
        (self.tmp / "config" / "host.json").write_text(json.dumps(host))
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

    def manifest(self, entries, claim="unlocked", clock=None) -> dict:
        return {"session": "//measure:session", "claim": claim, "rounds": 2, "reps": 3, "warmup": 10,
                "label": "@fsla//measure:session", "entries": entries, "clock": clock}

    def measure(self, manifest: dict, run: str = "run-1"):
        return session.measure(manifest, self.runfiles, run=run, scratch=self.tmp / "scratch" / run,
                               read_devices=lambda: [{"name": "stub", "driver": "0", "compute_cap": "0.0"}])


class Session(SessionCase):
    def test_an_unlocked_host_is_refused_unless_the_session_claims_unlocked_and_the_record_says_which(self):
        fast = self.entry("fast", "fixed", params={"ms": 0.5})
        with self.assertRaisesRegex(session.Refused, "offers no clock lock"):
            self.measure(self.manifest([fast], claim=""))
        doc, semantics, _provenance = self.measure(self.manifest([fast]))
        self.assertEqual((doc["clock"]["locked"], doc["clock"]["declared"], semantics["clock"]), (False, None, "unlocked"))
        self.assertEqual(len(doc["samples"]), 2 * 3)

    def test_a_locked_host_proves_its_clock_before_and_after(self):
        #: an agent whose (stub) backend locks the clock, at the card's default of 1500 MHz
        self.agent.stop()
        self.agent = fake_agent.Agent(self, self.short)
        fast = self.entry("fast", "fixed", params={"ms": 0.5})
        clock = self.entry("clock", "clock", cells=(), binds=(), kind="clock")
        with self.assertRaisesRegex(session.Refused, "names no clock reader"):
            self.measure(self.manifest([fast], claim=""))
        os.environ["FAKE_CLOCK_GHZ"] = "1.2"
        with self.assertRaisesRegex(session.Refused, "CLOCK: .* before the session"):
            self.measure(self.manifest([fast], claim="", clock=clock))
        os.environ["FAKE_CLOCK_GHZ"] = "1.5"
        doc, semantics, _provenance = self.measure(self.manifest([fast], claim="", clock=clock))
        self.assertEqual((doc["clock"]["locked"], doc["clock"]["before"], doc["clock"]["after"], semantics["clock"]),
                         (True, 1.5, 1.5, "locked"))
        #: each session locked the clock and the last one out reset it
        self.assertEqual(self.agent.lines(), ["lock 1500", "unlock"] * 3)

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

    def test_the_session_holds_the_gpu_and_the_quiet_lock_and_its_workers_run_at_its_priority(self):
        probe = self.entry("probe", "probe")
        doc, _semantics, _provenance = self.measure(self.manifest([probe]))
        built = doc["members"][0]["built"]
        self.assertTrue(built["gpu"] and built["host"])
        self.assertEqual(built["nice"], os.nice(0))

    def test_two_stopwatches_fail_the_session(self):
        with self.assertRaisesRegex(session.Refused, "one stopwatch"):
            self.measure(self.manifest([self.entry("fast", "fixed", params={"ms": 0.5}),
                                        self.entry("other", "other_clock", cells=("t16",))]))

    def test_a_null_gate_times_each_member_against_its_copy_in_a_second_worker_and_finds_a_biased_one(self):
        os.environ["FAKE_BIAS_DIR"] = str(self.tmp)
        self.addCleanup(os.environ.pop, "FAKE_BIAS_DIR", None)
        fair = self.entry("fair", "fixed", params={"ms": 0.125})
        biased = self.entry("biased", "biased")
        doc, semantics, _provenance = self.measure({**self.manifest([fair, biased]), "mode": "null"})
        rows = {r["owner"]: r for r in doc["null"]}
        self.assertEqual((rows["//measure:fair"]["trusted"], rows["//measure:fair"]["ratio_median"]), (True, 1.0))
        self.assertEqual((rows["//measure:biased"]["trusted"], rows["//measure:biased"]["ratio_median"]), (False, 0.5))
        #: each copy in a worker of its own
        pids = {m["owner"]: m["built"]["pid"] for m in doc["members"] if "pid" in m["built"]}
        self.assertNotEqual(pids["//measure:biased#a"], pids["//measure:biased#b"])
        self.assertTrue(semantics["null_gate"])

    def test_a_null_gate_whose_copy_could_not_run_has_no_finding_and_says_why(self):
        doc, _semantics, _provenance = self.measure({**self.manifest([self.entry("fast", "fixed", params={"ms": 1.0}),
                                                                      self.entry("unbuilt", "unbuilt")]),
                                                     "mode": "null"})
        row = {r["owner"]: r for r in doc["null"]}["//measure:unbuilt"]
        self.assertIsNone(row["trusted"])
        self.assertIn("no kernel", row["error"])

    def run_program(self, *args: str, env: dict | None = None) -> subprocess.CompletedProcess:
        path = "_main/measure/session.session.json"
        (self.runfiles / path).write_text(json.dumps(self.manifest([self.entry("fast", "fixed", params={"ms": 0.5})])))
        return subprocess.run([sys.executable, "-m", "fsla_devtools.timing.session", "--runfiles", str(self.runfiles),
                               "--manifest", path, *args], capture_output=True, text=True, timeout=300,
                              env={**os.environ, **(env or {}), "PYTHONPATH": os.pathsep.join(
                                  p for p in (str(ROOT), os.environ.get("PYTHONPATH")) if p)})

    def test_the_program_stores_one_sample_naming_what_ran_and_each_bundles_commit(self):
        from fsla_devtools.results import Store

        records = self.tmp / "records"
        done = self.run_program("--store-root", str(records))
        self.assertEqual(done.returncode, 0, done.stderr)
        (sample,) = Store("@fsla//measure:session", records).samples()
        semantics = sample["semantics"]
        self.assertEqual([e["owner"] for e in semantics["entries"]], ["//measure:fast"])
        self.assertEqual(semantics["entries"][0]["bundle"], {"digest": "d" * 64, "environment": "env0"})
        self.assertEqual(semantics["entries"][0]["cells"][0]["name"], "t8")
        self.assertEqual((semantics["clock"], semantics["rounds"], semantics["reps"]), ("unlocked", 2, 3))
        self.assertEqual(sample["provenance"]["checkouts"], {"//measure:fast": STAMP})
        self.assertEqual(sample["summary"]["samples"], 2 * 3)
        stored = json.loads((Store("@fsla//measure:session", records).output(sample)).read_text())
        self.assertEqual(stored["seed"], session.seed_of(sample["run"]))
        self.assertEqual(list((self.tmp / "scratch" / "timing").iterdir()), [])

    def test_no_store_keeps_the_session_and_stores_nothing(self):
        done = self.run_program("--no-store", "--store-root", str(self.tmp / "records"))
        self.assertEqual(done.returncode, 0, done.stderr)
        (kept,) = (self.tmp / "scratch" / "timing").glob("*/session.json")
        self.assertEqual(len(json.loads(kept.read_text())["samples"]), 2 * 3)
        self.assertFalse((self.tmp / "records").exists())


class DeviceAction(SessionCase):
    def run_program(self, *args: str, env: dict | None = None) -> subprocess.CompletedProcess:
        return Session.run_program(self, *args, env=env)

    def test_a_device_action_is_refused_where_the_platform_does_not_hold_the_device(self):
        done = self.run_program("--action", str(self.tmp / "measured"), env={session.HELD: ""})
        self.assertEqual(done.returncode, 2, done.stderr)
        self.assertIn("holds the device", done.stderr)
        self.assertFalse((self.tmp / "measured").exists())

    def test_a_held_device_action_takes_no_lock_writes_its_sample_and_the_store_step_stores_it_once(self):
        from fsla_devtools.results import Store, store_step

        measured, records = self.tmp / "measured", self.tmp / "records"
        done = self.run_program("--action", str(measured), env={session.HELD: "platform"})
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertFalse((self.tmp / "locks").exists())
        sample = json.loads((measured / store_step.SAMPLE).read_text())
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

    def test_machine_locks_takes_the_gpu_and_quiet_locks_unless_the_platform_holds_the_device(self):
        conn = agent.connect(self.agent.dir / "agent.sock")
        self.addCleanup(conn.close)
        held = {"exclusive": True, "shared": 0, "waiting": 0}
        free = {"exclusive": False, "shared": 0, "waiting": 0}
        with session.machine_locks("probe", held=True):
            status = conn.call("status")
            self.assertEqual((status["gpu"], status["quiet"]), (free, free))
        with session.machine_locks("probe", held=False):
            status = conn.call("status")
            self.assertEqual((status["gpu"], status["quiet"]), (held, held))


if __name__ == "__main__":
    unittest.main()
