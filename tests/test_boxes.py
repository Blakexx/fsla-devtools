"""The GPU box (fsla_devtools.graph.boxes, box_nebius, gpu): a provider's settings are refused where malformed (the
router reads them through the provider's schema); the spend book refuses a start past its ceiling; the box's worker
config is the router's contract (`router.providers`, `router.worker_properties`): it dials the provider's server
through the tunnel for its worker API, CAS and AC, and offers each platform's properties with the routing ones; a box's
platforms register only while it is up, and under a router of boxes alone Bazel's host platform keeps its actions
here; the lifecycle through a fake provider starts, stops, resumes and destroys a box and books it; the Nebius
implementation counts a box gone only when its record and a listing agree, and the prepared image's recipe carries the
pins and what its platforms grant (the counters at boot, the host agent for the clock lock, never a clock locked at
boot); the idle hold is the median of the provider's last cold starts, its declared one until it has any, and the
machine config overrides and caps it; the minder records a start's cold start and stops an idle box. No test rents,
downloads or reaches a host: the provider's CLI is a fake script."""
from __future__ import annotations

import datetime as dt
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

import fake_agent
from fake_reach import declared

from fsla_devtools import config, pinned
from fsla_devtools.graph import box_nebius, box_sandbox, boxes, boxlog, gpu, platforms, router

IDENT = "NVIDIA H100 80GB HBM3 / 580"
SHARED = {"name": "h100", "arch": "sm_90a", "backend": "executor", "grants": [],
          "exec_properties": {"gpu-identity": IDENT, "gpu_slots": "1"}}
EXCLUSIVE = {"name": "h100_exclusive", "arch": "sm_90a", "backend": "executor",
             "grants": ["gpu_counters", "gpu_clock_lock", "gpu_exclusive"],
             "exec_properties": {"gpu-identity": IDENT, "gpu_slots": "4"}}


