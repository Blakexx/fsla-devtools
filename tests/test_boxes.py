"""The GPU box (fsla_devtools.graph.boxes, box_nebius, gpu): a provider's settings are refused where malformed (the
router reads them through the provider's schema); the spend book refuses a start past its ceiling; the box's worker
config is the router's contract (`router.providers`, `router.worker_properties`): it dials the provider's server
through the tunnel for its worker API, CAS and AC, and offers each platform's properties with the routing ones; a box's
platforms register only while it is up, and under a router of boxes alone Bazel's host platform keeps its actions
here; the lifecycle through a fake provider starts, stops, resumes and destroys a box and books it; the Nebius
implementation counts a box gone only when its record and a listing agree, and the prepared image's recipe carries the
pins and the guards its platforms grant. No test rents, downloads or reaches a host: the provider's CLI is a fake
script."""
from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from fsla_devtools import config, pinned
from fsla_devtools.graph import box_nebius, boxes, gpu, platforms, router

IDENT = "NVIDIA H100 80GB HBM3 / 580"
SHARED = {"name": "h100", "arch": "sm_90a", "backend": "executor", "grants": [],
          "exec_properties": {"gpu-identity": IDENT, "resources:gpu_share": "1"}}
EXCLUSIVE = {"name": "h100_exclusive", "arch": "sm_90a", "backend": "executor",
             "grants": ["gpu_counters", "gpu_clock_lock", "gpu_exclusive"],
             "exec_properties": {"gpu-identity": IDENT, "resources:gpu_share": "4"}}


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
        value = {"build_cache": str(self.root / "cache"), "lock_dir": str(self.root / "locks"), "remote": "router",
                 "router": {"port": 50151, "cache": cache or [{"path": str(self.root / "tier"), "size_gb": 4}],
                            "executors": executors},
                 "gpu_platforms": [SHARED, EXCLUSIVE], **keys}
        (self.root / "locks").mkdir(exist_ok=True)
        (self.root / "host.json").write_text(json.dumps(value))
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
        value = {"cache": [{"path": str(self.root / "tier"), "size_gb": 4}],
                 "executors": [{"nebius": self.settings(), "platforms": ["h100"]}]}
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

    def test_a_missing_book_refuses(self):
        with self.assertRaises(SystemExit):
            boxes.Book(self.root / "absent.json").spent()


class Configs(_Box):
    def test_the_box_s_worker_reads_the_router_through_the_tunnel_and_offers_each_platform(self):
        entry = gpu.provider_entry(router.settings())
        out = gpu.worker_config(entry)
        port = entry["worker_port"]
        #: the router serves exactly that port: the worker API and its own CAS and AC
        served = {s["listener"]["http"]["socket_address"]: s["services"]
                  for s in router.nativelink_config(router.settings())["servers"]}
        self.assertIn("worker_api", served[f"127.0.0.1:{port}"])
        stores = {s["name"]: s for s in out["stores"]}
        self.assertEqual(stores["ROUTER_CAS"]["grpc"]["endpoints"], [{"address": f"grpc://127.0.0.1:{port}"}])
        self.assertEqual(stores["BOX_CAS"]["fast_slow"]["slow"], {"ref_store": {"name": "ROUTER_CAS"}})
        self.assertTrue(stores["BOX_CAS"]["fast_slow"]["fast"]["filesystem"]["content_path"].startswith(gpu.BOX_ROOT))
        worker = out["workers"][0]["local"]
        self.assertEqual(worker["worker_api_endpoint"]["uri"], f"grpc://127.0.0.1:{port}")
        self.assertEqual(worker["upload_action_result"], {"ac_store": "ROUTER_AC"})
        self.assertEqual(worker["entrypoint"], "/usr/local/bin/fsla-box-action")
        #: the exclusive platform asks the whole capacity, so it runs alone; the shared one a quarter; the routing
        #: properties (architecture, grants) are the router's
        props = worker["platform_properties"]
        self.assertEqual(props["resources:gpu_share"], {"values": ["4"]})
        self.assertEqual(props["gpu-identity"], {"values": [IDENT]})
        self.assertEqual(props["gpu_arch"], {"values": ["sm_90a"]})
        self.assertEqual(props["gpu_exclusive"], {"values": ["granted"]})

    def test_the_tunnel_forwards_the_provider_s_server_to_the_box_s_loopback(self):
        argv = gpu.tunnel_argv({"ssh_key": "/k"}, "203.0.113.7", 50161)
        self.assertEqual(argv[-1], "root@203.0.113.7")
        self.assertEqual([a for a in argv if "127.0.0.1" in a], ["50161:127.0.0.1:50161"])
        self.assertIn("ExitOnForwardFailure=yes", argv)

    def test_the_recipe_carries_the_pins_and_the_guards_its_platforms_grant(self):
        base, nl = pinned.read_pin("devbox_base"), pinned.read_pin("nativelink")
        script = gpu.prepare_script({"gpu_clock_lock", "gpu_counters"})
        self.assertIn(f"docker pull -q {base['image']}@{base['digest']}", script)
        self.assertIn(nl["asset_sha256"], script)
        self.assertIn("fsla-box-clock.service", script)
        self.assertIn("NVreg_RestrictProfilingToAdminUsers=0", script)
        self.assertIn("--network none", script)
        self.assertNotIn("SYS_ADMIN", script)
        bare = gpu.prepare_script(set())
        self.assertNotIn("fsla-box-clock.service", bare)
        self.assertNotIn("NVreg_RestrictProfilingToAdminUsers", bare)


