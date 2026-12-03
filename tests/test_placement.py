"""THE PLACEMENT (fsla_devtools.graph.placement): the router's placer chooses, for each GPU step at dispatch, the provider
of least expected cost -- the time value times the time to the result (the queue's wait, the start's, the expected
run) plus the provider's money (its start's billed part and the run, at 0 while Modal's credits cover the step's worst
case) -- among those that serve it, cover its timeout, have budget and are healthy, ties to the config's order; it
refuses naming each provider's reason, starts a box on demand, faults a queued step whose box failed to start, books
each retry, learns each step's duration; and the providers' prices, credits and billed totals come from their sources
of truth. Every provider here is a fake: no test rents, spends or calls a provider."""
from __future__ import annotations

import io
import json
import os
import socket
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

import fake_agent
from fake_reach import declared

from fsla_devtools import config
from fsla_devtools.graph import box_modal, box_nebius, boxes, front_door, placement, router

H100 = {"name": "h100", "arch": "sm_90a", "backend": "executor", "grants": [], "exec_properties": {"gpu_slots": "1"}}
#: a box's clock-locked platform (Modal withholds the clock lock) and a quiet host's
CLOCKED = {"name": "h100_clock", "arch": "sm_90a", "backend": "executor", "grants": ["gpu_clock_lock", "gpu_exclusive"],
           "exec_properties": {"gpu_slots": "4"}}
QUIETED = {"name": "h100_quiet", "arch": "sm_90a", "backend": "executor", "grants": ["host_quiet"],
           "exec_properties": {"gpu_slots": "4"}}
WHOLE = {"name": "h100_whole", "arch": "sm_90a", "backend": "executor", "grants": ["gpu_counters", "gpu_exclusive"],
         "exec_properties": {"gpu_slots": "4"}}
#: Modal's sandbox and a Nebius box, as their settings price them: $5.28 and $2.52 a running hour
MODAL_DPH, NEBIUS_DPH = 3.95 + 4 * 0.1419 + 32 * 0.024, 2.52


class FakeProvider:
    """A provider's interface without a provider: its booked cost at `dph`, its declared cold start, its caps."""

    def __init__(self, kind: str, dph: float, cold: float, stops: bool, avoids: dict, limits: dict | None = None,
                 credits: float | None = None, price: float | None = None):
        self.kind, self.dph, self.cold_start_secs, self.stops, self.avoids = kind, dph, cold, stops, avoids
        self._limits, self._credits, self._price = limits, credits, price

    def cost(self, running_minutes, minutes):
        return round(self.dph * running_minutes / 60, 4)

    def price(self):
        return boxes.Price(self._price or self.dph, "the fake's source")

    def __getattr__(self, name):
        if name == "limits" and self._limits is not None:
            return lambda: self._limits
        if name == "credits" and self._credits is not None:
            return lambda month_used: self._credits
        raise AttributeError(name)


class Started:
    """A start on demand, faked: running until `exit` is set."""

    def __init__(self):
        self.returncode = None

    def poll(self):
        return self.returncode


class _Placement(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / "tier").mkdir()
        (self.root / "router").mkdir()
        for name in ("modal.toml", "nebius.json"):
            (self.root / name).write_text("")
            (self.root / name).chmod(0o600)
        (self.root / "key").write_text("")
        for kind in ("modal", "nebius"):
            (self.root / f"{kind}-book.json").write_text(json.dumps({"ceiling": 100.0, "sessions": []}))
        patcher = mock.patch.dict(os.environ, {config.POINTER: str(self.root)})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(config.reload)
        self.now = 1_800_000_000.0
        self.states: dict[str, tuple[dict | None, bool]] = {}
        self.fakes = {
            "modal": FakeProvider("modal", MODAL_DPH, 175, False, {"kind": "sandbox", "volume_warm": True},
                                  {"run": 20.0, "month": 30.0}, credits=30.0),
            "nebius": FakeProvider("nebius", NEBIUS_DPH, 320, True, {"kind": "resume_stopped"}),
        }
        self.started: list[tuple[str, list[str]]] = []
        self.configure()

    def configure(self, modal: dict | None = None, nebius: dict | None = None, **host):
        executors = [
            {"modal": {"key_file": str(self.root / "modal.toml"), "book": str(self.root / "modal-book.json"),
                       "log": str(self.root / "modal.log"), "ssh_key": str(self.root / "key"), **(modal or {})},
             "platforms": ["h100", "h100_whole", "h100_quiet"]},
            {"nebius": {"key_file": str(self.root / "nebius.json"), "image": "fsla-box", "policy": "p",
                        "profile": "bench", "project": "project-1", "subnet": "s",
                        "book": str(self.root / "nebius-book.json"), "log": str(self.root / "nebius.log"),
                        "ssh_key": str(self.root / "key"), **(nebius or {})},
             "platforms": ["h100", "h100_whole", "h100_clock", "h100_quiet"]},
        ]
        value = {"build_cache": str(self.root / "cache"), "agent_dir": fake_agent.locks_agent(self), "remote": "router",
                 "router": declared({"port": 50351, "cache": [{"path": str(self.root / "tier"), "size_gb": 4}],
                            "executors": executors}), "gpu_platforms": [H100, WHOLE, CLOCKED, QUIETED], **host}
        config.write(value, self.root)
        config.reload()
        with mock.patch.object(boxes, "provider", lambda kind, settings: self.fakes[kind]):
            self.placer = placement.Placer(router.settings(), self.root / "router", now=lambda: self.now,
                                           starter=self.start)
        self.placer._box = lambda kind: self.states.get(kind, (None, False))
        self.placer.refresh_credits()

    def credit(self, left):
        """Modal's credits as its API now answers (the placer reads them off the request path, `refresh_credits`)."""
        self.fakes["modal"]._credits = left
        self.placer.refresh_credits()

    def start(self, kind, argv, log):
        self.started.append((kind, argv))
        proc = Started()
        self.procs = getattr(self, "procs", {})
        self.procs[kind] = proc
        return proc

    def warm(self, kind: str, minutes: int = 150, age: float = 60.0):
        self.states[kind] = ({"box": {"created": self.now - age, "running_since": self.now - age, "running_secs": 0.0},
                              "minutes": minutes}, True)

    def place(self, timeout: float = 30.0, operation: str = "op-1", slots: str = "1", **more) -> dict:
        request = {"op": "place", "operation": operation, "candidates": ["MODAL_0", "NEBIUS_1"],
                   "timeout_s": timeout, "properties": {"gpu_arch": "sm_90a", "gpu_slots": slots},
                   "command_digest": f"step-{operation}", "attempt": 0, "tried": [], **more}
        return self.placer.handle(request)


class FaultingStep(_Placement):
    """GPU session 4: each faulted action placed ~18 times in ~10 s -- the fork's retries held for each operation, and
    Bazel sent the action again as a new operation. The cap is the step's, across its operations."""

    def setUp(self):
        super().setUp()
        self.configure()
        self.warm("nebius")

    def fault(self, operation: str, attempt: int) -> None:
        self.placer.handle({"op": "done", "operation": operation, "scheduler": "NEBIUS_1", "outcome": "fault",
                            "attempt": attempt, "command_digest": "step-x", "error": "action input missing from CAS"})

    def test_a_step_whose_last_attempts_all_faulted_is_refused_whatever_operation_asks(self):
        for attempt in range(placement.MAX_RETRIES + 1):
            self.assertIn("scheduler", self.place(operation="a", command_digest="step-x"))
            self.fault("a", attempt)
        refused = self.place(operation="b", command_digest="step-x")["refused"]
        self.assertIn(f"last {placement.MAX_RETRIES + 1} attempts ended without a result", refused)
        self.assertIn("action input missing from CAS", refused)
        #: another step is placed as before, and this one again once the window passes since its last fault
        self.assertIn("scheduler", self.place(operation="c", command_digest="step-y"))
        self.now += placement.STEP_FAULT_SECS + 1
        self.assertIn("scheduler", self.place(operation="d", command_digest="step-x"))

    def test_a_faulted_attempt_holds_nothing_of_its_executor_s_queue(self):
        """GPU session 4: Nebius's queue grew by each faulted attempt's expected run (to 41,987 s)."""
        for i in range(4):
            chosen = self.place(operation=f"o{i}", command_digest=f"s{i}")["scheduler"]
            self.placer.handle({"op": "done", "operation": f"o{i}", "scheduler": chosen, "outcome": "fault",
                                "attempt": 0, "command_digest": f"s{i}", "error": "x"})
            self.assertEqual(self.placer.reserved, {})
        #: the fork's own retries of one operation, as GPU session 4's log has them: each attempt placed, then ended
        for i in range(3):
            for attempt in range(placement.MAX_RETRIES + 1):
                r = self.place(operation=f"r{i}", command_digest=f"t{i}", attempt=attempt,
                               tried=["NEBIUS_1"] if attempt else [])
                logged = [json.loads(line) for line in (self.root / "router" / "placements.jsonl").read_text().splitlines()]
                nebius = next(o for o in logged[-1]["options"] if o["scheduler"] == "NEBIUS_1")
                self.assertEqual(nebius["queue_wait"], 0.0, (i, attempt, r))
                self.placer.handle({"op": "done", "operation": f"r{i}", "scheduler": r["scheduler"],
                                    "outcome": "fault", "attempt": attempt, "command_digest": f"t{i}",
                                    "retried": attempt < placement.MAX_RETRIES, "error": "x"})

    def test_the_presence_rule_s_refusal_never_counts_toward_the_cap(self):
        """The BuildBuddy blip: inputs in no store that is up is the client's FAILED_PRECONDITION (it uploads them
        again and retries), not a fault of the step: however often it comes, the step is placed."""
        for attempt in range(3 * (placement.MAX_RETRIES + 1)):
            self.assertIn("scheduler", self.place(operation=f"a{attempt}", command_digest="step-x"))
            self.placer.handle({"op": "done", "operation": f"a{attempt}", "scheduler": "NEBIUS_1",
                                "outcome": "fault", "attempt": 0, "command_digest": "step-x",
                                "error": "2 inputs of action 3f/140 are in no store that is up, so 'NEBIUS_1' cannot "
                                         "read them: ab/3000, cd/700 : In PlatformRouterScheduler::add_action"})
        self.assertNotIn("step-x", self.placer.step_faults)
        self.assertIn("scheduler", self.place(operation="b", command_digest="step-x"))

    def test_a_result_clears_the_step_s_faults(self):
        for attempt in range(placement.MAX_RETRIES):
            self.place(operation="a", command_digest="step-x")
            self.fault("a", attempt)
        self.placer.handle({"op": "done", "operation": "a", "scheduler": "NEBIUS_1", "outcome": "result",
                            "command_digest": "step-x", "duration_s": 3.0, "exit_code": 1})
        self.place(operation="b", command_digest="step-x")
        self.fault("b", 0)
        self.assertIn("scheduler", self.place(operation="c", command_digest="step-x"))