class _Box(unittest.TestCase):
    """A dev config of its own whose router serves a Nebius box for the two H100 platforms."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "tier").mkdir()
        (self.root / "nebius.json").write_text("{}")
        (self.root / "nebius.json").chmod(0o600)
        (self.root / "key").write_text("")
        (self.root / "key.pub").write_text("ssh-ed25519 AAAA test\n")
        self.book = self.root / "book.json"
        self.book.write_text(json.dumps({"ceiling": 10.0, "sessions": []}))
        patcher = mock.patch.dict(os.environ, {config.POINTER: str(self.root)})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(config.reload)
        self.addCleanup(self.tmp.cleanup)
        self.host()

    def settings(self, **more) -> dict:
        return {"key_file": str(self.root / "nebius.json"), "image": "fsla-box", "policy": "policy-1",
                "profile": "bench", "project": "project-1", "subnet": "subnet-1", "book": str(self.book),
                "log": str(self.root / "api.log"), "ssh_key": str(self.root / "key"), **more}

    def host(self, executors: list | None = None, cache: list | None = None, **keys):
        executors = executors if executors is not None else [
            {"nebius": self.settings(), "platforms": ["h100", "h100_exclusive"]}]
        value = {"build_cache": str(self.root / "cache"), "agent_dir": fake_agent.locks_agent(self), "remote": "router",
                 "router": declared({"port": 50151, "cache": cache or [{"path": str(self.root / "tier"), "size_gb": 4}],
                            "executors": executors}),
                 "gpu_platforms": [SHARED, EXCLUSIVE], **keys}
        config.write(value, self.root)
        config.reload()


class Settings(_Box):
    def test_a_provider_s_settings_hold_every_required_key_of_its_kind(self):
        schema = box_nebius.SETTINGS
        self.assertIsNone(boxes.invalid_settings(schema, self.settings()))
        missing = {k: v for k, v in self.settings().items() if k != "subnet"}
        self.assertIn("missing ['subnet']", boxes.invalid_settings(schema, missing))
        self.assertIn("unknown ['zone']", boxes.invalid_settings(schema, self.settings(zone="x")))
        self.assertIn("positive int", boxes.invalid_settings(schema, self.settings(disk_gib="100")))
        filled = boxes.filled(schema, self.settings())
        self.assertEqual((filled["platform"], filled["disk_gib"], filled["max_dph"]), ("gpu-h100-sxm", 100, 2.5))

    def test_the_router_reads_a_provider_s_settings_by_its_schema(self):
        value = declared({"cache": [{"path": str(self.root / "tier"), "size_gb": 4}],
                 "executors": [{"nebius": self.settings(), "platforms": ["h100"]}]})
        self.assertIsNone(router.invalid(value))
        value["executors"][0]["nebius"] = {"key_file": "k", "image": "i", "policy": "p"}
        self.assertIn("missing", router.invalid(value))

    def test_the_router_serves_the_box_and_names_its_platforms(self):
        self.assertEqual(router.executor(), "grpc://localhost:50151")
        entry = gpu.provider_entry(router.settings())
        self.assertEqual((entry["kind"], [p["name"] for p in entry["platforms"]]), ("nebius", ["h100", "h100_exclusive"]))
        self.assertEqual(entry["worker_port"], 50151 + router.WORKER_PORT_OFFSET)
        rows = router.checks()
        self.assertTrue(all(ok for ok, what, _ in rows if "executor" in what), rows)


class Book(_Box):
    def test_the_book_refuses_a_start_whose_worst_case_passes_the_ceiling(self):
        b = boxes.Book(self.book)
        b.record({"vm": "a", "dollars": 4.0})
        self.assertEqual(b.spent(), 4.0)
        b.refuse(5.9)
        with self.assertRaises(SystemExit) as refused:
            b.refuse(6.1)
        self.assertIn("refused, nothing rented", str(refused.exception))

    def test_a_reconciled_book_counts_the_billed_total_and_the_sessions_since(self):
        self.book.write_text(json.dumps({"ceiling": 10.0, "billed": {"dollars": 3.0, "as_of": "2026-11-28T00:00Z"},
                                         "sessions": [{"date": "2026-11-27T00:00Z", "dollars": 2.0},
                                                      {"date": "2026-11-29T00:00Z", "dollars": 0.5}]}))
        self.assertEqual(boxes.Book(self.book).spent(), 3.5)
        self.assertEqual(boxes.Book(self.book).left(), 6.5)
        #: the book's line reads what is booked and what is spent of its ceiling from the book, and how the spent is made
        line = boxes.Book(self.book).summary()
        self.assertIn("$2.50 in its sessions; $3.50 spent of its $10.00 ceiling", line)
        self.assertIn("billed $3.00 as of 2026-11-28T00:00Z + $0.50 of sessions since; 1 sessions still at cap prices", line)
        self.book.write_text(json.dumps({"ceiling": 10.0, "sessions": [{"date": "2026-11-27T00:00Z", "dollars": 2.0}]}))
        self.assertIn("$2.00 in its sessions; $2.00 spent of its $10.00 ceiling (nothing billed yet",
                      boxes.Book(self.book).summary())

    def test_the_bill_reprices_the_sessions_it_names_and_gives_the_month_in_actual_dollars(self):
        """T366 (Blake, 2026-12-02: the budget is actual dollars): a session the bill's parts name counts its billed
        dollars with its cap-price figure kept beside it, the month is the bill's month, the ceiling is checked against
        the actual spend, and a session no part names stays at its cap prices (said)."""
        sessions = [{"date": "2026-11-30T10:00Z", "vm": "vm-a", "minutes": 59.0, "dollars": 3.0},
                    {"date": "2026-12-01T10:00Z", "vm": "vm-b", "minutes": 59.0, "dollars": 3.0},
                    {"date": "2026-12-01T20:00Z", "vm": "vm-c", "minutes": 59.0, "dollars": 3.0}]
        self.book.write_text(json.dumps({"ceiling": 10.0, "sessions": sessions}))
        items = ({"start": "2026-11-30T09:00:00Z", "end": "2026-11-30T10:00:00Z", "dollars": 1.0, "resource": "vm-a"},
                 {"start": "2026-12-01T09:00:00Z", "end": "2026-12-01T10:00:00Z", "dollars": 1.2, "resource": "vm-b"})
        b = boxes.Book(self.book)
        record = b.reconcile(boxes.Billed(2.2, "2026-12-01T12:00Z", "test", items=items))
        self.assertEqual(record["repriced"], 2)
        self.assertEqual(record["by_month"], {"2026-11": 1.0, "2026-12": 1.2})
        data = b.read()["sessions"]
        self.assertEqual([(s["dollars"], s.get("capped"), s.get("priced")) for s in data],
                         [(1.0, 3.0, "billed"), (1.2, 3.0, "billed"), (3.0, None, None)])
        #: spent is the bill plus the session since, at the cap prices (none priced), against a ceiling it no longer passes
        self.assertEqual(b.spent(), 5.2)
        self.assertEqual(b.month(dt.datetime(2026, 12, 15, tzinfo=dt.timezone.utc)), 4.2)
        self.assertEqual(b.month(dt.datetime(2026, 11, 15, tzinfo=dt.timezone.utc)), 1.0)
        b.refuse(4.7)
        with self.assertRaises(SystemExit):
            b.refuse(4.9)
        self.assertEqual(len(b.at_cap()), 1)
        self.assertIn("1 sessions still at cap prices ($3.00)", b.summary())

    def test_a_session_that_began_before_the_bill_s_date_is_in_the_bill_and_not_counted_again(self):
        """A box's session is booked when it ends, after a bill's date it began before: its part of the bill is its price,
        and spent counts it once, by the bill."""
        self.book.write_text(json.dumps({"ceiling": 50.0, "sessions": [
            {"date": "2026-12-02T18:25Z", "vm": "vm-l", "name": "box-l", "minutes": 727.0, "dollars": 16.0}]}))
        items = ({"start": "2026-12-02T06:00:00Z", "end": "2026-12-02T18:00:00Z", "dollars": 6.0,
                  "resource": "disk-9 box-l-boot"},)
        b = boxes.Book(self.book)
        b.reconcile(boxes.Billed(6.0, "2026-12-02T18:22Z", "test", items=items))
        self.assertEqual((b.spent(), b.month(dt.datetime(2026, 12, 2, tzinfo=dt.timezone.utc))), (6.0, 6.0))
        self.assertEqual(b.read()["sessions"][0]["capped"], 16.0)

    def test_a_session_is_booked_at_its_real_price_with_its_cap_figure_beside_it(self):
        class Priced:
            price_read = boxes.Price(1.27, "the spot price")

            def cost(self, running, minutes):
                return round(1.27 * running / 60, 3)

            def capped(self, running, minutes):
                return round(2.52 * running / 60, 3)

        self.assertEqual(gpu.session_price(Priced(), 60, 60),
                         {"capped": 2.52, "price_dph": 1.27, "price_source": "the spot price", "priced": "price"})
        Priced.price_read = None
        self.assertEqual(gpu.session_price(Priced(), 60, 60), {"capped": 2.52})

    def test_a_missing_book_refuses(self):
        with self.assertRaises(SystemExit):
            boxes.Book(self.root / "absent.json").spent()


class Hold(_Box):
    def resumes(self, *secs: float, env: str = "e1", **labels) -> list[dict]:
        return [{"kind": "resume_stopped", "secs": x, "env": env, **labels} for x in secs]

    def test_the_hold_is_the_median_of_the_last_five(self):
        self.assertEqual(boxes.hold([100.0, 300.0, 200.0], 320), 200)
        self.assertEqual(boxes.hold([100.0, 300.0, 200.0, 400.0], 320), 250)
        #: the last five alone: a start that came down brings the hold down
        self.assertEqual(boxes.hold([900.0, 900.0, 900.0, 60.0, 70.0, 80.0, 90.0, 100.0], 320), 80)

    def test_until_three_samples_exist_the_hold_is_the_provider_s_declared_one(self):
        self.assertEqual(boxes.hold([], 320), 320)
        self.assertEqual(boxes.hold([100.0, 120.0], 320), 320)
        self.assertEqual(boxes.hold([100.0, 120.0, 110.0], 320), 110)
        self.assertEqual(boxes.Book(self.book).hold(175, {}, {"kind": "sandbox"}), 175)

    def test_the_hold_is_clamped_to_thirty_seconds_and_the_machine_s_most(self):
        self.assertEqual(boxes.hold([5.0, 6.0, 7.0], 320), boxes.HOLD_MIN_SECS)
        self.assertEqual(boxes.hold([900.0, 1000.0, 1100.0], 320), 600)
        self.assertEqual(boxes.hold([900.0, 1000.0, 1100.0], 320, idle_max_secs=240), 240)
        self.assertIsNone(boxes.invalid_settings(boxes.schemas()["nebius"], self.settings(idle_max_secs=900)))
        self.assertIn("idle_max_secs is a positive int",
                      boxes.invalid_settings(boxes.schemas()["nebius"], self.settings(idle_max_secs=0)))

    def test_the_machine_config_s_hold_replaces_it_and_the_budget_and_lifetime_bound_every_hold(self):
        self.assertEqual(boxes.hold([100.0, 110.0, 120.0], 320, idle_secs=15), 15)
        self.assertEqual(boxes.hold([100.0, 110.0, 120.0], 320, idle_secs=900, idle_max_secs=240), 900)
        self.assertEqual(boxes.hold([300.0, 310.0, 320.0], 320, bound=42.4), 42)
        self.assertEqual(boxes.hold([], 320, idle_secs=900, bound=60), 60)

    def test_the_budget_left_and_the_box_s_lifetime_bound_the_hold(self):
        fake, now = FakeProvider(), time.time()
        box = {"created": now - 600, "running_since": now - 600, "running_secs": 0.0}
        #: $10 ceiling, nothing spent: the lifetime's 20 minutes left bind
        self.assertAlmostEqual(gpu.hold_bound(fake, {}, boxes.Book(self.book), box, 30, now), 1200, delta=1)
        #: $9.50 spent: 50 cents less this box's ten minutes (42 cents) buy about 114 s at $2.52 an hour
        boxes.Book(self.book).record({"vm": "a", "dollars": 9.50})
        left = 10.0 - 9.50 - fake.cost(10, 10)
        self.assertAlmostEqual(gpu.hold_bound(fake, {}, boxes.Book(self.book), box, 30, now),
                               left / (fake.cost(1, 1) / 60), delta=1)
        boxes.Book(self.book).record({"vm": "b", "dollars": 0.4})
        self.assertEqual(gpu.hold_bound(fake, {}, boxes.Book(self.book), box, 30, now), 0.0)

    def test_the_hold_reads_the_sessions_samples_of_the_kind_it_avoids_and_never_a_new_environment(self):
        book = boxes.Book(self.book)
        book.record({"vm": "a", "dollars": 0.1, "cold_starts": [
            *self.resumes(100.0, 110.0), {"kind": "from_image", "secs": 900.0, "env": "e1"}]})
        book.record({"vm": "b", "dollars": 0.1, "cold_starts": self.resumes(800.0, env="e2", new_environment=True)})
        self.assertEqual([c["secs"] for c in book.samples()], [100.0, 110.0, 900.0, 800.0])
        avoids = {"kind": "resume_stopped"}
        #: two of the kind, the third the open session's: the median of 100, 110, 120
        self.assertEqual(book.hold(320, {}, avoids), 320)
        self.assertEqual(book.hold(320, {}, avoids, pending=self.resumes(120.0)), 110)
        #: Modal's hold counts a sandbox on a warm Volume alone
        warm = {"kind": "sandbox", "volume_warm": True}
        book.record({"vm": "c", "dollars": 0.1, "cold_starts": [
            {"kind": "sandbox", "secs": s, "volume_warm": w} for s, w in ((150, True), (400, False), (160, True),
                                                                         (170, True))]})
        self.assertEqual(book.hold(175, {}, warm), 160)

    def test_a_sample_of_another_environment_is_labelled_new(self):
        before = self.resumes(100.0, env="e1")
        self.assertFalse(boxes.labelled({"kind": "resume_stopped", "env": "e1"}, before)["new_environment"])
        self.assertTrue(boxes.labelled({"kind": "resume_stopped", "env": "e2"}, before)["new_environment"])
        self.assertFalse(boxes.labelled({"kind": "resume_stopped", "env": "e2"}, [])["new_environment"])
        self.assertFalse(boxes.labelled({"kind": "resume_stopped", "env": None}, before)["new_environment"])

    def test_a_cold_start_is_the_request_to_the_worker_plus_its_first_action_s_staging(self):
        now = time.time()
        marks = gpu.read_marks(f"{int(now) - 10} 150\n{int(now) - 10}\n\n{int(now)}\n")
        self.assertEqual(marks["first"][1], 150.0)
        self.assertFalse(marks["busy"])
        state = {"start": {"kind": "resume_stopped", "asked": now - 400}, "registered_at": now - 325}
        #: four times: the ask, billing's start (the provider declares none here: the ask), the worker, the first step
        times = gpu.cold_start(state, marks)
        self.assertAlmostEqual(times["secs"], 225.0, delta=0.2)
        self.assertAlmostEqual(times["billed_secs"], 225.0, delta=0.2)
        self.assertAlmostEqual(times["first_step"] - times["worker_ready"], 150.0, delta=0.2)
        #: the provider's own start of billing (a VM RUNNING 20 s after the ask): the billed start is the shorter
        state["start"]["billing_begins"] = now - 380
        times = gpu.cold_start(state, marks)
        self.assertAlmostEqual((times["secs"], times["billed_secs"])[1], 205.0, delta=0.2)
        self.assertAlmostEqual(times["secs"] - times["billed_secs"], 20.0, delta=0.2)
        none = gpu.read_marks(f"\n\nop-1\n{int(now)}\n")
        self.assertIsNone(gpu.cold_start(state, none))
        self.assertTrue(none["busy"])


class SpendBook(_Box):
    def test_two_writers_at_once_lose_no_session(self):
        import subprocess
        import sys

        root = Path(__file__).resolve().parents[1]
        code = ("import sys\nfrom fsla_devtools.graph import boxes\nb = boxes.Book(sys.argv[1])\n"
                "for i in range(40):\n    b.record({'vm': sys.argv[2] + str(i), 'dollars': 0.01})\n")
        writers = [subprocess.Popen([sys.executable, "-c", code, str(self.book), w], env={**os.environ,
                                    "PYTHONPATH": str(root)}) for w in ("a", "b")]
        self.assertEqual([w.wait(timeout=60) for w in writers], [0, 0])
        vms = sorted(s["vm"] for s in json.loads(self.book.read_text())["sessions"])
        self.assertEqual(vms, sorted(f"{w}{i}" for w in ("a", "b") for i in range(40)))

    def test_the_new_book_is_synced_before_it_replaces_the_old_and_the_directory_after(self):
        calls = []
        real_fsync, real_replace = os.fsync, Path.replace

        def fsync(fd):
            calls.append(("fsync", os.path.realpath(f"/proc/self/fd/{fd}")))
            real_fsync(fd)

        def replace(path, target):
            calls.append(("rename", str(target)))
            return real_replace(path, target)
        with mock.patch.object(boxes.os, "fsync", fsync), mock.patch.object(Path, "replace", replace):
            boxes.Book(self.book).record({"vm": "a", "dollars": 1.0})
        self.assertEqual([c[0] for c in calls], ["fsync", "rename", "fsync"])
        self.assertTrue(calls[0][1].endswith(".tmp"))
        self.assertEqual(calls[2][1], os.path.realpath(self.root))
        self.assertEqual(json.loads(self.book.read_text())["sessions"][0]["vm"], "a")
        self.assertEqual([p.name for p in self.root.glob(".book.json.*.tmp")], [])

    def test_a_provider_with_no_book_has_one_in_the_dev_config_made_with_its_ceiling(self):
        made = boxes.book("nebius", {"ceiling": 12.5})
        self.assertEqual(made.path, self.root / "books" / "nebius.json")
        self.assertEqual(made.read(), {"ceiling": 12.5, "sessions": []})
        made.record({"vm": "a", "dollars": 1.0})
        #: an existing book keeps its own ceiling
        self.assertEqual(boxes.book("nebius", {"ceiling": 99.0}).read()["ceiling"], 12.5)
        with self.assertRaisesRegex(SystemExit, "ceiling"):
            boxes.book("modal", {}).spent()
        self.assertEqual(boxes.book("nebius", {"book": str(self.book)}).path, self.book)

    def test_a_closed_session_s_book_is_committed_and_pushed_where_it_is_in_a_checkout(self):
        import subprocess

        self.assertEqual(boxes.Book(self.book).publish("a session"), "not in a git checkout")
        repo, remote = self.root / "scratch", self.root / "remote.git"

        def git(*args, where=repo):
            subprocess.run(["git", "-C", str(where), *args], check=True, capture_output=True)
        subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
        subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
        git("config", "user.email", "test@example.invalid")
        git("config", "user.name", "test")
        (repo / "other.txt").write_text("another's change, never committed by the book\n")
        book = boxes.Book(repo / "book.json")
        (repo / "book.json").write_text(json.dumps({"ceiling": 5.0, "sessions": []}))
        self.assertEqual(book.publish("a session"), "committed; not pushed (no upstream)")
        git("remote", "add", "origin", str(remote))
        git("push", "-q", "-u", "origin", "main")
        book.record({"vm": "a", "dollars": 1.0})
        self.assertEqual(book.publish("a session"), "committed and pushed")
        shown = subprocess.run(["git", "-C", str(remote), "show", "main:book.json"], capture_output=True, text=True)
        self.assertEqual(json.loads(shown.stdout)["sessions"][0]["vm"], "a")
        status = subprocess.run(["git", "-C", str(repo), "status", "--porcelain"], capture_output=True, text=True)
        self.assertIn("?? other.txt", status.stdout)

    def test_a_booking_from_another_repository_s_worktree_commits_only_in_the_book_s_repository(self):
        import subprocess

        def init(where):
            subprocess.run(["git", "init", "-q", "-b", "main", str(where)], check=True)
            for k, v in (("user.email", "t@example.invalid"), ("user.name", "t")):
                subprocess.run(["git", "-C", str(where), "config", k, v], check=True)
            (where / "f.txt").write_text("x\n")
            subprocess.run(["git", "-C", str(where), "add", "."], check=True)
            subprocess.run(["git", "-C", str(where), "commit", "-q", "-m", "init"], check=True)

        def count(where):
            return subprocess.run(["git", "-C", str(where), "rev-list", "--count", "HEAD"], capture_output=True,
                                  text=True).stdout.strip()
        theirs, caller = self.root / "bookrepo", self.root / "callerrepo"
        for r in (theirs, caller):
            r.mkdir()
            init(r)
        (theirs / "b.json").write_text(json.dumps({"ceiling": 5.0, "sessions": []}))
        (caller / "b.json").write_text("{}\n")
        before = os.getcwd()
        old = {k: os.environ.get(k) for k in ("GIT_DIR", "GIT_WORK_TREE")}
        try:
            os.chdir(caller)
            os.environ["GIT_DIR"], os.environ["GIT_WORK_TREE"] = str(caller / ".git"), str(caller)
            self.assertEqual(boxes.Book(theirs / "b.json").publish("a session"), "committed; not pushed (no upstream)")
            #: a relative book path is made absolute where the book is made, not followed into the cwd later
            self.assertEqual(boxes.Book("b.json").path, caller / "b.json")
        finally:
            os.chdir(before)
            for k, v in old.items():
                os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
        self.assertEqual(count(theirs), "2")
        self.assertEqual(count(caller), "1")

    def test_the_entrypoint_marks_its_first_action_once_and_every_action_s_start(self):
        import subprocess

        marks = self.root / "marks"
        op = self.root / "box" / "work" / "op-1" / "exec"
        op.mkdir(parents=True)
        text = boxes.ACTION_MARKS.replace(boxes.MARKS, str(marks)).replace("@ROOT@", str(self.root / "box"))
        for _ in range(2):
            subprocess.run(["bash", "-euo", "pipefail", "-c", text], cwd=op, check=True)
        began, staged = (marks / "first-action").read_text().split()
        self.assertGreaterEqual(int(staged), 0)
        self.assertLessEqual(abs(int(began) - time.time()), 5)
        self.assertTrue((marks / "last-action").is_file())
        #: a mark that cannot be written never fails the action
        (self.root / "ro").write_text("")
        bad = boxes.ACTION_MARKS.replace(boxes.MARKS, str(self.root / "ro" / "marks")).replace("@ROOT@", "/x")
        done = subprocess.run(["bash", "-euo", "pipefail", "-c", bad + "echo ran"], cwd=op, check=True,
                              capture_output=True, text=True)
        self.assertEqual(done.stdout, "ran\n")


class Configs(_Box):
    def test_the_box_s_worker_reads_the_router_through_the_tunnel_and_offers_each_platform(self):
        entry = gpu.provider_entry(router.settings())
        out = gpu.worker_config(entry)
        #: T157: the box's directory cache, beside its work directory on the same disk, half the CAS's bound
        local = out["workers"][0]["local"]
        self.assertEqual(local["directory_cache"], {
            "max_entries": 20000, "max_size_bytes": gpu.BOX_CAS_GB // 2 * 1024**3,
            "cache_root": f"{gpu.BOX_ROOT}/directory_cache", "experimental_subtree_caching": True})
        port = entry["worker_port"]
        #: the router serves exactly that port: the worker API and its own CAS and AC
        served = {s["listener"]["http"]["socket_address"]: s["services"]
                  for s in router.nativelink_config(router.settings())["servers"]}
        self.assertIn("worker_api", served[f"127.0.0.1:{port}"])
        stores = {s["name"]: s for s in out["stores"]}
        #: one endpoint a tunnel, the worker API's port first
        #: the worker's own ping (T393) on every endpoint
        self.assertEqual(stores["ROUTER_CAS"]["grpc"]["endpoints"][0], {
            "address": f"grpc://127.0.0.1:{port}", "http2_keepalive_interval_s": gpu.WORKER_PING_SECS,
            "http2_keepalive_timeout_s": gpu.WORKER_PING_TIMEOUT_SECS})
        self.assertEqual(len(stores["ROUTER_CAS"]["grpc"]["endpoints"]), gpu.TUNNELS)
        #: its reach: its disk (the working store, filled and written), then this machine's tier through the router,
        #: written, never filled
        box = stores["BOX_CAS"]["fast_slow_union"]
        self.assertEqual((box["slow"], box["fast_direction"], box["slow_direction"]),
                         ({"ref_store": {"name": "ROUTER_CAS"}}, "both", "both"))
        self.assertEqual(box["fast"], {"ref_store": {"name": "BOX_DISK"}})
        self.assertTrue(stores["BOX_DISK"]["filesystem"]["content_path"].startswith(gpu.BOX_ROOT))
        #: THE BOX'S OWN DISK served on its loopback, read by the router through the first tunnel (`own_port`)
        [own] = [s for s in out["servers"] if s["name"] == "own"]
        self.assertEqual(own["listener"]["http"]["socket_address"], f"127.0.0.1:{gpu.BOX_OWN}")
        self.assertEqual(own["services"]["cas"], [{"instance_name": "", "cas_store": "BOX_DISK"}])
        worker = out["workers"][0]["local"]
        self.assertEqual(worker["worker_api_endpoint"]["uri"], f"grpc://127.0.0.1:{port}")
        self.assertEqual(worker["upload_action_result"], {"ac_store": "ROUTER_AC"})
        self.assertEqual(worker["entrypoint"], "/opt/fsla-worker/bin/fsla-action")
        #: the exclusive platform asks the whole capacity, so it runs alone; the shared one a quarter; the routing
        #: properties (architecture, grants) are the router's
        props = worker["platform_properties"]
        self.assertEqual(props["gpu_slots"], {"values": ["4"]})
        self.assertEqual(props["gpu-identity"], {"values": [IDENT]})
        self.assertEqual(props["gpu_arch"], {"values": ["sm_90a"]})
        self.assertEqual(props["gpu_exclusive"], {"values": ["granted"]})

    def test_the_worker_reads_buildbuddy_last_read_only_and_never_copies_it_to_the_router(self):
        key = self.root / "providers.key"
        key.write_text("dummy-providers-key-777")
        key.chmod(0o600)
        bb = {"buildbuddy": {"key_file": str(key), "providers_key_file": str(key)}}
        self.host(executors=[{"buildbuddy": {"key_file": str(key)}, "platforms": ["host"]},
                             {"nebius": self.settings(), "platforms": ["h100", "h100_exclusive"]}],
                  cache=[{"path": str(self.root / "tier"), "size_gb": 4}, bb])
        entry = gpu.provider_entry(router.settings())
        stores = {s["name"]: s for s in gpu.worker_config(entry)["stores"]}
        last = stores["BOX_CAS"]["fast_slow_union"]["slow"]["fast_slow_union"]
        #: the router's tiers first, then BuildBuddy behind its health state; what is read there streams past the
        #: router (update-only), and no output is written to BuildBuddy (read-only)
        self.assertEqual({k: v for k, v in last.items() if k != "slow"},
                         {"fast": {"ref_store": {"name": "ROUTER_CAS"}}, "fast_direction": "update",
                          "slow_direction": "read_only"})
        self.assertEqual(last["slow"]["health"]["name"], "buildbuddy")
        direct = last["slow"]["health"]["backend"]["grpc"]
        self.assertEqual(direct["endpoints"], [{"address": router.BUILDBUDDY, "tls_config": {"use_native_roots": True}}])
        #: the key's place holds its file's path, never the key
        self.assertEqual(direct["headers"], {router.HEADER: f"@@KEY:{key}@@"})
        self.assertNotIn("dummy-providers-key", json.dumps(stores))
        #: a router of no BuildBuddy tier: the worker reads the router alone
        self.host()
        plain = {s["name"]: s for s in gpu.worker_config(gpu.provider_entry(router.settings()))["stores"]}
        self.assertNotIn("grpcs://", json.dumps(plain["BOX_CAS"]))
        #: a box whose entry does not read BuildBuddy reads the router alone, beside a BuildBuddy tier
        self.host(executors=[{"buildbuddy": {"key_file": str(key)}, "platforms": ["host"]},
                             {"nebius": self.settings(), "platforms": ["h100", "h100_exclusive"],
                              "reads": ["disk", "tier"], "writes": ["disk", "tier"]}],
                  cache=[{"path": str(self.root / "tier"), "size_gb": 4}, bb])
        unread = {s["name"]: s for s in gpu.worker_config(gpu.provider_entry(router.settings()))["stores"]}
        self.assertNotIn("grpcs://", json.dumps(unread["BOX_CAS"]))

    def test_the_providers_key_reaches_the_box_s_memory_alone(self):
        key = self.root / "providers.key"
        key.write_text("dummy-providers-key-777\n")
        key.chmod(0o600)
        bb = {"buildbuddy": {"key_file": str(key), "providers_key_file": str(key)}}
        self.host(executors=[{"buildbuddy": {"key_file": str(key)}, "platforms": ["host"]},
                             {"nebius": self.settings(), "platforms": ["h100", "h100_exclusive"]}],
                  cache=[{"path": str(self.root / "tier"), "size_gb": 4}, bb])
        entry = gpu.provider_entry(router.settings())
        seen = []
        done = mock.Mock(returncode=0, stdout="", stderr="")
        with mock.patch.object(gpu, "ssh", side_effect=lambda *a, **k: seen.append((a[2], k["stdin"])) or done):
            gpu._worker_up({"ssh_key": "/k"}, "203.0.113.7", entry)
            gpu._worker_up({"ssh_key": "/k"}, "203.0.113.7", entry, mock.Mock(key_env="KEY_VAR", volume=None,
                                                                                 worker=boxes.WORKER))
        (command, stdin), (theirs, their_stdin) = seen
        #: filled here, written only into the box's tmpfs (refused without one), the worker's path a link to it
        self.assertIn('"dummy-providers-key-777"', stdin)
        self.assertIn("stat -f -c %T /run/fsla-box", command)
        self.assertIn(f"cat > {gpu.BOX_MEMORY_CONFIG}", command)
        self.assertIn(f"ln -sfn {gpu.BOX_MEMORY_CONFIG} {gpu.BOX_CONFIG}", command)
        self.assertNotIn(f"cat > {gpu.BOX_CONFIG}", command)
        self.assertNotIn("dummy-providers-key", command)
        #: a box holding the key itself (Modal's secret) gets the config with the place for it alone
        self.assertNotIn("dummy-providers-key", their_stdin)
        self.assertIn(json.dumps(gpu.KEY_PLACE), their_stdin)
        self.assertNotIn(str(key), their_stdin)

    def test_each_tunnel_is_an_ssh_of_its_own(self):
        entry = gpu.provider_entry(router.settings())
        ports = gpu.tunnel_ports(entry)
        self.assertEqual((ports[0], len(ports), len(set(ports))), (entry["worker_port"], gpu.TUNNELS, gpu.TUNNELS))
        argv = gpu.tunnel_argv({"ssh_key": "/k"}, "203.0.113.7", entry["worker_port"], ports[1])
        self.assertIn(f"{ports[1]}:127.0.0.1:{entry['worker_port']}", argv)
        stores = {s["name"]: s for s in gpu.worker_config(entry)["stores"]}
        self.assertEqual([e["address"] for e in stores["ROUTER_CAS"]["grpc"]["endpoints"]],
                         [f"grpc://127.0.0.1:{p}" for p in ports])

    def test_the_buildbuddy_count_is_what_neither_the_router_nor_a_volume_held(self):
        root, vol, started = self.root / "box", self.root / "vol", self.root / "started"
        for d in (root / "cas" / "d2", vol / "cas" / "d2", self.root / "tier" / "cas" / "d2"):
            d.mkdir(parents=True)
        started.touch()
        then = started.stat().st_mtime
        old = then - 3600
        #: on the box since the worker started: A (the router has it), B (the Volume had it), C (BuildBuddy's alone);
        #: D on the box from before
        for name, size in (("aaaa-10-3", 10), ("bbbb-20-3", 20), ("cccc-30-3", 30), ("dddd-40-3", 40)):
            (root / "cas" / "d2" / name).write_bytes(b"x" * size)
        os.utime(root / "cas" / "d2" / "dddd-40-3", (old, old))
        (vol / "cas" / "d2" / "bbbb-20-1").write_bytes(b"x" * 20)
        os.utime(vol / "cas" / "d2" / "bbbb-20-1", (old, old))
        (self.root / "tier" / "cas" / "d2" / "aaaa-10-9").write_bytes(b"x" * 10)
        here = subprocess.run([sys.executable, "-I", "-", str(root), str(vol), str(started)], input=gpu._EGRESS,
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(json.loads(here.stdout), {"aaaa-10": 10, "cccc-30": 30})
        with mock.patch.object(gpu, "ssh", return_value=mock.Mock(returncode=0, stdout=here.stdout, stderr="")):
            self.assertEqual(gpu.buildbuddy_egress({}, "203.0.113.7"), {"blobs": 1, "bytes": 30})

    def test_the_tunnel_forwards_the_provider_s_server_to_the_box_s_loopback(self):
        argv = gpu.tunnel_argv({"ssh_key": "/k"}, "203.0.113.7", 50161)
        self.assertEqual(argv[-1], "root@203.0.113.7")
        self.assertEqual([a for a in argv if "127.0.0.1" in a], ["50161:127.0.0.1:50161"])
        self.assertIn("ExitOnForwardFailure=yes", argv)

    def test_the_box_sends_with_bbr_and_large_buffers_and_the_limits_are_not_the_relays(self):
        # T396: a flow at 175 ms with ~60 KB in flight moves 0.3 MB/s; the relays (unwaited 256 KiB copies) and ssh's
        # 2 MiB channel window allow far more, so the box's TCP is the limit and the recipe sets it
        from fsla_devtools.graph import worker_program

        rtt = 0.175
        self.assertAlmostEqual(60e3 / rtt / 1e6, 0.34, places=2)
        self.assertGreater(2 * 1024 * 1024 / rtt / 1e6, 10)
        self.assertGreaterEqual(worker_program.CHUNK, 256 * 1024)
        script = gpu.prepare_script(set())
        step = script.split("step net\n")[1].split("step ")[0]
        self.assertIn("modprobe tcp_bbr", step)
        self.assertIn(gpu.BOX_NET_CONF, step)
        conf = step.split("<<'FSLA_EOF'\n")[1].split("\nFSLA_EOF")[0]
        self.assertIn("net.ipv4.tcp_congestion_control = bbr", conf)
        self.assertIn("net.core.default_qdisc = fq", conf)
        wmax = int(conf.split("net.ipv4.tcp_wmem = ")[1].split()[2])
        self.assertGreaterEqual(wmax, 100e6 * rtt)

    def test_the_recipe_carries_the_pins_and_the_guards_its_platforms_grant(self):
        base, nl = pinned.read_pin("devbox_base"), pinned.read_pin("nativelink")
        script = gpu.prepare_script({"gpu_clock_lock", "gpu_counters"})
        self.assertIn(f"docker pull -q {base['image']}@{base['digest']}", script)
        self.assertIn(nl["asset_sha256"], script)
        self.assertIn("NVreg_RestrictProfilingToAdminUsers=0", script)
        self.assertIn("--network none", script)
        # no capability is added: the profiles' JSON names CAP_SYS_ADMIN only as the default's own condition
        self.assertNotIn("--cap-add", script)
        self.assertNotIn("--privileged", script)
        wunit = script.split("cat > /etc/systemd/system/fsla-box-worker.service <<'FSLA_EOF'\n")[1].split("FSLA_EOF")[0]
        self.assertNotIn("SYS_ADMIN", wunit)
        #: THE BOX'S WORKER is a long-lived container of the one image (the base and the worker layer), its root
        #: read-only, no network but its relays to the tunnels, every GPU, the box's security options
        from fsla_devtools.graph import worker as one

        self.assertIn(f"echo {one.image_tag()} > {gpu.WORKER_IMAGE_FILE}", script)
        for part in ("docker run --rm --name fsla-worker --init --read-only", "--network none",
                     "--device nvidia.com/gpu=all", f"$(cat {gpu.WORKER_IMAGE_FILE})",
                     "$(cat /etc/fsla-box/security-opts)",
                     "/opt/fsla-worker/bin/fsla-worker run --nativelink /opt/fsla-worker/bin/nativelink"):
            self.assertIn(part, wunit)
        #: GPU session 4: the NVIDIA runtime's hook mounts a populated tmpfs over /proc/driver/nvidia, and linux-sandbox's
        #: proc mount is refused under it -- the box's GPUs come through CDI, its spec written before each start, and the
        #: prepare checks the sandbox in the worker's own container shape, failing with the proc mounts where it cannot
        self.assertNotIn("--gpus", wunit)
        #: A2 (on the box): the toolkit's own spec (/var/run/cdi, its refresh service's) carries a hook that mounts a
        #: params file over /proc/driver/nvidia/params, under which the sandbox's proc mount is refused: the spec is
        #: written there without it, after that service
        self.assertIn("ExecStartPre=/bin/bash -c 'nvidia-ctk cdi generate --disable-hook disable-device-node-modification "
                      "--output=/var/run/cdi/nvidia.yaml >/dev/null && rm -f /etc/cdi/nvidia.yaml'", wunit)
        self.assertIn("After=docker.service nvidia-cdi-refresh.service", wunit)
        check = script[script.index("step sandbox-check"):script.index("step units")]
        for part in ("docker run --rm --name fsla-sandbox-check", "--device nvidia.com/gpu=all",
                     "$(cat /etc/fsla-box/security-opts)", f"$(cat {gpu.WORKER_IMAGE_FILE})",
                     "/opt/fsla-worker/bin/linux-sandbox -h /tmp/r -W /tmp/r/w", "-N -H -R -- /bin/true",
                     "grep ' /proc' /proc/self/mountinfo"):
            self.assertIn(part.replace("'", "'\"'\"'") if "grep" in part else part, check)
        self.assertLess(script.index("step gpu-cdi"), script.index("step sandbox-check"))
        self.assertIn(one.layer_shell(gpu.LAYER_DIR), script)
        self.assertIn("ExecStart=/usr/bin/python3 -I /var/lib/fsla-box-layer/bin/fsla-worker host "
                      "/etc/fsla-box/host-relays.json", script)
        #: the clock lock is the host agent as a system service, never a lock at boot and never a sudoers rule: an
        #: earlier recipe's boot guard and its rule are removed and the clock reset
        from fsla_devtools import agent

        self.assertIn(f"cat > {agent.INSTALLED} <<'FSLA_EOF'\n{agent.SERVER.read_text().rstrip()}\nFSLA_EOF\n", script)
        unit = script.split(f"cat > {gpu.AGENT_UNIT} <<'FSLA_EOF'\n")[1].split("FSLA_EOF")[0]
        self.assertIn(f"ExecStart={agent.INSTALLED} serve --idle-secs 0 --gpu-slots 2 ", unit)
        self.assertIn('"--level=NVIDIA H100 80GB HBM3=1980"', unit)
        self.assertIn("systemctl enable fsla-host-agent.service; systemctl restart fsla-host-agent.service", script)
        self.assertIn(f"{agent.INSTALLED} offers\n", script)
        self.assertIn("rm -f /etc/sudoers.d/fsla-box-clock\n", script)
        self.assertNotIn("NOPASSWD", script)
        self.assertIn("systemctl disable --now fsla-box-clock.service", script)
        self.assertNotIn("enable --now fsla-box-clock", script)
        self.assertNotIn("-lgc", script.replace(agent.SERVER.read_text().rstrip(), ""))
        #: the actions on the box reach the agent: its directory mounted at its own path, read-only; no lock directory
        self.assertIn("-v /var/tmp/fsla-agent:/var/tmp/fsla-agent:ro", wunit)
        self.assertNotIn("/tmp/fsla-locks", script)
        bare = gpu.prepare_script(set())
        self.assertNotIn("NOPASSWD", bare)
        self.assertIn("rm -f /etc/sudoers.d/fsla-box-clock\n", bare)
        #: the agent runs on every box, its quiet lock held by every action (exclusive for a quiet host's step); with
        #: no clock grant its clock backend is none, so it offers no clock lock
        bare_unit = bare.split(f"cat > {gpu.AGENT_UNIT} <<'FSLA_EOF'\n")[1].split("FSLA_EOF")[0]
        self.assertIn(f"ExecStart={agent.INSTALLED} serve --idle-secs 0 --gpu-slots 2 ", bare_unit)
        self.assertIn(" --clock none", bare_unit)
        self.assertNotIn("--clock none", unit)
        #: every action's entrypoint is the worker layer's (tests/test_worker.py): the quiet lock, and the card's
        action = one._action()
        self.assertIn('if [ "${FSLA_HOST_QUIET:-}" = granted ]; then quiet_mode=exclusive; fi', action)
        self.assertIn('lock+=(--gpu "$gpu_mode")', action)
        self.assertNotIn("NVreg_RestrictProfilingToAdminUsers", bare)
        #: a box holds the digest of the recipe that prepared it; another recipe's is prepared again
        self.assertTrue(script.endswith(f"echo {gpu.recipe_digest_of({'gpu_clock_lock', 'gpu_counters'})} > "
                                        f"{gpu.RECIPE_MARK}\n"))
        self.assertNotEqual(gpu.recipe_digest_of(set()), gpu.recipe_digest_of({"gpu_clock_lock", "gpu_counters"}))

    def test_the_pinned_nativelink_is_installed_by_its_release_s_digest_not_its_version_line(self):
        #: 2026-11-29, live: every fork release says `nativelink 1.9.0`, so a box holding fsla.1 kept it under fsla.5
        from fsla_devtools import pinned

        nl = pinned.read_pin("nativelink")
        script = gpu.prepare_script(set())
        self.assertIn(f"if [ \"$(cat {gpu.NATIVELINK_MARK} 2>/dev/null)\" != {nl['asset_sha256']} ]; then", script)
        self.assertIn(f"  echo {nl['asset_sha256']} > {gpu.NATIVELINK_MARK}\nfi\n", script)
        self.assertNotIn("--version 2>/dev/null | grep -qx", script)

    def test_the_action_container_gets_its_user_namespaces_from_two_profiles_and_no_capability(self):
        script = gpu.prepare_script(set())
        self.assertIn("cat > /etc/fsla-box/seccomp.json", script)
        self.assertIn("apparmor_parser -r /etc/apparmor.d/fsla-box-action", script)
        # the host's options: on AppArmor, both profiles and docker's masks in the profile; without it, seccomp alone
        with_aa = ("echo '--security-opt seccomp=/etc/fsla-box/seccomp.json --security-opt apparmor=fsla-box-action "
                   "--security-opt systempaths=unconfined' > /etc/fsla-box/security-opts")
        without = "echo '--security-opt seccomp=/etc/fsla-box/seccomp.json' > /etc/fsla-box/security-opts"
        self.assertIn(with_aa, script)
        self.assertIn(without, script)
        self.assertLess(script.index("apparmor_parser -r"), script.index(with_aa))
        self.assertLess(script.index(with_aa), script.index("else\n  " + without))
        # the worker container's run reads them
        self.assertIn("$(cat /etc/fsla-box/security-opts) ", script)
        for word in ("seccomp=unconfined", "apparmor=unconfined", "--privileged", "--cap-add"):
            self.assertNotIn(word, script)


class SandboxProfiles(unittest.TestCase):
    def test_the_seccomp_profile_is_docker_s_default_with_exactly_the_namespace_syscalls_allowed(self):
        default = json.loads((box_sandbox.HERE / "box_seccomp_default.json").read_text())
        mine = box_sandbox.seccomp_profile()
        rest = {"defaultAction", "defaultErrnoRet", "archMap"}
        self.assertEqual({k: default[k] for k in rest}, {k: mine[k] for k in rest})
        self.assertEqual(set(mine), set(default))

        def allowed(profile, caps):
            names = set()
            for g in profile["syscalls"]:
                inc = g.get("includes") or {}
                if g["action"] == "SCMP_ACT_ALLOW" and not g.get("args") and set(inc.get("caps", [])) <= caps \
                        and not inc.get("arches") and not inc.get("minKernel") and not g.get("excludes"):
                    names |= set(g["names"])
            return names
        # without a capability the profile allows the default's set and the namespace syscalls, nothing else
        self.assertEqual(allowed(mine, set()) - allowed(default, set()), set(box_sandbox.USERNS_SYSCALLS))
        self.assertEqual(allowed(default, set()) - allowed(mine, set()), set())
        # the rest of the CAP_SYS_ADMIN group stays behind the capability (setns, fsopen, bpf, ...)
        for name in ("setns", "fsopen", "bpf", "perf_event_open", "clone3", "umount"):
            self.assertNotIn(name, allowed(mine, set()))
            self.assertIn(name, allowed(mine, {"CAP_SYS_ADMIN"}) | {"clone3"})
        self.assertEqual(mine["defaultAction"], "SCMP_ACT_ERRNO")

    def test_the_apparmor_profile_lifts_only_the_namespace_for_its_own_container(self):
        text = box_sandbox.apparmor_profile()
        self.assertIn("profile fsla-box-action ", text)
        self.assertIn("  userns,\n", text)
        self.assertIn("  mount,\n", text)
        self.assertNotIn("deny mount", text)
        self.assertNotIn("unconfined,", text.replace("peer=unconfined", ""))
        self.assertIn("deny @{PROC}/kcore rwklx,", text)
        old = box_sandbox.apparmor_profile(False)
        self.assertNotIn("abi <abi/4.0>", old)
        self.assertNotIn("userns", old)
        self.assertIn("deny @{PROC}/keys rwklx,", old)

    def test_docker_s_masks_are_denials_in_the_profile_wherever_systempaths_lifts_them(self):
        """`systempaths=unconfined` (so the kernel mounts a fresh proc in linux-sandbox's user namespace) unmounts
        docker's masked and read-only paths; the AppArmor profile closes each instead, and is named with it."""
        text = box_sandbox.apparmor_profile()
        self.assertEqual(text.count("{"), text.count("}"))
        for path in box_sandbox.MASKED_PATHS:
            glob = path.replace("/proc/", "@{PROC}/", 1)
            rule = f"  deny {glob[:-1]}{{,/**}} rwklx,\n" if path.endswith("/") else f"  deny {glob} rwklx,\n"
            self.assertIn(rule, text)
        for path in box_sandbox.READONLY_PATHS:
            if path == "/proc/sys/":
                continue
            glob = path.replace("/proc/", "@{PROC}/", 1)
            rule = f"  deny {glob[:-1]}{{,/**}} wklx,\n" if path.endswith("/") else f"  deny {glob} wklx,\n"
            self.assertIn(rule, text)
        # docker's lists (moby daemon/pkg/oci/defaults.go): every masked and read-only path it sets
        docker_masked = {"/proc/acpi", "/proc/asound", "/proc/interrupts", "/proc/kcore", "/proc/keys",
                         "/proc/latency_stats", "/proc/sched_debug", "/proc/scsi", "/proc/timer_list",
                         "/proc/timer_stats", "/sys/devices/virtual/powercap", "/sys/firmware"}
        self.assertLessEqual(docker_masked, {p.rstrip("/") for p in box_sandbox.MASKED_PATHS})
        self.assertIn("/sys/devices/system/cpu/cpu[0-9]*/thermal_throttle/", box_sandbox.MASKED_PATHS)
        self.assertEqual({p.rstrip("/") for p in box_sandbox.READONLY_PATHS},
                         {"/proc/bus", "/proc/fs", "/proc/irq", "/proc/sys", "/proc/sysrq-trigger"})
        # the rules sit inside the profile's block, before its close
        self.assertLess(text.index("deny @{PROC}/sys{,/**} klx,"), text.rindex("}\n"))

    def test_every_write_under_proc_sys_is_denied_but_the_sandbox_s_own_network_namespace_s_ping_range(self):
        """A2 (on the box): linux-sandbox's `-N` writes its new namespace's net/ipv4/ping_group_range; docker's template
        rule's negated classes matched "/" and so reached all of /proc/sys. AppArmor's matching as modelled here: `*` and
        `?` never match "/", `**` does, and a negated class matches "/" unless it names it."""
        import re

        def regex(glob: str) -> str:
            out, i = "", 0
            while i < len(glob):
                if glob.startswith("**", i):
                    out, i = out + ".*", i + 2
                elif glob[i] == "{":
                    depth, j, parts, begun = 0, i, [], i + 1
                    while True:
                        depth += {"{": 1, "}": -1}.get(glob[j], 0)
                        if glob[j] == "," and depth == 1:
                            parts.append(glob[begun:j])
                            begun = j + 1
                        if depth == 0:
                            break
                        j += 1
                    parts.append(glob[begun:j])
                    out, i = out + "(?:" + "|".join(regex(part) for part in parts) + ")", j + 1
                elif glob[i] == "[":
                    j = glob.index("]", i)
                    out, i = out + glob[i:j + 1], j + 1
                else:
                    out, i = out + {"*": "[^/]*", "?": "[^/]"}.get(glob[i], re.escape(glob[i])), i + 1
            return out

        text = box_sandbox.apparmor_profile()
        writes = [m.group(1).replace("@{PROC}", "/proc")
                  for m in re.finditer(r"^  deny (\S+) [rwklx]*w[rwklx]*,$", text, re.M)]

        def denied(path: str) -> list[str]:
            return [g for g in writes if re.fullmatch(regex(g), path)]

        self.assertEqual(denied("/proc/sys/net/ipv4/ping_group_range"), [])
        for path in ("/proc/sys/net/ipv4/ip_forward", "/proc/sys/kernel/sysrq", "/proc/sys/vm/swappiness",
                     "/proc/sys/net/ipv4/ping_group_rangex", "/proc/sys/net/ipv6/conf/all/forwarding",
                     "/proc/sysrq-trigger", "/proc/kcore", "/proc/bus/pci/x", "/proc/driver/x", "/proc/acpi/x"):
            self.assertTrue(denied(path), path)
        #: docker's own rule, unmended, reached the ping range (its classes match "/")
        self.assertTrue(re.fullmatch(regex("/proc/{[^1-9],[^1-9][^0-9],[^1-9s][^0-9y][^0-9s],[^1-9][^0-9][^0-9][^0-9]*}/**"),
                                     "/proc/sys/net/ipv4/ping_group_range"))
        # systempaths=unconfined only with the profile that holds the masks; never a capability
        self.assertEqual(box_sandbox.security_opts(), ["--security-opt", "seccomp=/etc/fsla-box/seccomp.json",
                                                       "--security-opt", "apparmor=fsla-box-action",
                                                       "--security-opt", "systempaths=unconfined"])
        self.assertEqual(box_sandbox.security_opts(False), ["--security-opt", "seccomp=/etc/fsla-box/seccomp.json"])


class IdleGuard(unittest.TestCase):
    """THE BOX-SIDE IDLE GUARD (boxes.IDLE_GUARD), run here in a directory of its own: the box ends itself once no
    action is in flight and none began for its hold plus the margin, whatever the desk does."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.marks, self.work, self.hold = root / "marks", root / "box" / "work", root / "hold"
        self.marks.mkdir()
        self.work.mkdir(parents=True)
        self.script = root / "fsla-box-idle"
        self.script.write_text(boxes.idle_guard(str(root / "box"), f"echo ended > {root / 'ended'}", poll=1,
                                                marks=str(self.marks), hold_file=str(self.hold)))
        self.script.chmod(0o755)
        self.ended = root / "ended"

    def once(self) -> bool:
        import subprocess

        return subprocess.run(["bash", str(self.script), "once"]).returncode == 0

    def aged(self, path: Path, secs: int) -> None:
        path.touch()
        os.utime(path, (time.time() - secs, time.time() - secs))

    def test_it_ends_the_box_once_no_action_began_for_the_hold_and_its_margin(self):
        self.hold.write_text("300\n")
        self.aged(self.marks / "last-action", 300 + boxes.IDLE_MARGIN_SECS + 5)
        self.assertTrue(self.once())
        self.aged(self.marks / "last-action", 300 + boxes.IDLE_MARGIN_SECS - 30)
        self.assertFalse(self.once())

    def test_an_action_in_flight_holds_the_box_however_old_the_last_start(self):
        self.hold.write_text("60\n")
        self.aged(self.marks / "last-action", 10_000)
        (self.work / "op-1").mkdir()
        self.assertFalse(self.once())

    def test_before_any_action_the_guard_counts_from_its_arming(self):
        self.hold.write_text("60\n")
        self.aged(self.marks / "armed", 60 + boxes.IDLE_MARGIN_SECS + 5)
        self.assertTrue(self.once())
        self.aged(self.marks / "armed", 10)
        self.assertFalse(self.once())

    def test_no_hold_or_a_hold_that_is_no_number_ends_nothing(self):
        self.aged(self.marks / "last-action", 10_000)
        self.assertFalse(self.once())
        self.hold.write_text("soon\n")
        self.assertFalse(self.once())

    def test_its_loop_runs_the_box_s_end_and_exits(self):
        import subprocess

        self.hold.write_text("0\n")
        self.aged(self.marks / "last-action", boxes.IDLE_MARGIN_SECS + 5)
        done = subprocess.run(["bash", str(self.script)], capture_output=True, text=True, timeout=30)
        self.assertEqual(done.returncode, 0)
        self.assertEqual(self.ended.read_text(), "ended\n")
        self.assertIn("the box ends", done.stdout)

    def test_the_recipe_installs_it_as_a_unit_from_every_boot_and_the_box_powers_off(self):
        script = gpu.prepare_script(set())
        self.assertIn("/usr/local/bin/fsla-box-idle", script)
        self.assertIn("/etc/systemd/system/fsla-box-idle.service", script)
        self.assertIn("systemctl poweroff", script)
        self.assertIn("enable fsla-box-relay.service fsla-box-worker.service fsla-box-idle.service", script)


class StepTimeout(unittest.TestCase):
    """A STEP'S OWN TIMEOUT on a box (boxes.STEP_TIMEOUT, step_run): a device action's stated timeout bounds its run,
    and its end past it is the worker's timeout (its side channel), never a fault."""

    def run_step(self, command: str | list[str], timeout: str | None, left: float | None = None) -> tuple[int, str]:
        """The step under a box's entrypoint (`STEP_TIMEOUT`, `box_end`, `step_run`): its exit code and its side
        channel; with `left`, the box ends that many seconds from now (its end file, `boxes.END_FILE`), else none
        written."""
        import subprocess

        with tempfile.TemporaryDirectory() as tmp:
            channel, end, deadline = Path(tmp) / "side", Path(tmp) / "end", Path(tmp) / "deadline"
            deadline.write_text(boxes.deadline_script(str(end)))
            deadline.chmod(0o755)
            if left is not None:
                end.write_text(f"{int(time.time() + boxes.END_MARGIN_SECS + left)}\n")
            env = {**os.environ, "FSLA_SIDE_CHANNEL": str(channel)}
            env.pop("FSLA_STEP_TIMEOUT_S", None)
            if timeout:
                env["FSLA_STEP_TIMEOUT_S"] = timeout
            script = ("set -euo pipefail\n" + boxes.STEP_TIMEOUT + boxes.box_end(str(deadline), str(end))
                      + boxes.step_run('"$@"'))
            argv = command.split() if isinstance(command, str) else command
            done = subprocess.run(["bash", "-c", script, "step", *argv], env=env, timeout=90,
                                  capture_output=True, text=True)
            self.said = done.stderr
            return done.returncode, channel.read_text() if channel.exists() else ""

    def test_a_step_past_its_stated_timeout_ends_as_a_timeout(self):
        rc, said = self.run_step("sleep 5", "1")
        self.assertEqual(rc, 124)
        self.assertEqual(json.loads(said), {"failure": "timeout"})

    def test_a_step_within_it_or_with_none_keeps_its_own_exit(self):
        self.assertEqual(self.run_step("true", "30"), (0, ""))
        self.assertEqual(self.run_step("false", None), (1, ""))
        #: and under a box's end far off
        self.assertEqual(self.run_step("false", "30", left=600), (1, ""))
        self.assertEqual(self.run_step("true", None, left=600), (0, ""))

    def test_a_step_still_running_at_its_box_s_end_is_killed_there_as_a_timeout_and_says_so(self):
        #: T140: placed by its expected run, a step whose timeout (or, a test's, the worker's) runs past the box's end
        #: no wall-clock bound: the step sleeps 120 s and `run_step` gives up at 90, so a step that ran on to its own end
        #: (exit 0, or the run's timeout) fails here, while a loaded runner's slow start (15 s seen on CI, T270) cannot
        for timeout in ("600", None):
            rc, said = self.run_step("sleep 120", timeout, left=1)
            self.assertEqual((rc, json.loads(said)), (124, {"failure": "timeout"}))
            self.assertIn("fsla-box: the step was killed at the box's end, 1 s after it began", self.said)
            self.assertIn(f"its own timeout {timeout or 'none'}", self.said)
        #: a step that ignores the TERM is killed after the 30 s grace, its `timeout` with it (exit 137, the desk lab's
        #: first run, T140): a timeout all the same
        rc, said = self.run_step(["bash", "-c", "trap '' TERM; sleep 60"], None, left=1)
        self.assertEqual((rc, json.loads(said)), (124, {"failure": "timeout"}), self.said)
        self.assertIn("killed at the box's end", self.said)
        #: its own timeout first: killed by that, saying nothing of the box
        rc, said = self.run_step("sleep 30", "1", left=600)
        self.assertEqual((rc, json.loads(said)), (124, {"failure": "timeout"}))
        self.assertNotIn("box's end", self.said)

    def test_every_box_s_entrypoint_runs_its_step_under_its_deadline(self):
        from fsla_devtools.graph import worker as one

        script = gpu.prepare_script(set())
        self.assertIn(f"cat > {boxes.DEADLINE_BIN} <<'FSLA_EOF'", script)
        self.assertIn(f"$(cat {boxes.END_FILE} 2>/dev/null || true)", script)
        #: the one entrypoint, in the layer the recipe writes, runs its step under the box's end
        action = one._action()
        end = boxes.box_end(f"{one.LAYER}/bin/fsla-deadline")
        self.assertIn(end, action)
        self.assertLess(action.index(boxes.STEP_TIMEOUT), action.index(end))
        self.assertIn(f"cat > {gpu.LAYER_DIR}/bin/fsla-deadline <<'FSLA_LAYER_EOF'", script)

    def test_the_worker_takes_its_longest_step_from_the_box_s_lifetime_and_hands_the_stated_timeout_on(self):
        from fsla_devtools.graph import router as routes

        provider = {"kind": "nebius", "settings": {"minutes": 150}, "worker_port": 50161,
                    "platforms": [{"name": "h100", "properties": {"gpu_arch": "sm_90a", "gpu_slots": "1"}}],
                    "reach": {"reads": ["disk", "tier"], "writes": ["disk", "tier"], "kinds": {"tier": "local"}}}
        worker = gpu.worker_config(provider)["workers"][0]["local"]
        self.assertEqual(worker["max_action_timeout_s"], 150 * 60)
        self.assertEqual(worker["additional_environment"]["FSLA_STEP_TIMEOUT_S"], {"property": routes.TIMEOUT})
        self.assertEqual(worker["additional_environment"]["FSLA_SIDE_CHANNEL"], "side_channel_file")


class Registration(_Box):
    def test_a_provider_s_platforms_register_whatever_box_is_up(self):
        #: the router places each step and starts a box on demand: Bazel sees the need sets, never a box's state
        self.assertIsNone(gpu.read_state("nebius"))
        up = platforms.remote()
        self.assertEqual([p["name"] for p in up], ["h100", "h100_exclusive"])
        self.assertEqual(up[0]["exec_properties"]["gpu_arch"], "sm_90a")
        self.assertEqual(up[0]["exec_properties"]["gpu_image"], router.box_image())

    def test_under_a_router_of_boxes_alone_bazel_s_host_platform_keeps_its_actions_here(self):
        line = (f"build --allowed_strategies_by_exec_platform={platforms.HOST_RESOLVED}="
                f"{platforms.HOST_STRATEGIES}")
        #: the host agent's directory, the sandbox's one lock input, the test's own
        (self.root / "agent").mkdir()
        self.host(agent_dir=str(self.root / "agent"))
        lines = platforms.rc_lines(self.root / "platforms", mounts={f"host:{self.root}/agent": "test"})
        self.assertIn(line, lines)
        #: the repository's canonical name in every workspace (Bazel 9.3.1); this machine's own platform's line is the
        #: local sandbox's alone, by its canonical name (a test's spawn follows its test exec group's platform)
        self.assertEqual(platforms.HOST_RESOLVED, "@@platforms//host:host")
        self.assertEqual([x for x in lines if ":local=" in x],
                         [f"build --allowed_strategies_by_exec_platform={platforms.LOCAL_RESOLVED}=linux-sandbox"])
        #: beside BuildBuddy, the default route takes them
        key = self.root / "bb.key"
        key.write_text("dummy")
        key.chmod(0o600)
        bb = {"buildbuddy": {"key_file": str(key)}}
        self.host(executors=[{**bb, "platforms": ["host"]}, {"nebius": self.settings(), "platforms": ["h100"]}],
                  cache=[{"path": str(self.root / "tier"), "size_gb": 4},
                         {"buildbuddy": {"key_file": str(key), "providers_key_file": str(key)}}],
                  agent_dir=str(self.root / "agent"))
        self.assertNotIn(line, platforms.rc_lines(self.root / "platforms", mounts={f"host:{self.root}/agent": "test"}))

    def test_up_needs_the_state_running_and_the_tunnel_open(self):
        self.assertFalse(gpu.up({"state": "running", "tunnel": None}))
        self.assertTrue(gpu.up({"state": "running", "tunnel": os.getpid()}))
        self.assertFalse(gpu.up({"state": "stopped", "tunnel": os.getpid()}))
        #: a state read as None is no box, never the router's first provider's (a second provider's start once took
        #: the first's box for its own)
        gpu.write_state({"kind": "nebius", "state": "running", "tunnel": os.getpid(), "box": {"id": "vm"}}, "nebius")
        self.assertTrue(gpu.up())
        self.assertFalse(gpu.up(None))


class FakeProvider:
    kind, stops, cold_start_secs = "nebius", True, 320
    avoids = {"kind": "resume_stopped"}

    def __init__(self):
        self.calls = []

    def start(self, image, minutes, command=None):
        self.calls.append(("start", image, minutes))
        self.command = command
        now = time.time()
        return boxes.Box(kind="nebius", id="vm-1", name="fsla-box-x", address="203.0.113.7", created=now - 60,
                         running_since=now - 30, phases={}, start_kind="from_image")

    def status(self, box):
        return boxes.Status("RUNNING", box.address, True)

    def stop(self, box):
        self.calls.append(("stop", box.id))
        box.running_secs += 600
        box.running_since, box.address = None, None
        return boxes.Status("STOPPED", None, True)

    def resume(self, box):
        self.calls.append(("resume", box.id))
        box.address, box.running_since, box.start_kind = "203.0.113.8", time.time(), "resume_stopped"
        return box

    def destroy(self, box):
        self.calls.append(("destroy", box.id))
        box.running_since = None
        return True

    def save_image(self, box, family):
        return "image-1"

    def cost(self, running, minutes):
        return round((2.5 * running + 0.02 * minutes) / 60, 3)


class Lifecycle(_Box):
    def setUp(self):
        super().setUp()
        self.fake = FakeProvider()
        done = mock.Mock(returncode=0, stdout="", stderr="")
        for target, value in ((boxes, "provider"), (gpu, "reach"), (gpu, "ssh"), (gpu, "open_tunnel"),
                              (gpu, "registered"), (router, "ensure"), (gpu, "_arm_minder")):
            patcher = mock.patch.object(target, value)
            m = patcher.start()
            self.addCleanup(patcher.stop)
            setattr(self, value, m)
        self.provider.return_value = self.fake
        self.reach.return_value = True
        self.ssh.return_value = done
        self.open_tunnel.return_value = [os.getpid()]
        self.registered.return_value = True
        self._arm_minder.return_value = 4343

    def test_a_box_starts_for_a_workspace_whose_devtools_is_not_the_router_s_owner(self):
        """T337 (nebius-session-7, 2026-12-02): every box the placer started refused, "the router's owner (...7ac74d4a)
        is not the code it runs (...a3267c4e)": the start ran the front door's router start under the router, with the
        hand-off's mark the supervisor had inherited. A start on demand is the router's own -- the placer's child, the
        router's code -- whatever commit the workspace pins or the owner is: it starts no router, and its environment
        carries no mark."""
        from fsla_devtools.graph import front_door, placement

        doc = config.merged(self.root)
        #: the machine config names an owner that is neither this code nor the workspace's (the pin moved on)
        doc["router"]["devtools"] = "7ac74d4aba1a0918f502687bfc2f86c21fc3d237"
        config.write(doc, self.root)
        config.reload()
        stale = {router.OWNER_RUN: "a3267c4ef822772fb00c0cc4344794794192ed5a"}
        #: the placer's spawn of the start: the router's code, no mark, whatever the router's own environment held
        with mock.patch.dict(os.environ, stale), mock.patch.object(placement.subprocess, "Popen") as popen:
            placer = placement.Placer.__new__(placement.Placer)
            placer._spawn("nebius", placement._start_command("nebius", 600, None, "4193c781f633"), self.root / "s.log")
        env = popen.call_args.kwargs["env"]
        self.assertNotIn(router.OWNER_RUN, env)
        self.assertEqual(env["PYTHONPATH"], str(front_door.CHECKOUT))
        self.assertEqual(popen.call_args.args[0][1:4], ["-m", "fsla_devtools.graph.gpu", "--provider"])
        #: the start itself, under the mark and the moved owner: the box starts, and no router start runs in it
        #: (the owner's checkout is not fetched here: the router's values are read from the file by this code)
        with mock.patch.dict(os.environ, stale), mock.patch.object(config, "_router_facts", return_value=None):
            self.assertEqual(gpu.start(30, "nebius", 600, "4193c781f633"), 0)
        self.ensure.assert_not_called()
        self.assertEqual([c[0] for c in self.fake.calls], ["start"])
        self.assertTrue(gpu.up(gpu.read_state("nebius")))

    def two_boxes(self):
        """The Nebius entry running up to two boxes (`max_boxes`), the provider's starts naming vm-1, vm-2."""
        self.host(executors=[{"nebius": self.settings(max_boxes=2), "platforms": ["h100", "h100_exclusive"]}])
        ids = iter(["vm-1", "vm-2"])
        plain = self.fake.start

        def start(image, minutes, command=None):
            box = plain(image, minutes, command)
            box.id, box.name = next(ids), f"fsla-box-x-{box.id}"
            return box
        self.fake.start = start

    def test_a_provider_entry_runs_up_to_max_boxes_each_with_its_own_state_tunnels_and_minder(self):
        """T401 (Blake: the same total time on two boxes is fine): a second box of the entry is its own VM, state, worker
        API port, tunnels and minder; the first keeps the kind's name and state, so a router with one box is as before."""
        self.two_boxes()
        entries = router.providers(router.settings())
        self.assertEqual([(e["kind"], e["name"], e["scheduler"]) for e in entries],
                         [("nebius", "nebius", "NEBIUS_0"), ("nebius", "nebius-2", "NEBIUS_1")])
        self.assertEqual(len({e["worker_port"] for e in entries}), 2)
        self.assertEqual(len({e["own_port"] for e in entries}), 2)
        self.assertEqual(gpu.start(30, "nebius"), 0)
        self.assertEqual(gpu.start(30, "nebius-2"), 0)
        self.assertEqual([c[0] for c in self.fake.calls], ["start", "start"])
        first, second = gpu.read_state("nebius"), gpu.read_state("nebius-2")
        self.assertEqual((first["box"]["id"], second["box"]["id"]), ("vm-1", "vm-2"))
        self.assertEqual((first["kind"], second["kind"]), ("nebius", "nebius"))
        self.assertEqual(gpu.state_path("nebius-2"), router.state_dir() / "gpu" / "nebius-2.json")
        self.assertTrue(gpu.up(first) and gpu.up(second))
        self.assertEqual([c.args[0] for c in self._arm_minder.call_args_list], ["nebius", "nebius-2"])
        #: each box's tunnels dial its own scheduler's worker port
        self.assertEqual([c.args[2]["worker_port"] for c in self.open_tunnel.call_args_list],
                         [e["worker_port"] for e in entries])
        self.assertEqual([c.args[3] for c in self.open_tunnel.call_args_list], ["nebius", "nebius-2"])
        #: a start of a box that is up again names no new box
        self.assertEqual(gpu.start(30, "nebius-2"), 0)
        self.assertEqual([c[0] for c in self.fake.calls], ["start", "start"])
        #: the router's log lists each, under the one provider
        self.assertEqual(sorted(b["box"] for b in boxlog.current(boxlog.read())), ["vm-1", "vm-2"])

    def test_each_box_is_stopped_by_its_own_minder_at_its_own_idle_hold(self):
        self.two_boxes()
        self.assertEqual(gpu.start(30, "nebius"), 0)
        self.assertEqual(gpu.start(30, "nebius-2"), 0)
        now = int(time.time())
        self.ssh.return_value = mock.Mock(returncode=0, stdout=f"{now - 1000} 150\n{now - 1000}\n\n{now}\n", stderr="")
        clock = iter(range(now, now + 10**6, 400))
        with mock.patch.object(gpu.time, "sleep"), mock.patch.object(gpu.time, "time", lambda: next(clock)), \
                mock.patch.object(gpu, "close_tunnel"):
            self.assertEqual(gpu.mind("nebius-2"), 0)
        #: THE SCALER'S DOWN (T415): the extra box, its idle hold ended, is destroyed, never stopped; the first is not
        self.assertIn(("destroy", "vm-2"), self.fake.calls)
        self.assertNotIn(("stop", "vm-2"), self.fake.calls)
        self.assertNotIn(("destroy", "vm-1"), self.fake.calls)
        self.assertEqual((gpu.read_state("nebius-2"), gpu.read_state("nebius")["state"]), (None, "running"))
        #: the first box, now the provider's last, is stopped at its hold, its session booked beside the second's
        with mock.patch.object(gpu.time, "sleep"), mock.patch.object(gpu.time, "time", lambda: next(clock)), \
                mock.patch.object(gpu, "close_tunnel"):
            self.assertEqual(gpu.mind("nebius"), 0)
        self.assertIn(("stop", "vm-1"), self.fake.calls)
        self.assertNotIn(("destroy", "vm-1"), self.fake.calls)
        self.assertEqual(gpu.read_state("nebius")["state"], "stopped")
        self.assertEqual(len(json.loads(self.book.read_text())["sessions"]), 1)

    def test_a_box_is_its_router_s_and_one_an_older_devtools_recorded_refuses_a_start(self):
        """A BOX IS ITS ROUTER'S (T52): its state in the router's state directory, so a router of another build cache
        (a session's private one, whose `gpu/` may link to the machine's) never sees it; a state where an older devtools
        kept it refuses a start of its kind, never adopted, never lost."""
        self.assertEqual(gpu.state_path("nebius"), router.state_dir() / "gpu" / "nebius.json")
        self.assertEqual(gpu.state_path("nebius").parent.parent, self.root / "cache" / "router")
        legacy = gpu.legacy_path("nebius")
        self.assertEqual(legacy, self.root / "cache" / "gpu" / "nebius.json")
        legacy.parent.mkdir(parents=True)
        legacy.write_text(json.dumps({"kind": "nebius", "state": "running", "box": {"id": "vm-old"}}))
        self.assertIsNone(gpu.read_state("nebius"))
        with self.assertRaises(SystemExit) as refused:
            gpu.start(30)
        self.assertIn("where an older fsla-devtools kept", str(refused.exception))
        self.assertEqual(self.fake.calls, [])
        legacy.unlink()
        self.assertEqual(gpu.start(30), 0)
        self.assertTrue(gpu.state_path("nebius").is_file())

    def test_a_box_that_ended_itself_is_booked_and_a_start_makes_a_new_one(self):
        """GPU session 4: a Modal sandbox that ended itself stayed `running` in its state, and the next start on
        demand failed on it ('GONE, not running'), which faulted the provider for ten minutes. Its two reads agreeing
        it is gone, its session is booked and its state cleared -- by the start, and by the minder of a box that ends
        itself -- and the start makes a new box."""
        self.assertEqual(gpu.start(30), 0)
        self.fake.status = lambda box: boxes.Status("GONE", None, True)
        #: its tunnel closed with it
        with mock.patch.object(gpu, "close_tunnel"), mock.patch.object(gpu, "up", return_value=False):
            self.assertEqual(gpu.start(30), 0)
        self.assertEqual([c[0] for c in self.fake.calls], ["start", "start"])
        session = json.loads(self.book.read_text())["sessions"][-1]
        self.assertEqual((session["vm"], session["gone"]), ("vm-1", True))
        self.assertEqual(gpu.read_state()["state"], "running")
        #: the minder's settle: booked once, the state cleared; one read that does not agree settles nothing
        before = len(json.loads(self.book.read_text())["sessions"])
        self.fake.status = lambda box: boxes.Status("GONE", None, False)
        self.assertFalse(gpu.settle_gone("nebius", self.fake, gpu._served("nebius")[1], "vm-1"))
        self.fake.status = lambda box: boxes.Status("GONE", None, True)
        with mock.patch.object(gpu, "close_tunnel"):
            self.assertTrue(gpu.settle_gone("nebius", self.fake, gpu._served("nebius")[1], "vm-1"))
        self.assertIsNone(gpu.read_state())
        self.assertEqual(len(json.loads(self.book.read_text())["sessions"]), before + 1)

    def test_start_stop_resume_destroy_books_the_session(self):
        self.assertEqual(gpu.start(30), 0)
        state = gpu.read_state()
        self.assertEqual((state["state"], state["box"]["id"], state["tunnel"]), ("running", "vm-1", os.getpid()))
        self.assertEqual(self.fake.calls[0], ("start", "fsla-box", 30))
        self.assertTrue(gpu.up())
        #: the box's own backstop at the cap and its end, which its steps are killed before (boxes.END_FILE: its
        #: creation plus its minutes, the end the placer fits within), its own idle guard's hold (the provider's
        #: declared cold start, none booked yet), then its worker's config over ssh
        commands = [c.args[2] for c in self.ssh.call_args_list]
        end = int(state["box"]["created"] + 30 * 60)
        self.assertIn(f"shutdown -h +30 >/dev/null 2>&1 || true; mkdir -p /etc/fsla-box && echo {end} > {boxes.END_FILE}",
                      commands)
        self.assertIn(f"mkdir -p /etc/fsla-box && echo 320 > {boxes.HOLD_FILE}", commands)
        self.assertTrue(any(gpu.BOX_CONFIG in c for c in commands))
        with mock.patch.object(gpu, "close_tunnel"):
            self.assertEqual(gpu.stop(), 0)
        self.assertEqual(gpu.read_state()["state"], "stopped")
        self.assertEqual(gpu.start(30), 0)
        self.assertIn(("resume", "vm-1"), self.fake.calls)
        #: a second reach keeps the first one's time, the later one numbered
        self.assertIn("reached 2", gpu.read_state()["box"]["phases"])
        self.assertEqual(gpu.read_state()["box"]["address"], "203.0.113.8")
        with mock.patch.object(gpu, "close_tunnel"):
            self.assertEqual(gpu.destroy(), 0)
        self.assertIsNone(gpu.read_state())
        session = json.loads(self.book.read_text())["sessions"][-1]
        self.assertEqual(session["vm"], "vm-1")
        self.assertTrue(session["gone"])
        self.assertGreater(session["running_minutes"], 9.9)

    def test_a_cold_start_warms_the_box_s_store_before_its_worker_and_a_reused_worker_warms_nothing(self):
        from fsla_devtools.graph import warmup

        folder = warmup.folder()
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "ws.json").write_text(json.dumps({"workspace": "/ws", "locks": "x", "archives": [
            {"sha256": "ab" * 32, "urls": ["https://x/a.whl"], "kind": "zip", "name": "a"}]}))
        reply = json.dumps({"archives": 1, "skipped": 0, "fetched": 1, "failed": 0, "fetched_bytes": 5})

        def ssh(settings, address, command, *rest, **kw):
            return mock.Mock(returncode=0, stdout=reply + "\n" if command == "bash -s" else "", stderr="")

        self.ssh.side_effect = ssh
        self.assertEqual(gpu.start(30), 0)
        commands = [c.args[2] for c in self.ssh.call_args_list]
        warmed = commands.index("bash -s")
        worker = next(i for i, c in enumerate(commands) if gpu.BOX_CONFIG in c)
        #: the store loads what is on the box's disk at the worker's start: the warm-up comes first
        self.assertLess(warmed, worker)
        #: NO PAGE-CACHE READ (T404): the box's disk is the ceiling a read of the whole CAS would share with the staging
        self.assertFalse([c for c in commands if "xargs" in c and "cat >/dev/null" in c])
        self.assertIn("warm_store.py", self.ssh.call_args_list[warmed].kwargs["stdin"])
        start = gpu.read_state()["start"]
        self.assertEqual(start["warm"]["fetched"], 1)
        self.assertGreaterEqual(start["warm"]["ended"], start["warm"]["began"])
        #: a live worker whose tunnel is reopened is no cold start: nothing is warmed
        state = gpu.read_state()
        state["tunnel"] = None
        gpu.write_state(state)
        before = len(self.ssh.call_args_list)
        self.assertEqual(gpu.start(30), 0)
        self.assertNotIn("bash -s", [c.args[2] for c in self.ssh.call_args_list[before:]])

    def test_the_start_reads_the_box_s_host_agent_s_offer_which_the_placer_reads_for_a_clock_step(self):
        from fsla_devtools import agent

        offered = json.dumps({"ok": True, "protocol": 1, "root": True, "offers": ["gpu_lock", "lock_clock"],
                              "clock": {"backend": "nvidia-smi", "card": "NVIDIA H100 80GB HBM3", "default_mhz": 1980}})

        def ssh(settings, address, command, *rest, **kw):
            return mock.Mock(returncode=0, stdout=offered + "\n" if command.startswith(f"{agent.INSTALLED} offers")
                             else "", stderr="")

        self.ssh.side_effect = ssh
        self.assertEqual(gpu.start(30), 0)
        #: the offer the router's placer reads before it places a step that locks the clock here (test_placement, Clock)
        self.assertEqual(gpu.read_state()["agent"]["offers"], ["gpu_lock", "lock_clock"])
        offered = ""
        with mock.patch.object(gpu, "close_tunnel"):
            self.assertEqual(gpu.stop(), 0)
        self.assertEqual(gpu.start(30), 0)
        #: no agent answering on the box: no offer, so no clock step is placed on it
        self.assertIsNone(gpu.read_state()["agent"])

    def test_the_minder_records_the_cold_start_and_stops_the_box_after_its_hold(self):
        self.assertEqual(gpu.start(30), 0)
        self._arm_minder.assert_called_once_with("nebius")
        state = gpu.read_state()
        self.assertEqual((state["start"]["kind"], state["cold"]), ("from_image", None))
        state["start"]["asked"] = state["registered_at"] - 75
        gpu.write_state(state)
        now = int(time.time())
        #: the first action staged 150 s and began; nothing ran since, past the 320 s hold the book holds (no samples)
        self.ssh.return_value = mock.Mock(returncode=0, stdout=f"{now - 1000} 150\n{now - 1000}\n\n{now}\n", stderr="")
        clock = iter(range(now, now + 10**6, 400))
        with mock.patch.object(gpu.time, "sleep"), mock.patch.object(gpu.time, "time", lambda: next(clock)), \
                mock.patch.object(gpu, "close_tunnel"):
            self.assertEqual(gpu.mind(), 0)
        self.assertIn(("stop", "vm-1"), self.fake.calls)
        state = gpu.read_state()
        self.assertEqual(state["state"], "stopped")
        self.assertEqual([(c["kind"], c["secs"], c["new_environment"]) for c in state["cold_starts"]],
                         [("from_image", 225.0, False)])
        self.assertGreater(state["idle_secs"], 0)
        #: the session books its cold starts and its idle time, and the hold reads them from there
        with mock.patch.object(gpu, "close_tunnel"):
            self.assertEqual(gpu.destroy(), 0)
        session = json.loads(self.book.read_text())["sessions"][-1]
        self.assertEqual(session["cold_starts"][0]["secs"], 225.0)
        self.assertIn("idle_minutes", session)
        self.assertEqual([c["secs"] for c in boxes.Book(self.book).samples()], [225.0])

    def test_a_resume_is_its_own_kind_and_a_reused_worker_records_nothing(self):
        self.assertEqual(gpu.start(30), 0)
        with mock.patch.object(gpu, "close_tunnel"):
            gpu.stop()
        self.assertEqual(gpu.start(30), 0)
        self.assertEqual(gpu.read_state()["start"]["kind"], "resume_stopped")
        #: a live box whose tunnel dropped: the same worker, no new cold start
        state = gpu.read_state()
        state["cold"], state["tunnel"] = 99.0, None
        gpu.write_state(state)
        before = gpu.read_state()["registered_at"]
        self.assertEqual(gpu.start(30), 0)
        self.assertEqual(gpu.read_state()["registered_at"], before)

    def test_the_minder_leaves_a_busy_box_running_and_ends_with_it(self):
        self.assertEqual(gpu.start(30), 0)
        now = int(time.time())
        busy = mock.Mock(returncode=0, stdout=f"\n{now - 5000}\nop-1\n{now}\n", stderr="")
        replies = iter([busy, busy])

        def ssh(*a, **k):
            try:
                return next(replies)
            except StopIteration:
                state = gpu.read_state()
                state["state"] = "stopped"
                gpu.write_state(state)
                return busy
        self.ssh.side_effect = ssh
        with mock.patch.object(gpu.time, "sleep"):
            self.assertEqual(gpu.mind(), 0)
        self.assertNotIn(("stop", "vm-1"), self.fake.calls)
        self.assertNotIn("cold_starts", gpu.read_state())

    def test_a_box_its_own_guard_powered_off_is_resumed_not_refused(self):
        self.assertEqual(gpu.start(30), 0)
        state = gpu.read_state()
        state["tunnel"] = None
        gpu.write_state(state)
        with mock.patch.object(self.fake, "status", lambda box: boxes.Status("STOPPED", None, True)), \
                redirect_stderr(io.StringIO()) as said:
            self.assertEqual(gpu.start(30), 0)
        self.assertIn(("resume", "vm-1"), self.fake.calls)
        self.assertIn("stopped itself", said.getvalue())
        self.assertEqual(gpu.read_state()["start"]["kind"], "resume_stopped")

    def test_a_box_preempted_while_it_is_reached_is_stopped_in_the_state_and_nothing_is_destroyed(self):
        """2026-12-02: a spot box was preempted four minutes after its resume; the start's ssh loop ran against the
        stopped box and ended `took no ssh key: destroy ends it`, the state still running."""
        self.reach.return_value = False
        with mock.patch.object(self.fake, "status", lambda box: boxes.Status("STOPPED", None, True)), \
                self.assertRaises(SystemExit) as raised:
            gpu.start(30)
        self.assertIn("preempted", str(raised.exception))
        self.assertNotIn("destroy", str(raised.exception))
        self.assertNotIn(("destroy", "vm-1"), self.fake.calls)
        self.assertEqual(gpu.read_state()["state"], "stopped")
        #: the ssh loop is told to end when the provider says stopped
        ended = self.reach.call_args.kwargs["ended"]
        with mock.patch.object(self.fake, "status", lambda box: boxes.Status("STOPPED", None, True)):
            self.assertTrue(ended())
        self.assertFalse(ended())
        #: a box still running that took no key keeps the old refusal
        with self.assertRaises(SystemExit) as refused:
            gpu.start(30)
        self.assertIn("took no ssh key", str(refused.exception))

    def test_a_preemption_under_a_resume_is_resumed_again_at_once(self):
        """T373: a preemption is no fault: the start retries its resume at once and succeeds"""
        state = {"kind": "nebius", "state": "stopped", "tunnel": None,
                 "box": boxes.Box(kind="nebius", id="vm-1", name="n", created=time.time() - 600).to_json()}
        gpu.write_state(state)
        real, tries = self.fake.resume, []

        def resume(box):
            tries.append(box.id)
            if len(tries) == 1:
                raise boxes.Preempted("box vm-1 did not start: STOPPED (preempted)", box)
            return real(box)

        with mock.patch.object(self.fake, "resume", resume), redirect_stderr(io.StringIO()) as said:
            self.assertEqual(gpu.start(30), 0)
        self.assertEqual(tries, ["vm-1", "vm-1"])
        self.assertIn("resuming it at once", said.getvalue())
        self.assertEqual(gpu.read_state()["state"], "running")

    def test_a_resume_refused_for_capacity_starts_a_new_box_and_ends_the_old(self):
        state = {"kind": "nebius", "state": "stopped", "tunnel": None,
                 "box": boxes.Box(kind="nebius", id="old-1", name="n", created=time.time() - 600).to_json()}
        gpu.write_state(state)

        def resume(box):
            raise boxes.Preempted("not resumed: capacity", box, capacity=True)

        with mock.patch.object(self.fake, "resume", resume), redirect_stderr(io.StringIO()):
            self.assertEqual(gpu.start(30), 0)
        self.assertIn(("start", "fsla-box", 30), self.fake.calls)
        self.assertIn(("destroy", "old-1"), self.fake.calls)
        self.assertEqual(gpu.read_state()["box"]["id"], "vm-1")

    def test_a_preemption_past_its_retries_exits_the_preempted_status_not_a_fault(self):
        state = {"kind": "nebius", "state": "stopped", "tunnel": None,
                 "box": boxes.Box(kind="nebius", id="vm-1", name="n", created=time.time() - 600).to_json()}
        gpu.write_state(state)

        def resume(box):
            raise boxes.Preempted("preempted again", box)

        with mock.patch.object(self.fake, "resume", resume), redirect_stderr(io.StringIO()):
            self.assertEqual(gpu.main(["start", "--minutes", "30"]), boxes.PREEMPTED_EXIT)
        self.assertEqual(gpu.read_state()["state"], "stopped")

    def test_a_start_on_demand_is_bounded_by_its_step_and_hold_never_its_whole_cap(self):
        book = boxes.Book(self.book)
        #: by hand: the cap and its margin; for one step: the cold start (320 s declared), the step, the hold (320 s)
        #: and the guard's margin, never past the cap
        self.assertEqual(gpu.worst_minutes(self.fake, {}, book, 600, None), 605)
        self.assertAlmostEqual(gpu.worst_minutes(self.fake, {}, book, 600, 300),
                               (320 + 300 + 320 + boxes.IDLE_MARGIN_SECS) / 60)
        self.assertEqual(gpu.worst_minutes(self.fake, {}, book, 10, 3600), 15)
        #: a 12-hour cap past a $1 ceiling: a start by hand is refused, one for a short step is not
        self.book.write_text(json.dumps({"ceiling": 1.0, "sessions": []}))
        with self.assertRaises(SystemExit):
            gpu.start(720)
        self.assertEqual(gpu.start(720, for_secs=60), 0)

    def test_the_minder_writes_its_hold_to_the_box_s_own_guard(self):
        self.assertEqual(gpu.start(30), 0)
        now = int(time.time())
        busy = mock.Mock(returncode=0, stdout=f"\n{now - 5}\nop-1\n{now}\n", stderr="")
        replies = iter([busy])

        def ssh(settings, address, command, *rest, **kw):
            if "fsla-box/first-action" in command:
                try:
                    return next(replies)
                except StopIteration:
                    state = gpu.read_state()
                    state["state"] = "stopped"
                    gpu.write_state(state)
            return busy
        self.ssh.side_effect = ssh
        self.ssh.reset_mock()
        with mock.patch.object(gpu.time, "sleep"):
            self.assertEqual(gpu.mind(), 0)
        commands = [c.args[2] for c in self.ssh.call_args_list]
        self.assertIn(f"mkdir -p /etc/fsla-box && echo 320 > {boxes.HOLD_FILE}", commands)

    def test_a_start_names_its_command_not_a_task_and_is_logged_in_the_routers_log(self):
        self.assertEqual(gpu.start(30, command="Abc123", pid=77), 0)
        self.assertEqual((gpu.read_state()["command"], self.fake.command), ("Abc123", "Abc123"))
        self.assertEqual(boxes.box_name("nebius", "20261129-101500", "Abc123"), "fsla-box-nebius-20261129-101500-abc123")
        self.assertEqual(boxes.box_name("modal", "20261129-101500"), "fsla-box-modal-20261129-101500-hand")
        found = boxlog.current(boxlog.read(), time.time())
        self.assertEqual([(b["provider"], b["box"], b["command"], b["pid"]) for b in found],
                         [("nebius", "vm-1", "Abc123", 77)])
        self.assertEqual(found[0]["state"], "busy" if found[0]["state"] != "starting" else "starting")

    def test_the_log_folds_to_the_boxes_up_with_their_idle_time_and_a_hold_asked_by_a_command(self):
        t = 1000.0
        records = [
            {"t": t, "op": "box", "event": "start", "provider": "nebius", "box": "a", "name": "n-a", "command": "c1"},
            {"t": t + 5, "op": "box", "event": "ready", "provider": "nebius", "box": "a"},
            {"t": t + 50, "op": "box", "event": "idle", "provider": "nebius", "box": "a", "since": t + 40, "hold": 60},
            {"t": t, "op": "box", "event": "start", "provider": "modal", "box": "b", "name": "n-b"},
            {"t": t + 9, "op": "box", "event": "end", "provider": "modal", "box": "b", "gone": True, "dollars": 0.1},
            {"t": t, "op": "box", "event": "start", "provider": "modal", "box": "c", "name": "n-c"},
            {"t": t + 9, "op": "box", "event": "stop", "provider": "modal", "box": "c", "dollars": 0.2},
        ]
        found = {b["box"]: b for b in boxlog.current(records, t + 100)}
        self.assertEqual(sorted(found), ["a", "c"])
        self.assertEqual((found["a"]["state"], found["a"]["idle_secs"], found["a"]["past_hold"]), ("idle", 60.0, False))
        self.assertTrue(boxlog.current(records, t + 300)[0]["past_hold"])
        self.assertEqual((found["c"]["state"], found["c"]["dollars"]), ("stopped", 0.2))

    def test_a_box_that_ended_itself_is_logged_ended_by_a_minder_whose_tunnel_closed_with_it(self):
        """T241: the sandbox's end closed its tunnel, which ended the minder before it looked for the end."""
        self.assertEqual(gpu.start(30), 0)
        self.fake.ends_idle = True
        self.fake.status = lambda box: boxes.Status("GONE", None, True)
        state = gpu.read_state()
        state["tunnel"] = None
        gpu.write_state(state)
        with mock.patch.object(gpu.time, "sleep"), mock.patch.object(gpu, "close_tunnel"), \
                mock.patch.object(gpu, "_book_session", wraps=gpu._book_session) as booked:
            self.assertEqual(gpu.mind(), 0)
        booked.assert_called_once()
        self.assertEqual(boxlog.current(boxlog.read(), time.time()), [])
        self.assertIsNone(gpu.read_state())

    def test_the_idle_time_a_box_reads_a_second_apart_is_one_idle_not_a_reset(self):
        self.assertEqual(gpu.start(30), 0)
        now = int(time.time())
        reads = iter([now - 300, now - 299, now - 300, now - 299])

        def ssh(*a, **k):
            try:
                return mock.Mock(returncode=0, stdout=f"\n{next(reads)}\n\n{now}\n", stderr="")
            except StopIteration:
                state = gpu.read_state()
                state["state"] = "stopped"
                gpu.write_state(state)
                return mock.Mock(returncode=0, stdout=f"\n{now - 300}\n\n{now}\n", stderr="")
        self.ssh.side_effect = ssh
        with mock.patch.object(gpu.time, "sleep"):
            self.assertEqual(gpu.mind(), 0)
        idle = [r for r in boxlog.read() if r["event"] == "idle"]
        self.assertEqual(len(idle), 1)

    def test_a_commands_idle_hold_replaces_the_default_the_longest_of_the_recent_asks(self):
        log = Path(self.tmp.name) / "holds.jsonl"
        now = time.time()
        rows = [{"t": now - 10, "op": "place", "box": "nebius", "idle_hold_s": 0},
                {"t": now - 5, "op": "place", "box": "nebius", "idle_hold_s": 600},
                {"t": now - 5, "op": "place", "box": "modal", "idle_hold_s": 5},
                {"t": now - 99999, "op": "place", "box": "nebius", "idle_hold_s": 9000},
                {"t": now - 1, "op": "place", "box": "nebius", "idle_hold_s": None}]
        log.write_text("".join(json.dumps(r) + "\n" for r in rows))
        watch = boxlog.HoldWatch(log)
        self.assertEqual(watch.asked("nebius", now)[0], 600)
        self.assertIsNone(watch.asked("buildbuddy", now))
        self.assertEqual(gpu.commanded(320, None), 320)
        self.assertEqual(gpu.commanded(320, (600, now)), 600)
        self.assertEqual(gpu.commanded(320, (600, now), 400), 400)
        self.assertEqual(gpu.commanded(320, (0, now)), boxlog.ZERO_HOLD_SECS)

    def test_a_step_placed_on_the_box_and_not_yet_begun_there_is_in_flight_to_its_minder(self):
        #: T404 run A: the minder stopped the box 25 s after a step was placed on it, before the step reached it
        log = Path(self.tmp.name) / "placed.jsonl"
        now = time.time()
        rows = [{"t": now - 20, "op": "place", "operation": "a", "chosen": "NEBIUS_0", "box": "nebius"},
                {"t": now - 40, "op": "place", "operation": "b", "chosen": "NEBIUS_0", "box": "nebius"},
                {"t": now - 30, "op": "done", "operation": "b", "scheduler": "NEBIUS_0", "outcome": "result"},
                {"t": now - 10, "op": "place", "operation": "c", "chosen": "NEBIUS_1", "box": "nebius"},
                {"t": now - boxlog.PLACED_SECS - 5, "op": "place", "operation": "d", "chosen": "NEBIUS_0"}]
        log.write_text("".join(json.dumps(r) + "\n" for r in rows))
        watch = boxlog.HoldWatch(log)
        #: a's place is open; b's done closed it; c is another box's; d is past PLACED_SECS (its done never came)
        self.assertEqual(watch.placed("NEBIUS_0", now), 1)
        self.assertEqual(watch.placed("NEBIUS_1", now), 1)
        #: re-placed on another box: the first box's place is the re-place's, not the first's
        with open(log, "a") as f:
            f.write(json.dumps({"t": now - 5, "op": "done", "operation": "a", "scheduler": "NEBIUS_0",
                                "outcome": "fault"}) + "\n")
            f.write(json.dumps({"t": now - 4, "op": "place", "operation": "a", "chosen": "NEBIUS_1"}) + "\n")
        self.assertEqual(watch.placed("NEBIUS_0", now), 0)
        self.assertEqual(watch.placed("NEBIUS_1", now), 2)

    def test_the_minder_keeps_a_box_up_while_a_step_placed_on_it_has_not_begun(self):
        self.assertEqual(gpu.start(30), 0)
        now = int(time.time())
        #: idle far past its hold, no action on the box: a step was placed on it and has not begun there
        self.ssh.return_value = mock.Mock(returncode=0, stdout=f"\n{now - 5000}\n\n{now}\n", stderr="")
        polls = iter([1, 1, 0])
        clock = iter(range(now, now + 10**6, 400))
        with mock.patch.object(boxlog.HoldWatch, "placed", lambda self, scheduler, now=None: next(polls)), \
                mock.patch.object(gpu.time, "sleep"), mock.patch.object(gpu.time, "time", lambda: next(clock)), \
                mock.patch.object(gpu, "close_tunnel"):
            self.assertEqual(gpu.mind(), 0)
        #: stopped only at the third look, once nothing was placed on it
        self.assertIn(("stop", "vm-1"), self.fake.calls)
        self.assertEqual(next(polls, "spent"), "spent")

    def test_a_start_past_the_ceiling_rents_nothing(self):
        self.book.write_text(json.dumps({"ceiling": 1.0, "sessions": []}))
        with self.assertRaises(SystemExit):
            gpu.start(60)
        self.assertEqual(self.fake.calls, [])

    def test_an_unprepared_image_stops_before_the_tunnel(self):
        #: a box of no recipe, or of an earlier one, holds no digest of this one
        self.ssh.side_effect = lambda s, a, command, *rest, **kw: mock.Mock(
            returncode=1 if command.startswith("test \"$(cat /etc/fsla-box/recipe") else 0, stdout="", stderr="")
        self.assertEqual(gpu.start(30), 3)
        self.open_tunnel.assert_not_called()
        #: prepared, the next start takes the same box, never a second one
        self.ssh.side_effect = None
        self.assertEqual(gpu.start(30), 0)
        self.assertEqual([c for c in self.fake.calls if c[0] == "start"], [("start", "fsla-box", 30)])
        self.assertTrue(gpu.up())

    def test_a_start_stopped_at_an_unprepared_image_owes_its_warm_up_to_the_start_after_prepare(self):
        from fsla_devtools.graph import warmup

        folder = warmup.folder()
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "ws.json").write_text(json.dumps({"workspace": "/ws", "locks": "x", "archives": [
            {"sha256": "ab" * 32, "urls": ["https://x/a.whl"], "kind": "zip", "name": "a"}]}))
        reply = json.dumps({"archives": 1, "skipped": 0, "fetched": 1, "failed": 0, "fetched_bytes": 5})
        prepared = [False]

        def ssh(settings, address, command, *rest, **kw):
            if command.startswith("test \"$(cat /etc/fsla-box/recipe"):
                return mock.Mock(returncode=0 if prepared[0] else 1, stdout="", stderr="")
            return mock.Mock(returncode=0, stdout=reply + "\n" if command == "bash -s" else "", stderr="")

        self.ssh.side_effect = ssh
        self.assertEqual(gpu.start(30), 3)
        self.assertNotIn("bash -s", [c.args[2] for c in self.ssh.call_args_list])
        prepared[0] = True
        self.assertEqual(gpu.start(30), 0)
        commands = [c.args[2] for c in self.ssh.call_args_list]
        #: the box is the same one (no second start), and its store is warmed before its worker
        self.assertEqual([c for c in self.fake.calls if c[0] == "start"], [("start", "fsla-box", 30)])
        self.assertLess(commands.index("bash -s"), next(i for i, c in enumerate(commands) if gpu.BOX_CONFIG in c))
        start = gpu.read_state()["start"]
        self.assertEqual((start["warm"]["fetched"], start["kind"]), (1, "fresh"))
        self.assertNotIn("warm_owed", start)

    def test_a_failed_worker_start_says_the_exit_code_the_step_and_both_streams(self):
        #: T429: an empty stderr made "the worker did not start on the box: " all it said
        said = gpu._worker_failed(mock.Mock(returncode=1, stdout="", stderr=""))
        self.assertIn("ssh exit 1", said)
        self.assertIn("stderr: (empty); stdout: (empty)", said)
        said = gpu._worker_failed(mock.Mock(returncode=255, stdout="out", stderr="x" * 900))
        self.assertIn("ssh exit 255 at the ssh connection", said)
        self.assertIn("stdout: out", said)
        self.assertLess(len(said), 1100)
        self.assertIn("key place", gpu._worker_failed(mock.Mock(returncode=9, stdout=None, stderr="no tmpfs")))

    def test_a_worker_that_does_not_start_leaves_no_tunnel_so_the_box_is_never_warm(self):
        #: 2026-11-29, live: a start whose worker failed left its tunnel open, and the router counted the box warm
        tunnel = subprocess.Popen(["sleep", "60"])
        self.addCleanup(tunnel.kill)
        self.open_tunnel.return_value = [tunnel.pid]
        with mock.patch.object(gpu, "_worker_up", side_effect=SystemExit("the worker did not start on the box")), \
                self.assertRaises(SystemExit):
            gpu.start(30)
        self.assertEqual(tunnel.wait(timeout=10), -15)
        self.assertIsNone(gpu.read_state()["tunnel"])
        self.assertFalse(gpu.up())