class Registration(_Box):
    def test_a_box_s_platforms_register_only_while_it_is_up(self):
        with mock.patch.object(gpu, "up_platforms", return_value=set()):
            self.assertEqual(platforms.remote(), [])
        with mock.patch.object(gpu, "up_platforms", return_value={"h100", "h100_exclusive"}):
            up = platforms.remote()
            self.assertEqual([p["name"] for p in up], ["h100", "h100_exclusive"])
            self.assertEqual(up[0]["exec_properties"]["gpu_arch"], "sm_90a")

    def test_under_a_router_of_boxes_alone_bazel_s_host_platform_keeps_its_actions_here(self):
        line = (f"build --allowed_strategies_by_exec_platform={platforms.HOST_RESOLVED}="
                f"{platforms.HOST_STRATEGIES}")
        lines = platforms.rc_lines(self.root / "platforms")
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
                  cache=[{"path": str(self.root / "tier"), "size_gb": 4}, bb])
        self.assertNotIn(line, platforms.rc_lines(self.root / "platforms"))

    def test_up_needs_the_state_running_and_the_tunnel_open(self):
        self.assertFalse(gpu.up({"state": "running", "tunnel": None}))
        self.assertTrue(gpu.up({"state": "running", "tunnel": os.getpid()}))
        self.assertFalse(gpu.up({"state": "stopped", "tunnel": os.getpid()}))


class FakeProvider:
    kind, stops = "nebius", True

    def __init__(self):
        self.calls = []

    def start(self, image, minutes):
        self.calls.append(("start", image, minutes))
        now = time.time()
        return boxes.Box(kind="nebius", id="vm-1", name="fsla-box-x", address="203.0.113.7", created=now - 60,
                         running_since=now - 30, phases={})

    def status(self, box):
        return boxes.Status("RUNNING", box.address, True)

    def stop(self, box):
        self.calls.append(("stop", box.id))
        box.running_secs += 600
        box.running_since, box.address = None, None
        return boxes.Status("STOPPED", None, True)

    def resume(self, box):
        self.calls.append(("resume", box.id))
        box.address, box.running_since = "203.0.113.8", time.time()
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
                              (gpu, "registered"), (router, "ensure")):
            patcher = mock.patch.object(target, value)
            m = patcher.start()
            self.addCleanup(patcher.stop)
            setattr(self, value, m)
        self.provider.return_value = self.fake
        self.reach.return_value = True
        self.ssh.return_value = done
        self.open_tunnel.return_value = os.getpid()
        self.registered.return_value = True

    def test_start_stop_resume_destroy_books_the_session(self):
        self.assertEqual(gpu.start(30), 0)
        state = gpu.read_state()
        self.assertEqual((state["state"], state["box"]["id"], state["tunnel"]), ("running", "vm-1", os.getpid()))
        self.assertEqual(self.fake.calls[0], ("start", "fsla-box", 30))
        self.assertTrue(gpu.up())
        self.assertEqual(gpu.up_platforms(), {"h100", "h100_exclusive"})
        #: the box's own backstop at the cap, then its worker's config over ssh
        commands = [c.args[2] for c in self.ssh.call_args_list]
        self.assertIn("shutdown -h +30 >/dev/null 2>&1 || true", commands)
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

    def test_a_start_past_the_ceiling_rents_nothing(self):
        self.book.write_text(json.dumps({"ceiling": 1.0, "sessions": []}))
        with self.assertRaises(SystemExit):
            gpu.start(60)
        self.assertEqual(self.fake.calls, [])

    def test_an_unprepared_image_stops_before_the_tunnel(self):
        self.ssh.side_effect = lambda s, a, command, *rest, **kw: mock.Mock(
            returncode=1 if command.startswith("test -x") else 0, stdout="", stderr="")
        self.assertEqual(gpu.start(30), 3)
        self.open_tunnel.assert_not_called()
        #: prepared, the next start takes the same box, never a second one
        self.ssh.side_effect = None
        self.assertEqual(gpu.start(30), 0)
        self.assertEqual([c for c in self.fake.calls if c[0] == "start"], [("start", "fsla-box", 30)])
        self.assertTrue(gpu.up())


#: the provider's CLI, faked: its replies read from a script directory's state, every call appended to calls.txt
FAKE_CLI = r'''#!/usr/bin/env python3
import json, sys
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

    def test_the_cost_books_running_minutes_at_the_cap_and_every_minute_s_disk(self):
        self.assertEqual(self.nebius.cost(60, 120), round((2.5 * 60 + 0.02 * 120) / 60, 3))


if __name__ == "__main__":
    unittest.main()