class Affinity(_Placement):
    """T391 (Blake, 2026-12-03: actions may declare a box affinity): every action stating one key is placed on the box
    the first was; a box lost invalidates the group, which restarts together on one new box."""

    KEY = "@fsla//measure:session_x"

    def setUp(self):
        super().setUp()
        self.configure()
        self.warm("nebius")
        self.warm("modal")
        self.name_box("nebius", "n-1")
        self.name_box("modal", "m-1")

    def name_box(self, kind: str, ident: str | None) -> None:
        state, warm = self.states[kind]
        self.states[kind] = (({**state, "box": {**state["box"], "id": ident}} if ident else None), warm and bool(ident))

    def keyed(self, operation: str, key: str | None = None, **more) -> dict:
        key = key or self.KEY
        return self.place(operation=operation, properties={"gpu_arch": "sm_90a", "gpu_slots": "1", "box_affinity": key},
                          **more)

    def lost_log(self) -> list[dict]:
        lines = (self.root / "router" / "placements.jsonl").read_text().splitlines()
        return [r for r in map(json.loads, lines) if r["op"] == "affinity_lost"]

    def test_every_action_of_a_key_is_placed_on_the_box_the_first_was_though_another_is_cheaper(self):
        first = self.keyed("r0")["scheduler"]
        other = ({"MODAL_0", "NEBIUS_1"} - {first}).pop()
        #: the same steps without a key go to both providers once the first one's queue is long
        free = {self.place(operation=f"f{i}", properties={"gpu_arch": "sm_90a", "gpu_slots": "1"})["scheduler"]
                for i in range(8)}
        self.assertEqual(free, {"MODAL_0", "NEBIUS_1"}, "an unkeyed step goes where it is cheapest")
        again = {self.keyed(f"r{i}")["scheduler"] for i in range(1, 9)}
        self.assertEqual(again, {first}, f"the group stays on {first}, never {other}")

    def test_two_keys_are_two_groups_each_free_to_pick_its_own_box(self):
        self.keyed("a0", key="k1")
        for i in range(8):
            self.place(operation=f"f{i}", properties={"gpu_arch": "sm_90a", "gpu_slots": "1"})
        chosen = {self.keyed(f"b{i}", key="k2")["scheduler"] for i in range(3)}
        self.assertEqual(len(chosen), 1)

    def test_a_box_stopped_and_resumed_is_the_same_box_of_the_group(self):
        first = self.keyed("r0")["scheduler"]
        kind = self.placer.entries[first]["kind"]
        self.states[kind] = (None, False)  # stopped: no tunnel, no worker; its state keeps its id
        self.name_box(kind, None)
        stopped = {"box": {"created": self.now - 600, "id": "n-1" if kind == "nebius" else "m-1"}, "minutes": 150}
        self.states[kind] = (stopped, False)
        self.assertEqual(self.keyed("r1")["scheduler"], first)
        self.assertEqual(self.lost_log(), [])

    def test_a_lost_box_invalidates_the_group_which_restarts_together_on_one_new_box(self):
        first = self.keyed("r0")["scheduler"]
        self.placer.handle({"op": "done", "operation": "r0", "scheduler": first, "outcome": "result", "duration_s": 5.0})
        self.assertEqual(self.keyed("r1")["scheduler"], first)
        kind = self.placer.entries[first]["kind"]
        #: the box is destroyed and another comes up under the same provider: another id
        self.warm(kind)
        self.name_box(kind, "replacement")
        again = self.keyed("r1", attempt=1, tried=[first])["scheduler"]
        (lost,) = self.lost_log()
        old = "n-1" if kind == "nebius" else "m-1"
        self.assertEqual((lost["key"], lost["box"], lost["scheduler"]), (self.KEY, old, first))
        self.assertEqual(lost["discarded"], ["r0"], "the round that finished on the old box is discarded")
        self.assertEqual(lost["in_flight"], ["r1"])
        group = self.placer.groups[self.KEY]
        self.assertEqual((group.epoch, group.scheduler, group.box), (1, again, "replacement" if again == first else group.box))
        #: and the whole group follows the one new choice
        rest = {self.keyed(f"r{i}")["scheduler"] for i in range(2, 8)}
        self.assertEqual(rest, {again})
        self.assertEqual(len(self.lost_log()), 1)

    def test_a_box_gone_with_no_replacement_restarts_the_group_where_a_box_can_come(self):
        first = self.keyed("r0")["scheduler"]
        kind = self.placer.entries[first]["kind"]
        self.states[kind] = (None, False)
        chosen = self.keyed("r1")["scheduler"]
        self.assertEqual(len(self.lost_log()), 1)
        self.assertEqual(self.placer.groups[self.KEY].scheduler, chosen)

    def test_a_box_that_cannot_take_the_step_loses_the_group_to_one_that_can(self):
        first = self.keyed("r0", timeout=30.0)["scheduler"]
        kind = self.placer.entries[first]["kind"]
        #: its end comes before this step's expected run could end, and a step is placed on it: refused there
        self.states[kind][0]["minutes"] = 1
        self.states[kind][0]["box"]["created"] = self.now - 59
        chosen = self.keyed("r1", timeout=30.0)
        self.assertIn("scheduler", chosen)
        self.assertEqual(len(self.lost_log()), 1)

    def test_a_burst_of_a_group_whose_timeouts_sum_past_its_boxs_cap_stays_on_one_box(self):
        """T402 (T386 session 2, 2026-12-02 22:12): eight rounds of 30 minutes' timeout placed in one burst: the third
        passed the box's run cap summed, the group moved to another box with two rounds already running on the first."""
        first = self.keyed("r0", timeout=1800.0)["scheduler"]
        worst = self.placer.reserved["r0"].worst
        self.assertGreater(worst, 0)
        for fake in self.fakes.values():
            fake._limits = {"run": 1.5 * worst, "month": 30.0}
        chosen = {self.keyed(f"r{i}", timeout=1800.0)["scheduler"] for i in range(1, 8)}
        self.assertEqual(chosen, {first})
        self.assertEqual(self.lost_log(), [])

    def test_places_of_one_group_at_the_same_moment_all_go_to_one_box(self):
        results, errors = {}, []

        def put(i: int) -> None:
            try:
                results[i] = self.keyed(f"c{i}", timeout=1800.0)
            except Exception as failed:  # noqa: BLE001 -- the test reports it
                errors.append(failed)

        threads = [threading.Thread(target=put, args=(i,)) for i in range(16)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        self.assertEqual(len({r["scheduler"] for r in results.values()}), 1, results)
        self.assertEqual(self.lost_log(), [])

    def test_a_waiting_member_of_a_group_that_moved_is_faulted_to_be_placed_again(self):
        first = self.keyed("r0")["scheduler"]
        self.keyed("r1")
        kind = self.placer.entries[first]["kind"]
        self.warm(kind)
        self.name_box(kind, "replacement")
        self.keyed("r2")  # the lost box is seen: the group's epoch is 1
        asked = {"op": "check", "operation": "r1", "scheduler": first}
        self.assertIn("moved to another box", self.placer.handle(asked).get("fault", ""))
        self.assertEqual(self.placer.handle({**asked, "operation": "r2"}), {})

    def test_a_group_is_logged_with_its_key_and_epoch(self):
        self.keyed("r0")
        lines = (self.root / "router" / "placements.jsonl").read_text().splitlines()
        placed = [r for r in map(json.loads, lines) if r["op"] == "place"][-1]
        self.assertEqual((placed["affinity"], placed["affinity_epoch"]), (self.KEY, 0))


class SecondBox(_Placement):
    """T401 (Blake: "the same total time just on two boxes that's fine"): a provider entry runs up to `max_boxes` boxes at
    once, each its own executor to the placer. GPU steps that must queue for a busy card go to another box where its
    start is shorter than the wait, which starts on demand; each box's own state, start, hold and affinity."""

    CLOCK = {"gpu_arch": "sm_90a", "gpu_slots": "4", "gpu_clock_lock": "granted", "gpu_exclusive": "granted"}

    def setUp(self):
        super().setUp()
        self.configure(nebius={"max_boxes": 2})
        self.warm("nebius")

    def warm(self, kind: str, minutes: int = 150, age: float = 60.0):
        super().warm(kind, minutes, age)
        #: a box's host agent offers the clock lock these steps ask
        self.states[kind][0]["agent"] = {"offers": ["lock_clock"]}

    def clocked(self, operation: str, timeout: float = 1800.0, **more) -> dict:
        return self.place(timeout=timeout, operation=operation, slots="4", candidates=["NEBIUS_1", "NEBIUS_2"],
                          properties=self.CLOCK, **more)

    def test_a_provider_entry_is_one_executor_a_box_up_to_max_boxes(self):
        self.assertEqual([(k, e["name"]) for k, e in self.placer.entries.items() if e["kind"] == "nebius"],
                         [("NEBIUS_1", "nebius"), ("NEBIUS_2", "nebius-2")])
        self.configure()
        self.assertEqual([e["name"] for e in self.placer.entries.values() if e["kind"] == "nebius"], ["nebius"])
        self.assertRaises(SystemExit, self.configure, nebius={"max_boxes": 0})

    def test_two_queued_exclusive_steps_start_a_second_box(self):
        """The first runs on the warm box; the second would wait its 1,800 s, longer than a box's start (320 s): the
        placer starts the second box, detached, under its own name."""
        self.assertEqual(self.clocked("a")["scheduler"], "NEBIUS_1")
        self.assertEqual(self.started, [])
        self.assertEqual(self.clocked("b")["scheduler"], "NEBIUS_2")
        (name, argv), = self.started
        self.assertEqual(name, "nebius-2")
        self.assertEqual(argv[argv.index("--provider") + 1], "nebius-2")
        self.assertIn("start", argv)
        placed = [json.loads(line) for line in (self.root / "router" / "placements.jsonl").read_text().splitlines()]
        self.assertEqual([r["box"] for r in placed if r["op"] == "place"], ["nebius", "nebius-2"])
        self.assertEqual([r["instance"] for r in placed if r["op"] == "start"], ["nebius-2"])

    def test_a_queue_shorter_than_a_start_waits_for_the_busy_box(self):
        self.clocked("a", timeout=60.0)
        self.assertEqual(self.clocked("b", timeout=60.0)["scheduler"], "NEBIUS_1")
        self.assertEqual(self.started, [])

    def test_the_box_count_caps_the_starts_and_a_box_starting_is_never_started_again(self):
        self.clocked("a")
        self.clocked("b")
        for i in range(6):
            self.assertIn(self.clocked(f"c{i}")["scheduler"], {"NEBIUS_1", "NEBIUS_2"})
        self.assertEqual([n for n, _ in self.started], ["nebius-2"], "one start, and no third box")
        self.assertEqual(set(self.placer.starts), {"nebius-2"})

    def test_a_box_that_cannot_start_faults_only_its_own_steps(self):
        self.clocked("a")
        self.clocked("b")
        self.procs["nebius-2"].returncode = 1
        self.assertIn("fault", self.placer.handle({"op": "check", "scheduler": "NEBIUS_2", "operation": "b"}))
        self.assertEqual(self.placer.handle({"op": "check", "scheduler": "NEBIUS_1", "operation": "a"}), {})

    def test_every_box_s_steps_are_held_against_the_one_book(self):
        """The providers' budgets and caps are the entry's: the steps held on both boxes count against its ceiling."""
        (self.root / "nebius-book.json").write_text(json.dumps({"ceiling": 2.0, "sessions": []}))
        self.assertEqual(self.clocked("a")["scheduler"], "NEBIUS_1")
        refused = self.clocked("b")
        self.assertIn("book has", refused.get("refused", ""), refused)
        self.assertEqual(self.started, [])

    def test_an_affinity_group_stays_on_its_box_the_second_included(self):
        key = "@fsla//measure:session_t401"
        keyed = {**self.CLOCK, "box_affinity": key}
        self.clocked("fill")
        first = self.place(timeout=1800.0, operation="g0", slots="4", candidates=["NEBIUS_1", "NEBIUS_2"], properties=keyed)
        self.assertEqual(first["scheduler"], "NEBIUS_2", "the group began where the start is shorter than the queue")
        self.warm("nebius-2")
        self.states["nebius-2"][0]["box"]["id"] = "n-2"
        for i in range(1, 5):
            again = self.place(timeout=60.0, operation=f"g{i}", slots="4", candidates=["NEBIUS_1", "NEBIUS_2"],
                               properties=keyed)
            self.assertEqual(again["scheduler"], "NEBIUS_2", "the group stays though the first box is free")
        #: the first box's own replacement is no loss of the group's: only its own box id counts
        self.states["nebius"] = ({**self.states["nebius"][0], "box": {"created": self.now, "id": "replaced"}}, True)
        self.assertEqual(self.place(timeout=60.0, operation="g9", slots="4", candidates=["NEBIUS_1", "NEBIUS_2"],
                                    properties=keyed)["scheduler"], "NEBIUS_2")
        lines = (self.root / "router" / "placements.jsonl").read_text().splitlines()
        self.assertEqual([r for r in map(json.loads, lines) if r["op"] == "affinity_lost"], [])

    def test_each_box_holds_its_own_idle_hold_and_end(self):
        self.warm("nebius-2", age=10.0)
        a = self.placer._hold(self.placer.entries["NEBIUS_1"], self.placer._book(self.placer.entries["NEBIUS_1"]),
                              self.states["nebius"][0])
        self.assertEqual(set(self.placer.holds), {"nebius"})
        self.placer._hold(self.placer.entries["NEBIUS_2"], self.placer._book(self.placer.entries["NEBIUS_2"]),
                          self.states["nebius-2"][0])
        self.assertEqual(set(self.placer.holds), {"nebius", "nebius-2"})
        self.assertGreater(a, 0)


class Objective(_Placement):
    """Blake, 2026-11-29: "we are always billing for my time rate, and then sometimes billing the providers rate, and
    just pick the smallest"."""

    def test_a_short_step_with_a_cold_box_goes_to_modal(self):
        #: Modal's 175 s start at $30 an hour of waiting, its credits pricing it at 0; the box's 320 s and its money
        self.assertEqual(self.place(), {"scheduler": "MODAL_0"})
        self.assertEqual(self.started[0][0], "modal")
        self.assertEqual(self.started[0][1][-6:], ["modal", "start", "--for-secs", "30", "--command", "router"])

    def test_a_short_step_with_a_warm_box_stays_on_the_box(self):
        self.warm("nebius")
        self.assertEqual(self.place(), {"scheduler": "NEBIUS_1"})
        self.assertEqual(self.started, [])

    def test_a_long_chunk_goes_to_the_box(self):
        #: four hours: past Modal's sandbox cap (15 minutes here), within the box's lifetime (6 hours)
        self.configure(modal={"minutes": 15}, nebius={"minutes": 360})
        self.assertEqual(self.place(timeout=4 * 3600), {"scheduler": "NEBIUS_1"})

    def test_batch_picks_the_cheapest_money(self):
        #: Modal's credits spent: at list price its start and run cost more than the box's; at $30 an hour of waiting
        #: its shorter start still wins, at the batch's 0 the box does
        self.credit(0.0)
        self.configure()
        self.assertEqual(self.place(headers={placement.TIME_VALUE_HEADER: "0"}), {"scheduler": "NEBIUS_1"})
        self.configure()
        self.assertEqual(self.place(), {"scheduler": "MODAL_0"})

    def test_a_box_running_a_long_chunk_loses_a_short_step_to_modal(self):
        self.warm("nebius", minutes=720)
        self.placer.reserved["chunk"] = placement.Reserved("chunk", "NEBIUS_1", "nebius", 1.0, self.now + 40000, 0,
                                                           slots=4, begin=self.now - 60, end=self.now + 36000)
        self.assertEqual(self.place(), {"scheduler": "MODAL_0"})

    def test_a_box_freeing_its_slot_in_twenty_seconds_keeps_the_step(self):
        self.warm("nebius", minutes=720)
        self.placer.reserved["almost"] = placement.Reserved("almost", "NEBIUS_1", "nebius", 0.1, self.now + 600, 0,
                                                            slots=4, begin=self.now - 100, end=self.now + 20)
        self.assertEqual(self.place(), {"scheduler": "NEBIUS_1"})
        [option] = [o for o in self.log()[-1]["options"] if o["scheduler"] == "NEBIUS_1"]
        self.assertEqual(option["queue_wait"], 20.0)

    def test_a_step_past_its_expected_end_is_queued_again_for_its_run(self):
        #: within their runs: as placed
        self.assertEqual(placement.overdue_ends(2, [(90.0, 110.0, 1), (95.0, 130.0, 1)], 100.0),
                         [(110.0, 1), (130.0, 1)])
        #: past their ends: each its run again, on the first slot free, in the order placed
        self.assertEqual(placement.overdue_ends(2, [(10.0, 20.0, 1), (11.0, 21.0, 1), (12.0, 22.0, 1)], 100.0),
                         [(110.0, 1), (110.0, 1), (120.0, 1)])
        self.assertEqual(placement.overdue_ends(2, [(90.0, 150.0, 1), (10.0, 30.0, 1)], 100.0),
                         [(120.0, 1), (150.0, 1)])
        held = placement.overdue_ends(2, [(10.0, 20.0, 1), (11.0, 21.0, 1), (12.0, 22.0, 1)], 100.0)
        self.assertEqual(placement.queue_wait(2, 1, held, 100.0), 10.0)
        #: a step holding none of the kind is none of its queue
        self.assertEqual(placement.overdue_ends(2, [(10.0, 20.0, 0)], 100.0), [])

    def test_the_queue_waits_only_for_a_slot_that_fits(self):
        self.assertEqual(placement.queue_wait(4, 1, [(110.0, 1), (200.0, 2)], 100.0), 0.0)
        self.assertEqual(placement.queue_wait(4, 4, [(110.0, 1), (200.0, 2)], 100.0), 100.0)
        self.assertEqual(placement.queue_wait(4, 2, [(110.0, 1), (200.0, 2)], 100.0), 10.0)
        self.assertEqual(placement.queue_wait(4, 3, [(110.0, 1), (200.0, 2)], 100.0), 100.0)
        #: a step past the box's capacity waits for the whole box
        self.assertEqual(placement.queue_wait(4, 9, [(110.0, 1)], 100.0), 10.0)

    def test_ties_go_to_the_config_s_order(self):
        self.fakes["nebius"] = FakeProvider("nebius", MODAL_DPH, 175, True, {"kind": "resume_stopped"})
        self.credit(None)
        self.fakes["modal"]._limits = None
        self.configure()
        self.assertEqual(self.place(), {"scheduler": "MODAL_0"})

    def test_a_step_s_recorded_runs_are_its_expected_run(self):
        self.placer.handle({"op": "done", "operation": "op-0", "scheduler": "NEBIUS_1", "outcome": "result",
                            "command_digest": "step-op-1", "duration_s": 12.5, "exit_code": 0})
        self.assertEqual(self.placer.history.expected("step-op-1"), 12.5)
        self.place(timeout=600)
        self.assertTrue(all(o["expected"] == 12.5 for o in self.log()[-1]["options"] if o["ok"]))
        #: a fault teaches nothing of the step's run
        self.placer.handle({"op": "done", "operation": "op-9", "scheduler": "NEBIUS_1", "outcome": "fault",
                            "command_digest": "step-x", "duration_s": 1})
        self.assertNotIn("step-x", self.placer.history.data)

    def log(self) -> list[dict]:
        return [json.loads(line) for line in (self.root / "router" / "placements.jsonl").read_text().splitlines()]


class Filter(_Placement):
    def test_nothing_serving_the_step_refuses_it_naming_each_provider_s_reason(self):
        (self.root / "modal.toml").unlink()
        (self.root / "nebius-book.json").write_text(json.dumps({"ceiling": 0.01, "sessions": []}))
        refused = self.place()["refused"]
        self.assertIn("no provider takes this step (gpu_arch=sm_90a, gpu_slots=1; timeout 30 s)", refused)
        self.assertIn("modal: modal's key file", refused)
        self.assertIn("nebius: its book has $0.01 left of its $0.01 ceiling", refused)
        self.assertEqual(self.started, [])

    def test_a_provider_whose_box_ends_too_soon_is_replaced_when_idle_and_skipped_when_busy(self):
        self.credit(0.0)
        self.configure(nebius={"minutes": 150})
        #: the box ends in 100 s, short of a 300 s step: idle, a fresh one replaces it
        self.warm("nebius", minutes=150, age=150 * 60 - 100)
        self.place(timeout=300, headers={placement.TIME_VALUE_HEADER: "0"})
        [option] = [o for o in Objective.log(self)[-1]["options"] if o["scheduler"] == "NEBIUS_1"]
        self.assertTrue(option["replace"])
        self.assertEqual(self.started[-1][1][:3], ["bash", "-c", self.started[-1][1][2]])
        #: destroyed, never stopped: a stopped box resumes with its own creation and minutes, the same short life
        self.assertIn(" destroy && ", self.started[-1][1][2])
        self.assertNotIn(" stop && ", self.started[-1][1][2])
        #: with a step on it, it is skipped, naming why
        option = self.placer.assess("NEBIUS_1", 300, "s", 30.0)
        self.assertFalse(option.ok)
        self.assertIn("its box ends in 100 s", option.why)

    def test_a_fresh_box_must_cover_its_start_and_the_step(self):
        self.configure(modal={"minutes": 5})
        option = self.placer.assess("MODAL_0", 200, "s", 30.0)
        self.assertFalse(option.ok)
        self.assertIn("a fresh box lives 300 s (minutes 5), short of its start 175 s", option.why)

    def test_the_month_s_and_the_start_s_caps_bound_the_step_s_worst_case(self):
        self.fakes["modal"]._limits = {"run": 0.05, "month": 30.0}
        self.configure()
        option = self.placer.assess("MODAL_0", 600, "s", 30.0)
        self.assertIn("its start's cap $0.05", option.why)
        self.fakes["modal"]._limits = {"run": 20.0, "month": 0.1}
        option = self.placer.assess("MODAL_0", 600, "s", 30.0)
        self.assertIn("its month has $0.10 left of its $0.10 cap", option.why)

    def test_steps_placed_and_not_ended_hold_their_worst_case(self):
        (self.root / "nebius-book.json").write_text(json.dumps({"ceiling": 1.0, "sessions": []}))
        self.credit(0.0)
        self.configure()
        self.warm("nebius")
        #: each 600 s step's worst case is $0.42: two fit the dollar, the third does not
        for n in range(2):
            self.assertEqual(self.place(timeout=600, operation=f"op-{n}", headers={placement.TIME_VALUE_HEADER: "0"}),
                             {"scheduler": "NEBIUS_1"})
        option = self.placer.assess("NEBIUS_1", 600, "s", 0.0)
        self.assertIn("placed steps hold $0.84", option.why)
        self.placer.handle({"op": "done", "operation": "op-0", "scheduler": "NEBIUS_1", "outcome": "result"})
        self.assertTrue(self.placer.assess("NEBIUS_1", 600, "s", 0.0).ok)

    def test_a_failed_start_faults_its_queued_step_and_its_provider_is_unhealthy(self):
        self.assertEqual(self.place(), {"scheduler": "MODAL_0"})
        self.assertEqual(self.placer.handle({"op": "check", "operation": "op-1", "scheduler": "MODAL_0"}), {})
        self.procs["modal"].returncode = 3
        (self.root / "router" / "start-modal.log").write_text("gpu: the sandbox was not created\n")
        fault = self.placer.handle({"op": "check", "operation": "op-1", "scheduler": "MODAL_0"})["fault"]
        self.assertIn("modal: its start failed (exit 3): gpu: the sandbox was not created", fault)
        #: its retry goes elsewhere, and the retry is booked in that provider's book
        self.assertEqual(self.place(operation="op-1", attempt=1, tried=["MODAL_0"], why=fault),
                         {"scheduler": "NEBIUS_1"})
        [retry] = json.loads((self.root / "nebius-book.json").read_text())["retries"]
        self.assertEqual((retry["attempt"], retry["tried"]), (1, ["MODAL_0"]))
        self.assertIn("its start failed", retry["why"])
        self.assertIn("unhealthy", self.placer.assess("MODAL_0", 30, "s", 30.0).why)

    def test_a_preempted_start_holds_its_provider_healthy_and_its_step_retries(self):
        """T373: a start that ended preempted (`boxes.PREEMPTED_EXIT`, past its retries) is no fault: the step's retry is
        told, the provider is not held unhealthy"""
        self.assertEqual(self.place(), {"scheduler": "MODAL_0"})
        self.procs["modal"].returncode = boxes.PREEMPTED_EXIT
        (self.root / "router" / "start-modal.log").write_text("gpu: preempted\n")
        fault = self.placer.handle({"op": "check", "operation": "op-1", "scheduler": "MODAL_0"}).get("fault", "")
        self.assertIn("exit 75", fault)
        self.assertTrue(self.placer.assess("MODAL_0", 30, "s", 30.0).ok)
        self.assertNotIn("modal", self.placer.faults)

    def test_a_box_warm_after_its_failed_start_is_healthy_again(self):
        #: an on-demand start stops at an image this recipe has not prepared (exit 3): the provider is faulted
        self.assertEqual(self.place(), {"scheduler": "MODAL_0"})
        self.procs["modal"].returncode = 3
        (self.root / "router" / "start-modal.log").write_text("gpu: the box's image is not prepared by this recipe\n")
        self.assertIn("unhealthy", self.placer.assess("MODAL_0", 30, "s", 30.0).why)
        #: `bazel --gpu prepare` and a start by hand bring its worker up within the fault's hold: the warm box takes steps
        self.warm("modal")
        option = self.placer.assess("MODAL_0", 30, "s", 30.0)
        self.assertTrue(option.ok, option.why)

    def test_a_step_whose_box_is_lost_is_faulted_and_placed_again(self):
        self.warm("nebius")
        self.assertEqual(self.place(), {"scheduler": "NEBIUS_1"})
        self.assertEqual(self.placer.handle({"op": "check", "operation": "op-1", "scheduler": "NEBIUS_1"}), {})
        #: its worker lost with the box (a spot preemption, a killed worker): re-queued where no worker will come
        self.states["nebius"] = (self.states["nebius"][0], False)
        fault = self.placer.handle({"op": "check", "operation": "op-1", "scheduler": "NEBIUS_1"})["fault"]
        self.assertIn("nebius: its box is gone", fault)
        self.assertEqual(self.place(operation="op-1", attempt=1, tried=["NEBIUS_1"], why=fault), {"scheduler": "MODAL_0"})

    def test_a_retry_prefers_a_provider_not_yet_tried_and_takes_a_tried_one_when_none_is_left(self):
        self.warm("nebius")
        self.assertEqual(self.place(operation="op-7", attempt=1, tried=["NEBIUS_1"]), {"scheduler": "MODAL_0"})
        (self.root / "modal.toml").unlink()
        self.assertEqual(self.place(operation="op-8", attempt=2, tried=["NEBIUS_1", "MODAL_0"]),
                         {"scheduler": "NEBIUS_1"})

    def test_one_start_serves_the_steps_placed_while_it_runs(self):
        self.assertEqual(self.place(operation="a"), {"scheduler": "MODAL_0"})
        self.now += 50
        self.assertEqual(self.place(operation="b"), {"scheduler": "MODAL_0"})
        self.assertEqual(len(self.started), 1)
        option = self.placer.assess("MODAL_0", 30, "s", 30.0)
        self.assertEqual((option.start_wait, option.start_billed), (125.0, 0.0))


class ExpectedRun(_Placement):
    """T140: a box fits a step's EXPECTED run -- its recorded runs' median, its timeout only with none -- for its queue
    and its life; its timeout stays the kill bound and the money's worst case. A step whose timeout runs past the box's
    end is placed there and killed at it (the entrypoint's boxes.DEADLINE), and the placer records that it was."""

    def setUp(self):
        super().setUp()
        self.configure(nebius={"minutes": 150})
        #: the box ends in 600 s; its steps' timeouts are 1800 s
        self.warm("nebius", minutes=150, age=150 * 60 - 600)

    def learn(self, digest: str, secs: float) -> None:
        self.placer.handle({"op": "done", "operation": f"learn-{digest}", "scheduler": "NEBIUS_1", "outcome": "result",
                            "command_digest": digest, "duration_s": secs, "exit_code": 0})

    def done(self, operation: str, digest: str, outcome: str, secs: float | None) -> dict:
        self.placer.handle({"op": "done", "operation": operation, "scheduler": "NEBIUS_1", "outcome": outcome,
                            "command_digest": digest, "duration_s": secs})
        lines = (self.root / "router" / "placements.jsonl").read_text().splitlines()
        return [r for r in map(json.loads, lines) if r["op"] == "done" and r["operation"] == operation][-1]

    def test_a_warm_box_takes_a_step_whose_expected_run_fits_its_life_though_its_timeout_does_not(self):
        #: no run recorded: its expected run is its timeout, which the box cannot hold (idle: a fresh one replaces it)
        self.assertTrue(self.placer.assess("NEBIUS_1", 1800, "long", 30.0).replace)
        self.learn("long", 120.0)
        option = self.placer.assess("NEBIUS_1", 1800, "long", 30.0)
        self.assertTrue(option.ok and option.warm and not option.replace, option.why)
        self.assertEqual(option.expected, 120.0)
        #: its timeout runs past the box's end: killed there, the margin before it
        self.assertAlmostEqual(option.cut_at, self.now + 600 - boxes.END_MARGIN_SECS)
        #: the money's budget filter still holds its whole timeout as its worst case
        self.assertAlmostEqual(option.worst, self.fakes["nebius"].cost(30, 30))
        #: a step that fits by its timeout too is not cut
        self.assertEqual(self.placer.assess("NEBIUS_1", 300, "long", 30.0).cut_at, 0.0)

    def test_a_warm_box_with_an_unseen_step_queued_wins_over_a_start(self):
        """A warm box with one unseen step placed (a 1200 s timeout) is the next step's choice over a box's start: an
        unseen GPU step's expected run is the GPU steps' median, so the box's queue is what such steps take, never their
        timeouts."""
        self.credit(0.0)
        self.configure(nebius={"minutes": 150})
        self.warm("nebius", minutes=150, age=60)
        for n in range(3):
            self.learn(f"seen{n}", 40.0)
        self.assertEqual(self.placer.history.expected("never-run"), 40.0)
        #: the median never passes the step's own timeout
        self.assertEqual(self.placer.history.expected("never-run", most=30.0), 30.0)
        self.assertEqual(self.place(timeout=1200, operation="first", slots="8", command_digest="unseen-a"),
                         {"scheduler": "NEBIUS_1"})
        self.assertAlmostEqual(self.placer.reserved["first"].end - self.placer.reserved["first"].begin, 40.0)
        chosen = self.place(timeout=1800, operation="second", slots="8", command_digest="unseen-b")
        logged = [json.loads(line) for line in (self.root / "router" / "placements.jsonl").read_text().splitlines()]
        self.assertEqual(chosen, {"scheduler": "NEBIUS_1"}, logged[-1]["options"])
        nebius = next(o for o in logged[-1]["options"] if o["scheduler"] == "NEBIUS_1")
        self.assertAlmostEqual(nebius["queue_wait"], 40.0)

    def test_the_queue_and_the_life_are_the_placed_steps_expected_runs(self):
        self.credit(0.0)
        self.configure(nebius={"minutes": 150})
        for n in range(3):
            self.learn(f"q{n}", 200.0)
        #: two 200 s runs of the whole box (its 4 slots) fit the 510 s left one after the other, each with an 1800 s
        #: timeout
        for n in range(2):
            self.assertEqual(self.place(timeout=1800, operation=f"op-{n}", slots="4", command_digest=f"q{n}"),
                             {"scheduler": "NEBIUS_1"})
        self.assertAlmostEqual(self.placer.reserved["op-1"].begin, self.now + 200)
        #: a third would begin at 400 s and end past it: refused there, naming the expected run
        option = self.placer.assess("NEBIUS_1", 1800, "q2", 30.0, need=4)
        self.assertFalse(option.ok)
        self.assertIn("before this step's expected run could end (400 s to begin, its expected run 200 s", option.why)
        self.assertIn("and 2 step(s) are placed on it", option.why)

    def test_a_fresh_box_fits_the_expected_run_and_cuts_the_timeout_at_its_end(self):
        self.configure(modal={"minutes": 15})
        option = self.placer.assess("MODAL_0", 1800, "fresh", 30.0)
        self.assertIn("a fresh box lives 900 s (minutes 15), short of its start 175 s, its queue 0 s, this step's "
                      "expected run 1800 s", option.why)
        self.learn("fresh", 300.0)
        option = self.placer.assess("MODAL_0", 1800, "fresh", 30.0)
        self.assertTrue(option.ok, option.why)
        self.assertAlmostEqual(option.cut_at, self.now + 900 - boxes.END_MARGIN_SECS)

    def test_a_step_killed_at_its_box_s_end_is_recorded_so_and_its_run_is_a_bound(self):
        self.learn("long", 120.0)
        self.assertEqual(self.place(timeout=1800, operation="op-1", command_digest="long"), {"scheduler": "NEBIUS_1"})
        held = self.placer.reserved["op-1"]
        self.assertAlmostEqual(held.cut_at, self.now + 510)
        #: let go once the box has ended, never held to its timeout
        self.assertAlmostEqual(held.until, self.now + 600 + placement.RESERVE_GRACE_SECS)
        self.now += 512
        #: a timeout before its own: the box's end killed it
        done = self.done("op-1", "long", "timeout", 512.0)
        self.assertEqual((done["cut_at_box_end"], done["timeout_s"]), (True, 1800))
        self.assertEqual(self.placer.history.data["long"][-1], {"secs": 512.0, "scheduler": "NEBIUS_1",
                                                                "at": mock.ANY, "cut": True})
        #: a bound, not a sample: at least twice the run it was allowed, never past its timeout
        self.assertEqual(self.placer.history.expected("long", most=1800), 1024.0)
        self.assertEqual(self.placer.history.expected("long", most=900), 900.0)
        #: a whole run longer than the bound is the expected run again
        self.learn("long", 1500.0)
        self.assertEqual(self.placer.history.expected("long", most=1800), 1024.0)

    def test_no_result_once_the_box_s_end_came_is_a_cut_too_and_a_timeout_of_its_own_is_not(self):
        self.learn("a", 120.0)
        self.learn("b", 120.0)
        self.place(timeout=1800, operation="op-a", command_digest="a")
        self.place(timeout=1800, operation="op-b", command_digest="b")
        self.now += 600
        done = self.done("op-a", "a", "fault", None)
        self.assertTrue(done["cut_at_box_end"])
        self.assertTrue(self.placer.history.data["a"][-1]["cut"])
        #: a step that ran to its own timeout ran its timeout: a run, not a cut
        done = self.done("op-b", "b", "timeout", 1800.0)
        self.assertNotIn("cut_at_box_end", done)
        self.assertNotIn("cut", self.placer.history.data["b"][-1])


class BoxState(_Placement):
    def test_a_provider_with_no_box_is_cold_whatever_another_provider_s_box_is(self):
        from fsla_devtools.graph import gpu

        self.placer._box = placement.Placer._box.__get__(self.placer)
        gpu.write_state({"kind": "modal", "state": "running", "tunnel": os.getpid(), "box": {"id": "sb"}}, "modal")
        self.assertEqual(self.placer._box("nebius"), (None, False))
        self.assertTrue(self.placer._box("modal")[1])


class Clock(_Placement):
    def test_a_clock_lock_step_goes_only_to_a_box_whose_agent_offers_the_clock_lock(self):
        self.warm("nebius")
        props = {"gpu_arch": "sm_90a", "gpu_clock_lock": "granted", "gpu_exclusive": "granted", "gpu_slots": "4"}
        option = self.placer.assess("NEBIUS_1", 30, "s", 30.0, 4, clock=True)
        self.assertIn("offers no clock lock", option.why)
        self.states["nebius"][0]["agent"] = {"ok": True, "offers": ["lock_gpu", "lock_clock"]}
        self.assertEqual(self.place(properties=props, candidates=["NEBIUS_1"]), {"scheduler": "NEBIUS_1"})


class Command(_Placement):
    def test_a_start_on_demand_names_the_command_and_no_task(self):
        self.assertEqual(self.place(headers={placement.COMMAND_HEADER: "abc123", placement.PID_HEADER: "4242"}),
                         {"scheduler": "MODAL_0"})
        self.assertEqual(self.started[0][1][-4:], ["--command", "abc123", "--pid", "4242"])
        self.assertNotIn("--task", self.started[0][1])
        #: a command with no header is still placed: no task owns a start
        self.configure()
        self.assertEqual(self.place(operation="op-2"), {"scheduler": "MODAL_0"})

    def test_each_place_is_logged_with_its_command_pid_needs_and_hold(self):
        self.place(headers={placement.COMMAND_HEADER: "abc123", placement.PID_HEADER: "4242",
                            placement.IDLE_HOLD_HEADER: "0"},
                   properties={"gpu_arch": "sm_90a", "gpu_slots": "1", "gpu_counters": "granted"})
        rows = [json.loads(x) for x in (self.root / "router" / "placements.jsonl").read_text().splitlines()]
        placed = next(r for r in rows if r["op"] == "place")
        self.assertEqual((placed["command"], placed["pid"], placed["needs"], placed["box"], placed["idle_hold_s"]),
                         ("abc123", "4242", ["gpu_counters"], "modal", 0))

    def test_the_idle_hold_flag_is_a_header_in_seconds_and_refused_out_of_range(self):
        self.assertEqual(placement.idle_hold_flags(["//a", "--gpu_idle_hold=2.5", "--x"]),
                         (["//a", "--x"], ["--remote_exec_header=x-fsla-idle-hold=150"]))
        self.assertEqual(placement.idle_hold_flags(["--", "--gpu_idle_hold=1"]), (["--", "--gpu_idle_hold=1"], []))
        for bad in ("-1", "x", "99999"):
            with self.assertRaises(SystemExit):
                placement.idle_hold_flags([f"--gpu_idle_hold={bad}"])

    def test_a_start_carries_its_commands_idle_hold(self):
        self.place(headers={placement.COMMAND_HEADER: "abc123", placement.IDLE_HOLD_HEADER: "0"})
        self.assertEqual(self.started[0][1][-2:], ["--idle-hold", "0"])

    def test_a_start_on_demand_is_logged_for_its_command_with_its_need(self):
        self.place(headers={placement.COMMAND_HEADER: "abc123"},
                   properties={"gpu_arch": "sm_90a", "gpu_slots": "1", "gpu_counters": "granted"})
        rows = [json.loads(x) for x in (self.root / "router" / "placements.jsonl").read_text().splitlines()]
        start = next(r for r in rows if r["op"] == "start")
        self.assertEqual((start["command"], start["needs"], start["box"]),
                         ("abc123", ["gpu_counters"], "fsla-box-modal-<time>-abc123"))
        self.assertIn("gpu_counters", front_door.announcement(start))
        self.assertIn(start["provider"], front_door.announcement(start))


class Money(_Placement):
    def test_modal_is_priced_at_0_while_its_credits_cover_the_step_and_at_list_after(self):
        covered = self.placer.assess("MODAL_0", 600, "s", 30.0)
        self.assertEqual(covered.money, 0.0)
        self.assertIn("cover it: priced at 0", covered.price_source)
        self.credit(0.5)
        self.configure()
        listed = self.placer.assess("MODAL_0", 600, "s", 30.0)
        self.assertGreater(listed.money, 0.5)
        self.assertIn(": list price", listed.price_source)

    def test_the_price_is_the_provider_s_cached_a_day_and_the_config_s_replaces_it(self):
        self.fakes["nebius"]._price = 2.0
        said = self.placer.refresh()
        self.assertTrue(any("nebius: price" in line and "2.0" in line for line in said))
        dph, source = self.placer.prices.get("nebius", self.placer.entries["NEBIUS_1"]["settings"],
                                             self.fakes["nebius"], self.now)
        self.assertEqual((dph, source.split(",")[0]), (2.0, "the fake's source"))
        self.configure(nebius={"price_dph": 1.25})
        self.assertEqual(self.placer.assess("NEBIUS_1", 30, "s", 30.0).price_dph, 1.25)

    def modal(self, **settings) -> box_modal.Modal:
        return box_modal.Modal(boxes.filled(boxes.schemas()["modal"], {"key_file": "/k", "log": str(self.root / "m.log"),
                                                                       "ssh_key": "/key", **settings}))

    def test_modal_s_rates_are_read_by_their_keys_in_the_shape_its_client_returns(self):
        #: T117/T128's live replies (tests/modal_rates.json): a Function's and a Sandbox's cpu and memory rates side by
        #: side, which a match by word read as "no single key" -- the price fell back to the estimate
        real = json.loads((Path(__file__).parent / "modal_rates.json").read_text())["rates"]
        provider = self.modal(gpu="L40S")
        self.assertEqual(provider.rate_keys(), {"gpu": "gpu_hour_cost_l40s", "cpu": "cpu_hour_cost_sandbox",
                                                "mem": "mem_gib_hour_cost_sandbox"})
        with mock.patch.object(provider, "call", return_value=(0, {"rates": real}, "")):
            found = provider.price()
        #: the sandbox's rates, dollars an hour by their names: the GPU's 1.95, four cores at 0.1419, 32 GiB at 0.024
        self.assertAlmostEqual(found.dph, 1.95 + 4 * 0.1419 + 32 * 0.024, places=4)
        self.assertEqual(found.source, "Modal's rates (Workspace.billing.rates)")
        #: the cost counts actual dollars at those rates once read; the settings' rates (`capped`) before and beside
        self.assertAlmostEqual(provider.cost(60, 60), found.dph, places=4)
        self.assertAlmostEqual(provider.capped(60, 60), 3.95 + 4 * 0.1419 + 32 * 0.024, places=4)
        self.assertEqual(provider.price_read, found)
        self.assertEqual(self.modal(gpu="A100-80GB").rate_keys()["gpu"], "gpu_hour_cost_a100_80gb")
        self.assertIsNone(self.modal(gpu="none").rate_keys()["gpu"])

    def test_a_rate_modal_s_reply_lacks_is_the_settings_and_no_reply_is_the_estimate(self):
        real = json.loads((Path(__file__).parent / "modal_rates.json").read_text())["rates"]
        provider = self.modal(gpu="H100!", gpu_dph=3.95)
        #: the logged tails hold no H100 key: its rate the settings', the cores' and memory's Modal's own
        lacking = {k: v for k, v in real.items() if k != "gpu_hour_cost_h100"}
        with mock.patch.object(provider, "call", return_value=(0, {"rates": lacking}, "")):
            found = provider.price()
        self.assertAlmostEqual(found.dph, 3.95 + 4 * 0.1419 + 32 * 0.024, places=4)
        self.assertIn("absent from them: gpu_hour_cost_h100 (the settings' gpu_dph)", found.source)
        with mock.patch.object(provider, "call", return_value=(0, {"rates": {**lacking, "gpu_hour_cost_h100": "4.10"}}, "")):
            self.assertAlmostEqual(provider.price().dph, 4.10 + 4 * 0.1419 + 32 * 0.024, places=4)
        with mock.patch.object(provider, "call", return_value=(1, {}, "no token")):
            self.assertIn("estimate", provider.price().source)

    def test_nebius_s_spot_price_under_its_policy_s_cap_is_its_price(self):
        items = [{"compute_instance": {"platform": "gpu-h100-sxm"}, "price": {"value": "1.85"}, "region": "a"},
                 {"compute_instance": {"platform": "gpu-h100-sxm"}, "price": {"value": "2.10"}, "region": "b"},
                 {"compute_instance": {"platform": "gpu-h200-sxm"}, "price": {"value": "3.50"}}]
        self.assertEqual(box_nebius.spot_price(items, "gpu-h100-sxm"), 2.10)
        self.assertIsNone(box_nebius.spot_price(items, "gpu-b200"))
        provider = box_nebius.Nebius(boxes.filled(boxes.schemas()["nebius"], {
            "key_file": "/k", "image": "i", "policy": "p", "profile": "x", "project": "project-1", "subnet": "s",
            "log": str(self.root / "n.log"), "ssh_key": "/key"}))
        with mock.patch.object(provider, "cli", return_value=(0, json.dumps({"items": items}), "")):
            self.assertEqual(provider.price().dph, round(2.10 + 0.02, 4))
        with mock.patch.object(provider, "cli", return_value=(0, json.dumps({"items": [
                {"compute_instance": {"platform": "gpu-h100-sxm"}, "price": {"value": "9"}}]}), "")):
            self.assertEqual(provider.price().dph, round(2.50 + 0.02, 4))
        #: no billing contract named: its book is not reconciled, and says why
        self.assertIn("no billing_contract", provider.billed(None).why)
        #: THE EXPORT'S REPLY AS THE CLI PRINTS IT (recorded 2026-11-29, its URL a stand-in): the create's `--format`
        #: is the export's, so its reply is YAML; the export succeeded, its download a tar.gz of the FOCUS CSVs
        reply = ("metadata:\n  id: billingonetimeexport-e00dkr5y82n7x2fjkm\n  parent_id: contract-1\n"
                 '  created_at: "2026-11-29T22:22:33.490099Z"\nspec:\n  format: EXPORT_FORMAT_FOCUS_1_2_CSV\n'
                 "  start_period: 2026-11\n  end_period: 2026-11\nstatus:\n  state: ONE_TIME_EXPORT_STATE_SUCCESS\n"
                 "  download_url: https://storage.example/export.tar.gz?X-Amz-Expires=900&x-id=GetObject\n"
                 '  expires_at: "2026-12-06T22:22:33.490099Z"\n\n')
        self.assertEqual(box_nebius.export_reply(reply), ("billingonetimeexport-e00dkr5y82n7x2fjkm",
                                                          "https://storage.example/export.tar.gz?X-Amz-Expires=900&x-id=GetObject"))
        self.assertEqual(box_nebius.export_reply(reply.split("status:")[0]), ("billingonetimeexport-e00dkr5y82n7x2fjkm",
                                                                              None))
        csv = ("BilledCost,SubAccountId,ResourceId,ChargePeriodStart,ChargePeriodEnd\n"
               "1.25,project-1,computeinstance-a,2026-11-29 10:00:00,2026-11-29 11:00:00\n"
               "9.00,project-2,computeinstance-b,2026-11-29 10:00:00,2026-11-29 11:00:00\n")
        import io
        import tarfile

        packed = io.BytesIO()
        with tarfile.open(fileobj=packed, mode="w:gz") as tar:
            for name in ("part-0.csv", "part-1.csv"):
                body = csv.encode()
                info = tarfile.TarInfo(name)
                info.size = len(body)
                tar.addfile(info, io.BytesIO(body))

        class Reply(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *_):
                return False

        contracted = box_nebius.Nebius({**provider.s, "billing_contract": "contract-1"})
        with mock.patch.object(contracted, "cli", return_value=(0, reply, "waiting for operation ...\n")), \
                mock.patch("urllib.request.urlopen", return_value=Reply(packed.getvalue())):
            billed = contracted.billed("2026-11")
        self.assertEqual((billed.dollars, billed.as_of, len(billed.items)), (2.5, "2026-11-29T11:00Z", 2))


class Timeout(unittest.TestCase):
    def test_a_test_s_timeout_is_reapi_s_a_device_action_s_its_property_else_the_default(self):
        self.assertEqual(placement.step_timeout({"timeout_s": 300}), 300)
        self.assertEqual(placement.step_timeout({"timeout_s": 0, "properties": {router.TIMEOUT: "1800"}}), 1800)
        self.assertEqual(placement.step_timeout({"timeout_s": 0, "properties": {}}), placement.DEFAULT_STEP_SECS)
        self.assertEqual(placement.step_timeout({"timeout_s": 2.0**64}), placement.DEFAULT_STEP_SECS)

    def test_the_front_door_s_urgency_is_a_header_never_an_action_s_key(self):
        rest, flags = placement.urgency_flags(["--gpu_urgency=batch", "//x:y"])
        self.assertEqual((rest, flags), (["//x:y"], ["--remote_exec_header=x-fsla-time-value=0"]))
        rest, flags = placement.urgency_flags(["--gpu_urgency=120", "//x", "--", "--gpu_urgency=batch"])
        self.assertEqual((rest, flags), (["//x", "--", "--gpu_urgency=batch"],
                                         ["--remote_exec_header=x-fsla-time-value=120"]))
        with self.assertRaises(SystemExit):
            placement.urgency_flags(["--gpu_urgency=soon"])
        self.assertEqual(placement.time_value({"headers": {"x-fsla-time-value": "0"}}), 0.0)


class ColdStarts(unittest.TestCase):
    def test_the_wait_and_the_billed_start_are_each_their_own_median_and_an_old_sample_is_its_wait(self):
        avoids = {"kind": "resume_stopped"}
        new = [{"kind": "resume_stopped", "secs": w, "billed_secs": b} for w, b in ((300, 250), (320, 260), (310, 270))]
        self.assertEqual(placement.cold_medians(new, avoids, 999), (310, 260))
        old = [{"kind": "resume_stopped", "secs": s} for s in (300, 320, 310)]
        self.assertEqual(placement.cold_medians(old, avoids, 999), (310, 310))
        self.assertEqual(placement.cold_medians(new[:2], avoids, 999), (999, 999))
        other = [{"kind": "from_image", "secs": 50}] * 3 + [{"kind": "resume_stopped", "secs": 1, "new_environment": True}]
        self.assertEqual(placement.cold_medians(other, avoids, 320), (320, 320))


class Reconciliation(unittest.TestCase):
    def test_the_billed_total_replaces_the_booked_and_each_session_s_billed_part_shows_beside_its_booking(self):
        with tempfile.TemporaryDirectory() as tmp:
            book = boxes.Book(Path(tmp) / "book.json")
            book.path.write_text(json.dumps({"ceiling": 50.0, "sessions": [
                {"date": "2026-11-28T10:30Z", "vm": "sb-1", "minutes": 20, "dollars": 1.0},
                {"date": "2026-11-28T14:10Z", "vm": "sb-2", "minutes": 10, "dollars": 0.5},
                {"date": "2026-11-29T09:00Z", "vm": "sb-3", "minutes": 5, "dollars": 0.2}]}))
            items = ({"start": "2026-11-28T10:00:00+00:00", "end": "2026-11-28T11:00:00+00:00", "dollars": 1.4},
                     {"start": "2026-11-28T14:00:00+00:00", "end": "2026-11-28T15:00:00+00:00", "dollars": 0.6},
                     {"start": "2026-11-28T20:00:00+00:00", "end": "2026-11-28T21:00:00+00:00", "dollars": 0.05})
            record = book.reconcile(boxes.Billed(2.05, "2026-11-29T00:00Z", "a report", items=items))
            self.assertEqual(record["booked_to_then"], 1.5)
            self.assertEqual([(s["vm"], s["booked"], s["billed"]) for s in record["by_session"]],
                             [("sb-1", 1.0, 1.4), ("sb-2", 0.5, 0.6)])
            self.assertEqual(record["unattributed"], 0.05)
            #: spent is the billed total plus the sessions since
            self.assertEqual(book.spent(), 2.25)

    def test_a_focus_export_s_rows_of_the_project_are_its_total_by_resource(self):
        text = ("BilledCost,ChargePeriodStart,ChargePeriodEnd,ResourceId,SubAccountId\n"
                "1.5,2026-11-28T10:00:00Z,2026-11-28T11:00:00Z,computeinstance-vm-1,project-1\n"
                "0.25,2026-11-28T11:00:00Z,2026-11-28T12:00:00Z,computedisk-d-1,project-1\n"
                "9,2026-11-28T11:00:00Z,2026-11-28T12:00:00Z,computeinstance-x,project-2\n")
        dollars, as_of, items = box_nebius.focus_total(text, "project-1")
        self.assertEqual((dollars, as_of, len(items)), (1.75, "2026-11-28T12:00Z", 2))
        parts = boxes.attribute(items, [{"date": "2026-11-28T11:30Z", "vm": "vm-1", "minutes": 80, "dollars": 1.6}])
        self.assertEqual(parts["by_session"][0]["billed"], 1.75)

    def test_reconcile_reads_the_provider_once_a_day_and_says_why_it_did_not(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "book.json"
            path.write_text(json.dumps({"ceiling": 5.0, "sessions": []}))
            provider = mock.Mock()
            provider.billed.return_value = boxes.Billed(None, None, "Nebius's export", "no billing_contract setting")
            self.assertIn("not reconciled: Nebius's export: no billing_contract", placement.reconcile(
                "nebius", {"book": str(path)}, provider))
            provider.billed.return_value = boxes.Billed(0.75, "2026-11-29T00:00Z", "Modal's report")
            self.assertIn("reconciled: billed $0.75", placement.reconcile("modal", {"book": str(path)}, provider))
            self.assertIn("reconciled today", placement.reconcile("modal", {"book": str(path)}, provider))
            self.assertEqual(provider.billed.call_count, 2)


class Holds(_Placement):
    """T320: a placed step's worst case holds its provider's budget (2026-12-02: session 6 was refused on every GPU step
    with $35 held by 34 steps whose Bazel clients were long gone). Each way a step can end releases it."""

    def setUp(self):
        super().setUp()
        self.configure()
        self.warm("nebius")
        self.gone: set[int] = set()
        self.placer.alive = lambda pid: pid not in self.gone

    def hold(self, operation: str, pid: int = 4242, timeout: float = 1800.0) -> dict:
        return self.place(timeout=timeout, operation=operation, slots="1", headers={placement.PID_HEADER: str(pid)})

    def holding(self) -> float:
        return sum(r.worst for r in self.placer.reserved.values())

    def released(self) -> list[dict]:
        lines = (self.root / "router" / "placements.jsonl").read_text().splitlines()
        return [r for r in map(json.loads, lines) if r["op"] == "done" and r.get("outcome") == "released"]

    def test_a_step_that_ended_releases_its_hold(self):
        self.assertEqual(self.hold("a"), {"scheduler": "NEBIUS_1"})
        self.assertGreater(self.holding(), 0)
        self.placer.handle({"op": "done", "operation": "a", "scheduler": "NEBIUS_1", "outcome": "result",
                            "duration_s": 3.0})
        self.assertEqual(self.holding(), 0)

    def test_a_step_bazel_cancelled_releases_its_hold(self):
        """The Execute stream closed: the fork tells the placer `cancelled`, or `fault` for an attempt that failed."""
        for outcome in ("cancelled", "fault", "timeout"):
            self.hold(f"op-{outcome}")
            self.placer.handle({"op": "done", "operation": f"op-{outcome}", "scheduler": "NEBIUS_1",
                                "outcome": outcome, "error": "stream closed"})
        self.assertEqual(self.holding(), 0)
        self.assertEqual(self.placer.reserved, {})

    def test_a_hold_whose_client_is_gone_is_released_though_nothing_told_the_placer(self):
        """The fork's report was lost (its connect refused, EAGAIN): the Bazel client's process is gone."""
        self.hold("dead-1", pid=111)
        self.hold("dead-2", pid=111)
        self.hold("live", pid=222)
        self.gone.add(111)
        #: looked at again after CLIENT_LOOK_SECS, never on every place
        self.now += 1
        self.placer._expire()
        self.assertEqual(sorted(self.placer.reserved), ["dead-1", "dead-2", "live"])
        self.now += placement.CLIENT_LOOK_SECS
        self.placer._expire()
        self.assertEqual(sorted(self.placer.reserved), ["live"])
        why = self.released()
        self.assertEqual({r["operation"] for r in why}, {"dead-1", "dead-2"})
        self.assertEqual({r["released"] for r in why}, {"client_gone"})

    def test_a_refused_step_is_let_in_once_a_dead_clients_holds_are_released(self):
        self.fakes["nebius"].cost = lambda running, minutes: 40.0
        self.assertEqual(self.hold("a", pid=111), {"scheduler": "NEBIUS_1"})
        self.assertEqual(self.hold("b", pid=111), {"scheduler": "NEBIUS_1"})
        refused = self.hold("c", pid=222)
        self.assertIn("refused", refused)
        self.assertIn("placed steps hold $80.00", refused["refused"])
        self.gone.add(111)
        self.now += placement.CLIENT_LOOK_SECS + 1
        self.assertEqual(self.hold("c", pid=222), {"scheduler": "NEBIUS_1"})

    def test_a_hold_past_its_steps_timeout_is_released(self):
        self.hold("slow", timeout=100.0)
        self.now += 100 + placement.RESERVE_GRACE_SECS - 1
        self.placer._expire(force=True)
        self.assertIn("slow", self.placer.reserved)
        self.now += 2
        self.assertEqual(self.placer._expire(force=True), ["slow"])
        self.assertEqual(self.released()[-1]["released"], "expired")

    def test_a_restart_carries_no_hold_over_only_the_live_steps_hold(self):
        """The placer is rebuilt empty: the holds are the steps placed since, never the ones the old placer held."""
        for n in range(3):
            self.hold(f"old-{n}")
        self.assertEqual(len(self.placer.reserved), 3)
        with mock.patch.object(boxes, "provider", lambda kind, settings: self.fakes[kind]):
            fresh = placement.Placer(router.settings(), self.root / "router", now=lambda: self.now, starter=self.start)
        fresh._box = lambda kind: self.states.get(kind, (None, False))
        self.assertEqual(fresh.reserved, {})
        self.assertEqual(fresh.reap({})["in_flight"], 0)
        fresh.handle({"op": "place", "operation": "live", "candidates": ["NEBIUS_1"], "timeout_s": 30.0,
                      "properties": {"gpu_arch": "sm_90a", "gpu_slots": "1"}, "command_digest": "s", "attempt": 0})
        #: the old placer's step ending is told to the new one: nothing held for it, nothing broken
        fresh.handle({"op": "done", "operation": "old-0", "scheduler": "NEBIUS_1", "outcome": "result"})
        self.assertEqual(sorted(fresh.reserved), ["live"])

    def test_the_reconcile_op_lets_go_the_stale_holds_and_counts_what_remains(self):
        self.hold("dead", pid=111)
        self.hold("live", pid=222)
        self.gone.add(111)
        answer = self.placer.handle({"op": "reap"})
        self.assertEqual((answer["released"], answer["in_flight"], answer["operations"]), (1, 1, ["dead"]))
        self.assertEqual(list(answer["holding"]), ["NEBIUS_1"])
        self.assertEqual(self.placer.handle({"op": "reap"})["released"], 0)

    def test_the_drain_counts_only_steps_whose_client_lives(self):
        self.hold("dead", pid=111)
        self.hold("live", pid=222)
        self.gone.add(111)
        self.assertEqual(self.placer.handle({"op": "drain", "on": True})["operations"], ["live"])

    def test_the_socket_takes_a_burst_of_connections(self):
        """The stream server's backlog of 5 refused the fork's connection at once under a burst (EAGAIN), losing its
        report of a cancelled step."""
        self.assertGreaterEqual(placement._Server.request_queue_size, 1024)


class Socket(_Placement):
    def test_the_router_s_requests_are_answered_on_the_socket_one_line_each_way(self):
        path = self.root / "router" / placement.SOCKET
        server = placement._Server(str(path), placement._Handler)
        server.placer = self.placer
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        def ask(request: dict) -> dict:
            with socket.socket(socket.AF_UNIX) as s:
                s.connect(str(path))
                s.sendall((json.dumps(request) + "\n").encode())
                return json.loads(s.makefile().readline())

        self.warm("nebius")
        self.assertEqual(ask({"op": "place", "operation": "o", "candidates": ["MODAL_0", "NEBIUS_1"], "timeout_s": 30,
                              "properties": {}}), {"scheduler": "NEBIUS_1"})
        self.assertIn("no op", ask({"op": "nope"})["refused"])
        #: a placer that fails answers a refusal, never a hang
        with mock.patch.object(self.placer, "place", side_effect=ZeroDivisionError("x")):
            self.assertIn("the placer failed: ZeroDivisionError", ask({"op": "place"})["refused"])

    def test_a_socket_path_past_a_unix_socket_s_length_is_refused(self):
        with self.assertRaises(SystemExit):
            placement.socket_path(Path("/" + "x" * 120))


class Burst(_Placement):
    """T342 (2026-12-02: "router placer did not answer within 10 s" rejected four gates, and 2,190 BrokenPipeError
    tracebacks filled placer.log): a request is answered from memory. What reached the provider's API or the disk under
    the placer's lock -- Modal's credits (a call of seconds, every `CREDITS_SECS`) and the 2.5 MB history's write (90 ms
    every `HISTORY_WRITE_SECS`) -- is read and written by the upkeep thread. The deadline is the client's (`ask`'s 10 s)."""

    DEADLINE = 10.0

    def serve(self):
        path = self.root / "router" / placement.SOCKET
        server = placement._Server(str(path), placement._Handler)
        server.placer = self.placer
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return self.root / "router"

    def burst(self, folder: Path, steps: int, threads: int = 32) -> list[float]:
        """`steps` places over the socket by `threads` clients at once, every one still in flight (the live burst: 2,900
        placed in two seconds, their dones minutes after), then each one's done; each place's seconds."""
        waited: list[float] = []
        failed: list[str] = []
        self.phase: dict[str, float] = {}
        placed: dict[int, str | None] = {}

        def ask(first: int, op: str) -> None:
            for n in range(first, steps, threads):
                began = time.perf_counter()
                if op == "place":
                    answer = placement.ask(folder, {
                        "op": "place", "operation": f"b{n}", "candidates": ["MODAL_0", "NEBIUS_1"], "timeout_s": 30,
                        "properties": {"gpu_arch": "sm_90a", "gpu_slots": "1"}, "command_digest": f"step-b{n}",
                        "attempt": 0, "tried": []}, timeout=self.DEADLINE)
                    waited.append(time.perf_counter() - began)
                    if "scheduler" not in answer:
                        failed.append(str(answer))
                    placed[n] = answer.get("scheduler")
                else:
                    placement.ask(folder, {"op": "done", "operation": f"b{n}", "scheduler": placed[n],
                                           "outcome": "result", "duration_s": 3.0, "command_digest": f"step-b{n}"},
                                  timeout=self.DEADLINE)

        for op in ("place", "done"):
            began = time.perf_counter()
            clients = [threading.Thread(target=ask, args=(i, op)) for i in range(threads)]
            for t in clients:
                t.start()
            for t in clients:
                t.join()
            self.phase[op] = time.perf_counter() - began
        self.assertEqual(failed, [])
        self.assertEqual(len(self.placer.reserved), 0)
        return sorted(waited)

    def test_a_burst_of_places_answers_every_one_inside_the_clients_deadline(self):
        folder = self.serve()
        self.warm("nebius", minutes=100000)
        #: the live history's size: 8,384 steps, 2.5 MB
        self.placer.history.data = {f"old-{n}": [{"secs": 3.0, "scheduler": "NEBIUS_1", "at": 1}] * 5 for n in range(8000)}
        began = time.perf_counter()
        #: 2,900 placed in two seconds was the live 12-02 burst
        waited = self.burst(folder, 2900)
        took = time.perf_counter() - began
        print(f"\nburst: {len(waited)} places in {self.phase['place']:.1f} s ({took:.1f} s with their dones); "
              f"place p50 {waited[len(waited) // 2] * 1e3:.1f} ms, p99 "
              f"{waited[int(len(waited) * .99)] * 1e3:.1f} ms, max {waited[-1] * 1e3:.1f} ms")
        #: the property is the client's deadline, not a millisecond bound (T369: one place of 2,900 waited 3.7 s on a shared
        #: CI runner, 32 client threads and the server on its few cores, where this box's worst is 50-150 ms): every place
        #: answered inside it (`ask` raises past it, `failed` is empty), and the burst's median is not the stall of a
        #: lock held across it -- the tests below gate the credits read and the history write for that
        self.assertEqual(len(waited), 2900)
        self.assertLess(waited[-1], self.DEADLINE)
        self.assertLess(waited[len(waited) // 2], self.DEADLINE / 10)

    def test_a_place_costs_the_same_with_thousands_of_steps_in_flight(self):
        self.warm("nebius")
        costs = []
        for n in range(3000):
            self.now += 0.05
            began = time.perf_counter()
            self.place(operation=f"f{n}")
            costs.append(time.perf_counter() - began)
        early, late = sum(costs[100:600]) / 500, sum(costs[-500:]) / 500
        print(f"\nplace: {early * 1e3:.2f} ms at 100-600 in flight, {late * 1e3:.2f} ms at 2,500-3,000")
        self.assertLess(late, max(3 * early, 0.002))

    def test_the_queue_read_from_the_holders_in_order_is_the_queue_read_by_a_pass_over_them(self):
        import random

        rng = random.Random(3)
        for _ in range(3000):
            capacity, ready = rng.randint(1, 8), 100.0
            held = []
            for _ in range(rng.randint(0, 15)):
                begin = rng.uniform(50, 150)
                held.append((begin, begin + rng.choice([0, 1, 5, 20, 60]), rng.randint(0, min(3, capacity + 1))))
            need = rng.randint(1, capacity + 1)
            want = placement.queue_wait(capacity, need, placement.overdue_ends(capacity, held, ready), ready)
            ends = sorted((end, slots, str(i)) for i, (_, end, slots) in enumerate(held) if slots)
            begins = {str(i): begin for i, (begin, _, _) in enumerate(held)}
            got = placement.queue_wait_held(capacity, need, ends, begins.__getitem__, ready) if ends else 0.0
            self.assertAlmostEqual(got, want, msg=f"{capacity=} {need=} {held=}")

    def test_a_credits_read_that_hangs_delays_no_place(self):
        folder = self.serve()
        self.warm("nebius")
        gate = threading.Event()
        self.addCleanup(gate.set)
        self.fakes["modal"].__dict__["credits"] = lambda month_used: gate.wait(60) or 30.0
        slow = threading.Thread(target=self.placer.refresh_credits, daemon=True)
        slow.start()
        self.now += placement.CREDITS_SECS + 1
        began = time.perf_counter()
        for n in range(20):
            self.assertIn("scheduler", placement.ask(folder, {
                "op": "place", "operation": f"h{n}", "candidates": ["MODAL_0", "NEBIUS_1"], "timeout_s": 30,
                "properties": {"gpu_arch": "sm_90a", "gpu_slots": "1"}}, timeout=self.DEADLINE))
        self.assertLess(time.perf_counter() - began, 2.0)
        self.assertTrue(slow.is_alive())

    def test_a_price_read_that_hangs_delays_no_place(self):
        folder = self.serve()
        self.warm("nebius")
        gate = threading.Event()
        self.addCleanup(gate.set)
        self.fakes["nebius"].price = lambda: (gate.wait(60), boxes.Price(1.0, "the fake"))[1]
        slow = threading.Thread(target=self.placer.refresh, daemon=True)
        slow.start()
        began = time.perf_counter()
        for n in range(20):
            self.assertIn("scheduler", placement.ask(folder, {
                "op": "place", "operation": f"p{n}", "candidates": ["MODAL_0", "NEBIUS_1"], "timeout_s": 30,
                "properties": {"gpu_arch": "sm_90a", "gpu_slots": "1"}}, timeout=self.DEADLINE))
        self.assertLess(time.perf_counter() - began, 2.0)
        self.assertTrue(slow.is_alive())

    def test_a_history_write_holds_no_place(self):
        """The property, not a runner's milliseconds: a place is answered while the write is held mid-serialize."""
        self.warm("nebius")
        self.placer.history.data = {f"old-{n}": [{"secs": 3.0, "scheduler": "NEBIUS_1", "at": 1}] * 5 for n in range(8000)}
        self.placer.history.dirty = True
        inside, gate = threading.Event(), threading.Event()
        self.addCleanup(gate.set)
        real = placement.json

        class Held:
            def __getattr__(self, name):
                return getattr(real, name)

            def dumps(self, *args, **kwargs):
                if threading.current_thread() is write:
                    inside.set()
                    gate.wait(30)
                return real.dumps(*args, **kwargs)

        write = threading.Thread(target=self.placer.history.flush)
        with mock.patch.object(placement, "json", Held()):
            write.start()
            self.assertTrue(inside.wait(10))
            self.assertIn("scheduler", self.place(operation="during"))
            self.assertTrue(write.is_alive())
            gate.set()
            write.join()

    def test_a_client_gone_before_its_answer_is_said_once_and_leaves_no_traceback(self):
        folder = self.serve()
        self.warm("nebius")
        request = (json.dumps({"op": "place", "operation": "gone", "candidates": ["NEBIUS_1"], "timeout_s": 30,
                               "properties": {"gpu_arch": "sm_90a", "gpu_slots": "1"}}) + "\n").encode()
        with redirect_stderr(io.StringIO()) as said:
            for _ in range(5):
                with socket.socket(socket.AF_UNIX) as sock:
                    sock.connect(str(folder / placement.SOCKET))
                    sock.sendall(request)
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, b"\x01\x00\x00\x00\x00\x00\x00\x00")
                with socket.socket(socket.AF_UNIX) as sock:
                    sock.connect(str(folder / placement.SOCKET))
            deadline = time.time() + 5
            while self.placer.left < 5 and time.time() < deadline:
                time.sleep(0.05)
        self.assertGreaterEqual(self.placer.left, 5)
        self.assertEqual(said.getvalue().count("a client left"), 1)
        self.assertNotIn("Traceback", said.getvalue())


class Drain(_Placement):
    """T315: a needed router restart waits for the steps in flight, bounded, and admits no new one meanwhile."""

    def serve(self):
        path = self.root / "router" / placement.SOCKET
        path.parent.mkdir(parents=True, exist_ok=True)
        server = placement._Server(str(path), placement._Handler)
        server.placer = self.placer
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return self.root / "router"

    def test_a_drain_counts_the_steps_in_flight_and_holds_a_new_one_until_it_ends(self):
        folder = self.serve()
        self.warm("nebius")
        self.assertEqual(self.place(operation="inflight")["scheduler"], "NEBIUS_1")
        self.assertEqual(placement.ask(folder, {"op": "drain", "on": True})["in_flight"], 1)
        answers = []
        held = threading.Thread(target=lambda: answers.append(self.place(operation="new")), daemon=True)
        held.start()
        held.join(0.5)
        self.assertTrue(held.is_alive(), "a new step is admitted while the router drains")
        #: the step in flight ends; a later attempt of work in flight is never held
        self.placer.handle({"op": "done", "operation": "inflight", "scheduler": "NEBIUS_1", "outcome": "result",
                            "seconds": 3.0})
        self.assertEqual(placement.ask(folder, {"op": "drain", "on": True})["in_flight"], 0)
        self.assertTrue(held.is_alive())
        placement.ask(folder, {"op": "drain", "on": False})
        held.join(5)
        self.assertEqual(answers[0]["scheduler"], "NEBIUS_1")

    def test_the_router_s_deadline_for_the_placer_outlasts_a_drain_s_hold(self):
        """T371: a `place` held while the router drains is answered when the drain ends, at most its bound and slack
        on; the fork's client gave up at its default 10 s (four runs of gate rejections, each inside a drain)."""
        self.assertGreater(placement.PLACE_ANSWER_SECS, placement.DRAIN_SECS + placement.DRAIN_SLACK_SECS)

    def test_the_restart_waits_for_the_step_in_flight_and_logs_it(self):
        folder = self.serve()
        self.warm("nebius")
        self.place(operation="inflight")
        threading.Timer(1.0, lambda: self.placer.handle({"op": "done", "operation": "inflight",
                                                         "scheduler": "NEBIUS_1", "outcome": "result"})).start()
        began = time.time()
        with redirect_stderr(io.StringIO()) as said:
            left = router.drain(folder, bound=30, poll=0.1)
        self.assertEqual(left, 0)
        self.assertGreaterEqual(time.time() - began, 0.9)
        self.assertIn("1 in flight", said.getvalue())
        self.assertIn("drained after", (folder / "drain.log").read_text())

    def test_the_drain_is_bounded_and_restarts_with_a_step_still_in_flight(self):
        folder = self.serve()
        self.warm("nebius")
        self.place(operation="stuck")
        with redirect_stderr(io.StringIO()):
            left = router.drain(folder, bound=0.5, poll=0.1)
        self.assertEqual(left, 1)
        self.assertIn("bound reached", (folder / "drain.log").read_text())

    def test_no_placer_to_drain_restarts_at_once(self):
        with redirect_stderr(io.StringIO()) as said:
            self.assertEqual(router.drain(self.root / "router", bound=30), 0)
        self.assertIn("no placer drains", said.getvalue())

    def test_a_placer_left_draining_admits_again_past_the_bound(self):
        self.warm("nebius")
        self.placer.handle({"op": "drain", "on": True})
        self.placer.drain_until = time.time() + 0.3
        began = time.time()
        self.assertEqual(self.place()["scheduler"], "NEBIUS_1")
        self.assertGreaterEqual(time.time() - began, 0.25)


#: the desk's card, as `machine.devices` names it, and a need set the stand-in box serves on the same architecture
CARD = {"name": "NVIDIA GeForce RTX 3080 Ti", "uuid": "GPU-2c48d680-1492-9fcd-4161-d9ef15b0f7bc", "driver": "610.88",
        "compute_cap": "8.6", "memory_mib": 12288}
SM86 = {"name": "sm86", "arch": "sm_86", "backend": "executor", "grants": ["gpu_exclusive"],
        "exec_properties": {"gpu_slots": "1"}}


class _Desk(_Placement):
    """A router whose desk runs steps on its one worker and its card (`router.desk_gpus`), beside a Nebius box."""

    def configure_desk(self, devices: list[dict] | None = None, **host):
        executors = [
            {"nebius": {"key_file": str(self.root / "nebius.json"), "image": "fsla-box", "policy": "p",
                        "profile": "bench", "project": "project-1", "subnet": "s",
                        "book": str(self.root / "nebius-book.json"), "log": str(self.root / "nebius.log"),
                        "ssh_key": str(self.root / "key")},
             "platforms": ["h100", "sm86"]},
        ]
        value = declared({"port": 50351, "cache": [{"path": str(self.root / "tier"), "size_gb": 4}],
                          "executors": executors})
        value["desk"] = {**value["desk"], "platforms": ["host"], "slots": 2}
        doc = {"build_cache": str(self.root / "cache"), "agent_dir": fake_agent.locks_agent(self), "remote": "router",
               "router": value, "gpu_platforms": [H100, SM86], "devices": [CARD] if devices is None else devices,
               "remote_exec_properties": {"OSFamily": "Linux", "container-image": f"docker://{router.box_image()}"},
               **host}
        config.write(doc, self.root)
        config.reload()
        with mock.patch.object(boxes, "provider", lambda kind, settings: self.fakes[kind]):
            self.placer = placement.Placer(router.settings(), self.root / "router", now=lambda: self.now,
                                           starter=self.start, watch=config.file("router"))
        self.placer._box = lambda kind: self.states.get(kind, (None, False))
        self.placer.refresh_credits()

    def gpu(self, operation: str = "g-1", arch: str = "sm_86", grants: tuple = ("gpu_exclusive",),
            timeout: float = 60.0) -> dict:
        props = {"gpu_arch": arch, "gpu_image": router.box_image(), "gpu_slots": "1",
                 **dict.fromkeys(grants, "granted")}
        return self.placer.handle({"op": "place", "operation": operation, "candidates": ["DESK", "NEBIUS_0"],
                                   "timeout_s": timeout, "properties": props, "command_digest": f"step-{operation}",
                                   "attempt": 0, "tried": []})

    def option(self, scheduler: str) -> dict:
        return next(o for o in self.log()[-1]["options"] if o["scheduler"] == scheduler)

    def log(self) -> list[dict]:
        return [json.loads(line) for line in (self.root / "router" / "placements.jsonl").read_text().splitlines()
                if json.loads(line)["op"] == "place"]


class DeskCards(_Desk):
    """Blake, 2026-11-29: under the router the desk is one more provider, offering each listed card's architecture and
    capabilities, placed by cost like any provider (no money, warm); the busy desk priced by its queue's wait; and
    2026-12-02: the desk runs ONE worker -- all its cores, one memory part, every card offered -- GPU steps serialized
    per card by the GPU lock, CPU steps sharing by the per-action memory accounting."""

    def test_a_step_its_card_serves_goes_to_the_desk_at_no_money_over_a_warm_box(self):
        self.configure_desk()
        self.warm("nebius")
        self.assertEqual(self.gpu(), {"scheduler": "DESK"})
        desk = self.option("DESK")
        self.assertEqual((desk["money"], desk["start_wait"], desk["queue_wait"], desk["card"]), (0.0, 0.0, 0.0, 0))
        self.assertIn("RTX 3080 Ti", desk["price_source"])
        self.assertEqual(self.placer.reserved["g-1"].card, 0)
        #: a desk without a card runs no GPU work
        self.configure_desk(devices=[])
        self.gpu("g-2")
        self.assertIn("it has no GPU", self.option("DESK")["why"])

    def test_no_step_is_placed_where_one_of_its_needs_cannot_be_served(self):
        """THE ROUTER IS THE FIRST LAYER (Blake, 2026-11-29: "ideally the router should guarantee this doesn't happen,
        but it's good to have multiple layers of trust"; the worker refuses the rest): for every need set, the
        executors the route sends it to and the placer takes are only those that offer every need -- the desk a card
        of its architecture and grants, a box a platform granting them (its clock lock only where its host agent
        offers it), never BuildBuddy GPU work."""
        import itertools

        from fsla_devtools import needs
        from fsla_devtools.graph import platforms

        self.configure_desk()
        routes = router.routes(router.settings())
        for agent in ([], ["lock_clock"]):
            self.warm("nebius")
            self.states["nebius"][0]["agent"] = {"ok": True, "offers": ["gpu_lock", "quiet_lock", *agent]}
            for arch, picked in itertools.product(("sm_86", "sm_90a"), itertools.product((0, 1), repeat=4)):
                grants = [g for g, on in zip(platforms.GRANTS, picked, strict=True) if on]
                if "gpu_clock_lock" in grants and "gpu_exclusive" not in grants:
                    continue
                props = {"gpu_arch": arch, "gpu_image": router.box_image(), "gpu_slots": "1",
                         **dict.fromkeys(grants, router.GRANTED)}
                route = next((r for r in routes if r["match"].items() <= props.items()), None)
                if route is None:
                    continue
                step = self.placer.step({"properties": props, "timeout_s": 60, "command_digest": "x"})
                for scheduler in route["place"]:
                    option = self.placer._assess(scheduler, step)
                    if not option.ok:
                        continue
                    entry = self.placer.entries[scheduler]
                    if entry["kind"] == placement.DESK:
                        card = entry["cards"][option.card]
                        offers = [card["arch"], *card["grants"]]
                    elif entry["kind"] == placement.BUILDBUDDY:
                        offers = []
                    else:
                        offers = [w for p in entry["platforms"] if p["properties"].items() <= props.items()
                                  for w in (p["properties"][router.ARCH_PROPERTY],
                                            *(k for k, v in p["properties"].items() if v == router.GRANTED))]
                        offers = [w for w in offers if w != "gpu_clock_lock" or "lock_clock" in agent]
                    self.assertEqual(needs.unmet([arch, *grants], offers), [],
                                     (scheduler, arch, grants, agent, route["match"]))

    def test_a_step_its_card_cannot_serve_is_refused_there_naming_why(self):
        self.configure_desk()
        self.warm("nebius")
        self.assertEqual(self.gpu(arch="sm_90a", grants=()), {"scheduler": "NEBIUS_0"})
        self.assertIn("its card (NVIDIA GeForce RTX 3080 Ti) is sm_86, the step needs sm_90a",
                      self.option("DESK")["why"])
        #: a grant the card lacks (no agent here offers the clock lock) is refused too; a quiet host the card serves
        #: (the machine's agent offers its quiet lock), the whole desk drained for it
        refused = self.gpu(operation="g-2", grants=("gpu_exclusive", "gpu_clock_lock"))["refused"]
        self.assertIn("desk: its card offers no gpu_clock_lock (it grants gpu_exclusive, host_quiet)", refused)
        self.placer.reserved["cpu"] = placement.Reserved("cpu", "DESK", "desk", 0.0, self.now + 4000, 0, slots=0,
                                                         begin=self.now - 60, end=self.now + 300, cpu=1)
        self.gpu(operation="g-3", grants=("gpu_exclusive", "host_quiet"))
        desk = self.option("DESK")
        self.assertTrue(desk["ok"], desk["why"])
        self.assertAlmostEqual(desk["queue_wait"], 300.0)
        #: while it runs it holds the desk whole: a CPU step waits for it
        held = self.placer.reserved["g-3"]
        self.assertTrue(held.quiet)
        cpu = self.placer.step({"properties": {"OSFamily": "Linux"}, "timeout_s": 60, "command_digest": "c"})
        self.assertGreaterEqual(self.placer._assess("DESK", cpu).queue_wait, held.end - self.now - 1e-6)
        self.placer.reserved.pop("g-3", None)
        del self.placer.reserved["cpu"]
        #: and with nothing else to take it, the refusal names the card's reason
        refused = self.placer.handle({"op": "place", "operation": "g-4", "candidates": ["DESK"],
                                      "timeout_s": 60, "properties": {"gpu_arch": "sm_90a"}, "attempt": 0})
        self.assertIn("desk: its card (NVIDIA GeForce RTX 3080 Ti) is sm_86", refused["refused"])

    def test_two_exclusive_steps_queue_on_the_one_card_and_the_second_is_priced_by_its_wait(self):
        self.configure_desk()
        self.placer.handle({"op": "done", "operation": "x", "scheduler": "DESK", "outcome": "result",
                            "command_digest": "step-g-1", "duration_s": 300.0})
        self.placer.handle({"op": "done", "operation": "y", "scheduler": "DESK", "outcome": "result",
                            "command_digest": "step-g-2", "duration_s": 300.0})
        self.assertEqual(self.gpu("g-1"), {"scheduler": "DESK"})
        #: an exclusive step asks every slot of the card (the GPU lock's shared holders): the second waits the first's
        #: expected run, priced at the time value, and still costs less than a cold box's start
        self.assertEqual(self.gpu("g-2"), {"scheduler": "DESK"})
        self.assertAlmostEqual(self.option("DESK")["queue_wait"], 300.0)
        #: a shared step asks one slot, free only once both have run: 600 s of waiting, so a cold box takes it
        self.assertEqual(self.gpu("s-1", grants=()), {"scheduler": "NEBIUS_0"})
        self.assertAlmostEqual(self.option("DESK")["queue_wait"], 600.0)

    def test_cpu_steps_beside_a_gpu_step_wait_for_its_slots_never_and_share_its_memory(self):
        """THE ONE WORKER (Blake, 2026-12-02): a GPU step holds its card's slots alone, so CPU steps take the CPU slots
        beside it at once; its memory is the one part's, so a CPU step that does not fit beside it waits."""
        self.configure_desk()
        self.placer.handle({"op": "done", "operation": "x", "scheduler": "DESK", "outcome": "result",
                            "command_digest": "step-g-1", "duration_s": 300.0})
        self.assertEqual(self.gpu("g-1"), {"scheduler": "DESK"})
        cpu = self.placer.step({"properties": {"OSFamily": "Linux"}, "timeout_s": 60, "command_digest": "c"})
        option = self.placer._assess("DESK", cpu)
        self.assertEqual((option.ok, option.queue_wait, option.card), (True, 0.0, -1))
        #: the GPU step held a slot's share of the one part: the part over the worker's actions at once (2 CPU slots
        #: and the card's 2)
        entry = self.placer.entries["DESK"]
        self.assertEqual(entry["inflight"], 4)
        self.assertEqual(self.placer.reserved["g-1"].memory, entry["capacities"]["memory"] // 4)
        whole = entry["capacities"]["memory"] * placement.MEMORY_UNIT_MB
        big = self.placer.step({"properties": {"OSFamily": "Linux", "EstimatedMemory": f"{whole - 256}MB"},
                                "timeout_s": 60, "command_digest": "big"})
        self.assertAlmostEqual(self.placer._assess("DESK", big).queue_wait, 300.0)

    def test_a_step_queues_on_the_serving_card_that_frees_first(self):
        """Two cards of one kind in the one worker: an exclusive step on card 0 leaves card 1 free, so the next is
        queued on card 1 at once; a step naming the card (`gpu_card`) only on a card of that model."""
        twin = {**CARD, "uuid": "GPU-twin"}
        self.configure_desk(devices=[CARD, twin])
        self.assertEqual([c["uuid"] for c in self.placer.entries["DESK"]["cards"]], [CARD["uuid"], "GPU-twin"])
        self.placer.handle({"op": "done", "operation": "x", "scheduler": "DESK", "outcome": "result",
                            "command_digest": "step-g-1", "duration_s": 300.0})
        self.gpu("g-1")
        self.assertEqual((self.option("DESK")["card"], self.placer.reserved["g-1"].card), (0, 0))
        self.gpu("g-2")
        self.assertEqual((self.option("DESK")["card"], self.option("DESK")["queue_wait"]), (1, 0.0))
        #: the third waits for the card that frees first: card 1's step, its expected run its 60 s timeout
        self.gpu("g-3")
        self.assertEqual(self.option("DESK")["card"], 1)
        self.assertAlmostEqual(self.option("DESK")["queue_wait"], 60.0)
        named = self.placer.step({"properties": {"gpu_arch": "sm_86", "gpu_card": "h100_sxm"}, "timeout_s": 60,
                                  "command_digest": "n"})
        self.assertIn("no card of it serves the step: card 0: the step names the card h100_sxm",
                      self.placer._assess("DESK", named).why)

    def test_the_one_worker_counts_a_large_need_and_refuses_one_past_its_part(self):
        """The sanitizer's large need (fsla's `//tests:sanitizer`) on the desk's one worker of 6 GiB: it holds 4 GiB
        of it, so a second step stating 3 GiB waits for it on the card; one stating 8 GiB is no candidate there."""
        self.configure_desk()
        router_ = config.merged(self.root)
        router_["router"]["desk"]["memory_gb"] = 6
        config.write(router_, self.root)
        config.reload()
        with mock.patch.object(boxes, "provider", lambda kind, settings: self.fakes[kind]):
            self.placer = placement.Placer(router.settings(), self.root / "router", now=lambda: self.now,
                                           starter=self.start)
        self.placer._box = lambda kind: self.states.get(kind, (None, False))
        self.placer.refresh_credits()
        self.assertEqual(self.placer.entries["DESK"]["capacities"]["memory"], 24)

        def step(operation, memory):
            props = {"gpu_arch": "sm_86", "gpu_image": router.box_image(), "gpu_slots": "1",
                     "EstimatedMemory": memory}
            return self.placer.handle({"op": "place", "operation": operation, "candidates": ["DESK"],
                                       "timeout_s": 600, "properties": props, "command_digest": f"step-{operation}",
                                       "attempt": 0, "tried": []})

        self.assertEqual(step("sanitizer", "4GB"), {"scheduler": "DESK"})
        self.assertEqual(self.placer.reserved["sanitizer"].memory, 16)
        self.assertEqual(step("beside", "3GB"), {"scheduler": "DESK"})
        self.assertAlmostEqual(self.option("DESK")["queue_wait"], 600.0)
        refused = step("past", "8GB")
        self.assertIn("needs 8192 MB of memory (EstimatedMemory), more than this worker's whole part of the machine's "
                      "memory budget, 6144 MB", refused["refused"])

    def test_the_desk_s_cards_need_no_device_of_one_kind(self):
        #: a machine may list GPUs of different kinds: every card the one worker's
        other = {**CARD, "name": "NVIDIA H100 80GB HBM3", "uuid": "GPU-1", "compute_cap": "9.0"}
        self.configure_desk(devices=[CARD, other])
        cards = router.desk_gpus(router.settings(), offered=[])
        self.assertEqual([(c["index"], c["arch"], c["card"]) for c in cards],
                         [(0, "sm_86", "rtx_3080_ti"), (1, "sm_90a", "h100_80gb_hbm3")])
        self.gpu(arch="sm_90a", grants=())
        self.assertEqual(self.option("DESK")["card"], 1)


class MarginalMoney(_Placement):
    def test_a_step_inside_a_box_s_idle_window_pays_the_extension_of_its_idle_end(self):
        #: T118's finding: a step inside the idle window was free, though the minder restarts the hold after it -- a
        #: box kept up by a stream of steps was never charged its holds. Now: (new idle end - old idle end) x price
        self.warm("nebius", minutes=720, age=30)
        self.placer.holds["nebius"] = (self.now, 300.0)
        self.placer.handle({"op": "done", "operation": "x", "scheduler": "NEBIUS_1", "outcome": "result",
                            "command_digest": "step-op-1", "duration_s": 100.0})
        option = self.placer.assess("NEBIUS_1", 600, "step-op-1", 30.0)
        #: its idle end was now + 300 s; after the step it is now + 100 s + 300 s
        self.assertAlmostEqual(option.extends, 100.0)
        self.assertAlmostEqual(option.money, option.price_dph / 3600 * 100.0)
        #: a box whose idle end has passed ends now: the step extends it by its run and the hold after it
        self.placer.last_end["nebius"] = self.now - 1000
        self.assertAlmostEqual(self.placer.assess("NEBIUS_1", 600, "step-op-1", 30.0).extends, 400.0)


class Reload(_Desk):
    def test_a_settings_change_reaches_a_running_placer(self):
        self.configure_desk()
        self.warm("nebius")
        self.gpu("g-1", arch="sm_90a", grants=())
        self.assertAlmostEqual(self.option("NEBIUS_0")["price_dph"], NEBIUS_DPH)
        #: the machine config's price changes, the placer not restarted: the next step sees it
        doc = config.merged(self.root)
        doc["router"]["executors"][0]["nebius"]["price_dph"] = 9.5
        config.write(doc, self.root)
        self.placer.watched = (0.0, self.placer.watched[1])
        with mock.patch.object(boxes, "provider", lambda kind, settings: self.fakes[kind]):
            self.gpu("g-2", arch="sm_90a", grants=())
        self.assertEqual(self.option("NEBIUS_0")["price_dph"], 9.5)
        self.assertIn("the machine config (price_dph)", self.option("NEBIUS_0")["price_source"])
        reloads = [json.loads(line) for line in (self.root / "router" / "placements.jsonl").read_text().splitlines()
                   if json.loads(line)["op"] == "reload"]
        self.assertEqual(len(reloads), 1)
        #: a config the placer refuses leaves the settings as they were
        config.file("router").write_text("{not json")
        self.placer.watched = (0.0, self.placer.watched[1])
        self.gpu("g-3", arch="sm_90a", grants=())
        self.assertEqual(self.option("NEBIUS_0")["price_dph"], 9.5)


if __name__ == "__main__":
    unittest.main()


class CpuWork(_Placement):
    """Blake, 2026-11-29: every executor is a provider offering the platforms it runs -- the desk CPU at 0, BuildBuddy
    CPU at its plan's price, a box CPU at its price, marginal -- and the router places every step, CPU and GPU, by the
    same total cost, with a data-movement term from the reach table (the fork's survey, `absent`)."""

    def configure_cpu(self, desk: dict | None = None, bb: dict | None = None, nebius_host: bool = True):
        (self.root / "bb.key").write_text("")
        (self.root / "bb.key").chmod(0o600)
        executors = [
            {"buildbuddy": {"key_file": str(self.root / "bb.key"), **(bb or {})}, "platforms": ["host"]},
            {"nebius": {"key_file": str(self.root / "nebius.json"), "image": "fsla-box", "policy": "p",
                        "profile": "bench", "project": "project-1", "subnet": "s",
                        "book": str(self.root / "nebius-book.json"), "log": str(self.root / "nebius.log"),
                        "ssh_key": str(self.root / "key")},
             "platforms": ["host", "h100"] if nebius_host else ["h100"]},
        ]
        value = declared({"port": 50351, "cache": [{"path": str(self.root / "tier"), "size_gb": 4},
                                                   {"buildbuddy": {"key_file": str(self.root / "bb.key"),
                                                                   "providers_key_file": str(self.root / "bb.key")}}],
                          "executors": executors})
        value["desk"] = {**value["desk"], "platforms": ["host"], "slots": 2, **(desk or {})}
        host = {"build_cache": str(self.root / "cache"), "agent_dir": fake_agent.locks_agent(self), "remote": "router",
                "router": value, "gpu_platforms": [H100],
                "remote_exec_properties": {"OSFamily": "Linux", "container-image": f"docker://{router.box_image()}"}}
        config.write(host, self.root)
        config.reload()
        with mock.patch.object(boxes, "provider", lambda kind, settings: self.fakes[kind]):
            self.placer = placement.Placer(router.settings(), self.root / "router", now=lambda: self.now,
                                           starter=self.start)
        self.placer._box = lambda kind: self.states.get(kind, (None, False))
        self.placer.refresh_credits()

    def cpu(self, operation: str = "c-1", absent: dict | None = None, timeout: float = 0.0, **more) -> dict:
        return self.placer.handle({"op": "place", "operation": operation, "candidates": ["DESK", "BUILDBUDDY",
                                                                                          "NEBIUS_0"],
                                   "timeout_s": timeout, "command_digest": f"cpu-{operation}", "attempt": 0,
                                   "tried": [], "properties": {"OSFamily": "Linux"}, "absent": absent or {}, **more})

    def lacking(self, bb_bytes: int, others: int = 0, **up) -> dict:
        def one(n):
            return {"blobs": 3 if n else 0, "bytes": n, "reads_up": up.get("reads_up", True),
                    "copy_to_up": up.get("copy_to_up", True)}
        return {"BUILDBUDDY": one(bb_bytes), "DESK": one(others), "NEBIUS_0": one(others)}

    def test_the_router_places_cpu_work_among_the_desk_buildbuddy_and_a_box_that_runs_it(self):
        self.configure_cpu()
        [cpu] = [r for r in router.routes(router.settings()) if "OSFamily" in r["match"]]
        self.assertEqual(cpu, {"match": {"OSFamily": "Linux", "container-image": f"docker://{router.box_image()}"},
                               "place": ["DESK", "BUILDBUDDY", "NEBIUS_0"]})
        [gpu] = [r for r in router.routes(router.settings()) if "gpu_arch" in r["match"]]
        #: the desk is every GPU route's first candidate: its cards' GPU work, and CPU work (a test's XML spawn)
        self.assertEqual(gpu["place"], ["DESK", "NEBIUS_0"])

    def test_an_idle_desk_takes_cpu_work_at_zero_and_a_full_one_hands_it_to_buildbuddy(self):
        self.configure_cpu()
        self.assertEqual(self.cpu("a", self.lacking(0)), {"scheduler": "DESK"})
        self.assertEqual(self.cpu("b", self.lacking(0)), {"scheduler": "DESK"})
        #: the desk's two slots are held (the steps' expected run: their timeout, the default hour, none recorded)
        self.assertEqual(self.cpu("c", self.lacking(0)), {"scheduler": "BUILDBUDDY"})
        self.placer.handle({"op": "done", "operation": "a", "scheduler": "DESK", "outcome": "result",
                            "command_digest": "cpu-a", "duration_s": 2.0})
        self.assertEqual(self.cpu("d", self.lacking(0)), {"scheduler": "DESK"})

    def test_a_box_up_and_idle_soaks_up_cpu_work_whose_inputs_buildbuddy_lacks(self):
        self.configure_cpu(desk={"slots": 1})
        self.cpu("hold-the-desk")
        self.warm("nebius", minutes=720, age=30)
        #: 200 MB BuildBuddy lacks: 20 s of the home link at $30 an hour; the box's next 10 s are inside its idle hold,
        #: and still move its idle end by their 10 s (the minder restarts the hold after the step): that is its money
        self.placer.handle({"op": "done", "operation": "x", "scheduler": "NEBIUS_0", "outcome": "result",
                            "command_digest": "cpu-c-1", "duration_s": 10.0})
        self.assertEqual(self.cpu(absent=self.lacking(200_000_000)), {"scheduler": "NEBIUS_0"})
        [option] = [o for o in self.log()[-1]["options"] if o["scheduler"] == "NEBIUS_0"]
        self.assertAlmostEqual(option["extends"], 10.0)
        self.assertAlmostEqual(option["money"], option["price_dph"] / 3600 * 10.0)
        [bb] = [o for o in self.log()[-1]["options"] if o["scheduler"] == "BUILDBUDDY"]
        self.assertAlmostEqual(bb["transfer"], 20.0)

    def test_cpu_work_stays_on_buildbuddy_when_the_box_would_cost_money(self):
        self.configure_cpu(desk={"slots": 1})
        self.cpu("hold-the-desk")
        #: the box up for an hour with nothing run since its worker started: its idle hold long passed, so a step
        #: there extends its life by the whole step; BuildBuddy holds every input
        self.warm("nebius", minutes=720, age=3600)
        self.assertEqual(self.cpu(absent=self.lacking(0), timeout=600), {"scheduler": "BUILDBUDDY"})
        [option] = [o for o in self.log()[-1]["options"] if o["scheduler"] == "NEBIUS_0"]
        self.assertGreater(option["extends"], 0)
        self.assertGreater(option["money"], 0)

    def test_cpu_work_never_starts_a_box(self):
        self.configure_cpu(desk={"slots": 1})
        self.cpu("hold-the-desk")
        self.assertEqual(self.cpu(absent=self.lacking(10**9)), {"scheduler": "BUILDBUDDY"})
        [option] = [o for o in self.log()[-1]["options"] if o["scheduler"] == "NEBIUS_0"]
        self.assertIn("CPU work goes to a box already up", option["why"])
        self.assertEqual(self.started, [])

    def test_buildbuddy_s_plan_prices_its_run_and_the_copy_s_transfer(self):
        self.configure_cpu(bb={"price_dph": 0.0, "transfer_usd_per_gb": 0.5})
        option = self.placer.assess("BUILDBUDDY", 60, "s", 30.0, cpu=True, absent={"blobs": 1, "bytes": 2 * 10**9})
        self.assertAlmostEqual(option.transfer_money, 1.0)
        self.assertAlmostEqual(option.money, 1.0)
        self.assertAlmostEqual(option.transfer, 200.0)

    def test_an_executor_whose_tiers_are_down_is_absent_from_placement(self):
        self.configure_cpu()
        down = {"blobs": 3, "bytes": 10, "reads_up": False, "copy_to_up": False}
        self.assertEqual(self.cpu(absent={**self.lacking(0), "DESK": down}), {"scheduler": "BUILDBUDDY"})
        [option] = [o for o in self.log()[-1]["options"] if o["scheduler"] == "DESK"]
        self.assertEqual(option["why"], "none of the tiers it reads is up")

    def test_a_cpu_step_with_no_runs_of_its_own_expects_the_recent_cpu_steps_median(self):
        self.configure_cpu()
        for n, secs in enumerate((2.0, 4.0, 30.0)):
            self.cpu(f"r{n}")
            self.placer.handle({"op": "done", "operation": f"r{n}", "scheduler": "DESK", "outcome": "result",
                                "command_digest": f"cpu-r{n}", "duration_s": secs})
        self.cpu("new")
        self.assertTrue(all(o["expected"] == 4.0 for o in self.log()[-1]["options"] if o["ok"]))

    def test_a_cpu_step_with_no_runs_of_its_own_expects_its_program_s_runs_on_that_executor(self):
        """T258: the desk's tests (`test-setup.sh`, staging a 6 GB environment) ran 72 s where its CPU steps' median was
        1.7 s, so a gate's new tests were each costed at 1.7 s there and went to its 8 slots, BuildBuddy idle."""
        self.configure_cpu()
        test = "external/bazel_tools/tools/test/test-setup.sh"
        runs = [("DESK", "gcc", 1.0), ("DESK", "gcc", 2.0), ("DESK", "gcc", 1.5), ("DESK", test, 80.0),
                ("BUILDBUDDY", test, 5.0)]
        for n, (scheduler, program, secs) in enumerate(runs):
            self.cpu(f"r{n}", program=program)
            self.placer.handle({"op": "done", "operation": f"r{n}", "scheduler": scheduler, "outcome": "result",
                                "command_digest": f"cpu-r{n}", "duration_s": secs})
        self.assertEqual(self.cpu("new", self.lacking(0), program=test), {"scheduler": "BUILDBUDDY"})
        options = {o["scheduler"]: o for o in self.log()[-1]["options"]}
        self.assertEqual((options["DESK"]["expected"], options["BUILDBUDDY"]["expected"]), (80.0, 5.0))
        #: a compile there expects the compiles' runs; a program never run there, the executor's every CPU step
        self.cpu("cc", self.lacking(0), program="external/x/bin/gcc")
        self.assertEqual(next(o for o in self.log()[-1]["options"] if o["scheduler"] == "DESK")["expected"], 1.5)
        self.cpu("other", self.lacking(0), program="bin/ar")
        self.assertEqual(next(o for o in self.log()[-1]["options"] if o["scheduler"] == "DESK")["expected"], 1.75)
        #: and the log names no device need for CPU work
        self.assertEqual(self.log()[-1]["needs"], [])

    def test_steps_past_their_expected_ends_still_hold_the_desk(self):
        """T258: 150 steps placed on the desk's worker and queued there, their 1.7 s expected runs long passed, read as
        a free desk (queue 0 s) while each waited 326 s; held until their ends come back, they queue the next step."""
        self.configure_cpu()
        self.cpu("seed", self.lacking(0), candidates=["DESK"])
        self.placer.handle({"op": "done", "operation": "seed", "scheduler": "DESK", "outcome": "result",
                            "command_digest": "cpu-seed", "duration_s": 60.0})
        for n in range(6):
            self.cpu(f"q{n}", self.lacking(0), candidates=["DESK"])
        self.assertEqual([r.scheduler for r in self.placer.reserved.values()].count("DESK"), 6)
        self.now += 600
        self.cpu("next", self.lacking(0))
        desk = next(o for o in self.log()[-1]["options"] if o["scheduler"] == "DESK")
        #: two slots, six steps of 60 s outstanding: three rounds before a slot frees for this one
        self.assertAlmostEqual(desk["queue_wait"], 180.0)

    def test_the_placer_writes_no_file_a_step(self):
        self.configure_cpu()
        steps = self.root / "router" / "steps.json"
        for n in range(20):
            self.cpu(f"s{n}")
            self.placer.handle({"op": "done", "operation": f"s{n}", "scheduler": "DESK", "outcome": "result",
                                "command_digest": f"cpu-s{n}", "duration_s": 1.0})
        self.assertFalse(steps.exists())
        #: written by the placer's upkeep thread (`serve`), never by a request (T342)
        self.placer.history.flush()
        self.assertIn("cpu-s19", json.loads(steps.read_text()))

    def test_a_test_s_xml_spawn_is_cpu_work_placed_on_the_desk_never_a_box_without_a_timeout(self):
        self.configure_cpu()
        self.warm("nebius", minutes=720)
        xml = {"op": "place", "operation": "xml", "candidates": ["NEBIUS_0", "DESK"], "timeout_s": 2.0 ** 64,
               "command_digest": "xml", "attempt": 0, "tried": [], "properties": {"gpu_arch": "sm_90a",
                                                                                   "gpu_slots": "1"},
               "program": "external/bazel_tools/tools/test/generate-xml.sh"}
        self.assertEqual(self.placer.handle(xml), {"scheduler": "DESK"})
        entry = self.log()[-1]
        self.assertEqual((entry["cpu"], entry["timeout_s"]), (True, float(boxes.XML_SECS)))
        #: on a box it runs under the entrypoint's timeout
        self.assertIn(boxes.XML_PROGRAM, boxes.STEP_TIMEOUT)
        self.assertIn(f"FSLA_STEP_TIMEOUT_S={boxes.XML_SECS}", boxes.STEP_TIMEOUT)
        #: a GPU step never goes to the desk
        gpu = {**xml, "operation": "g", "program": "bazel-out/k8-fastbuild/bin/tests/test_gpu", "timeout_s": 60}
        self.assertEqual(self.placer.handle(gpu), {"scheduler": "NEBIUS_0"})
        [desk] = [o for o in self.log()[-1]["options"] if o["scheduler"] == "DESK"]
        self.assertIn("it has no GPU", desk["why"])

    def test_the_desk_counts_each_step_s_memory_against_its_worker_s_part_like_its_slots(self):
        """Blake, 2026-12-02: actions declare a memory need (`EstimatedMemory`) that the router places on and the
        worker enforces. The desk's CPU worker of 2 GiB and two slots: a step stating none holds a slot's share (1 GiB);
        one stating 1500 MB holds six 256 MiB units, so a 1 GiB step beside it waits for it though a slot is free; one
        larger than the whole part is no candidate there."""
        self.configure_cpu(desk={"memory_gb": 2})
        self.assertEqual(self.placer.entries["DESK"]["capacities"]["memory"], 8)
        mem = {"OSFamily": "Linux", "EstimatedMemory": "1500MB"}
        self.assertEqual(self.cpu("big", self.lacking(0), properties=mem), {"scheduler": "DESK"})
        self.assertEqual((self.placer.reserved["big"].memory, self.log()[-1]["memory_mb"]), (6, 1500))
        self.assertEqual(self.cpu("next", self.lacking(0), properties={**mem, "EstimatedMemory": "1GB"}),
                         {"scheduler": "BUILDBUDDY"})
        [desk] = [o for o in self.log()[-1]["options"] if o["scheduler"] == "DESK"]
        self.assertTrue(desk["ok"])
        self.assertAlmostEqual(desk["queue_wait"], self.placer.reserved["big"].end - self.now)
        #: a step stating none asks a slot's share, 4 units: it waits as well, and BuildBuddy, whose memory is its own,
        #: counts none
        self.assertEqual(self.placer.memory_units(self.placer.entries["DESK"], self.placer.step({"properties": {}})), 4)
        self.assertEqual(self.cpu("share", self.lacking(0)), {"scheduler": "BUILDBUDDY"})
        [desk] = [o for o in self.log()[-1]["options"] if o["scheduler"] == "DESK"]
        self.assertAlmostEqual(desk["queue_wait"], self.placer.reserved["big"].end - self.now)
        self.assertEqual(self.placer.reserved["share"].memory, 0)
        #: larger than the worker's whole part: refused there, naming it
        self.assertEqual(self.cpu("huge", self.lacking(0), properties={**mem, "EstimatedMemory": "3GB"}),
                         {"scheduler": "BUILDBUDDY"})
        [desk] = [o for o in self.log()[-1]["options"] if o["scheduler"] == "DESK"]
        self.assertIn("needs 3072 MB of memory (EstimatedMemory), more than this worker's whole part of the machine's "
                      "memory budget, 2048 MB", desk["why"])
        #: its end frees the memory
        self.placer.handle({"op": "done", "operation": "big", "scheduler": "DESK", "outcome": "result",
                            "command_digest": "cpu-big", "duration_s": 2.0})
        self.assertEqual(self.cpu("after", self.lacking(0), properties={**mem, "EstimatedMemory": "1GB"}),
                         {"scheduler": "DESK"})
        #: BuildBuddy's memory is its own: never counted
        self.assertEqual(self.placer.entries["BUILDBUDDY"]["capacities"]["memory"], 0)

    def test_a_test_s_xml_spawn_holds_a_slot_s_share_never_its_test_s_memory(self):
        self.configure_cpu(desk={"memory_gb": 2})
        xml = {"op": "place", "operation": "xml", "candidates": ["DESK"], "timeout_s": 60, "command_digest": "xml",
               "attempt": 0, "tried": [], "properties": {"gpu_arch": "sm_90a", "gpu_slots": "1",
                                                          "EstimatedMemory": "12GB"},
               "program": "external/bazel_tools/tools/test/generate-xml.sh"}
        self.assertEqual(self.placer.handle(xml), {"scheduler": "DESK"})
        self.assertEqual((self.placer.reserved["xml"].memory, self.log()[-1]["memory_mb"]), (4, None))

    def log(self) -> list[dict]:
        return [json.loads(line) for line in (self.root / "router" / "placements.jsonl").read_text().splitlines()]


class QuietHost(_Placement):
    """Blake, 2026-11-29: a quiet host is a declared need; the router models it for cost -- the provider's drain time
    joins the step's time until its result, and while it runs the provider counts as full."""

    def quiet(self, operation: str = "q", **more) -> dict:
        return self.place(operation=operation, slots="4",
                          properties={"gpu_arch": "sm_90a", "gpu_slots": "4", "host_quiet": "granted"}, **more)

    def test_a_quiet_step_chooses_the_idle_provider_and_holds_it_full(self):
        self.warm("nebius", minutes=720)
        self.warm("modal", minutes=720)
        #: the box runs a step for ten more minutes, using one of its four slots: a quiet step there waits its drain
        self.placer.reserved["busy"] = placement.Reserved("busy", "NEBIUS_1", "nebius", 0.1, self.now + 4000, 0,
                                                          slots=1, begin=self.now - 60, end=self.now + 600)
        self.assertEqual(self.quiet(), {"scheduler": "MODAL_0"})
        [nebius] = [o for o in Objective.log(self)[-1]["options"] if o["scheduler"] == "NEBIUS_1"]
        self.assertEqual(nebius["queue_wait"], 600.0)
        #: while it runs Modal is full: a one-slot step waits for it there, so goes to the box's free slots
        self.assertEqual(self.place(operation="next"), {"scheduler": "NEBIUS_1"})
        [modal] = [o for o in Objective.log(self)[-1]["options"] if o["scheduler"] == "MODAL_0"]
        self.assertGreater(modal["queue_wait"], 0)

    def test_a_quiet_host_is_never_declared_and_is_in_the_need_vocabulary(self):
        """The desk's cards grant it exactly when its host agent offers the quiet lock (`router.desk_gpus`)."""
        from fsla_devtools.graph import platforms

        self.assertIn("host_quiet", platforms.GRANTS)
        self.assertIn("host_quiet is never declared", platforms.grants_invalid(["host_quiet"]))
        #: it is a grant, so its platform's exec property: every action on it carries it, its cache key
        self.assertEqual(router.routing_properties({"arch": "sm_90a", "grants": ["host_quiet"]}),
                         {"gpu_arch": "sm_90a", "host_quiet": "granted"})
        self.assertIn("sm_90a+host_quiet", platforms.served([{"arch": "sm_90a", "grants": ["host_quiet"]}]))


class StartKinds(unittest.TestCase):
    PIN = "pin-fsla11"

    def sample(self, kind, secs, pin=PIN, **more):
        return {"kind": kind, "secs": secs, "billed_secs": secs - 25, **({"pin": pin} if pin else {}), **more}

    def test_each_start_kind_is_its_own_median_and_a_sample_under_another_pin_or_none_is_dropped(self):
        resumes = [self.sample("resume_stopped", s) for s in (100, 110, 120)]
        creates = [self.sample("from_image", s) for s in (200, 210, 220)]
        rebuilds = [self.sample("from_image", s, rebuilt=True) for s in (500, 520, 540)]
        mixed = [*creates, *resumes, *rebuilds]
        self.assertEqual(placement.start_medians(mixed, "resume_stopped", False, self.PIN), (110, 85))
        self.assertEqual(placement.start_medians(mixed, "from_image", False, self.PIN), (210, 185))
        self.assertEqual(placement.start_medians(mixed, "from_image", True, self.PIN), (520, 495))
        #: today's placements.jsonl shape: two resumes from before the label (fsla.10's 220 s of staging) and one under .11
        old = [{"kind": "resume_stopped", "secs": 355.3, "billed_secs": 330.4, "new_environment": False},
               {"kind": "resume_stopped", "secs": 320.9, "billed_secs": 295.0, "new_environment": False}]
        self.assertIsNone(placement.start_medians([*old, resumes[0]], "resume_stopped", False, self.PIN))
        self.assertIsNone(placement.start_medians([*old, *resumes[:2]], "resume_stopped", False, "pin-fsla12"))
        self.assertIsNone(placement.start_medians(old, "resume_stopped", False, self.PIN))

    def placer(self, state, samples, rebuild):
        from types import SimpleNamespace
        provider = SimpleNamespace(cold_start_secs=320)
        book = SimpleNamespace(samples=lambda: samples)
        placer = placement.Placer.__new__(placement.Placer)
        with mock.patch("fsla_devtools.graph.gpu.rebuild_owed", return_value=rebuild), \
                mock.patch("fsla_devtools.graph.gpu.worker_pin", return_value=self.PIN):
            return placer._start_estimate({"kind": "nebius"}, provider, book, state)

    def test_the_resume_the_create_and_the_rebuild_are_priced_apart_and_the_rebuild_where_it_would_be_triggered(self):
        samples = [self.sample("resume_stopped", 100)] * 3 + [self.sample("from_image", 200)] * 3
        stopped = {"state": "stopped"}
        self.assertEqual(self.placer(stopped, samples, False), (100, 75, "resume_stopped"))
        self.assertEqual(self.placer(None, samples, False), (200, 175, "from_image"))
        #: no rebuild sample of its own: the plain create's wait and the measured rebuild (T414: 245 s)
        self.assertEqual(self.placer(None, samples, True),
                         (200 + placement.IMAGE_REBUILD_SECS, 175 + placement.IMAGE_REBUILD_SECS,
                          "from_image with an image rebuild"))
        rebuilt = [*samples, *[self.sample("from_image", 500, rebuilt=True)] * 3]
        self.assertEqual(self.placer(None, rebuilt, True), (500, 475, "from_image with an image rebuild"))
        #: the pin moved under them all: the declared start, plus the rebuild where one is owed
        gone = [{**c, "pin": "other"} for c in samples]
        self.assertEqual(self.placer(stopped, gone, False)[:2], (320, 320))
        self.assertEqual(self.placer(None, gone, True)[:2], (320 + placement.IMAGE_REBUILD_SECS,) * 2)

    def test_an_image_is_owed_a_rebuild_only_where_a_recorded_recipe_differs_from_the_recipe_now(self):
        from fsla_devtools.graph import gpu
        entry = {"kind": "nebius", "platforms": [{"name": "h100"}]}
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(gpu, "state_path", lambda k=None: Path(tmp) / f"{k}.json"), \
                mock.patch.object(gpu, "grants_of", return_value={"gpu"}):
            now = gpu.recipe_digest_of({"gpu"})
            self.assertFalse(gpu.rebuild_owed(entry, None))
            gpu.note_image("nebius", "old")
            self.assertTrue(gpu.rebuild_owed(entry, None))
            self.assertTrue(gpu.rebuild_owed(entry, {"state": "stopped"}))
            self.assertFalse(gpu.rebuild_owed(entry, {"state": "stopped", "recipe": now}))
            gpu.note_image("nebius", now)
            self.assertFalse(gpu.rebuild_owed(entry, None))