class Tunnels(unittest.TestCase):
    """The tunnels a start opens: one sshd closed at once is opened again (sshd's MaxStartups drops connections that
    arrive together: 2026-11-29, 2 of 16 to a Modal sandbox)."""

    def opened(self, closes: dict[int, int]) -> tuple[list[int], list[int]]:
        """`closes`: the box ports whose ssh exits at once, and how many times. Returns the pids and each port's
        opens."""
        opens: list[int] = []

        class Ssh:
            count = 0

            def __init__(self, argv, **kw):
                port = int(argv[argv.index("-R") + 1].split(":")[0])
                opens.append(port)
                Ssh.count += 1
                self.pid = 10_000 + Ssh.count
                self.code = 255 if opens.count(port) <= closes.get(port, 0) else None

            def poll(self):
                return self.code

            @property
            def returncode(self):
                return self.code

            def terminate(self):
                self.code = -15

        entry = {"worker_port": 50961}
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(gpu, "state_path", return_value=Path(tmp) / "m.json"), \
                mock.patch.object(gpu.subprocess, "Popen", Ssh), mock.patch.object(gpu.time, "sleep"):
            return gpu.open_tunnel({"ssh_key": "/k"}, "203.0.113.9:2222", entry, "modal"), opens

    def test_a_tunnel_closed_at_once_is_opened_again(self):
        pids, opens = self.opened({gpu.TUNNEL_PORT_BASE + 3: 1, gpu.TUNNEL_PORT_BASE + 7: 2})
        self.assertEqual(len(pids), gpu.TUNNELS)
        self.assertEqual(opens.count(gpu.TUNNEL_PORT_BASE + 3), 2)
        self.assertEqual(opens.count(gpu.TUNNEL_PORT_BASE + 7), 3)
        self.assertEqual(opens.count(50961), 1)

    def test_a_tunnel_that_keeps_closing_fails_the_start(self):
        with self.assertRaises(SystemExit) as raised:
            self.opened({gpu.TUNNEL_PORT_BASE + 1: gpu.TUNNEL_TRIES})
        self.assertIn(f"1 of the {gpu.TUNNELS} tunnels", str(raised.exception))


