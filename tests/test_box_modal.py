"""The Modal box provider (fsla_devtools.graph.box_modal, box_modal_sdk) and what it asks of the box lifetime
(fsla_devtools.graph.gpu, boxes, platforms): the router takes a Modal entry by its schema; its sandbox is the thin
image, its outbound network cut and its ssh open; a sandbox counts as running or gone only when its record and the
app's listing agree, and a terminate is repeated until they do; a start is refused past the book's ceiling, a start's
own cap and the month's; the box's worker reads a three-tier CAS (its disk, the Volume, the router); the session's end
records the Volume's last use and evicts the least recently used to the cap, never a blob the session used; each
provider entry has a box of its own, the old single state read as its kind's; Modal's platforms register before a
rented box's. No test reaches Modal: its client is a fake script, and the SDK's `modal` a fake module."""
from __future__ import annotations

import contextlib
import datetime as dt
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

import fake_agent
from fake_reach import declared

from fsla_devtools import config
from fsla_devtools.graph import box_modal, box_modal_sdk, boxes, gpu, platforms, router

IDENT = "NVIDIA H100 80GB HBM3 / 620"
SHARED = {"name": "modal_h100", "arch": "sm_90a", "backend": "executor", "grants": [],
          "exec_properties": {"gpu-identity": IDENT, "gpu_slots": "1"}}
EXCLUSIVE = {"name": "modal_h100_exclusive", "arch": "sm_90a", "backend": "executor",
             "grants": ["gpu_counters", "gpu_exclusive"],
             "exec_properties": {"gpu-identity": IDENT, "gpu_slots": "4"}}
BOX = {"name": "h100", "arch": "sm_90a", "backend": "executor", "grants": ["gpu_counters", "gpu_clock_lock",
                                                                          "gpu_exclusive"],
       "exec_properties": {"gpu-identity": "NVIDIA H100 80GB HBM3 / 580", "gpu_slots": "4"}}

#: Modal's client, faked: `python -I <sdk> VERB JSON`, its sandboxes in state.json beside it, every call in calls.txt
FAKE_SDK = r'''#!/usr/bin/env python3
import json, sys
from pathlib import Path
here = Path(__file__).parent
state = json.loads((here / "state.json").read_text())
verb, arg = sys.argv[3], json.loads(sys.argv[4])
with open(here / "calls.txt", "a") as f:
    f.write(json.dumps([verb, arg]) + "\n")
boxes = state.setdefault("boxes", {})
if verb == "create":
    sid = "sb-%d" % (len(boxes) + 1)
    boxes[sid] = {"running": True, "listed": True, "ignore_terminates": state.get("ignore_terminates", 0)}
    out = {"id": sid, "app_id": "ap-1", "host": "203.0.113.9", "port": 40001}
elif verb == "status":
    b = boxes[arg["id"]]
    out = {"poll": None if b["running"] else 0, "listed": b["listed"], "host": "203.0.113.9" if b["running"] else None,
           "port": 40001 if b["running"] else None}
elif verb == "warmed":
    out = {"marks": state.get("marks", [])}
elif verb == "warm":
    out = {"id": "sb-warm", "returncode": 0, "secs": 60, "err": "", "out": json.dumps({
        "archives": 1, "skipped": 0, "fetched": 1, "failed": 0, "fetched_bytes": 7, "bytes_written": 9}) + "\n" + json.dumps({
        "bake": {"baked": 3, "bytes": 30, "missing": 0, "unmarked": 0, "secs": 1.0}}), "image_id": "im-baked",
        "snapshot_secs": 5.0}
elif verb == "apps":
    out = {"apps": [{"app_id": "ap-" + n, "name": n} for n in state.get("apps", [])]}
elif verb == "stop_app":
    state["apps"].remove(arg["name"])
    out = {"stopped": arg["name"]}
elif verb == "terminate":
    b = boxes[arg["id"]]
    if b["ignore_terminates"]:
        b["ignore_terminates"] -= 1
    else:
        b["running"], b["listed"] = False, False
    out = {"terminated": arg["id"]}
(here / "state.json").write_text(json.dumps(state))
print(json.dumps(out))
'''


