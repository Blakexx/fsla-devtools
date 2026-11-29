"""The router (fsla_devtools.graph.router) and the credential helper (fsla_devtools.graph.credentials): the dev config's
router is refused where its tiers or executors are malformed; NativeLink's config is the router test's (the local tiers,
BuildBuddy's last and written through, the AC over a completeness check, the Execute key forwarded) with each key's
place holding its file's path; past the seam (more than one executor, a Nebius box) the router is refused; the machine rc
points Bazel at it and hands every key to the credential helper, never to an rc; the check reads a key file's existence
and mode, never its bytes; and the lifecycle -- a fake NativeLink of the pinned release's name, so no test downloads --
starts one router, reuses it, restarts it on a changed config, fills its keys through a pipe (none on its command line,
in its environment or its log) and stops it, by hand and under the idle rule. Every key here is a dummy."""
from __future__ import annotations

import io
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from fsla_devtools import config, pinned
from fsla_devtools.graph import credentials, front_door, platforms, router

KEY = "dummy-router-key-0123456789"
DIRECT = "dummy-direct-key-9876543210"

#: a NativeLink of the pin's name: `--version` says the pin's text; run on a config it records it, prints a line that
#: carries its key header, and answers /status on the config's port
FAKE = '''#!/usr/bin/env python3
import http.server, json, sys
from pathlib import Path
if sys.argv[1:] == ["--version"]:
    print("nativelink 1.9.0")
    sys.exit(0)
text = open(sys.argv[1]).read()
Path(__file__).with_name("seen.json").write_text(text)
cfg = json.loads(text)
headers = [s["grpc"]["headers"] for s in cfg["stores"] if "grpc" in s]
print("starting; store headers", json.dumps(headers), flush=True)
port = int(cfg["servers"][0]["listener"]["http"]["socket_address"].rsplit(":", 1)[1])
class Status(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200 if self.path == "/status" else 404)
        self.end_headers()
        self.wfile.write(b"[]")
    def log_message(self, *args):
        pass
print("Ready, listening on", port, flush=True)
http.server.HTTPServer(("127.0.0.1", port), Status).serve_forever()
'''


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Machine(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        for name in ("config", "ssd", "hdd", "keys", "locks", "outputs"):
            (self.root / name).mkdir()
        self.key = self.root / "keys" / "router.key"
        self.key.write_text(KEY + "\n")
        self.key.chmod(0o600)
        self.direct = self.root / "keys" / "direct.key"
        self.direct.write_text(DIRECT + "\n")
        self.direct.chmod(0o600)
        patcher = mock.patch.dict(os.environ, {config.POINTER: str(self.root / "config")})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.host()
        self.addCleanup(config.reload)

    def routed(self, **over) -> dict:
        value = {"cache": [{"path": str(self.root / "ssd"), "size_gb": 2}, {"path": str(self.root / "hdd"), "size_gb": 100},
                           {"buildbuddy": {"key_file": str(self.key)}}],
                 "executors": [{"buildbuddy": {"key_file": str(self.key)}, "platforms": ["host"]}]}
        return value | over

    def host(self, **keys):
        keys = {"build_cache": str(self.root / "cache"), "tools_dir": str(self.root / "tools"),
                "lock_dir": str(self.root / "locks"), "bazel_output_roots": [str(self.root / "outputs")]} | keys
        (self.root / "config" / "host.json").write_text(json.dumps(keys))
        config.reload()


class Schema(Machine):
    def test_the_router_test_s_shape_is_valid_and_takes_its_default_port(self):
        self.assertIsNone(router.invalid(self.routed()))
        self.host(remote="router", router=self.routed())
        self.assertEqual(router.settings()["port"], router.DEFAULT_PORT)
        self.assertEqual(router.mode(), "router")

    def test_the_default_path_is_local_and_has_no_router(self):
        self.assertEqual(router.mode(), "local")
        self.assertIsNone(router.settings())
        self.assertIsNone(router.executor())

    def test_malformed_routers_are_refused_naming_why(self):
        bb = {"buildbuddy": {"key_file": str(self.key)}}
        cases = {
            "the BuildBuddy tier is the last": self.routed(cache=[bb, {"path": "/x", "size_gb": 2}]),
            "needs the BuildBuddy cache tier": self.routed(cache=[{"path": "/x", "size_gb": 2}]),
            "is served by executors 0 and 1": self.routed(executors=[
                {"buildbuddy": {"key_file": "/k"}, "platforms": ["host"]},
                {"nebius": {"key_file": "/n", "image": "fsla-box", "policy": "spot"}, "platforms": ["host"]}]),
            "nebius takes": self.routed(executors=[{"nebius": {"key_file": "/n"}, "platforms": ["h100"]}]),
            "unknown ['tiers']": {"cache": [], "tiers": []},
            "at least one tier on this machine": self.routed(cache=[bb]),
            "also holds the AC's": self.routed(cache=[{"path": "/x", "size_gb": 1}, bb]),
            "two cache tiers share a path": self.routed(cache=[{"path": "/x", "size_gb": 2},
                                                               {"path": "/x", "size_gb": 3}, bb]),
            "platforms is a list": self.routed(executors=[{"buildbuddy": {"key_file": "/k"}, "platforms": []}]),
        }
        for why, value in cases.items():
            with self.subTest(why):
                self.assertIn(why, router.invalid(value) or "")

    def test_the_dev_config_refuses_a_malformed_router_and_the_two_paths_at_once(self):
        self.host(remote="router", router={"cache": []})
        with self.assertRaises(SystemExit) as refused:
            config.machine("host.router")
        self.assertIn("cache is a list of tiers", str(refused.exception))
        self.host(remote="router")
        with self.assertRaises(SystemExit) as refused:
            router.mode()
        self.assertIn("router is null", str(refused.exception))
        self.host(remote="router", router=self.routed(), remote_executor="grpcs://remote.buildbuddy.io")
        with self.assertRaises(SystemExit) as refused:
            router.mode()
        self.assertIn("set remote_executor null", str(refused.exception))
        self.host(remote="worker")
        with self.assertRaises(SystemExit):
            router.mode()


class NativeLinkConfig(Machine):
    def stores(self, value: dict) -> dict:
        return {s["name"]: s for s in router.nativelink_config(router.expanded(value))["stores"]}

    def test_the_cas_is_the_tiers_fastest_first_then_buildbuddy_written_through(self):
        stores = self.stores(self.routed())
        self.assertEqual(stores["TIER0"]["filesystem"]["content_path"], f"{self.root / 'ssd'}/cas")
        self.assertEqual(stores["TIER1"]["filesystem"]["eviction_policy"]["max_bytes"], 99 * router.GIB)
        self.assertEqual(stores["LOCAL0"]["fast_slow"], {"fast": {"ref_store": {"name": "TIER0"}},
                                                         "slow": {"ref_store": {"name": "TIER1"}}})
        self.assertEqual(stores["CAS"]["fast_slow"], {"fast": {"ref_store": {"name": "LOCAL0"}},
                                                      "slow": {"ref_store": {"name": "BB_CAS"}}})
        self.assertEqual(stores["BB_CAS"]["grpc"]["endpoints"][0]["address"], router.BUILDBUDDY)

    def test_the_ac_is_a_local_tier_over_a_completeness_check_of_buildbuddy_s(self):
        ac = self.stores(self.routed())["AC"]["fast_slow"]
        self.assertEqual(ac["fast"]["filesystem"]["content_path"], f"{self.root / 'hdd'}/ac")
        self.assertEqual(ac["slow"], {"completeness_checking": {"backend": {"ref_store": {"name": "BB_AC"}},
                                                                "cas_store": {"ref_store": {"name": "CAS"}}}})

    def test_the_scheduler_forwards_bazel_s_key_and_the_stores_hold_only_the_key_file_s_path(self):
        cfg = router.nativelink_config(router.expanded(self.routed()))
        text = json.dumps(cfg)
        self.assertEqual(cfg["schedulers"][0]["grpc"]["forward_headers"], [router.HEADER])
        self.assertEqual(cfg["servers"][0]["services"]["execution"][0]["scheduler"], "EXECUTOR")
        self.assertEqual(cfg["servers"][0]["listener"]["http"]["socket_address"], "127.0.0.1:50051")
        self.assertIn(f'"@@KEY:{self.key}@@"', text)
        self.assertNotIn(KEY, text)

    def test_a_cache_only_router_serves_no_execution(self):
        cfg = router.nativelink_config(router.expanded(self.routed(executors=[])))
        self.assertNotIn("schedulers", cfg)
        self.assertNotIn("execution", cfg["servers"][0]["services"])

    def test_a_local_only_cache_has_no_buildbuddy_store(self):
        stores = self.stores({"cache": [{"path": str(self.root / "hdd"), "size_gb": 10}]})
        self.assertEqual(stores["CAS"], {"name": "CAS", "ref_store": {"name": "TIER0"}})
        self.assertIn("filesystem", stores["AC"])
        self.assertNotIn("BB_CAS", stores)

    def test_past_the_seam_the_router_is_refused(self):
        nebius = {"nebius": {"key_file": "/n", "image": "fsla-box", "policy": "spot"}, "platforms": ["h100"]}
        two = router.expanded(self.routed(executors=[*self.routed()["executors"], nebius]))
        with self.assertRaises(SystemExit) as refused:
            router.served(two)
        self.assertIn("Blake's to rule", str(refused.exception))
        with self.assertRaises(SystemExit) as refused:
            router.served(router.expanded(self.routed(executors=[nebius])))
        self.assertIn("does not serve a nebius executor", str(refused.exception))

    def test_the_keys_are_filled_from_their_files_and_scrubbed_from_every_line(self):
        text = json.dumps(router.nativelink_config(router.expanded(self.routed())))
        full, keys = router.filled(text)
        self.assertEqual(keys, [KEY])
        self.assertEqual(json.loads(full)["stores"][-4]["grpc"]["headers"], {router.HEADER: KEY})
        self.assertNotIn("@@KEY", full)
        self.assertNotIn(KEY, router.scrub(f"\x1b[32mINFO\x1b[0m sent {KEY}\n", keys))
        self.assertEqual(router.scrub('x-buildbuddy-api-key: "other-key-value"', []),
                         'x-buildbuddy-api-key: "<redacted>"')


class MachineRc(Machine):
    def rc(self) -> str:
        return front_door.machine_rc().read_text()

    def test_the_router_is_the_cache_and_the_executor_and_its_key_goes_to_the_helper(self):
        self.host(remote="router", router=self.routed(port=50123), remote_upload=True)
        text = self.rc()
        self.assertIn("common --remote_cache=grpc://localhost:50123", text)
        self.assertIn("build --remote_executor=grpc://localhost:50123", text)
        self.assertIn(front_door.REMOTE_STRATEGY, text)
        #: the BuildBuddy tier writes every upload through: a local result is never uploaded
        self.assertIn("build --noremote_upload_local_results", text)
        self.assertRegex(text, r"common --credential_helper=localhost=\S+/credential-helper-[0-9a-f]{12}\n")
        self.assertNotIn(KEY, text)

    def test_a_cache_only_router_names_no_executor(self):
        self.host(remote="router", router=self.routed(executors=[]))
        text = self.rc()
        self.assertIn("--remote_cache=grpc://localhost:50051", text)
        self.assertNotIn("--remote_executor", text)
        self.assertNotIn("--credential_helper=localhost", text)

    def test_the_direct_path_s_key_goes_to_the_helper_for_buildbuddy(self):
        self.host(remote_executor="grpcs://remote.buildbuddy.io", buildbuddy_key_file=str(self.direct))
        text = self.rc()
        self.assertIn("--remote_executor=grpcs://remote.buildbuddy.io", text)
        self.assertIn("common --credential_helper=remote.buildbuddy.io=", text)
        self.assertNotIn("--remote_cache", text)
        self.assertNotIn(DIRECT, text)

    def test_the_default_path_names_no_remote_and_no_helper(self):
        text = self.rc()
        self.assertNotIn("--remote_cache", text)
        self.assertNotIn("--remote_executor", text)
        self.assertNotIn("--credential_helper", text)

    def test_gpu_platforms_are_registered_under_the_router_s_executor(self):
        pool = {"name": "h100", "arch": "sm_90a", "backend": "executor"}
        self.host(gpu_platforms=[pool])
        self.assertEqual(platforms.remote(), [])
        self.host(gpu_platforms=[pool], remote="router", router=self.routed())
        self.assertEqual([p["name"] for p in platforms.remote()], ["h100"])


class CredentialHelper(Machine):
    def test_a_host_in_scope_gets_its_key_and_any_other_none(self):
        self.host(remote="router", router=self.routed(), buildbuddy_key_file=str(self.direct))
        self.assertEqual(credentials.answer({"uri": "grpc://localhost:50051"}), {"headers": {router.HEADER: [KEY]}})
        self.assertEqual(credentials.answer({"uri": "grpcs://remote.buildbuddy.io"}),
                         {"headers": {router.HEADER: [DIRECT]}})
        self.assertEqual(credentials.answer({"uri": "https://github.com/x.tar.gz"}), {"headers": {}})

    def test_bazel_runs_the_wrapper_and_reads_the_header(self):
        self.host(remote="router", router=self.routed())
        wrapper = credentials.wrapper()
        self.assertNotIn(KEY, wrapper.read_text())
        run = subprocess.run([str(wrapper), "get"], input='{"uri": "grpc://localhost:50051"}', capture_output=True,
                             text=True, env={"PATH": os.environ.get("PATH", "/usr/bin:/bin")})
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(json.loads(run.stdout), {"headers": {router.HEADER: [KEY]}})

    def test_a_missing_key_file_is_named_and_its_key_is_never_printed(self):
        self.host(buildbuddy_key_file=str(self.root / "keys" / "absent.key"))
        with self.assertRaises(SystemExit) as refused:
            credentials.answer({"uri": "grpcs://remote.buildbuddy.io"})
        self.assertIn("absent.key", str(refused.exception))


class Check(Machine):
    def rows(self) -> list[tuple[bool, str, str]]:
        return router.checks()

    def failing(self) -> list[str]:
        return [what for ok, what, _ in self.rows() if not ok]

    def test_an_unmounted_tier_and_a_loose_or_missing_key_file_are_named(self):
        value = self.routed()
        value["cache"][1]["path"] = str(self.root / "unmounted")
        value["executors"][0]["buildbuddy"]["key_file"] = str(self.root / "keys" / "absent.key")
        self.key.chmod(0o644)
        self.host(remote="router", router=value)
        failing = " | ".join(self.failing())
        self.assertIn("unmounted", failing)
        self.assertIn("readable by others (mode 644)", failing)
        self.assertIn("absent.key is missing", failing)

    def test_a_key_file_is_checked_by_its_mode_and_never_read(self):
        self.key.chmod(0o200)  # unreadable: a check that read it would fail
        self.host(remote="router", router=self.routed())
        rows = self.rows()
        self.assertTrue(all(ok for ok, what, _ in rows if "key file" in what))
        self.key.chmod(0o600)

    def test_past_the_seam_and_an_undeclared_platform_are_named(self):
        nebius = {"nebius": {"key_file": str(self.key), "image": "fsla-box", "policy": "spot"}, "platforms": ["h100"]}
        self.host(remote="router", router=self.routed(executors=[*self.routed()["executors"], nebius]))
        failing = " | ".join(self.failing())
        self.assertIn("Blake's to rule", failing)
        self.assertIn("['h100'] this machine does not declare", failing)

    def test_the_default_path_is_one_row(self):
        self.assertEqual(self.rows(), [(True, "build path \"local\": every action on this machine", "")])


class Samples(unittest.TestCase):
    """The README's sample dev configs (samples/dev-config/): each reads under the schema; the router's serves
    BuildBuddy once its Nebius entry, past the seam, is deleted."""
    SAMPLES = Path(__file__).resolve().parents[1] / "samples" / "dev-config"

    def read(self, name: str):
        with mock.patch.dict(os.environ, {config.POINTER: str(self.SAMPLES / name)}):
            config.reload()
            try:
                return router.mode(), router.settings()
            finally:
                config.reload()

    def test_the_local_sample_is_the_default_path(self):
        self.assertEqual(self.read("local"), ("local", None))

    def test_the_router_sample_reads_and_its_nebius_entry_is_past_the_seam(self):
        path, settings = self.read("router")
        self.assertEqual(path, "router")
        self.assertEqual([next(iter(e)) for e in settings["executors"]], ["buildbuddy", "nebius"])
        self.assertFalse(settings["cache"][0]["path"].startswith("~"))
        with self.assertRaises(SystemExit):
            router.served(settings)
        today = {**settings, "executors": settings["executors"][:1]}
        self.assertEqual(router.served(today)[0], "buildbuddy")
        self.assertIn("forward_headers", json.dumps(router.nativelink_config(today)))


class Lifecycle(Machine):
    def setUp(self):
        super().setUp()
        binary = self.root / "tools" / pinned.read_pin("nativelink")["archive_root"] / "nativelink"
        binary.parent.mkdir(parents=True)
        binary.write_text(FAKE.replace("#!/usr/bin/env python3", f"#!{sys.executable}", 1))
        binary.chmod(0o755)
        self.seen = binary.with_name("seen.json")
        self.port = free_port()
        self.addCleanup(self.stop)

    def stop(self):
        with redirect_stdout(io.StringIO()):
            router.main(["stop"])

    def start(self):
        with redirect_stderr(io.StringIO()):
            router.ensure()

    def configure(self, idle: int = 1200, **over):
        self.host(remote="router", router=self.routed(port=self.port, **over), server_idle_secs=idle)

    def test_one_router_starts_is_reused_and_restarts_on_a_changed_config(self):
        self.configure()
        self.start()
        first = router._state()
        self.assertTrue(router.healthy(self.port))
        self.start()
        self.assertEqual(router._state()["nativelink"], first["nativelink"])
        cache = self.routed()["cache"]
        cache[0]["size_gb"] = 3
        self.configure(cache=cache)
        self.start()
        second = router._state()
        self.assertNotEqual(second["nativelink"], first["nativelink"])
        self.assertFalse(router._alive(first["nativelink"]))

    def test_the_key_reaches_nativelink_through_a_pipe_and_nowhere_else(self):
        self.configure()
        self.start()
        state = router._state()
        seen = json.loads(self.seen.read_text())
        self.assertIn({router.HEADER: KEY}, [s["grpc"]["headers"] for s in seen["stores"] if "grpc" in s])
        cmdline = Path(f"/proc/{state['nativelink']}/cmdline").read_bytes().decode()
        self.assertRegex(cmdline, r"/dev/fd/\d+")
        self.assertNotIn(KEY, cmdline)
        self.assertNotIn(KEY, Path(f"/proc/{state['nativelink']}/environ").read_bytes().decode(errors="replace"))
        self.assertNotIn(KEY, Path(f"/proc/{state['supervisor']}/cmdline").read_bytes().decode())
        folder = router.state_dir()
        for _ in range(50):
            if "Ready" in (folder / "nativelink.log").read_text():
                break
            time.sleep(0.1)
        log = (folder / "nativelink.log").read_text()
        self.assertIn("<redacted>", log)
        for path in folder.iterdir():
            if path.is_file():
                self.assertNotIn(KEY, path.read_text(errors="replace"), path.name)

    def test_a_stop_by_hand_stops_nativelink(self):
        self.configure()
        self.start()
        pid = router._state()["nativelink"]
        self.stop()
        self.assertIsNone(router._state())
        self.assertFalse(router._alive(pid))
        self.assertFalse(router.healthy(self.port))

    def test_the_router_stops_itself_once_idle_with_no_bazel_server(self):
        self.configure(idle=1)
        self.start()
        pid = router._state()["nativelink"]
        for _ in range(100):
            if not router._alive(pid):
                break
            time.sleep(0.1)
        self.assertFalse(router._alive(pid))
        self.assertIsNone(router._state())

    def test_a_live_bazel_server_keeps_it_running(self):
        base = self.root / "outputs" / "base" / "server"
        base.mkdir(parents=True)
        (base / "server.pid.txt").write_text(str(os.getpid()))
        self.configure(idle=1)
        router.touch()
        os.utime(router.state_dir() / "used", (0, 0))
        self.assertFalse(router.idle())
        (base / "server.pid.txt").unlink()
        router.touch()
        self.assertFalse(router.idle())
        self.assertTrue(router.idle(time.time() + 5))

    def test_a_missing_tier_refuses_the_start_before_anything_runs(self):
        cache = self.routed()["cache"]
        cache[0]["path"] = str(self.root / "unmounted")
        self.configure(cache=cache)
        with self.assertRaises(SystemExit) as refused:
            self.start()
        self.assertIn("unmounted", str(refused.exception))
        self.assertIsNone(router._state())


if __name__ == "__main__":
    unittest.main()