#: the provider's CLI, faked: its replies read from a script directory's state, every call appended to calls.txt
FAKE_CLI = r'''#!/usr/bin/env python3
import json, sys
from contextlib import redirect_stderr
from pathlib import Path
here = Path(__file__).parent
state = json.loads((here / "state.json").read_text())
args = sys.argv[3:]
with open(here / "calls.txt", "a") as f:
    f.write(" ".join(args) + "\n")
kind, verb = args[1], args[2]
items = state.setdefault(kind, {})
def rid():
    return args[args.index("--id") + 1]
if verb == "get":
    if rid() not in items:
        print("rpc error: code = NotFound", file=sys.stderr); sys.exit(1)
    print(json.dumps(items[rid()]))
elif verb == "list":
    if state.get("listing_fails"):
        sys.exit(1)
    print(json.dumps({"items": list(items.values())}))
elif verb == "delete":
    state["deletes"] = state.get("deletes", 0) + 1
    if state["deletes"] > state.get("deletes_before_gone", 0):
        items.pop(rid(), None)
elif verb == "create" and kind == "image":
    name = args[args.index("--name") + 1]
    n = len(state.get("image", {})) + state.get("images_made", 0) + 1
    state["images_made"] = state.get("images_made", 0) + 1
    ident = f"img-{n}"
    items[ident] = {"metadata": {"id": ident, "name": name, "created_at": f"2026-11-29T12:00:{n:02d}Z"},
                    "spec": {"image_family": args[args.index("--image-family") + 1]}}
    print(json.dumps(items[ident]))
elif verb == "stop":
    items[rid()]["status"]["state"] = "STOPPED"
elif verb == "start":
    if state.get("start_exit"):
        print("Error: operation failed [code=10]: operation was aborted due to vm preemption caused by service error: "
              "Resource conflict ResourceConflict: instance was preempted" if state["start_exit"] == 62 else
              "Error: internal", file=sys.stderr)
        (here / "state.json").write_text(json.dumps(state))
        sys.exit(state["start_exit"])
    items[rid()]["status"]["state"] = "RUNNING"
elif verb == "create":
    name = args[args.index("--name") + 1]
    items["vm-9"] = {"metadata": {"id": "vm-9", "name": name}, "status": {"state": "RUNNING",
                     "network_interfaces": [{"public_ip_address": {"address": "198.51.100.4/32"}}]}}
    state.setdefault("disk", {})["disk-9"] = {"metadata": {"id": "disk-9", "name": name + "-boot"}}
    print(json.dumps(items["vm-9"]))
(here / "state.json").write_text(json.dumps(state))
'''