class _Modal(unittest.TestCase):
    """A dev config of its own whose router serves a Modal entry for two H100 platforms."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "tier").mkdir()
        (self.root / "modal.toml").write_text("")
        (self.root / "modal.toml").chmod(0o600)
        (self.root / "key").write_text("")
        (self.root / "key.pub").write_text("ssh-ed25519 AAAA test\n")
        self.book = self.root / "book.json"
        self.book.write_text(json.dumps({"ceiling": 10.0, "sessions": []}))
        self.sdk = self.root / "sdk"
        self.sdk.mkdir()
        (self.sdk / "python").write_text(FAKE_SDK)
        (self.sdk / "python").chmod(0o755)
        (self.sdk / "state.json").write_text("{}")
        patcher = mock.patch.dict(os.environ, {config.POINTER: str(self.root)})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(config.reload)
        self.addCleanup(self.tmp.cleanup)
        self.host()

    def settings(self, **more) -> dict:
        return {"key_file": str(self.root / "modal.toml"), "book": str(self.book), "log": str(self.root / "api.log"),
                "ssh_key": str(self.root / "key"), "python": str(self.sdk / "python"), **more}

    def nebius(self) -> dict:
        (self.root / "nebius.json").write_text("{}")
        (self.root / "nebius.json").chmod(0o600)
        return {"key_file": str(self.root / "nebius.json"), "image": "fsla-box", "policy": "policy-1",
                "profile": "bench", "project": "project-1", "subnet": "subnet-1", "book": str(self.book),
                "log": str(self.root / "nebius.log"), "ssh_key": str(self.root / "key")}

    def host(self, executors: list | None = None, gpu_platforms: list | None = None):
        executors = executors if executors is not None else [
            {"modal": self.settings(), "platforms": ["modal_h100", "modal_h100_exclusive"]}]
        value = {"build_cache": str(self.root / "cache"), "agent_dir": fake_agent.locks_agent(self), "remote": "router",
                 "router": declared({"port": 50351, "cache": [{"path": str(self.root / "tier"), "size_gb": 4}],
                            "executors": executors}),
                 "gpu_platforms": gpu_platforms or [SHARED, EXCLUSIVE]}
        config.write(value, self.root)
        config.reload()

    def provider(self, **more) -> box_modal.Modal:
        return box_modal.Modal(boxes.filled(box_modal.SETTINGS, self.settings(**more)))

    def calls(self) -> list:
        path = self.sdk / "calls.txt"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.is_file() else []


class Settings(_Modal):
    def test_the_router_takes_a_modal_entry_by_its_schema(self):
        self.assertIsNone(router.invalid(config.machine("router.router")))
        self.assertEqual([p["kind"] for p in router.providers(config.machine("router.router"))], ["modal"])
        bad = {**config.machine("router.router"),
               "executors": [{"modal": self.settings(volumes="x"), "platforms": ["modal_h100"],
                              "reads": ["volume", "tier"], "writes": ["volume", "tier"]}]}
        self.assertIn("unknown ['volumes']", router.invalid(bad))
        bad["executors"][0]["modal"] = self.settings(cache_max_gb=0)
        self.assertIn("cache_max_gb", router.invalid(bad))

    def test_defaults_fill_the_sandbox_s_shape_and_prices(self):
        s = boxes.filled(box_modal.SETTINGS, self.settings())
        self.assertEqual((s["gpu"], s["cpu"], s["memory_gib"], s["cache_max_gb"], s["volume"]),
                         ("H100!", 4, 32, 200, "fsla-box-cas"))
        #: every running minute at the GPU's, the cores' and the memory's rates
        self.assertAlmostEqual(self.provider().cost(60, 60), 3.95 + 4 * 0.1419 + 32 * 0.024, places=4)


class Book(_Modal):
    def test_a_start_past_its_own_cap_or_the_month_s_rents_nothing(self):
        book = boxes.Book(self.book)
        book.refuse(1.5, run=2.0, month=30.0)
        with self.assertRaisesRegex(SystemExit, "a start's cap"):
            book.refuse(2.5, run=2.0, month=30.0)
        last_month = (dt.datetime.now(dt.timezone.utc).replace(day=1) - dt.timedelta(days=2)).strftime("%Y-%m-%dT%H:%MZ")
        this_month = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%MZ")
        self.book.write_text(json.dumps({"ceiling": 100.0, "sessions": [
            {"date": last_month, "dollars": 20.0}, {"date": this_month, "dollars": 1.5}]}))
        self.assertEqual(book.month(), 1.5)
        book.refuse(1.0, month=3.0)
        with self.assertRaisesRegex(SystemExit, "the month's cap"):
            book.refuse(2.0, month=3.0)

    def test_the_month_counts_the_reconciled_total_where_the_book_holds_one(self):
        now = dt.datetime.now(dt.timezone.utc)
        stamp = lambda d: d.strftime("%Y-%m-%dT%H:%MZ")  # noqa: E731
        early, late = now.replace(day=1, hour=0, minute=5), now.replace(day=1, hour=0, minute=30)
        sessions = [{"date": stamp(early), "dollars": 0.9}, {"date": stamp(late), "dollars": 0.1}]
        #: billed 0.6 as of between the two sessions: the month is 0.6 and the session after it, not the 0.9 booked
        self.book.write_text(json.dumps({"ceiling": 100.0, "billed": {"dollars": 0.6, "as_of": stamp(early.replace(
            minute=10))}, "sessions": sessions}))
        self.assertEqual(boxes.Book(self.book).month(), 0.7)
        #: a reconciliation of another month leaves this month's sessions as booked
        last = now.replace(day=1) - dt.timedelta(days=3)
        self.book.write_text(json.dumps({"ceiling": 100.0, "billed": {"dollars": 5.0, "as_of": stamp(last)},
                                         "sessions": sessions}))
        self.assertEqual(boxes.Book(self.book).month(), 1.0)


class Calls(_Modal):
    def test_start_creates_the_thin_sandbox_arms_the_watchdog_and_logs_no_key(self):
        with mock.patch.object(box_modal, "arm_watchdog", return_value=4242) as armed:
            box = self.provider().start(None, 15)
        self.assertEqual((box.id, box.address), ("sb-1", "203.0.113.9:40001"))
        verb, arg = self.calls()[0]
        self.assertEqual(verb, "create")
        self.assertEqual((arg["timeout_s"], arg["gpu"], arg["volume"], arg["mount"], arg["memory_mib"]),
                         (900, "H100!", "fsla-box-cas", "/vol", 32768))
        self.assertIn("buildpack-deps@sha256:", arg["image"]["devbox_base"])
        self.assertEqual(len(arg["image"]["nativelink"]["sha256"]), 64)
        self.assertEqual(arg["pubkey"], "ssh-ed25519 AAAA test")
        #: Modal ends it at the cap; this machine's watchdog a minute after, by a terminate of its id
        script, secs = armed.call_args.args[:2]
        self.assertEqual(secs, 960)
        self.assertIn("terminate", script)
        self.assertIn("sb-1", script)
        self.assertNotIn("AAAA", (self.root / "api.log").read_text())

    def test_running_and_gone_need_the_record_and_the_listing_to_agree(self):
        with mock.patch.object(box_modal, "arm_watchdog", return_value=1):
            p = self.provider()
            box = p.start(None, 15)
        self.assertEqual(p.status(box), boxes.Status("RUNNING", "203.0.113.9:40001", True))
        state = json.loads((self.sdk / "state.json").read_text())
        state["boxes"]["sb-1"]["listed"] = False
        (self.sdk / "state.json").write_text(json.dumps(state))
        self.assertFalse(p.status(box).verified)
        state["boxes"]["sb-1"].update(running=False, listed=True)
        (self.sdk / "state.json").write_text(json.dumps(state))
        self.assertEqual(p.status(box), boxes.Status("GONE", None, False))

    def test_destroy_repeats_the_terminate_until_both_reads_agree(self):
        (self.sdk / "state.json").write_text(json.dumps({"ignore_terminates": 2}))
        with mock.patch.object(box_modal, "arm_watchdog", return_value=1), mock.patch.object(box_modal.time, "sleep"):
            p = self.provider()
            box = p.start(None, 15)
            self.assertTrue(p.destroy(box))
        self.assertEqual([v for v, _ in self.calls()].count("terminate"), 3)
        self.assertGreater(box.running_secs, 0)
        self.assertIsNone(box.running_since)

    def test_the_provider_stops_its_own_older_apps_and_no_other(self):
        """Blake, 2026-12-02: only the current app stays deployed; older ones of its making are stopped and said."""
        mine = ["fsla-box", "fsla-t10", "fsla-t79", "fsla-box-old", "fsla-t", "fsla-tx1", "other-app", "fsla-box2"]
        (self.sdk / "state.json").write_text(json.dumps({"apps": mine}))
        p = self.provider()
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(p.reconcile(), ["fsla-t10", "fsla-t79", "fsla-box-old"])
        self.assertEqual(json.loads((self.sdk / "state.json").read_text())["apps"],
                         ["fsla-box", "fsla-t", "fsla-tx1", "other-app", "fsla-box2"])
        self.assertEqual(err.getvalue().count("stopped orphan Modal app"), 3)
        self.assertIn("fsla-t10", err.getvalue())
        self.assertEqual([a for v, a in self.calls() if v == "stop_app"],
                         [{"name": "fsla-t10"}, {"name": "fsla-t79"}, {"name": "fsla-box-old"}])
        self.assertEqual(p.reconcile(), [])

    def test_the_current_app_follows_the_setting(self):
        (self.sdk / "state.json").write_text(json.dumps({"apps": ["mine", "mine-1", "fsla-box", "fsla-t5"]}))
        self.assertEqual(self.provider(app="mine").reconcile(), ["mine-1", "fsla-t5"])

    def test_a_reconcile_that_does_not_answer_stops_nothing(self):
        p = self.provider(python="/nonexistent/python")
        self.assertEqual(p.reconcile(), [])

    def test_a_sandbox_is_never_stopped_or_imaged(self):
        p = self.provider()
        self.assertFalse(p.stops)
        for call in (lambda: p.stop(None), lambda: p.resume(None), lambda: p.save_image(None, "f")):
            with self.assertRaises(SystemExit):
                call()


class FakeModule(unittest.TestCase):
    """box_modal_sdk against a fake `modal`: what it asks Modal for."""

    def test_the_sandbox_takes_ssh_in_cuts_its_outbound_and_mounts_the_volume_v2(self):
        made = {}

        class Image:
            @staticmethod
            def from_registry(ref):
                made["registry"] = ref
                return Image()

            def run_commands(self, *commands):
                made["commands"] = commands
                return self

        class Sandbox:
            object_id = "sb-9"

            @staticmethod
            def create(*args, **kw):
                made["args"], made["kw"] = args, kw
                return Sandbox()

            def tunnels(self, timeout=50):
                return {22: types.SimpleNamespace(unencrypted_host="h", unencrypted_port=7)}

        fake = types.SimpleNamespace(
            App=types.SimpleNamespace(lookup=lambda name, create_if_missing: types.SimpleNamespace(app_id="ap-9")),
            Volume=types.SimpleNamespace(from_name=lambda name, create_if_missing, version: ("volume", name, version)),
            Image=Image, Sandbox=Sandbox)
        spec = box_modal.image_spec()
        with mock.patch.dict(sys.modules, {"modal": fake}):
            out = box_modal_sdk.create({"app": "fsla-box", "name": "n", "image": spec, "gpu": "H100!", "cpu": 4,
                                        "memory_mib": 1024, "timeout_s": 900, "volume": "v", "mount": "/vol",
                                        "pubkey": "ssh-ed25519 AAAA"})
        self.assertEqual(out, {"id": "sb-9", "app_id": "ap-9", "host": "h", "port": 7})
        kw = made["kw"]
        self.assertEqual(kw["outbound_cidr_allowlist"], ["127.0.0.1/32"])
        self.assertEqual(kw["unencrypted_ports"], [22])
        self.assertEqual(kw["volumes"], {"/vol": ("volume", "v", 2)})
        self.assertEqual((kw["timeout"], kw["gpu"]), (900, "H100!"))
        self.assertNotIn("block_network", kw)
        self.assertEqual(made["registry"], spec["devbox_base"])
        self.assertIn("--no-upgrade openssh-server", made["commands"][0])
        self.assertIn(spec["nativelink"]["sha256"], made["commands"][1])
        #: the key is an argument of the box's command, never a part of its text
        self.assertEqual(made["args"][-2:], ("ssh-ed25519 AAAA", ""))
        self.assertNotIn("AAAA", made["args"][2])
        #: a sandbox of cores alone asks for no GPU
        with mock.patch.dict(sys.modules, {"modal": fake}):
            box_modal_sdk.create({"app": "a", "name": "n", "image": spec, "gpu": None, "cpu": 4, "memory_mib": 1024,
                                  "timeout_s": 60, "volume": "v", "mount": "/vol", "pubkey": "k"})
        self.assertIsNone(made["kw"]["gpu"])
        #: the presence rule's last tier: the providers' key read here into Modal's secret, BuildBuddy let out
        key = Path(tempfile.mkdtemp()) / "providers.key"
        key.write_text("dummy-providers-key-888\n")
        fake.Secret = types.SimpleNamespace(from_dict=lambda d: ("secret", d))
        with mock.patch.dict(sys.modules, {"modal": fake}), \
                mock.patch.object(box_modal_sdk, "addresses", return_value={"192.0.2.10"}):
            box_modal_sdk.create({"app": "a", "name": "n", "image": spec, "gpu": None, "cpu": 4, "memory_mib": 1024,
                                  "timeout_s": 60, "volume": "v", "mount": "/vol", "pubkey": "k",
                                  "buildbuddy": {"endpoint": "grpcs://bb.example", "key_file": str(key),
                                                 "env": box_modal.KEY_ENV}})
        self.assertEqual(made["kw"]["secrets"], [("secret", {box_modal.KEY_ENV: "dummy-providers-key-888"})])
        self.assertEqual(made["kw"]["outbound_cidr_allowlist"], ["127.0.0.1/32", "192.0.2.10/32"])
        self.assertNotIn("dummy-providers-key", json.dumps(made["args"]))
        #: A0: the sandbox names BuildBuddy at its addresses itself, no resolver asked
        self.assertEqual(made["args"][-1], "192.0.2.10 bb.example\n")

    def test_a_baked_image_makes_the_sandbox_and_one_modal_cannot_start_falls_back_to_the_thin_image(self):
        made = []

        class Error(Exception):
            pass

        class Image:
            def __init__(self, what):
                self.what = what

            @staticmethod
            def from_registry(ref):
                return Image("thin")

            @staticmethod
            def from_id(i):
                return Image(i)

            def run_commands(self, *commands):
                return self

        class Sandbox:
            object_id = "sb-9"

            @staticmethod
            def create(*args, **kw):
                made.append(kw["image"].what)
                if kw["image"].what == "im-gone":
                    raise Error("image not found")
                return Sandbox()

            def tunnels(self, timeout=50):
                return {22: types.SimpleNamespace(unencrypted_host="h", unencrypted_port=7)}

        fake = types.SimpleNamespace(
            App=types.SimpleNamespace(lookup=lambda name, create_if_missing: types.SimpleNamespace(app_id="ap-9")),
            Volume=types.SimpleNamespace(from_name=lambda name, create_if_missing, version: "v"),
            Image=Image, Sandbox=Sandbox, exception=types.SimpleNamespace(Error=Error))
        arg = {"app": "a", "name": "n", "image": box_modal.image_spec(), "gpu": None, "cpu": 4, "memory_mib": 1024,
               "timeout_s": 900, "volume": "v", "mount": "/vol", "pubkey": "k"}
        with mock.patch.dict(sys.modules, {"modal": fake}):
            box_modal_sdk.create({**arg, "baked_image": "im-ok"})
            box_modal_sdk.create({**arg, "baked_image": "im-gone"})
            box_modal_sdk.create(arg)
        self.assertEqual(made, ["im-ok", "im-gone", "thin", "thin"])


class SandboxAgent(unittest.TestCase):
    """Blake, 2026-11-29: one host agent serves every lock, on every machine that builds -- the sandbox too: its quiet
    lock held by every action, exclusive for a quiet host's step, so a quiet host is the sandbox's guarantee."""

    def test_the_setup_starts_the_agent_and_every_action_holds_its_quiet_lock(self):
        from fsla_devtools import agent

        script = box_modal.setup_script({"idle_minutes": 10, "cache_max_gb": 200}, "/var/lib/fsla-box")
        self.assertIn(f"cat > {box_modal.AGENT_BIN} <<'FSLA_EOF'\n{agent.SERVER.read_text().strip()}\nFSLA_EOF\n", script)
        self.assertIn(f"setsid nohup {box_modal.AGENT_BIN} serve --idle-secs 0 --clock none", script)
        #: every action is the one entrypoint of the worker layer, written in after the agent answers: its card's GPU
        #: lock and the quiet lock, from the layer's copy of the agent's file (the same file)
        self.assertLess(script.index(f"{box_modal.AGENT_BIN} offers\n"),
                        script.index("cat > /opt/fsla-worker/bin/fsla-action"))
        action = script.split("cat > /opt/fsla-worker/bin/fsla-action <<'FSLA_EOF'\n")[1].split("FSLA_EOF")[0]
        self.assertIn('if [ "${FSLA_HOST_QUIET:-}" = granted ]; then quiet_mode=exclusive; fi', action)
        self.assertIn('lock=(/opt/fsla-worker/bin/fsla-host-agent hold --dir "$FSLA_AGENT_DIR" --holder', action)
        self.assertIn('lock+=(--gpu "$gpu_mode")', action)
        self.assertIn(f"cat > /opt/fsla-worker/bin/fsla-host-agent <<'FSLA_EOF'\n{agent.SERVER.read_text().strip()}",
                      script)
        done = subprocess.run(["bash", "-n"], input=action, text=True, capture_output=True)
        self.assertEqual(done.returncode, 0, done.stderr)


class KeyInMemory(unittest.TestCase):
    """The sandbox's launcher fills the providers' key from Modal's secret into a copy of the worker's config."""

    def fill(self, config: str, env: dict, first_env: dict | None = None) -> subprocess.CompletedProcess:
        script = box_modal.setup_script({"idle_minutes": 10, "cache_max_gb": 200}, "/var/lib/fsla-box")
        code = script.split("python3 -I -c '", 1)[1].split("'", 1)[0]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "worker.json"
            path.write_text(config)
            first = Path(tmp) / "environ"
            first.write_text("".join(f"{k}={v}\0" for k, v in (first_env or {}).items()))
            return subprocess.run([sys.executable, "-I", "-c", code, box_modal.KEY_ENV, str(path), gpu.KEY_PLACE,
                                   str(first) if first_env is not None else str(Path(tmp) / "absent")],
                                  capture_output=True, text=True, env={**env, "PATH": os.environ["PATH"]}, timeout=60)

    def test_the_key_is_filled_from_the_secret_and_refused_without_it(self):
        config = json.dumps({"headers": {"x-buildbuddy-api-key": gpu.KEY_PLACE}})
        done = self.fill(config, {box_modal.KEY_ENV: "dummy-providers-key-999"})
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(done.stdout), {"headers": {"x-buildbuddy-api-key": "dummy-providers-key-999"}})
        self.assertNotEqual(self.fill(config, {}).returncode, 0)
        #: an ssh session holds none of the sandbox's environment: the key is its first process's (2026-11-29, live)
        done = self.fill(config, {}, {"HOME": "/root", box_modal.KEY_ENV: "dummy-providers-key-777"})
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(done.stdout), {"headers": {"x-buildbuddy-api-key": "dummy-providers-key-777"}})
        self.assertNotEqual(self.fill(config, {}, {"HOME": "/root"}).returncode, 0)
        self.assertIn(" /proc/1/environ > ", box_modal.setup_script({"idle_minutes": 10, "cache_max_gb": 200},
                                                                   "/var/lib/fsla-box"))
        #: a config with no place for it is copied as it is
        self.assertEqual(self.fill('{"stores": []}', {}).stdout, '{"stores": []}')
        script = box_modal.setup_script({"idle_minutes": 10, "cache_max_gb": 200}, "/var/lib/fsla-box")
        self.assertIn(f"/opt/fsla-box/nativelink {box_modal.CONFIG}", script)
        self.assertTrue(box_modal.CONFIG.startswith("/dev/shm/"))


class End(unittest.TestCase):
    """The session's end, run here on two directories standing in for the box's disk and the Volume."""

    def test_last_use_is_recorded_and_the_oldest_unused_are_evicted_to_the_cap(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, vol = Path(tmp) / "box", Path(tmp) / "vol"
            (root / "cas" / "d2").mkdir(parents=True)
            (vol / "cas" / "d2").mkdir(parents=True)
            #: the session used A (its disk holds A, of another generation); B and C it never read
            (root / "cas" / "d2" / "aaaa-10-7").write_bytes(b"a" * 10)
            old = time.time() - 30 * 86400
            for name, size, age in (("aaaa-10-1", 10, 3), ("bbbb-2000-1", 2000, 2), ("cccc-5000-1", 5000, 1)):
                path = vol / "cas" / "d2" / name
                path.write_bytes(b"x" * size)
                os.utime(path, (old - age * 86400, old - age * 86400))
            script = Path(tmp) / "end.py"
            script.write_text(box_modal.end_script({"cache_max_gb": 0}, str(root), str(vol),
                                                   worker="true"))
            done = subprocess.run([sys.executable, "-I", str(script)], capture_output=True, text=True, timeout=60)
            self.assertEqual(done.returncode, 0, done.stderr)
            out = json.loads(done.stdout.strip().splitlines()[-1])
            self.assertEqual((out["used_local"], out["volume_blobs"], out["touched"], out["evicted"]), (1, 3, 1, 2))
            self.assertEqual(sorted(p.name for p in (vol / "cas" / "d2").iterdir()), ["aaaa-10-1"])
            self.assertLess(time.time() - (vol / "cas" / "d2" / "aaaa-10-1").stat().st_mtime, 60)

    def test_under_the_cap_nothing_is_evicted(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, vol = Path(tmp) / "box", Path(tmp) / "vol"
            (root / "cas").mkdir(parents=True)
            (vol / "cas" / "d2").mkdir(parents=True)
            (vol / "cas" / "d2" / "bbbb-20-1").write_bytes(b"b" * 20)
            script = Path(tmp) / "end.py"
            script.write_text(box_modal.end_script({"cache_max_gb": 1}, str(root), str(vol),
                                                   worker="true"))
            done = subprocess.run([sys.executable, "-I", str(script)], capture_output=True, text=True, timeout=60)
            self.assertEqual(json.loads(done.stdout.strip().splitlines()[-1])["evicted"], 0, done.stderr)

    def test_the_restart_waits_for_nativelink_and_says_what_the_log_holds_when_it_never_comes(self):
        #: T429: the check was `sleep 1; [ -n pid ]`, a silent exit 1 when a slow sandbox's worker had not spawned nativelink
        text = box_modal.setup_script({"idle_hold_secs": 420, "cache_max_gb": 50}, "/var/lib/fsla-box")
        self.assertNotIn('sleep 1; [ -n "$(pid)" ]', text)
        self.assertIn("seq 75); do [ -n \"$(pid)\" ] && exit 0", text)
        self.assertIn("tail -n 15 /var/log/fsla-box-worker.log >&2; exit 1", text)

    def test_the_setup_writes_the_sandbox_s_programs_with_its_settings(self):
        text = box_modal.setup_script({"idle_hold_secs": 420, "cache_max_gb": 50}, "/var/lib/fsla-box")
        for program in ("fsla-box-worker", "fsla-box-idle", "fsla-box-end"):
            self.assertIn(f"cat > /usr/local/bin/{program} <<'FSLA_EOF'", text)
        for program in ("fsla-action", "fsla-group", "fsla-deadline", "fsla-worker"):
            self.assertIn(f"cat > /opt/fsla-worker/bin/{program} <<'FSLA_EOF'", text)
        #: the worker is the one launcher (no relays: the sandbox's network is Modal's, the tunnels its way to the router)
        self.assertIn("/opt/fsla-worker/bin/fsla-worker run --nativelink /opt/fsla-box/nativelink", text)
        #: the box-side idle guard (boxes.IDLE_GUARD), its hold written beside it, its end the session's then sshd's
        self.assertIn("echo 420 > /etc/fsla-box/idle-hold", text)
        self.assertIn('/usr/local/bin/fsla-box-end; kill "$(cat /run/fsla-box/sshd.pid)"', text)
        #: the action runs under a step's own stated timeout, and under the sandbox's end (boxes.DEADLINE), which the
        #: start writes before the set-up
        self.assertIn("FSLA_STEP_TIMEOUT_S", text)
        self.assertIn(f"cat > {boxes.DEADLINE_BIN} <<'FSLA_EOF'", text)
        self.assertIn(boxes.box_end("/opt/fsla-worker/bin/fsla-deadline"), text)
        self.assertIn(", 50 * 1024**3", text)
        self.assertIn("/vol/cas", text)


class Worker(_Modal):
    def test_the_worker_reads_its_disk_then_the_volume_then_the_router(self):
        entry = router.providers(config.machine("router.router"))[0]
        stores = {s["name"]: s for s in gpu.worker_config(entry, box_modal.MOUNT)["stores"]}
        tiers = stores["BOX_CAS"]["fast_slow_union"]
        #: its disk a named store, which its own server serves too (the router's live copy of what it made)
        self.assertEqual(tiers["fast"], {"ref_store": {"name": "BOX_DISK"}})
        self.assertEqual(stores["BOX_DISK"]["filesystem"]["content_path"], f"{gpu.BOX_ROOT}/cas")
        middle = tiers["slow"]["fast_slow_union"]
        #: the Volume's store is reached by ref: a filesystem store directly in the chain is handed the action's output
        #: file to rename from the box's disk, across devices; a ref streams a copy instead
        self.assertEqual(middle["fast"], {"ref_store": {"name": "VOLUME"}})
        self.assertEqual(stores["VOLUME"]["filesystem"]["content_path"], "/vol/cas")
        self.assertEqual(stores["VOLUME"]["filesystem"]["temp_path"], "/vol/tmp-cas")
        #: the Volume is bounded by its provider's sweep, never by NativeLink
        self.assertEqual(stores["VOLUME"]["filesystem"]["eviction_policy"], {"max_bytes": 0})
        self.assertEqual((middle["slow"], middle["fast_direction"]), ({"ref_store": {"name": "ROUTER_CAS"}}, "both"))
        #: no filesystem store sits bare in the chain: only BOX_DISK and VOLUME hold one, each by name
        self.assertNotIn('"filesystem"', json.dumps(stores["BOX_CAS"]))
        grpc = stores["ROUTER_CAS"]["grpc"]
        #: the worker's own ping (T393) on every endpoint
        self.assertEqual(grpc["endpoints"][0], {
            "address": "grpc://127.0.0.1:50361", "http2_keepalive_interval_s": gpu.WORKER_PING_SECS,
            "http2_keepalive_timeout_s": gpu.WORKER_PING_TIMEOUT_SECS})
        #: a blob it lacks costs a round trip to the desk: many in flight, over several connections, each tunnel its own
        #: TCP flow
        self.assertEqual(len(grpc["endpoints"]), gpu.TUNNELS)
        self.assertGreaterEqual(len(grpc["endpoints"]) * grpc["connections_per_endpoint"], gpu.TUNNEL_CONNECTIONS)
        #: an entry that reads no Volume reads its disk, then the router
        entry = {**entry, "reach": {**entry["reach"], "reads": ["disk", "tier"], "writes": ["disk", "tier"]}}
        plain = {s["name"]: s for s in gpu.worker_config(entry, box_modal.MOUNT)["stores"]}
        self.assertEqual(plain["BOX_CAS"]["fast_slow_union"]["slow"], {"ref_store": {"name": "ROUTER_CAS"}})
        #: an entry that reads a Volume its box has not is refused
        entry = {**entry, "reach": {**entry["reach"], "reads": ["volume", "tier"], "writes": ["tier"]}}
        with self.assertRaises(SystemExit):
            gpu.worker_config(entry)

    def test_ssh_reaches_a_box_behind_its_provider_s_tcp_tunnel(self):
        argv = gpu.ssh_argv({"ssh_key": "/k"}, "203.0.113.9:40001", "true")
        self.assertEqual(argv[:5], ["ssh", "-i", "/k", "-p", "40001"])
        self.assertIn("root@203.0.113.9", argv)
        tunnel = gpu.tunnel_argv({"ssh_key": "/k"}, "203.0.113.9:40001", 50361)
        self.assertEqual(tunnel[3:5], ["-p", "40001"])
        self.assertIn("50361:127.0.0.1:50361", tunnel)
        self.assertNotIn("-p", gpu.ssh_argv({"ssh_key": "/k"}, "203.0.113.7", "true"))


class Lifecycle(_Modal):
    def setUp(self):
        super().setUp()
        self.commands = []

        def ssh(settings, address, command, timeout=600, stdin=None, user="root"):
            self.commands.append((command, stdin))
            out = json.dumps({"touched": 3, "evicted": 1}) if command == box_modal.WORKER["end"] else "1"
            return mock.Mock(returncode=0, stdout=out, stderr="")

        for target, name, value in ((gpu, "ssh", ssh), (gpu, "reach", lambda *a, **k: True),
                                    (gpu, "open_tunnel", lambda *a, **k: [os.getpid()]),
                                    (router, "ensure", lambda *a, **k: None),
                                    (box_modal, "arm_watchdog", lambda *a, **k: 1),
                                    (gpu, "_arm_minder", lambda *a, **k: 1),
                                    (box_modal.time, "sleep", lambda *a: None)):
            patcher = mock.patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_start_sets_the_sandbox_up_and_destroy_ends_its_session_and_books_it(self):
        self.assertEqual(gpu.start(15), 0)
        self.assertTrue((self.root / "cache" / "router" / "gpu" / "modal.json").is_file())
        #: a sandbox's cold start is its own kind, labelled with whether the Volume held the cache
        start = gpu.read_state("modal")["start"]
        self.assertEqual((start["kind"], start["volume_warm"]), ("sandbox", True))
        #: its idle end holds the provider's declared cold start until three of its kind exist
        self.assertIn(f"echo {box_modal.COLD_START_SECS} > /etc/fsla-box/idle-hold",
                      [s for c, s in self.commands if c == "bash -s"][0])
        #: its billing begins at the sandbox's creation, as the provider declares
        self.assertIsNotNone(start["billing_begins"])
        setup = [stdin for command, stdin in self.commands if command == "bash -s"]
        self.assertTrue(setup and "fsla-box-end" in setup[0])
        written = [(c, s) for c, s in self.commands if gpu.BOX_CONFIG in c]
        self.assertTrue(written[0][0].endswith(box_modal.WORKER["restart"]))
        stores = {s["name"] for s in json.loads(written[0][1])["stores"]}
        self.assertEqual(stores, {"BOX_DISK", "ROUTER_CAS", "ROUTER_AC", "BOX_CAS", "VOLUME"})
        self.assertIn("/vol/cas", written[0][1])
        with self.assertRaisesRegex(SystemExit, "destroy"):
            gpu.stop()
        with mock.patch.object(gpu, "close_tunnel"):
            self.assertEqual(gpu.destroy(), 0)
        self.assertIn(box_modal.WORKER["end"], [c for c, _ in self.commands])
        self.assertIsNone(gpu.read_state("modal"))
        session = json.loads(self.book.read_text())["sessions"][-1]
        self.assertEqual((session["vm"], session["gone"], session["end"]), ("sb-1", True, {"touched": 3, "evicted": 1}))

    def test_the_volume_is_warmed_before_the_sandbox_is_made_and_its_window_kept(self):
        from fsla_devtools.graph import warmup

        folder = warmup.folder()
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "ws.json").write_text(json.dumps({"workspace": "/ws", "locks": "x", "archives": [
            {"sha256": "cd" * 32, "urls": ["https://x/c.whl"], "kind": "zip", "name": "c"}]}))
        self.assertEqual(gpu.start(15), 0)
        #: (its rates read first: the book counts actual dollars)
        verbs = [v for v, _ in self.calls() if v != "rates"]
        #: the Volume's markers read, its warm-up's sandbox run, then the GPU sandbox made: its mount holds the warm-up
        self.assertEqual(verbs[:3], ["warmed", "warm", "create"])
        warm = gpu.read_state("modal")["start"]["warm"]
        self.assertEqual((warm["fetched"], warm["archives"]), (1, 1))
        self.assertEqual(json.loads(self.book.read_text())["sessions"][-1]["purpose"], "warm-up")

    def record(self, *shas):
        from fsla_devtools.graph import warmup

        folder = warmup.folder()
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "ws.json").write_text(json.dumps({"workspace": "/ws", "locks": "x", "archives": [
            {"sha256": sha, "urls": ["https://x/c.whl"], "kind": "zip", "name": "c"} for sha in shas]}))

    def created(self):
        return [a for v, a in self.calls() if v == "create"]

    def test_the_warm_up_s_snapshot_is_the_image_the_sandbox_is_made_from_and_a_later_start_reuses_it(self):
        self.record("cd" * 32)
        self.assertEqual(gpu.start(15), 0)
        warm = [a for v, a in self.calls() if v == "warm"][0]
        #: the sandbox is snapshotted, and its program bakes the store where the GPU sandbox keeps its own
        self.assertTrue(warm["snapshot"])
        self.assertEqual(self.created()[0]["baked_image"], "im-baked")
        self.assertEqual(gpu.read_state("modal")["start"]["warm"]["baked"]["baked"], 3)
        with mock.patch.object(gpu, "close_tunnel"):
            gpu.destroy()
        #: the Volume's markers name the archive and the image is recorded: no warm-up sandbox, the same image
        (self.sdk / "state.json").write_text(json.dumps({"marks": ["cd" * 32]}))
        self.assertEqual(gpu.start(15), 0)
        self.assertEqual([v for v, _ in self.calls() if v == "warm"], ["warm"])
        self.assertEqual(self.created()[1]["baked_image"], "im-baked")

    def test_other_archives_are_another_key_and_a_dropped_image_is_baked_again(self):
        self.record("cd" * 32)
        self.assertEqual(gpu.start(15), 0)
        with mock.patch.object(gpu, "close_tunnel"):
            gpu.destroy()
        self.record("cd" * 32, "ef" * 32)
        (self.sdk / "state.json").write_text(json.dumps({"marks": ["cd" * 32, "ef" * 32]}))
        self.assertEqual(gpu.start(15), 0)
        #: every archive marked, but none baked for this set: the warm-up's sandbox runs, to bake
        self.assertEqual([v for v, _ in self.calls() if v == "warm"], ["warm", "warm"])
        #: an image past its ttl is not used
        p = self.provider()
        key = next(iter(json.loads(p.baked_file().read_text())))
        self.assertEqual(p.baked_image(key), "im-baked")
        self.assertIsNone(p.baked_image(key, now=time.time() + 26 * 86400))

    def test_the_setup_prefetches_the_baked_variants_detached(self):
        text = box_modal.setup_script({"cache_max_gb": 1}, gpu.BOX_ROOT)
        self.assertIn(f"cd {gpu.BOX_ROOT}/cas.exec/d2 && setsid nohup sh -c 'ls | xargs -P 32 -n 100 cat > /dev/null'", text)

    def test_the_bake_s_store_is_where_the_worker_keeps_its_own(self):
        self.assertEqual(box_modal.BAKE_ROOT, gpu.BOX_ROOT)

    def test_a_sandbox_s_worst_case_is_its_cap_and_a_minute_and_it_is_booked_no_longer(self):
        p = self.provider()
        self.host([{"modal": self.settings(run_usd=round(p.cost(6, 6), 4)),
                    "platforms": ["modal_h100", "modal_h100_exclusive"]}])
        self.assertEqual(gpu.start(5), 0)
        state = gpu.read_state("modal")
        state["box"]["created"] -= 3600
        state["box"]["running_since"] -= 3600
        gpu.write_state(state, "modal")
        with mock.patch.object(gpu, "close_tunnel"):
            gpu.destroy()
        session = json.loads(self.book.read_text())["sessions"][-1]
        self.assertEqual((session["minutes"], session["running_minutes"]), (6, 6))

    def test_a_start_past_the_run_cap_creates_nothing(self):
        self.host([{"modal": self.settings(run_usd=0.5), "platforms": ["modal_h100", "modal_h100_exclusive"]}])
        with self.assertRaisesRegex(SystemExit, "a start's cap"):
            gpu.start(15)
        self.assertEqual([v for v, _ in self.calls() if v != "rates"], [])


class Sample(unittest.TestCase):
    def test_the_modal_sample_routes_modal_s_platforms_to_its_sandboxes_and_the_clock_lock_to_the_box(self):
        where = Path(__file__).resolve().parents[1] / "samples" / "dev-config" / "modal"
        with mock.patch.dict(os.environ, {config.POINTER: str(where)}):
            config.reload()
            try:
                settings = router.settings()
                self.assertIsNone(router.invalid(config.machine("router.router")))
                cfg = router.nativelink_config(settings)
            finally:
                config.reload()
        routes = cfg["schedulers"][0]["platform_router"]["routes"]
        #: the need sets, most specific first: the clock lock the box's alone (Modal withholds it), the others placed
        #: between Modal and the box in the config's order
        self.assertEqual([r["place"] for r in routes], [["NEBIUS_1"], ["MODAL_0", "NEBIUS_1"], ["MODAL_0", "NEBIUS_1"]])
        self.assertEqual([r["match"].get("gpu_clock_lock") for r in routes], ["granted", None, None])
        self.assertIn("placer", cfg["schedulers"][0]["platform_router"])


class Withheld(_Modal):
    def test_a_modal_platform_granting_the_clock_lock_is_refused(self):
        self.host([{"modal": self.settings(), "platforms": ["h100"]}], [BOX])
        with self.assertRaisesRegex(SystemExit, r"grants \['gpu_clock_lock'\]: a modal box cannot offer it"):
            router.providers(router.settings())


class Providers(_Modal):
    def test_each_provider_entry_has_its_box_and_no_provider_ranks_over_another(self):
        self.host([{"nebius": self.nebius(), "platforms": ["h100"]},
                   {"modal": self.settings(), "platforms": ["modal_h100", "modal_h100_exclusive"]}],
                  [BOX, SHARED, EXCLUSIVE])
        self.assertIsNone(router.invalid(config.machine("router.router")))
        for kind, names in (("nebius", ["h100"]), ("modal", ["modal_h100", "modal_h100_exclusive"])):
            #: the rented box's start read its host agent's offer (Modal's sandbox has no agent)
            agent = {"ok": True, "offers": ["gpu_lock", "lock_clock"]} if kind == "nebius" else None
            gpu.write_state({"kind": kind, "state": "running", "tunnel": os.getpid(), "platforms": names,
                             "box": {"kind": kind, "id": kind, "name": kind}, "agent": agent}, kind)
        #: the config's order: which provider runs a step is the router's at dispatch, never Bazel's
        self.assertEqual([p["name"] for p in platforms.remote()], ["h100", "modal_h100", "modal_h100_exclusive"])
        #: the box's platform alone grants the clock lock: a measurement needing it routes there
        self.assertEqual([p["name"] for p in platforms.remote() if "gpu_clock_lock" in p["grants"]], ["h100"])
        #: a box whose agent offered no clock lock keeps the need set's grant: the router places a clock-lock step
        #: only on a box whose agent offers it (tests/test_placement.py, Clock)
        state = gpu.read_state("nebius")
        gpu.write_state({**state, "agent": {"ok": True, "offers": ["gpu_lock"]}}, "nebius")
        self.assertEqual([p["name"] for p in platforms.remote() if "gpu_clock_lock" in p["grants"]], ["h100"])

    def test_the_single_state_of_before_is_an_older_record_of_its_kind_s_alone(self):
        self.host([{"nebius": self.nebius(), "platforms": ["h100"]},
                   {"modal": self.settings(), "platforms": ["modal_h100"]}], [BOX, SHARED])
        legacy = self.root / "cache" / "gpu" / gpu.LEGACY
        legacy.parent.mkdir(parents=True)
        legacy.write_text(json.dumps({"kind": "nebius", "state": "running", "box": {"id": "vm-1"}}))
        self.assertIsNone(gpu.read_state("nebius"))
        self.assertEqual(gpu.legacy_record("nebius"), legacy)
        self.assertIsNone(gpu.legacy_record("modal"))


if __name__ == "__main__":
    unittest.main()


class SandboxHolds(unittest.TestCase):
    """T166's live proof (2026-11-29): under Modal's gVisor an action wrote /usr -- linux-sandbox's read-only binds do
    not hold there -- so Modal's actions hold no sandbox feature, and an entry declaring one is refused: a declared
    feature is a guarantee. A box holds both."""

    def test_modal_holds_no_sandbox_feature_and_an_entry_naming_one_is_refused(self):
        from fsla_devtools.graph import router

        self.assertEqual((boxes.sandbox_holds("modal"), boxes.sandbox_holds("nebius")),
                         ((), ("filesystem", "network")))
        self.assertEqual(router.PROVIDER_SANDBOX["modal"], [])
        why = router._provider_invalid("modal", {"key_file": "/k", "sandbox": ["filesystem"]})
        self.assertIn("sandbox names ['filesystem'], which its actions cannot hold (it holds none)", why)


class Boot(unittest.TestCase):
    """The sandbox's own command writes sshd's pid where the idle end reads it."""

    def test_the_set_up_runs_before_sshd_is_backgrounded(self):
        from fsla_devtools.graph import box_modal_sdk

        #: an and-list ending in `sshd ... &` backgrounds its mkdir with it, and the pid's write races the directory
        #: (2026-11-29, live: no pid file, so the idle end's kill could not end the sandbox)
        setup, rest = box_modal_sdk.BOOT.split("|| exit 1; ", 1)
        self.assertIn("mkdir -p /root/.ssh /run/sshd /run/fsla-box", setup)
        self.assertTrue(rest.startswith("/usr/sbin/sshd -D "))
        self.assertIn("& echo $! > /run/fsla-box/sshd.pid; wait", rest)
        with tempfile.TemporaryDirectory() as tmp:
            boot = box_modal_sdk.BOOT.replace("/root/.ssh", f"{tmp}/ssh").replace("/run/sshd", f"{tmp}/sshd").replace(
                "/run/fsla-box", f"{tmp}/box").replace("ssh-keygen -A", "true").replace(
                "/usr/sbin/sshd -D", "sleep 0.3; true").replace("/etc/hosts", f"{tmp}/hosts")
            named = box_modal_sdk.hosts("grpcs://remote.buildbuddy.io", {"192.0.2.10", "192.0.2.9"})
            done = subprocess.run(["bash", "-c", boot, "boot", "ssh-ed25519 AAAA", named], capture_output=True,
                                  text=True, timeout=30)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertTrue((Path(tmp) / "box" / "sshd.pid").read_text().strip().isdigit())
            #: A0: BuildBuddy by its name at its addresses, no resolver asked
            self.assertEqual((Path(tmp) / "hosts").read_text(),
                             "192.0.2.10 remote.buildbuddy.io\n192.0.2.9 remote.buildbuddy.io\n")


class BillingReport(unittest.TestCase):
    """The app's hourly report, asked a week at a time: Modal refuses one spanning more than 7 days (2026-11-29)."""

    def test_a_month_is_asked_in_weeks_and_only_the_app_s_rows_kept(self):
        from fsla_devtools.graph import box_modal_sdk

        spans = []

        class Billing:
            def report(self, start, end, resolution):
                self.assertion(start, end, resolution)
                return [types.SimpleNamespace(object_id="ap-1", description="fsla-box", interval_start=start, cost=1),
                        types.SimpleNamespace(object_id="ap-2", description="other", interval_start=start, cost=5)]

            def assertion(self, start, end, resolution):
                spans.append((start, end))
                if end - start > dt.timedelta(days=7) or resolution != "h":
                    raise AssertionError("Billing report range limit exceeded")

        fake = types.SimpleNamespace(
            App=types.SimpleNamespace(lookup=lambda name, create_if_missing: types.SimpleNamespace(app_id="ap-1")),
            Workspace=types.SimpleNamespace(from_context=lambda: types.SimpleNamespace(billing=Billing())))
        start = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=20)).strftime("%Y-%m-%d")
        with mock.patch.dict(sys.modules, {"modal": fake}):
            reply = box_modal_sdk.billing({"app": "fsla-box", "start": start})
        self.assertGreaterEqual(len(spans), 3)
        self.assertEqual([s for s, _ in spans[1:]], [e for _, e in spans[:-1]])
        self.assertEqual(len(reply["items"]), len(spans))
        self.assertTrue(all(i["object_id"] == "ap-1" for i in reply["items"]))