class NebiusCli(_Box):
    def setUp(self):
        super().setUp()
        self.dir = self.root / "cli"
        self.dir.mkdir()
        (self.dir / "nebius").write_text(FAKE_CLI)
        (self.dir / "nebius").chmod(0o755)
        self.state({})
        self.nebius = box_nebius.Nebius(boxes.filled(box_nebius.SETTINGS, self.settings(cli=str(self.dir / "nebius"))))
        patcher = mock.patch.object(box_nebius.time, "sleep")
        patcher.start()
        self.addCleanup(patcher.stop)

    def state(self, value: dict) -> None:
        (self.dir / "state.json").write_text(json.dumps(value))

    def test_gone_needs_not_found_and_a_listing_that_lacks_it(self):
        self.state({"instance": {}, "listing_fails": True})
        self.assertFalse(self.nebius.absent("instance", "vm-1"))
        self.state({"instance": {}})
        self.assertTrue(self.nebius.absent("instance", "vm-1"))
        self.state({"instance": {"vm-1": {"metadata": {"id": "vm-1"}}}})
        self.assertFalse(self.nebius.absent("instance", "vm-1"))

    def test_start_arms_the_watchdog_and_destroy_repeats_until_both_reads_agree(self):
        with mock.patch.object(box_nebius, "arm_watchdog", return_value=4242) as dog:
            box = self.nebius.start("fsla-box", 20)
        self.assertEqual((box.id, box.address), ("vm-9", "198.51.100.4"))
        self.assertEqual(dog.call_args.args[1], 25 * 60)
        self.assertIn("compute instance delete --id vm-9", dog.call_args.args[0])
        calls = (self.dir / "calls.txt").read_text()
        self.assertIn("--spot-pricing-policy-id policy-1", calls)
        self.assertIn("--recovery-policy FAIL", calls)
        state = json.loads((self.dir / "state.json").read_text())
        state["deletes_before_gone"] = 1
        self.state(state)
        self.assertTrue(self.nebius.destroy(box))
        final = json.loads((self.dir / "state.json").read_text())
        self.assertEqual((final["instance"], final["disk"]), ({}, {}))
        log = [json.loads(line) for line in (self.root / "api.log").read_text().splitlines()]
        self.assertTrue(all("args" in e and "exit" in e for e in log))

    def test_a_resume_preempted_during_its_start_says_so(self):
        """2026-12-02: the start CLI exited 62 (`operation was aborted due to vm preemption`) and the router said only
        `did not start: STOPPED`."""
        with mock.patch.object(box_nebius, "arm_watchdog", return_value=4242):
            box = self.nebius.start("fsla-box", 20)
        self.nebius.stop(box)
        state = json.loads((self.dir / "state.json").read_text())
        state["start_exit"] = 62
        self.state(state)
        with self.assertRaises(SystemExit) as raised:
            self.nebius.resume(box)
        said = str(raised.exception)
        self.assertIn("did not start: STOPPED", said)
        self.assertIsInstance(raised.exception, boxes.Preempted)
        self.assertIn("Nebius preempted it during the start, exit 62", said)
        self.assertIn("a later start resumes it", said)
        state["start_exit"] = 1
        self.state(state)
        with self.assertRaises(SystemExit) as other:
            self.nebius.resume(box)
        self.assertIn("the start's CLI call failed, exit 1", str(other.exception))
        state.pop("start_exit")
        self.state(state)
        self.assertEqual(self.nebius.resume(box).address, "198.51.100.4")

    def test_a_resume_refused_for_capacity_is_told_from_a_preemption_and_a_fault(self):
        refused = box_nebius.Nebius.refused_for_capacity
        self.assertTrue(refused(1, "", "ResourceExhausted: no capacity for the preset"))
        self.assertFalse(refused(62, "", "operation was aborted due to vm preemption: capacity"))
        self.assertFalse(refused(1, "", "permission denied"))
        self.assertFalse(refused(0, "", "capacity"))

    def test_a_saved_image_is_labelled_by_its_recipe_and_its_family_keeps_the_last_two(self):
        #: amendment 8: the box image is a cached build output, labelled by the recipe's digest, its last two kept
        self.state({"instance": {}, "image": {
            "img-a": {"metadata": {"id": "img-a", "name": "fsla-box-old", "created_at": "2026-11-28T00:00:00Z"},
                      "spec": {"image_family": "fsla-box"}},
            "img-b": {"metadata": {"id": "img-b", "name": "fsla-box-older", "created_at": "2026-11-27T00:00:00Z"},
                      "spec": {"image_family": "fsla-box"}},
            "img-x": {"metadata": {"id": "img-x", "name": "other-1", "created_at": "2026-11-01T00:00:00Z"},
                      "spec": {"image_family": "other"}}}})
        with mock.patch.object(box_nebius, "arm_watchdog", return_value=4242):
            box = self.nebius.start("fsla-box", 20)
        made = self.nebius.save_image(box, "fsla-box", "ab12" * 16)
        calls = (self.dir / "calls.txt").read_text()
        self.assertIn(f"--name fsla-box-rab12ab12ab12-{box.name} --image-family fsla-box", calls)
        self.assertIn("compute instance stop --id vm-9", calls)
        self.assertEqual(self.nebius.prune_images("fsla-box"), ["img-b"])
        left = json.loads((self.dir / "state.json").read_text())["image"]
        self.assertEqual(sorted(left), sorted([made, "img-a", "img-x"]))

    def test_the_cost_counts_running_minutes_at_the_spot_price_read_and_every_minute_s_disk(self):
        #: no price read: the cap stands in; once `price` has read the spot price, the cost is actual dollars
        self.assertEqual(self.nebius.cost(60, 120), round((2.5 * 60 + 0.02 * 120) / 60, 3))
        self.nebius.spot = 1.25
        self.assertEqual(self.nebius.cost(60, 120), round((1.25 * 60 + 0.02 * 120) / 60, 3))
        self.assertEqual(self.nebius.capped(60, 120), round((2.5 * 60 + 0.02 * 120) / 60, 3))

    def test_the_price_read_is_the_spot_price_under_the_cap_and_prices_the_cost(self):
        reply = {"items": [{"compute_instance": {"platform": "gpu-h100-sxm"}, "price": {"value": "1.25"}},
                           {"compute_instance": {"platform": "gpu-h100-sxm"}, "price": {"value": "3.10"}}]}
        with mock.patch.object(self.nebius, "cli", return_value=(0, json.dumps(reply), "")):
            found = self.nebius.price()
        #: the highest of its regions' spot prices, capped at the policy's cap
        self.assertEqual((found.dph, self.nebius.spot, self.nebius.price_read), (2.52, 2.5, found))
        self.assertEqual(self.nebius.cost(60, 60), round(2.5 + 0.02, 3))


if __name__ == "__main__":
    unittest.main()


class Marks(unittest.TestCase):
    """What the minder reads on a box: one line a mark, whatever newline each file or command ends in (2026-11-29,
    live: the first action's file ended in a newline, the lines shifted, and a box read busy for ever)."""

    def test_the_marks_of_an_idle_box_read_idle(self):
        with tempfile.TemporaryDirectory() as tmp:
            marks, work = Path(tmp) / "marks", Path(tmp) / "work"
            marks.mkdir()
            work.mkdir()
            (marks / "first-action").write_text("1795953098 262\n")
            (marks / "last-action").write_text("")
            command = gpu.marks_command().replace(boxes.MARKS, str(marks)).replace(gpu.BOX_ROOT, tmp)
            idle = gpu.read_marks(subprocess.run(["bash", "-c", command], capture_output=True, text=True).stdout)
            self.assertFalse(idle["busy"])
            self.assertIsNotNone(idle["last"])
            self.assertEqual(idle["first"][1], 262.0)
            (work / "action-1").mkdir()
            busy = gpu.read_marks(subprocess.run(["bash", "-c", command], capture_output=True, text=True).stdout)
            self.assertTrue(busy["busy"])
            #: a box that ran nothing yet: no marks at all
            for f in marks.iterdir():
                f.unlink()
            (work / "action-1").rmdir()
            empty = gpu.read_marks(subprocess.run(["bash", "-c", command], capture_output=True, text=True).stdout)
            self.assertEqual((empty["first"], empty["last"], empty["busy"]), (None, None, False))

    def test_prepare_starts_the_box_s_own_guard_now(self):
        script = gpu.prepare_script(set())
        self.assertIn("systemctl restart fsla-box-idle.service", script)


class Poll(unittest.TestCase):
    """THE ROUTER'S POLL (fsla_devtools.graph.boxpoll): the box log reconciled with what each provider lists."""

    T = 1000.0

    def records(self):
        t = self.T
        return [{"t": t, "op": "box", "event": "start", "provider": "modal", "box": "up", "name": "n-up", "minutes": 70},
                {"t": t, "op": "box", "event": "start", "provider": "modal", "box": "lost", "name": "n-lost", "minutes": 70},
                {"t": t, "op": "box", "event": "start", "provider": "modal", "box": "old", "name": "n-old"},
                {"t": t + 5, "op": "box", "event": "end", "provider": "modal", "box": "old", "gone": True}]

    def run_poll(self, listed, strikes=None, gone=True, owned=None, settled=None):
        from fsla_devtools.graph import boxpoll

        return boxpoll.reconcile(
            self.records(), listed, self.T + 600, confirm_gone=lambda *a: gone, owned=lambda kind, box: owned == box,
            settle=lambda kind, box: settled.append(box) or True if settled is not None else True,
            estimate=lambda kind, b, now: {"minutes": 10.0, "dollars": 0.5}, strikes={} if strikes is None else strikes)

    def test_a_box_the_log_has_up_and_the_provider_no_longer_lists_is_recorded_ended(self):
        events = self.run_poll({"modal": [{"id": "up", "name": ""}, {"id": "old", "name": ""}]})
        self.assertEqual([(e["event"], e["box"], e["by"], e["gone"], e["dollars"]) for e in events],
                         [("end", "lost", "poll", True, 0.5)])

    def test_a_listing_that_did_not_answer_or_a_status_that_does_not_confirm_ends_nothing(self):
        self.assertEqual(self.run_poll({"modal": None}), [])
        self.assertEqual(self.run_poll({"modal": [{"id": "up", "name": ""}]}, gone=False), [])

    def test_the_box_this_machines_state_names_is_booked_by_its_settling_not_by_a_second_end(self):
        settled = []
        self.assertEqual(self.run_poll({"modal": [{"id": "up", "name": ""}]}, owned="lost", settled=settled), [])
        self.assertEqual(settled, ["lost"])

    def test_a_box_the_log_never_knew_is_recorded_and_flagged_at_its_second_poll_only(self):
        strikes = {}
        listed = {"modal": [{"id": "up", "name": ""}, {"id": "old", "name": ""}, {"id": "stray", "name": "s"}]}
        first = [e for e in self.run_poll(listed, strikes) if e["event"] == "start"]
        self.assertEqual(first, [])
        second = [e for e in self.run_poll(listed, strikes) if e["event"] == "start"]
        self.assertEqual([(e["box"], e["found"], e["command"]) for e in second], [("stray", True, None)])
        #: a box this machine's state names is a start's own, never found
        self.assertEqual([e for e in self.run_poll(listed, {}, owned="stray") if e["event"] == "start"], [])

    def test_a_found_box_is_up_in_the_log_and_flagged_in_its_report(self):
        records = [{"t": self.T, "op": "box", "event": "start", "provider": "modal", "box": "stray", "name": "s",
                    "command": None, "pid": None, "found": True}]
        found = boxlog.current(records, self.T + 10)
        self.assertTrue(found[0]["found"])
        out = io.StringIO()
        with mock.patch.object(boxlog, "read", return_value=records), mock.patch("sys.stdout", out):
            boxlog.report()
        self.assertIn("FOUND BY THE POLL", out.getvalue())

    def test_the_poll_writes_what_it_reconciles_to_the_log_and_a_failing_listing_is_no_empty_one(self):
        from fsla_devtools.graph import boxpoll

        class Provider:
            ends_at_cap = True

            def __init__(self, answer):
                self.answer = answer

            def listing(self):
                if isinstance(self.answer, Exception):
                    raise self.answer
                return self.answer

            def status(self, box):
                return boxes.Status("GONE", None, True)

            def cost(self, running, minutes):
                return round(minutes / 60, 3)

        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "placements.jsonl"
            lines = [{"t": time.time() - 600, "op": "box", "event": "start", "provider": "modal", "box": "lost",
                      "name": "n", "minutes": 70}]
            log.write_text("".join(json.dumps(r) + "\n" for r in lines))
            poll = boxpoll.BoxPoll(["modal"])
            with mock.patch.object(boxlog, "path", return_value=log), mock.patch.object(gpu, "read_state", return_value=None):
                poll.cache["modal"] = ({}, Provider(RuntimeError("down")))
                self.assertEqual(poll.once(), [])
                poll.cache["modal"] = ({}, Provider([]))
                events = poll.once()
                self.assertEqual([(e["box"], e["by"], e["estimated"]) for e in events], [("lost", "poll", True)])
                self.assertEqual(boxlog.current(boxlog.read(log), time.time()), [])
                self.assertEqual(poll.once(), [])

    def test_the_poll_asks_each_provider_to_reconcile_its_own_resources_and_a_failure_fails_nothing(self):
        from fsla_devtools.graph import boxpoll

        class Provider:
            def __init__(self, fails=False):
                self.asked, self.fails = 0, fails

            def listing(self):
                return []

            def reconcile(self):
                self.asked += 1
                if self.fails:
                    raise RuntimeError("down")
                return ["fsla-t1"]

        class Plain:
            def listing(self):
                return []

        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "placements.jsonl"
            log.write_text("")
            poll = boxpoll.BoxPoll(["modal", "nebius", "bad"])
            good, bad = Provider(), Provider(fails=True)
            poll.cache.update({"modal": ({}, good), "nebius": ({}, Plain()), "bad": ({}, bad)})
            with mock.patch.object(boxlog, "path", return_value=log), mock.patch.object(gpu, "read_state", return_value=None):
                self.assertEqual(poll.once(), [])
                self.assertEqual(poll.once(), [])
        self.assertEqual((good.asked, bad.asked), (2, 2))

    def test_a_stopped_extra_box_is_due_and_the_last_only_past_its_keep_and_a_running_or_unheld_never(self):
        from fsla_devtools.graph import boxpoll

        t = self.T
        records = [{"t": t, "op": "box", "event": "start", "provider": "nebius", "box": "a", "name": "n"},
                   {"t": t + 10, "op": "box", "event": "stop", "provider": "nebius", "box": "a", "dollars": 1.0}]
        listed = {"nebius": [{"id": "a", "state": "STOPPED"}, {"id": "b", "state": "STOPPED"},
                             {"id": "c", "state": "RUNNING"}, {"id": "stray", "state": "STOPPED"}],
                  "modal": None}
        holders = {"a": "nebius", "b": "nebius-2", "c": "nebius-3", "stray": None}
        seen = {}

        def run(now, keep=21600):
            return boxpoll.expired(records, listed, now, holder=lambda k, b: holders[b],
                                   extra=lambda k, n: n != "nebius", keep=lambda k: keep, seen=seen)
        #: the extra box at once; the last ("a", stopped at t+10) only after 6 hours; "c" runs, "stray" is no state's
        self.assertEqual(run(t + 100), [("nebius", "b", "nebius-2")])
        self.assertEqual(run(t + 21610), [("nebius", "b", "nebius-2")])
        self.assertEqual(run(t + 21611), [("nebius", "a", "nebius"), ("nebius", "b", "nebius-2")])
        self.assertEqual(run(t + 10 ** 6, keep=None), [("nebius", "b", "nebius-2")])
        listed["nebius"] = [{"id": "a", "state": "RUNNING"}]
        run(t + 10 ** 6)
        self.assertEqual(seen, {})

    def test_an_extra_box_is_one_another_box_was_used_more_recently_than_and_a_tie_goes_to_the_newer(self):
        from fsla_devtools.graph import router

        entries = [{"kind": "nebius", "name": n} for n in ("nebius", "nebius-2", "nebius-3")]
        stopped = {"state": "stopped", "box": {"created": 100.0}}
        states = {"nebius": {**stopped, "last_used": 500.0},
                  "nebius-2": {**stopped, "last_used": 900.0, "box": {"created": 50.0}}, "nebius-3": None}
        with mock.patch.object(router, "settings", return_value={"router": 1}), \
                mock.patch.object(router, "providers", return_value=entries), \
                mock.patch.object(gpu, "read_state", side_effect=lambda n=None: states.get(n)):
            #: the most recently used is kept (the first-created is not the keeper), the less recently used is extra
            self.assertEqual([gpu.is_extra(n) for n in ("nebius", "nebius-2")], [True, False])
            #: a tie goes to the newer box
            states["nebius"]["last_used"] = 900.0
            self.assertEqual([gpu.is_extra(n) for n in ("nebius", "nebius-2")], [False, True])
            #: a running box is in use: the stopped one is extra
            states["nebius-3"] = {"state": "running", "box": {"created": 10.0}}
            self.assertEqual([gpu.is_extra(n) for n in ("nebius", "nebius-2", "nebius-3")], [True, True, False])
            #: no recorded use: its last cold start's first step, else its worker's registration, else its creation
            cold = {"state": "stopped", "cold_starts": [{"first_step": 7.0}], "box": {"created": 1.0}}
            self.assertEqual(gpu.last_used(cold), 7.0)
            self.assertEqual(gpu.last_used({"state": "stopped", "box": {"created": 1.0}}), 1.0)

    def test_the_poll_destroys_a_stopped_extra_box_and_the_last_past_its_keep_and_a_failing_destroy_is_tried_again(self):
        from fsla_devtools.graph import boxpoll, router

        class Provider:
            def listing(self):
                return [{"id": "a", "name": "n-a", "state": "STOPPED"}, {"id": "b", "name": "n-b", "state": "STOPPED"}]

        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "placements.jsonl"
            log.write_text("")
            poll = boxpoll.BoxPoll(["nebius"])
            poll.cache["nebius"] = ({"stopped_keep_secs": 100}, Provider())
            asked = []
            poll.destroyer = lambda name, expired=None: asked.append((name, expired)) or (1 if len(asked) == 1 else 0)
            #: nebius was used more recently than nebius-2, which is the extra one
            states = {"nebius": {"box": {"id": "a"}, "last_used": 900.0}, "nebius-2": {"box": {"id": "b"}, "last_used": 100.0}}
            entries = [{"kind": "nebius", "name": "nebius"}, {"kind": "nebius", "name": "nebius-2"}]
            with mock.patch.object(boxlog, "path", return_value=log), \
                    mock.patch.object(gpu, "read_state", side_effect=lambda n=None: states.get(n)), \
                    mock.patch.object(router, "settings", return_value={"router": 1}), \
                    mock.patch.object(router, "providers", return_value=entries), \
                    mock.patch.object(boxpoll.BoxPoll, "names", return_value=["nebius", "nebius-2"]):
                poll.once(now=2000.0)
                poll.once(now=2060.0)
                #: the last box (stopped, first seen at 2000) goes only past its keep
                poll.once(now=2200.0)
        self.assertEqual([a[0] for a in asked][:2], ["nebius-2", "nebius-2"])
        self.assertEqual([a[0] for a in asked][2:], ["nebius", "nebius-2"])

    def test_destroying_an_expired_box_books_it_with_its_reason_and_spares_one_resumed_meanwhile(self):
        class Prov:
            stops = True
            ends_at_cap = False

            def __init__(self, state):
                self.state, self.destroyed = state, 0

            def status(self, box):
                return boxes.Status(self.state, None, True)

            def destroy(self, box):
                self.destroyed += 1
                return True

            def cost(self, running, minutes):
                return 1.0

        box = boxes.Box(kind="nebius", id="a", name="n-a", created=time.time() - 7200).to_json()
        state = {"state": "stopped", "box": box}
        events = []
        for seen, calls, code in (("RUNNING", 0, 1), ("STOPPED", 1, 0)):
            prov = Prov(seen)
            with mock.patch.object(gpu, "_served", return_value=("nebius", {}, [], {"name": "nebius"})), \
                    mock.patch.object(gpu, "priced_provider", return_value=prov), \
                    mock.patch.object(gpu, "read_state", return_value=dict(state)), \
                    mock.patch.object(gpu, "write_state"), mock.patch.object(gpu, "close_tunnel"), \
                    mock.patch.object(gpu, "_log_egress"), mock.patch.object(gpu, "_end"), \
                    mock.patch.object(gpu.boxes, "book") as book, \
                    mock.patch.object(boxlog, "event", side_effect=lambda *a, **k: events.append((a, k))):
                self.assertEqual(gpu.destroy("nebius", expired="stopped 99 s"), code)
                self.assertEqual(prov.destroyed, calls)
        ended = [k for a, k in events if a[0] == "end"]
        self.assertEqual([(k["by"], k["reason"]) for k in ended], [("stopped_expiry", "stopped 99 s")])
        self.assertEqual(book.return_value.record.call_args.args[0]["destroyed_for"], "stopped 99 s")

    def test_the_last_boxs_stopped_keep_defaults_to_six_hours(self):
        schema = boxes.schemas()["nebius"]
        filled = boxes.filled(schema, {k: "x" for k, v in schema.items() if v.default is None and not v.kind.endswith("?")})
        self.assertEqual(filled["stopped_keep_secs"], 21600)

    def test_a_box_started_for_a_step_with_no_command_is_named_for_the_router_not_a_hand(self):
        from fsla_devtools.graph import placement

        argv = placement._start_command("modal", 60, None)
        self.assertEqual(argv[argv.index("--command") + 1], placement.ROUTER_COMMAND)
        self.assertIn("abc", placement._start_command("modal", 60, None, "abc"))
        self.assertEqual(boxes.box_name("modal", "s", placement.ROUTER_COMMAND), "fsla-box-modal-s-router")

    def test_a_run_carries_its_command_id_as_a_build_and_a_test_do(self):
        from fsla_devtools.graph import front_door

        self.assertEqual(front_door.RUNS, ("run",))
        self.assertNotIn("run", front_door.BUILDS + front_door.TESTS)
