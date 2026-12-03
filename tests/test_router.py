"""The router (fsla_devtools.graph.router): the dev config's router is refused where its tiers or executors are
malformed; NativeLink's config is the router test's (the local tiers, BuildBuddy's last and written through, the AC over
a completeness check, the Execute key the grpc scheduler's own, read from its key file) with each key's place holding
its file's path; its executors are routed to by platform (the fork's platform_router: BuildBuddy the
default, each need set the providers serve a placed route among their simple schedulers, by its architecture,
grants, box image and own properties, and the placer on its socket), and routes that would take actions of another
platform served by other schedulers are refused; the machine rc
points Bazel at it and hands it no key (no rc, no helper); the check reads a key file's existence
and mode, never its bytes; and the lifecycle -- a fake NativeLink of the pinned release's name, so no test downloads --
starts one router, reuses it, restarts it on a changed config, fills its keys through a pipe (none on its command line,
in its environment or its log), stays up with no use and no Bazel server, and stops by hand; a start whose port
another router holds fails naming the holder, never reports that one up. Every key here is a dummy."""
from __future__ import annotations

import io
import json
import os
import socket
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

import fake_agent
from fake_reach import declared

from fsla_devtools import config, pinned
from fsla_devtools.graph import cache_reach, front_door, gpu, placement, platforms, router

KEY = "dummy-router-key-0123456789"
#: a provider's platform (every grant, its pool and a resource) and a BuildBuddy pool's
H100 = {"name": "h100", "arch": "sm_90a", "backend": "executor",
        "grants": ["gpu_counters", "gpu_clock_lock", "gpu_exclusive"],
        "exec_properties": {"Pool": "h100", "gpu_slots": "1"}}
POOL = {"name": "a100", "arch": "sm_90a", "backend": "executor", "exec_properties": {"Pool": "bb-a100"}}
DIRECT = "dummy-direct-key-9876543210"
#: the desk's card as `machine.devices` names it
CARD = {"name": "NVIDIA GeForce RTX 3080 Ti", "uuid": "GPU-2c48d680-1492-9fcd-4161-d9ef15b0f7bc", "driver": "610.88",
        "compute_cap": "8.6", "memory_mib": 12288}
#: a Modal sandbox's settings beside its key file (fsla_devtools.graph.box_modal.SETTINGS' required ones)
#: a Modal platform (its sandboxes grant no clock lock)
MODAL_H100 = {"name": "h100_modal", "arch": "sm_90a", "backend": "executor", "grants": [],
              "exec_properties": {"Pool": "modal", "gpu_slots": "1"}}
MODAL = {"book": "/modal-book.json", "log": "/modal.log", "ssh_key": "/key"}
#: a Nebius box's settings beside its key file (fsla_devtools.graph.box_nebius.SETTINGS' required ones)
NEBIUS = {"image": "fsla-box", "policy": "spot", "profile": "bench", "project": "project-1", "subnet": "subnet-1",
          "book": "/book.json", "log": "/api.log", "ssh_key": "/key"}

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
headers = [s["health"]["backend"]["grpc"]["headers"] for s in cfg["stores"]
           if "headers" in s.get("health", {}).get("backend", {}).get("grpc", {})]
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
        self.providers_key = self.root / "keys" / "providers.key"
        self.providers_key.write_text("dummy-providers-key-555\n")
        self.providers_key.chmod(0o600)
        patcher = mock.patch.dict(os.environ, {config.POINTER: str(self.root / "config")})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.host()
        self.addCleanup(config.reload)

    def routed(self, **over) -> dict:
        value = {"cache": [{"path": str(self.root / "ssd"), "size_gb": 2}, {"path": str(self.root / "hdd"), "size_gb": 100},
                           {"buildbuddy": {"key_file": str(self.key)}}],
                 "executors": [{"buildbuddy": {"key_file": str(self.key)}, "platforms": ["host"]}]}
        return declared(value | over)

    def boxed(self, **over) -> dict:
        """The router with BuildBuddy for the host platform and a BuildBuddy pool (a100), and a Nebius box for h100."""
        executors = [{"buildbuddy": {"key_file": str(self.key)}, "platforms": ["host", "a100"]},
                     {"nebius": {**NEBIUS, "key_file": "/n", "disk_gib": 100},
                      "platforms": ["h100"]}]
        cache = [*self.routed()["cache"][:-1], {"buildbuddy": {"key_file": str(self.key),
                                                               "providers_key_file": str(self.providers_key)}}]
        return declared(self.routed(executors=executors, cache=cache) | over)

    def host(self, **keys):
        keys = {"build_cache": str(self.root / "cache"), "tools_dir": str(self.root / "tools"),
                "agent_dir": fake_agent.locks_agent(self), "bazel_output_roots": [str(self.root / "outputs")]} | keys
        (self.root / "config" / "host.json").write_text(json.dumps(keys))
        config.reload()


class Schema(Machine):
    def test_the_router_test_s_shape_is_valid_and_takes_its_default_port(self):
        self.assertIsNone(router.invalid(self.routed()))
        self.host(remote="router", router=self.routed())
        self.assertEqual(router.settings()["port"], router.DEFAULT_PORT)
        self.assertEqual(router.mode(), "router")

    def test_the_default_path_is_the_local_only_router_of_the_desk_s_one_worker(self):
        self.assertEqual(router.mode(), "router")
        routing = router.settings()
        self.assertEqual((routing["executors"], routing["desk"]["platforms"]), ([], ["host"]))
        self.assertEqual(router.executor(), "grpc://localhost:50051")
        self.assertEqual([w["name"] for w in router.desk_workers(routing)], ["desk"])

    def test_malformed_routers_are_refused_naming_why(self):
        bb = {"buildbuddy": {"key_file": str(self.key)}}
        cases = {
            "the BuildBuddy tier is the last": self.routed(cache=[bb, {"path": "/x", "size_gb": 2}]),
            "needs the BuildBuddy cache tier": self.routed(cache=[{"path": "/x", "size_gb": 2}]),
            "is served by executors [0] and 1": self.routed(executors=[
                {"buildbuddy": {"key_file": "/k"}, "platforms": ["h100"]},
                {"nebius": {**NEBIUS, "key_file": "/n"}, "platforms": ["h100"]}]),
            "name ['nebius'] twice": self.routed(executors=[
                {"nebius": {**NEBIUS, "key_file": "/n"}, "platforms": ["h100"]},
                {"nebius": {**NEBIUS, "key_file": "/m"}, "platforms": ["h100_pcie"]}]),
            "names a platform twice": self.routed(executors=[
                {"nebius": {**NEBIUS, "key_file": "/n"}, "platforms": ["h100", "h100"]}]),
            "names its credentials' key_file": self.routed(executors=[
                *self.routed()["executors"], {"nebius": {"image": "fsla-box"}, "platforms": ["h100"]}]),
            "are strings or numbers": self.routed(executors=[
                *self.routed()["executors"], {"nebius": {"key_file": "/n", "ok": True}, "platforms": ["h100"]}]),
            "2 BuildBuddy entries": self.routed(executors=[
                {"buildbuddy": {"key_file": "/k"}, "platforms": ["host"]},
                {"buildbuddy": {"key_file": "/k"}, "platforms": ["a100"]}]),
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
        self.host(remote="router", router={"cache": [], "desk": {"reads": [], "writes": []}})
        with self.assertRaises(SystemExit) as refused:
            config.machine("router.router")
        self.assertIn("cache is a list of tiers", str(refused.exception))
        self.host(remote="router", router=None)
        with self.assertRaises(SystemExit) as refused:
            config.machine("router.router")
        self.assertIn("may not be null", str(refused.exception))
        #: the plain path and the direct executor are gone
        self.host(remote="local")
        with self.assertRaises(SystemExit) as refused:
            router.mode()
        self.assertIn("the plain local path is gone", str(refused.exception))
        self.host(remote_executor="grpcs://remote.buildbuddy.io")
        with self.assertRaises(SystemExit) as refused:
            config.machine("router.remote")
        self.assertIn("undeclared key(s) ['remote_executor']", str(refused.exception))


class Reach(Machine):
    """THE REACH TABLE (fsla_devtools.graph.cache_reach): every tier named, the desk's and each executor's reads (nearest
    first) and writes declared, every store chain derived from them, and THE PRESENCE RULE handed to the fork."""

    def table(self) -> dict:
        """Blake's table (2026-11-29) on this test's tiers: BuildBuddy reads and writes itself; the desk reads its disk,
        ssd, hdd, BuildBuddy and writes ssd and hdd; the box its disk, the desk's tiers, BuildBuddy, writing its disk
        and the desk's; Modal its Volume, the desk's tiers, BuildBuddy, writing its Volume and the desk's."""
        value = self.boxed()
        value["executors"].append({"modal": {**MODAL, "key_file": "/m"}, "platforms": ["h100_modal"],
                                   "reads": ["volume", "ssd", "hdd", "buildbuddy"], "writes": ["volume", "ssd", "hdd"]})
        return value

    def test_blake_s_table_is_valid_and_is_the_table(self):
        self.host(gpu_platforms=[H100, POOL, MODAL_H100])
        value = self.table()
        self.assertIsNone(router.invalid(value))
        t = cache_reach.table(router.expanded(value))
        self.assertEqual(t["entries"], {
            "desk": {"reads": ["disk", "ssd", "hdd", "buildbuddy"], "writes": ["ssd", "hdd"]},
            "buildbuddy": {"reads": ["buildbuddy"], "writes": ["buildbuddy"]},
            "nebius": {"reads": ["disk", "ssd", "hdd", "buildbuddy"], "writes": ["disk", "ssd", "hdd"]},
            "modal": {"reads": ["volume", "ssd", "hdd", "buildbuddy"], "writes": ["volume", "ssd", "hdd"]}})
        self.assertEqual({n: v["kind"] for n, v in t["tiers"].items()},
                         {"ssd": "local", "hdd": "local", "buildbuddy": "buildbuddy"})
        self.assertEqual(t["own"]["modal"], ["disk", "volume"])

    def test_a_reach_that_is_not_declared_or_does_not_hold_is_refused_naming_why(self):
        value = self.table()
        nebius, modal = value["executors"][1], value["executors"][2]
        bare_bb = {"name": "buildbuddy", "buildbuddy": {"key_file": str(self.key)}}
        cases = {
            'cache tier 0 is {"name"': {**value, "cache": [{k: v for k, v in value["cache"][0].items() if k != "name"},
                                                 *value["cache"][1:]]},
            "share a name": {**value, "cache": [value["cache"][0], {**value["cache"][1], "name": "ssd"},
                                                 value["cache"][2]]},
            "is an entry's own tier's": {**value, "cache": [{**value["cache"][0], "name": "disk"}, *value["cache"][1:]]},
            "and no \"desk\"": {k: v for k, v in value.items() if k != "desk"},
            'the tiers it "reads" and "writes"': {**value, "executors": [
                *value["executors"][:1], {k: v for k, v in nebius.items() if k != "writes"}]},
            "neither a cache tier's name": {**value, "desk": {"reads": ["disk", "nvme"], "writes": []}},
            "reads its own tiers": {**value, "executors": [
                *value["executors"][:1], {**nebius, "reads": ["ssd", "disk"]}]},
            "which it does not read": {**value, "desk": {"reads": ["disk", "ssd"], "writes": ["ssd", "hdd"]}},
            "the desk writes a cache tier": {**value, "desk": {"reads": ["disk", "ssd"], "writes": []}},
            "reaches BuildBuddy's cache alone": {**value, "executors": [
                {**value["executors"][0], "reads": ["ssd", "buildbuddy"]}, *value["executors"][1:]]},
            "writes a tier of this machine": {**value, "executors": [
                *value["executors"][:1], {**nebius, "writes": ["disk"]}]},
            "never writes BuildBuddy's cache": {**value, "executors": [
                *value["executors"][:2], {**modal, "writes": ["volume", "ssd", "buildbuddy"]}]},
            "providers_key_file": {**value, "cache": [*value["cache"][:2], bare_bb]},
        }
        for why, case in cases.items():
            with self.subTest(why):
                self.assertIn(why, router.invalid(case) or "")
        #: a provider that does not read BuildBuddy needs no providers' key
        no_bb = {**value, "cache": [*value["cache"][:2], bare_bb],
                 "executors": [value["executors"][0], {**nebius, "reads": ["disk", "ssd", "hdd"]}]}
        self.assertIsNone(router.invalid(no_bb))

    def test_no_provider_writes_buildbuddy_its_outputs_land_on_this_machine_s_tiers(self):
        self.host(gpu_platforms=[H100, POOL])
        stores = self.stores(self.boxed())
        #: the box's server: ssd and hdd, both written, a read filling ssd; BuildBuddy is no part of it
        self.assertEqual(stores["CAS_NEBIUS"]["fast_slow_union"], {
            "fast": {"ref_store": {"name": "TIER_SSD"}}, "fast_direction": "both",
            "slow": {"ref_store": {"name": "TIER_HDD"}}, "slow_direction": "both"})
        self.assertNotIn("TIER_BUILDBUDDY", json.dumps(stores["CAS_NEBIUS"]))
        self.assertNotIn("PROVIDER_CAS", stores)
        #: the presence rule's source: every shared tier, then the box's own disk through its box, read-only
        self.assertEqual(json.dumps(stores["REACH_SOURCE"]).count('"read_only"'), 6)
        self.assertIn('"OWN_NEBIUS"', json.dumps(stores["REACH_SOURCE"]))
        cfg = router.nativelink_config(router.expanded(self.boxed()))
        self.assertEqual(cfg["servers"][1]["services"]["cas"], [{"instance_name": "", "cas_store": "CAS_NEBIUS"}])
        self.assertEqual(cfg["servers"][1]["services"]["ac"], [{"instance_name": "", "ac_store": "LOCAL_AC"}])

    def test_a_provider_reads_buildbuddy_directly_on_the_providers_key_where_it_reads_it(self):
        self.host(gpu_platforms=[H100, POOL])
        [box] = router.providers(router.expanded(self.boxed()))
        self.assertEqual(box["buildbuddy"], {"endpoint": router.BUILDBUDDY, "key_file": str(self.providers_key)})
        self.assertEqual(box["reach"]["reads"], ["disk", "ssd", "hdd", "buildbuddy"])
        value = self.boxed()
        value["executors"][1] = {**value["executors"][1], "reads": ["disk", "ssd", "hdd"]}
        self.assertIsNone(router.providers(router.expanded(value))[0]["buildbuddy"])
        #: the router itself never reads the providers' key: only a box's start does (the check reads its mode)
        self.assertNotIn(str(self.providers_key), json.dumps(router.nativelink_config(router.expanded(self.boxed()))))
        self.assertIn(str(self.providers_key), [p for _, p in router.key_files(router.expanded(self.boxed()))])
        self.assertNotIn(str(self.providers_key),
                         [p for _, p in router.key_files(router.expanded(self.boxed()), boxes=False)])

    def test_the_desk_writing_buildbuddy_uploads_no_local_result(self):
        value = self.routed()
        value["desk"] = {"reads": ["disk", "ssd", "hdd", "buildbuddy"], "writes": ["ssd", "buildbuddy"]}
        self.host(remote="router", router=value, remote_upload=True)
        self.assertFalse(router.uploads())
        self.host(remote="router", router=self.routed(), remote_upload=True)
        self.assertTrue(router.uploads())

    def stores(self, value: dict) -> dict:
        return {s["name"]: s for s in router.nativelink_config(router.expanded(value))["stores"]}


class NativeLinkConfig(Machine):
    def stores(self, value: dict) -> dict:
        return {s["name"]: s for s in router.nativelink_config(router.expanded(value))["stores"]}

    def test_bazel_s_cas_is_the_desk_s_tiers_nearest_first_each_behind_its_health_never_writing_buildbuddy(self):
        stores = self.stores(self.routed())
        ssd, hdd, bb = (stores[f"TIER_{n}"]["health"] for n in ("SSD", "HDD", "BUILDBUDDY"))
        self.assertEqual((ssd["name"], ssd["timeout_s"], ssd["recheck_s"]), ("ssd", 10, 30))
        self.assertEqual(ssd["backend"]["filesystem"]["content_path"], f"{self.root / 'ssd'}/cas")
        self.assertEqual(hdd["backend"]["filesystem"]["eviction_policy"]["max_bytes"], 99 * router.GIB)
        self.assertEqual(bb["backend"]["grpc"]["endpoints"][0]["address"], router.BUILDBUDDY)
        #: the desk reads ssd, hdd, buildbuddy and writes ssd and hdd: a union, a read filling this machine's tiers
        self.assertEqual(stores["CAS"]["fast_slow_union"], {
            "fast": {"ref_store": {"name": "TIER_SSD"}}, "fast_direction": "both", "slow_direction": "both",
            "slow": {"fast_slow_union": {"fast": {"ref_store": {"name": "TIER_HDD"}}, "fast_direction": "both",
                                         "slow": {"ref_store": {"name": "TIER_BUILDBUDDY"}},
                                         "slow_direction": "read_only"}}})

    def test_the_ac_is_a_local_tier_over_buildbuddy_s_behind_a_completeness_check(self):
        stores = self.stores(self.routed())
        self.assertEqual(stores["AC"]["fast_slow_union"], {
            "fast": {"ref_store": {"name": "LOCAL_AC"}}, "fast_direction": "both",
            "slow": {"ref_store": {"name": "AC_BUILDBUDDY"}}, "slow_direction": "read_only"})
        self.assertEqual(stores["LOCAL_AC"]["health"]["backend"]["filesystem"]["content_path"],
                         f"{self.root / 'hdd'}/ac")
        self.assertEqual(stores["AC_BUILDBUDDY"]["health"]["backend"]["completeness_checking"]["cas_store"],
                         {"ref_store": {"name": "TIER_BUILDBUDDY"}})

    def test_the_scheduler_holds_its_own_key_file_and_the_stores_hold_only_the_key_file_s_path(self):
        cfg = router.nativelink_config(router.expanded(self.routed()))
        text = json.dumps(cfg)
        schedulers = {s["name"]: s for s in cfg["schedulers"]}
        self.assertEqual(schedulers["ROUTER"], {"name": "ROUTER", "platform_router": {
            "routes": [], "default_scheduler": "BUILDBUDDY", "child_timeout_s": router.CHILD_TIMEOUT_SECS,
            #: THE PRESENCE RULE: BuildBuddy's executor reads BuildBuddy alone, so its inputs are copied there
            "reach": {"source": "REACH_SOURCE", "verified_ttl_s": 300,
                      "children": {"BUILDBUDDY": {"reads": ["TIER_BUILDBUDDY"], "copy_to": ["TIER_BUILDBUDDY"]}}}}})
        #: the scheduler's own key (the fork's header_files): read by NativeLink from the key file, nothing of
        #: Bazel's forwarded
        self.assertEqual(schedulers["BUILDBUDDY"]["grpc"]["header_files"], {router.HEADER: str(self.key)})
        self.assertNotIn("forward_headers", schedulers["BUILDBUDDY"]["grpc"])
        self.assertEqual(schedulers["BUILDBUDDY"]["grpc"]["endpoint"]["address"], router.BUILDBUDDY)
        self.assertEqual(cfg["servers"][0]["services"]["execution"][0]["scheduler"], "ROUTER")
        self.assertEqual(cfg["servers"][0]["services"]["capabilities"][0]["remote_execution"]["scheduler"], "ROUTER")
        self.assertEqual(len(cfg["servers"]), 1)
        self.assertEqual(cfg["servers"][0]["listener"]["http"]["socket_address"], "127.0.0.1:50051")
        self.assertIn(f'"@@KEY:{self.key}@@"', text)
        self.assertNotIn(KEY, text)

    def test_a_cache_only_router_serves_no_execution(self):
        cfg = router.nativelink_config(router.expanded(self.routed(executors=[])))
        self.assertNotIn("schedulers", cfg)
        self.assertNotIn("execution", cfg["servers"][0]["services"])

    def test_a_local_only_cache_has_no_buildbuddy_store(self):
        stores = self.stores(declared({"cache": [{"path": str(self.root / "hdd"), "size_gb": 10}]}))
        self.assertEqual(stores["CAS"], {"name": "CAS", "ref_store": {"name": "TIER_HDD"}})
        self.assertEqual(stores["AC"], {"name": "AC", "ref_store": {"name": "LOCAL_AC"}})
        self.assertNotIn("TIER_BUILDBUDDY", stores)

    def test_a_provider_s_platform_is_routed_to_its_simple_scheduler_and_worker_api(self):
        self.host(gpu_platforms=[H100, POOL])
        cfg = router.nativelink_config(router.expanded(self.boxed(port=50200)))
        schedulers = {s["name"]: s for s in cfg["schedulers"]}
        #: a placed route: the placer on its socket chooses among the schedulers of every entry serving the need set
        self.assertEqual(schedulers["ROUTER"]["platform_router"], {"routes": [{"match": {
            "gpu_arch": "sm_90a", "gpu_counters": "granted", "gpu_clock_lock": "granted", "gpu_exclusive": "granted",
            "gpu_image": router.box_image(), "Pool": "h100"}, "place": ["NEBIUS_0"]}], "default_scheduler": "BUILDBUDDY",
            "child_timeout_s": router.CHILD_TIMEOUT_SECS,
            "reach": {"source": "REACH_SOURCE", "verified_ttl_s": 300, "children": {
                "BUILDBUDDY": {"reads": ["TIER_BUILDBUDDY"], "copy_to": ["TIER_BUILDBUDDY"]},
                "NEBIUS_0": {"reads": ["TIER_SSD", "TIER_HDD", "TIER_BUILDBUDDY"],
                             "copy_to": ["TIER_SSD", "TIER_HDD", "TIER_BUILDBUDDY"]}}},
            "placer": {"socket": str(router.placer_socket()), "max_retries": 2,
                       "timeout_s": placement.PLACE_ANSWER_SECS,
                       "headers": ["x-fsla-time-value", "x-fsla-command", "x-fsla-pid", "x-fsla-idle-hold"]}})
        self.assertEqual(schedulers["NEBIUS_0"]["simple"]["supported_platform_properties"], {
            "Pool": "exact", "gpu_arch": "exact", "gpu_clock_lock": "exact", "gpu_counters": "exact",
            "gpu_exclusive": "exact", "gpu_image": "exact", "gpu_slots": "minimum",
            #: a device action's stated timeout, clock level and memory need: taken with the action, matching no worker
            #: (NativeLink's `ignore`)
            "action_timeout_s": "ignore", "gpu_clock_mhz": "ignore", "EstimatedMemory": "ignore",
            "box_affinity": "ignore"})
        #: the provider's scheduler retries as little as NativeLink lets it (its 0 reads as its default): the router
        #: places an attempt without a result again
        self.assertEqual({k: schedulers["NEBIUS_0"]["simple"][k] for k in router.PROVIDER_RETRIES},
                         {"max_job_retries": 1, "max_worker_loss_retries": 1, "max_timeout_retries": 0})
        self.assertEqual(schedulers["NEBIUS_0"]["simple"]["no_worker_action_timeout_s"], router.NO_WORKER_SECS)
        #: a cancel reaches the box (T402): its scheduler retires a queued action and kills a running one 20 s after
        #: its client's last refresh, not NativeLink's 60 s, which let a box start an action after its Bazel was killed;
        #: it must outlast the 10 s refresh of an attached client
        self.assertEqual(schedulers["NEBIUS_0"]["simple"]["client_action_timeout_s"], router.CLIENT_GONE_SECS)
        self.assertGreater(router.CLIENT_GONE_SECS, 10)
        workers = cfg["servers"][1]
        self.assertEqual(workers["listener"]["http"]["socket_address"], "127.0.0.1:50210")
        #: the boxes' server: the worker API, the tiers of this machine its entry reads as their CAS (never
        #: BuildBuddy's: a BuildBuddy action's inputs reach BuildBuddy by the presence rule) and the router's AC
        self.assertEqual(workers["services"], {"worker_api": {"scheduler": "NEBIUS_0"},
                                               "cas": [{"instance_name": "", "cas_store": "CAS_NEBIUS"}],
                                               "ac": [{"instance_name": "", "ac_store": "LOCAL_AC"}],
                                               "bytestream": [{"instance_name": "", "cas_store": "CAS_NEBIUS"}],
                                               "capabilities": [{"instance_name": ""}]})
        #: the BuildBuddy pool's platform is no route's: the default takes it
        self.assertEqual(schedulers["BUILDBUDDY"]["grpc"]["header_files"], {router.HEADER: str(self.key)})
        self.assertNotIn("a100", json.dumps(schedulers["ROUTER"]))

    def test_a_box_s_worker_declares_what_its_platforms_carry(self):
        shared = {**H100, "name": "h100_shared"}
        exclusive = {**H100, "name": "h100_exclusive", "exec_properties": {"Pool": "h100", "gpu_slots": "4"}}
        self.host(gpu_platforms=[shared, exclusive])
        value = self.boxed(executors=[self.routed()["executors"][0],
                                      {"nebius": {**NEBIUS, "key_file": "/n"},
                                       "platforms": ["h100_shared", "h100_exclusive"]}])
        [box] = router.providers(router.expanded(value))
        self.assertEqual(box["worker_port"], router.DEFAULT_PORT + router.WORKER_PORT_OFFSET)
        #: NativeLink's worker shape; a resource's capacity the most a platform asks, so the exclusive one runs alone
        self.assertEqual(router.worker_properties(box), {
            "Pool": {"values": ["h100"]}, "gpu_arch": {"values": ["sm_90a"]}, "gpu_clock_lock": {"values": ["granted"]},
            "gpu_counters": {"values": ["granted"]}, "gpu_exclusive": {"values": ["granted"]},
            "gpu_image": {"values": [router.box_image()]}, "gpu_slots": {"values": ["4"]}})
        #: two platforms of one box may differ by their resources alone: one route, placed on its scheduler
        self.assertEqual(router.routes(router.expanded(value)), [{"match": router._match(box["platforms"][0]["properties"]),
                                                                  "place": ["NEBIUS_0"]}])

    def test_a_router_of_boxes_alone_has_no_default(self):
        self.host(gpu_platforms=[H100])
        value = declared({"cache": [{"path": str(self.root / "hdd"), "size_gb": 10}],
                 "executors": [{"nebius": {**NEBIUS, "key_file": "/n", "minutes": 90}, "platforms": ["h100"]}]})
        self.assertIsNone(router.invalid(value))
        cfg = router.nativelink_config(router.expanded(value))
        self.assertEqual([s["name"] for s in cfg["schedulers"]], ["ROUTER", "NEBIUS_0"])
        self.assertNotIn("default_scheduler", cfg["schedulers"][0]["platform_router"])
        self.assertNotIn("BB_CAS", json.dumps(cfg))

    def test_a_need_set_two_providers_serve_is_one_route_placed_among_both_in_the_config_s_order(self):
        self.host(gpu_platforms=[{**H100, "grants": ["gpu_counters", "gpu_exclusive"]}])
        value = self.boxed(executors=[*self.boxed()["executors"][:1],
                                      {"modal": {**MODAL, "key_file": "/m"}, "platforms": ["h100"]},
                                      {"nebius": {**NEBIUS, "key_file": "/n"}, "platforms": ["h100"]}])
        self.assertIsNone(router.invalid(value))
        [route] = router.routes(router.expanded(value))
        self.assertEqual(route["place"], ["MODAL_0", "NEBIUS_1"])
        self.assertEqual([b["worker_port"] for b in router.providers(router.expanded(value))], [50061, 50062])
        self.assertEqual(router.provider_platforms(router.expanded(value)), {"h100": ["modal", "nebius"]})

    def test_routes_that_would_take_actions_of_a_platform_other_schedulers_serve_are_refused(self):
        first = {**H100, "grants": ["gpu_counters", "gpu_exclusive"]}
        second = {**first, "name": "h100_pcie"}
        self.host(gpu_platforms=[first, second])
        value = self.boxed(executors=[*self.boxed()["executors"],
                                      {"modal": {**MODAL, "key_file": "/m"}, "platforms": ["h100_pcie"]}])
        with self.assertRaises(SystemExit) as refused:
            router.providers(router.expanded(value))
        self.assertIn("would take platform", str(refused.exception))
        self.host(gpu_platforms=[first, {**second, "exec_properties": {"Pool": "pcie"}}])
        self.assertEqual([b["worker_port"] for b in router.providers(router.expanded(value))], [50061, 50062])

    def test_a_platform_naming_a_card_is_served_only_by_an_entry_holding_that_card(self):
        carded = {**H100, "card": "h100_sxm"}
        self.host(gpu_platforms=[carded])
        with self.assertRaises(SystemExit) as refused:
            router.providers(router.expanded(self.boxed()))
        self.assertIn("its own card is None", str(refused.exception))
        value = self.boxed(executors=[*self.boxed()["executors"][:1],
                                      {"nebius": {**NEBIUS, "key_file": "/n", "card": "h100_sxm"}, "platforms": ["h100"]}])
        [box] = router.providers(router.expanded(value))
        self.assertEqual(box["platforms"][0]["properties"]["gpu_card"], "h100_sxm")

    def test_a_provider_s_route_never_takes_a_pool_s_actions(self):
        #: a pool the default serves carries its architecture and grants too, never the box image a provider's platform
        #: carries (a reserved property): no placed route matches its actions, whatever else they share
        pool = {**H100, "name": "bb_h100", "exec_properties": {**H100["exec_properties"], "use-self-hosted-executors": "true"}}
        self.host(gpu_platforms=[H100, pool])
        self.assertEqual(len(router.providers(router.expanded(self.boxed()))), 1)
        self.assertIn("routing properties", platforms.invalid([{**pool, "exec_properties": {"gpu_image": "x"}}]))

    def test_an_undeclared_platform_and_an_uncounted_resource_are_refused(self):
        self.host(gpu_platforms=[POOL])
        with self.assertRaises(SystemExit) as refused:
            router.nativelink_config(router.expanded(self.boxed()))
        self.assertIn("does not declare", str(refused.exception))
        self.host(gpu_platforms=[{**H100, "exec_properties": {"gpu_slots": "all"}}])
        with self.assertRaises(SystemExit) as refused:
            router.providers(router.expanded(self.boxed()))
        self.assertIn("each a count", str(refused.exception))

    def test_the_keys_are_filled_from_their_files_and_scrubbed_from_every_line(self):
        text = json.dumps(router.nativelink_config(router.expanded(self.routed())))
        full, keys = router.filled(text)
        self.assertEqual(keys, [KEY])
        bb = {s["name"]: s for s in json.loads(full)["stores"]}["TIER_BUILDBUDDY"]["health"]["backend"]
        self.assertEqual(bb["grpc"]["headers"], {router.HEADER: KEY})
        self.assertNotIn("@@KEY", full)
        self.assertNotIn(KEY, router.scrub(f"\x1b[32mINFO\x1b[0m sent {KEY}\n", keys))
        self.assertEqual(router.scrub('x-buildbuddy-api-key: "other-key-value"', []),
                         'x-buildbuddy-api-key: "<redacted>"')


class MachineRc(Machine):
    def rc(self) -> str:
        return front_door.machine_rc().read_text()

    def test_the_router_is_the_cache_and_the_executor_and_bazel_holds_no_key(self):
        self.host(remote="router", router=self.routed(port=50123), remote_upload=True)
        text = self.rc()
        self.assertIn("common --remote_cache=grpc://localhost:50123", text)
        self.assertIn("build --remote_executor=grpc://localhost:50123", text)
        self.assertIn(front_door.REMOTE_STRATEGY, text)
        #: the desk writes this machine's tiers, never BuildBuddy's: a local result is uploaded there
        self.assertNotIn("build --noremote_upload_local_results", text)
        #: the router holds every key: Bazel is handed none, by no helper
        self.assertNotIn("--credential_helper", text)
        self.assertNotIn(KEY, text)
        #: no local fallback under a router of executors, whatever they serve: the desk is one more provider, and the
        #: user rc's fallback is unset (Bazel would run any platform's action on this machine)
        self.assertIn(f"build {router.NO_FALLBACK}", text)
        self.host(remote="router", router=self.boxed(port=50123), gpu_platforms=[H100])
        self.assertIn(f"build {router.NO_FALLBACK}", self.rc())

    def test_a_cache_only_router_names_no_executor(self):
        self.host(remote="router", router=self.routed(executors=[]))
        text = self.rc()
        self.assertIn("--remote_cache=grpc://localhost:50051", text)
        self.assertNotIn("--remote_executor", text)
        self.assertNotIn("--credential_helper", text)
        self.assertNotIn(router.NO_FALLBACK, text)

    def test_the_default_path_is_the_local_only_router_and_names_no_helper(self):
        text = self.rc()
        self.assertIn("common --remote_cache=grpc://localhost:50051", text)
        self.assertIn("build --remote_executor=grpc://localhost:50051", text)
        self.assertIn(f"build {router.NO_FALLBACK}", text)
        self.assertNotIn("--credential_helper", text)

    def test_gpu_platforms_are_registered_under_the_router_s_executor(self):
        pool = {"name": "h100", "arch": "sm_90a", "backend": "executor"}
        self.host(gpu_platforms=[pool], router=self.routed(executors=[], desk={"reads": ["ssd"], "writes": ["ssd"]}))
        self.assertEqual(platforms.remote(), [])
        self.host(gpu_platforms=[pool], remote="router", router=self.routed())
        self.assertEqual([p["name"] for p in platforms.remote()], ["h100"])

    def test_every_platform_carries_the_routing_properties_its_key(self):
        self.host(gpu_platforms=[H100, POOL], remote="router", router=self.boxed())
        #: a provider's platform registers whatever box is up (the router places each step and starts a box on demand),
        #: keyed on the box image its actions run in, never on a provider
        got = {p["name"]: p["exec_properties"] for p in platforms.remote()}
        self.assertEqual(got["h100"], {"Pool": "h100", "gpu_slots": "1", "gpu_arch": "sm_90a",
                                       "gpu_counters": "granted", "gpu_clock_lock": "granted",
                                       "gpu_exclusive": "granted", "gpu_image": router.box_image()})
        #: its clock lock is a need set's, kept whatever box is up: the router places such a step only on a box whose
        #: host agent offers it (tests/test_placement.py)
        self.assertEqual(got["a100"], {**POOL["exec_properties"], "gpu_arch": "sm_90a"})
        text = self.rc()
        self.assertIn("--remote_executor=grpc://localhost:50051", text)
        self.assertNotIn("--credential_helper", text)
        self.assertNotIn(KEY, text)

    def test_a_step_the_router_refuses_never_falls_back_to_this_machine(self):
        #: a user rc's --remote_local_fallback would run a refused GPU step here, under its platform's key
        self.host(gpu_platforms=[H100], remote="router", router=self.boxed())
        self.assertIn(f"build {router.NO_FALLBACK}", self.rc())
        #: and under a router of BuildBuddy alone: an outage is the desk executor's to serve, never Bazel's fallback
        self.host(gpu_platforms=[H100], remote="router", router=self.routed())
        self.assertIn(f"build {router.NO_FALLBACK}", self.rc())

    def test_a_platform_s_own_exec_properties_never_name_a_routing_property(self):
        self.assertIn("routing properties", platforms.invalid([{**H100, "exec_properties": {"gpu_arch": "sm_86"}}]))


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

    def test_an_undeclared_platform_is_named(self):
        nebius = {"nebius": {**NEBIUS, "key_file": str(self.key)}, "platforms": ["h100"]}
        self.host(remote="router", router=self.boxed(executors=[*self.routed()["executors"], nebius]))
        failing = " | ".join(self.failing())
        self.assertIn("which router.gpu_platforms does not declare", failing)
        self.assertIn("['h100'] this machine does not declare", failing)

    def test_the_executors_row_names_the_default_and_each_provider_s_workers(self):
        self.host(remote="router", router=self.boxed(), gpu_platforms=[H100, POOL])
        #: the provider's credentials are checked (never read); a start needs none of them
        release = f"NativeLink {pinned.read_pin('nativelink')['version']} (nativelink 1.9.0)"
        self.assertEqual(self.failing(), ["executor 1 (nebius): key file /n is missing",
                                          f"{release} installed: {pinned.installed('nativelink')}"])
        rows = [what for ok, what, _ in self.rows() if what.startswith("executors:")]
        self.assertEqual(rows, ["executors: buildbuddy (the default); nebius (h100; its workers at 127.0.0.1:50061)"])

    def test_the_default_path_is_the_local_only_router_s_rows(self):
        rows = [what for ok, what, _ in self.rows()]
        self.assertEqual(rows[0], "build path \"router\": NativeLink at grpc://localhost:50051")
        self.assertIn("the desk's worker: fsla-worker-50051-desk (sandbox ['filesystem', 'network']", rows[2])
        self.assertIn("executors: none but the desk's", rows)


class Samples(unittest.TestCase):
    """The README's sample dev configs (samples/dev-config/): each reads under the schema; the router's routes the host
    platform to BuildBuddy and its h100 to the Nebius boxes."""
    SAMPLES = Path(__file__).resolve().parents[1] / "samples" / "dev-config"

    def read(self, name: str):
        with mock.patch.dict(os.environ, {config.POINTER: str(self.SAMPLES / name)}):
            config.reload()
            try:
                return router.mode(), router.settings()
            finally:
                config.reload()

    def test_the_local_sample_is_the_default_path(self):
        #: the local-only router: one tier and the desk's workers, no account
        path, settings = self.read("local")
        with mock.patch.dict(os.environ, {config.POINTER: str(self.SAMPLES / "absent")}):
            config.reload()
            try:
                default = router.settings()
            finally:
                config.reload()
        self.assertEqual((path, settings), ("router", default))

    def test_the_router_sample_routes_its_h100_to_the_nebius_boxes_and_places_cpu_work_among_every_executor(self):
        with mock.patch.dict(os.environ, {config.POINTER: str(self.SAMPLES / "router")}):
            config.reload()
            try:
                path, settings = router.mode(), router.settings()
                cfg = router.nativelink_config(settings)
                slots = router.desk_workers(settings)[0]["slots"]
            finally:
                config.reload()
        self.assertEqual(path, "router")
        self.assertEqual([next(iter(e)) for e in settings["executors"]], ["buildbuddy", "nebius"])
        self.assertFalse(settings["cache"][0]["path"].startswith("~"))
        gpu, cpu = cfg["schedulers"][0]["platform_router"]["routes"]
        self.assertEqual((gpu["place"], gpu["match"]["gpu_arch"]), (["DESK", "NEBIUS_0"], "sm_90a"))
        self.assertEqual((cpu["place"], cpu["match"]["OSFamily"]), (["DESK", "BUILDBUDDY", "NEBIUS_0"], "Linux"))
        self.assertNotIn("workers", cfg)
        self.assertEqual(slots, 8)
        self.assertIn("header_files", json.dumps(cfg))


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

    def configure(self, **over):
        self.host(remote="router", router=self.routed(port=self.port, **over), server_idle_secs=1)

    def test_a_start_whose_port_another_router_holds_fails_naming_its_holder(self):
        #: another router answers /status on the port: this start's NativeLink cannot bind it, and the start must not
        #: take that one's health for its own (T91: `bazel --router start` said "up" over another router)
        import http.server
        import threading

        class Status(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.end_headers()

            def log_message(self, *args):
                pass

        other = http.server.HTTPServer(("127.0.0.1", self.port), Status)
        threading.Thread(target=other.serve_forever, daemon=True).start()
        self.addCleanup(other.server_close)
        self.addCleanup(other.shutdown)
        self.configure()
        with self.assertRaises(SystemExit) as refused, redirect_stderr(io.StringIO()):
            router.ensure()
        self.assertIn(f"port {self.port} is held by pid {os.getpid()}", str(refused.exception))
        self.assertIsNone(router._state())

    def test_the_listener_of_a_port_is_found_by_its_socket_s_inode(self):
        proc = self.root / "proc"
        (proc / "net").mkdir(parents=True)
        header = "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n"
        (proc / "net" / "tcp").write_text(header + "   0: 0100007F:C383 00000000:0000 0A 00000000:00000000 00:00000000 "
                                          "00000000  1000        0 424242 1 0000000000000000 100 0 0 10 0\n")
        (proc / "net" / "tcp6").write_text(header)
        for pid, inode in ((111, "1"), (222, "424242")):
            (proc / str(pid) / "fd").mkdir(parents=True)
            os.symlink(f"socket:[{inode}]", proc / str(pid) / "fd" / "3")
        self.assertEqual(router.listener(0xC383, proc), 222)
        self.assertIsNone(router.listener(50052, proc))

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
        self.assertIn({router.HEADER: KEY}, [s["health"]["backend"]["grpc"]["headers"] for s in seen["stores"]
                                             if "grpc" in s.get("health", {}).get("backend", {})])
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

    def test_the_router_stays_up_with_no_use_and_no_bazel_server(self):
        #: no idle stop (Blake, 2026-11-30): the servers' own idle span is a second here, and the router outlives it
        self.configure()
        self.start()
        pid = router._state()["nativelink"]
        time.sleep(3)
        self.assertTrue(router._alive(pid))
        self.assertEqual(router._state()["nativelink"], pid)
        self.assertFalse(hasattr(router, "idle"))

    def test_a_router_with_a_provider_starts_on_its_generated_config(self):
        #: the provider's credentials (/n) are absent: a start needs none of them
        self.configure(executors=self.boxed()["executors"], cache=self.boxed()["cache"])
        self.host(**json.loads((self.root / "config" / "host.json").read_text()), gpu_platforms=[H100, POOL])
        self.start()
        seen = json.loads(self.seen.read_text())
        self.assertEqual([s["name"] for s in seen["schedulers"]], ["ROUTER", "BUILDBUDDY", "NEBIUS_0"])
        self.assertEqual(seen["servers"][1]["listener"]["http"]["socket_address"],
                         f"127.0.0.1:{self.port + router.WORKER_PORT_OFFSET}")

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


class Executors(Machine):
    """Blake, 2026-11-29: every executor is a provider offering the platforms it runs -- the desk CPU at 0, BuildBuddy
    CPU, the boxes CPU and their GPUs -- and the router places every step by one rule; a box's own disk and the desk
    executor's working store are live copies the router serves a client's read from (T114's open finding)."""

    def everyone(self, **desk) -> dict:
        value = self.boxed()
        value["executors"][1]["platforms"] = ["host", "h100"]
        value["desk"] = {**value["desk"], "platforms": ["host"], "slots": 3, **desk}
        return value

    def config_for(self, value: dict, image: str | None = None) -> dict:
        self.host(gpu_platforms=[H100, POOL], remote="router", router=value,
                  remote_exec_properties={"OSFamily": "Linux",
                                          "container-image": image or f"docker://{router.box_image()}"})
        return router.nativelink_config(router.settings())

    def test_the_desk_runs_cpu_work_on_its_one_worker_in_a_container(self):
        #: Blake, 2026-11-29: the desk's workers out of the router's process, each the one worker program; 2026-12-02:
        #: the desk runs one worker, all its cores
        cfg = self.config_for(self.everyone())
        self.assertNotIn("workers", cfg)
        [w] = router.desk_workers(router.settings())
        self.assertEqual((w["name"], w["scheduler"], w["slots"], w["gpu"], w["sandbox"], w["cpus"]),
                         ("desk", "DESK", 3, None, ["filesystem", "network"], os.cpu_count()))
        local = router.desk_worker_config(router.settings(), w)["workers"][0]["local"]
        self.assertEqual(local["worker_api_endpoint"]["uri"], f"grpc://127.0.0.1:{router.DEFAULT_PORT + 9}")
        self.assertEqual((local["cas_fast_slow_store"], local["max_inflight_tasks"]), ("WORKER_CAS", 3))
        self.assertEqual(local["entrypoint"], "/opt/fsla-worker/bin/fsla-action")
        self.assertEqual(local["upload_action_result"], {"ac_store": "ROUTER_AC"})
        #: T157: the directory cache, subtree-keyed, beside the work directory, bounded at half the store's work_gb
        gib = 1024**3
        self.assertEqual(local["directory_cache"], {
            "max_entries": 20000, "max_size_bytes": router.settings()["desk"]["work_gb"] // 2 * gib,
            "cache_root": f"{router.WORKER_STATE}/directory_cache", "experimental_subtree_caching": True})
        self.assertEqual(os.path.dirname(local["directory_cache"]["cache_root"]), os.path.dirname(local["work_directory"]))
        #: its server: the worker API, the desk's CAS and the router's AC, which the worker dials through its relay
        servers = {x["name"]: x["services"] for x in cfg["servers"]}
        self.assertEqual(servers["worker_api_desk"]["cas"], [{"instance_name": "", "cas_store": "CAS"}])
        self.assertEqual(servers["worker_api_desk"]["ac"], [{"instance_name": "", "ac_store": "AC"}])
        schedulers = {s["name"]: s for s in cfg["schedulers"]}
        #: the placer sends it CPU work alone, so it takes whatever properties a step carries
        self.assertEqual(set(schedulers["DESK"]["simple"]["supported_platform_properties"].values()), {"ignore"})
        self.assertIn("gpu_arch", schedulers["DESK"]["simple"]["supported_platform_properties"])
        #: the presence rule covers it: what Bazel reads
        reach = schedulers["ROUTER"]["platform_router"]["reach"]["children"]["DESK"]
        self.assertEqual(reach["reads"], ["TIER_SSD", "TIER_HDD", "TIER_BUILDBUDDY"])
        #: its container: hardened, its own limit, the router reached through its relays alone
        spec = router.worker_spec(router.settings(), w, "fsla-worker:abc")
        argv = " ".join(__import__("fsla_devtools.graph.container", fromlist=["x"]).Docker("docker").run_argv(spec))
        for part in ("--read-only", "--network none", f"--cpus={os.cpu_count()}", "--init",
                     f"seccomp={router.desk_dir()}/seccomp.json"):
            self.assertIn(part, argv)
        self.assertNotIn("--user", argv)

    def test_a_lone_desk_takes_the_cpu_route_and_a_desk_only_router_is_an_executor(self):
        value = self.routed(executors=[])
        value["desk"] = {**value["desk"], "platforms": ["host"]}
        cfg = self.config_for(value)
        routes = cfg["schedulers"][0]["platform_router"]["routes"]
        self.assertEqual([r["place"] for r in routes if "OSFamily" in r["match"]], [["DESK"]])
        self.assertEqual(router.executor(), "grpc://localhost:50051")

    def test_the_cpu_route_is_placed_among_every_executor_running_bazel_s_host_platform(self):
        cfg = self.config_for(self.everyone())
        routes = cfg["schedulers"][0]["platform_router"]["routes"]
        cpu = [r for r in routes if "OSFamily" in r["match"]]
        self.assertEqual([r["place"] for r in cpu], [["DESK", "BUILDBUDDY", "NEBIUS_0"]])
        #: a box running CPU work takes the host platform's actions (their properties ignored by its scheduler)
        nebius = {s["name"]: s for s in cfg["schedulers"]}["NEBIUS_0"]["simple"]["supported_platform_properties"]
        self.assertEqual((nebius["OSFamily"], nebius["container-image"]), ("ignore", "ignore"))
        #: with BuildBuddy alone running it, it stays BuildBuddy's default, unplaced
        alone = self.boxed()
        cfg = self.config_for(alone)
        self.assertFalse([r for r in cfg["schedulers"][0]["platform_router"]["routes"] if "OSFamily" in r["match"]])
        self.assertNotIn("workers", cfg)

    def test_a_box_or_the_desk_runs_cpu_work_only_in_the_image_buildbuddy_runs_it_in(self):
        self.host(gpu_platforms=[H100, POOL], remote="router", router=self.everyone(),
                  remote_exec_properties={"OSFamily": "Linux", "container-image": "docker://other@sha256:0"})
        with self.assertRaises(SystemExit) as refused:
            router.nativelink_config(router.settings())
        self.assertIn("so a CPU action's result is one wherever it runs", str(refused.exception))

    def test_a_box_s_own_disk_and_the_desk_s_workers_disks_are_live_copies(self):
        cfg = self.config_for(self.everyone())
        stores = {s["name"]: s for s in cfg["stores"]}
        own = stores["OWN_NEBIUS"]["health"]
        #: through the first tunnel, down until its box answers: no caller waits on a box that is not up
        self.assertEqual(own["backend"]["grpc"]["endpoints"],
                         [{"address": f"grpc://127.0.0.1:{router.DEFAULT_PORT + 30}"}])
        self.assertTrue(own["start_down"])
        desk = stores["OWN_DESK"]["health"]
        self.assertEqual(desk["backend"]["grpc"]["endpoints"],
                         [{"address": f"grpc://127.0.0.1:{router.DEFAULT_PORT + router.DESK_OWN_OFFSET}"}])
        text = json.dumps(stores["CAS"])
        self.assertLess(text.index("TIER_BUILDBUDDY"), text.index("OWN_NEBIUS"))
        #: a desk worker's disk is the presence rule's source alone, never what Bazel is told is present
        self.assertNotIn("OWN_DESK", text)
        self.assertIn("OWN_DESK", json.dumps(stores["REACH_SOURCE"]))
        self.assertIn("OWN_NEBIUS", json.dumps(stores["REACH_SOURCE"]))
        #: read-only: nothing is written into a box through the router
        self.assertNotIn('"update"', json.dumps(stores["CAS"]).split("OWN_NEBIUS")[1])
        entry = router.providers(router.settings())[0]
        self.assertIn(f"127.0.0.1:{entry['own_port']}:127.0.0.1:50082",
                      " ".join(gpu.tunnel_argv(
                          {"ssh_key": "/k"}, "203.0.113.7", entry["worker_port"], None, entry["own_port"])))

    def test_a_provider_entry_s_max_boxes_are_executors_each_with_its_own_scheduler_port_and_disk(self):
        """T401: `max_boxes` boxes of one entry, the first named by the kind: one scheduler and worker API port each, one
        route over all of them for each platform, one served CAS and one own-disk store a box, the presence rule's reach
        the entry's for every box."""
        self.host(gpu_platforms=[H100, POOL])
        base = self.boxed()
        nebius = base["executors"][1]["nebius"]
        nebius["max_boxes"] = 2
        settings = router.expanded(base)
        boxes = router.providers(settings)
        self.assertEqual([b["name"] for b in boxes], ["nebius", "nebius-2"])
        self.assertEqual(len({b["scheduler"] for b in boxes}), 2)
        self.assertEqual(len({b["worker_port"] for b in boxes} | {b["own_port"] for b in boxes}), 4)
        cfg = router.nativelink_config(settings)
        names = [s["name"] for s in cfg["stores"]]
        self.assertEqual(len(names), len(set(names)), "no store named twice")
        self.assertIn("OWN_NEBIUS", names)
        self.assertIn("OWN_NEBIUS-2", names)
        self.assertEqual(names.count("CAS_NEBIUS"), 1)
        servers = {x["name"]: x for x in cfg["servers"]}
        for b in boxes:
            self.assertIn(f"worker_api_{b['scheduler'].lower()}", servers)
        schedulers = [b["scheduler"] for b in boxes]
        route = next(r for r in cfg["schedulers"][0]["platform_router"]["routes"] if schedulers == r["place"][-2:])
        self.assertEqual(route["place"][-2:], schedulers)
        children = cfg["schedulers"][0]["platform_router"]["reach"]["children"]
        self.assertEqual(children[schedulers[0]], children[schedulers[1]])
        self.assertEqual(router.kind_of_name("nebius-2"), "nebius")
        self.assertEqual(router.kind_of_name("nebius"), "nebius")
        nebius["max_boxes"] = 0
        self.assertIn("max_boxes", router.invalid(base) or "")

    def test_a_box_s_uploads_reach_the_router_through_windows_and_pings_sized_to_the_tunnel(self):
        """T379, T393: the server a box's worker uploads to has HTTP/2 windows past the tunnel's bandwidth-delay product
        and pings that outwait a stalled flow, its tunnels' ssh survives a stall of two minutes, and the largest upload is
        stated at the measured rate."""
        self.host(gpu_platforms=[H100, POOL])
        settings = router.expanded(self.boxed())
        servers = {x["name"]: x for x in router.nativelink_config(settings)["servers"]}
        served = next(x for n, x in servers.items() if n.startswith("worker_api_nebius"))
        self.assertEqual(served["listener"]["http"]["advanced_http"],
                         router.upload_listener("x")["http"]["advanced_http"])
        entry = router.providers(settings)[0]
        adv = router.upload_listener("127.0.0.1:1")["http"]["advanced_http"]
        #: a stream's window holds a 10 MB/s flow's product at a 0.2 s round trip (T393 measured 0.3 MB/s at 0.175 s)
        self.assertGreaterEqual(adv["experimental_http2_initial_stream_window_size"], 10e6 * 0.2)
        self.assertGreaterEqual(adv["experimental_http2_keep_alive_timeout"], 2 * adv["http2_keep_alive_interval"])
        argv = gpu.tunnel_argv({"ssh_key": "/k"}, "203.0.113.7", entry["worker_port"])
        self.assertIn("ServerAliveCountMax=8", argv)
        self.assertEqual(router.largest_upload_mb(600), 1500)  # T396: 2.5 MB/s on BBR (0.3 under CUBIC: 180)

    def test_a_worker_s_ping_never_waits_out_its_timeout_behind_its_own_queued_upload(self):
        """T393: the worker's client pinged every 30 s and dropped a connection whose answer took 20 s; behind T379's
        windows (8 MiB a stream, 32 MiB a connection) ~7 MB of its own upload sat in the relays and ssh buffers ahead of
        the ping, draining at the tunnel's 0.3 MB/s, so the answer came after ~20 s and a healthy 50 MB upload died at
        19 MB (KeepAliveTimedOut, the router answering in 0.25 s). The queue a ping waits behind is the connection's
        window: drained at the measured rate it is a quarter of the worker's timeout at most, and the old settings are
        the failure this reproduces."""
        def wait(connection_window_bytes):
            return connection_window_bytes / (router.UPLOAD_MB_S * 1e6)
        #: T379's, at the CUBIC rate T393 measured (0.3 MB/s; BBR, T396, carries ~10x): a ping behind a full connection
        #: window waited minutes, a full stream window past the 20 s default
        self.assertGreater(32 * 1024 * 1024 / 0.3e6, 20)
        self.assertGreater(8 * 1024 * 1024 / 0.3e6, 20)
        adv = router.upload_listener("127.0.0.1:1")["http"]["advanced_http"]
        window = adv["experimental_http2_initial_connection_window_size"]
        #: the connection's window bounds every stream's queue together (several outputs share a connection)
        self.assertLessEqual(window, adv["experimental_http2_initial_stream_window_size"])
        self.assertAlmostEqual(router.ping_wait_secs(), wait(window))
        self.assertLessEqual(4 * router.ping_wait_secs(), gpu.WORKER_PING_TIMEOUT_SECS)
        self.assertLessEqual(router.ping_wait_secs(), 20 / 2)
        #: and the worker's config carries that timeout on every endpoint it uploads through
        self.host(gpu_platforms=[H100, POOL])
        config = gpu.worker_config(router.providers(router.expanded(self.boxed()))[0])
        cas = next(x for x in config["stores"] if x["name"] == "ROUTER_CAS")["grpc"]
        self.assertEqual(len(cas["endpoints"]), gpu.TUNNELS)
        for endpoint in cas["endpoints"]:
            self.assertEqual(endpoint["http2_keepalive_timeout_s"], gpu.WORKER_PING_TIMEOUT_SECS)
            self.assertEqual(endpoint["http2_keepalive_interval_s"], gpu.WORKER_PING_SECS)

    def test_the_desk_s_worker_files_name_its_sandbox_its_relays_and_its_cards(self):
        self.desked([CARD])
        router.write_desk(router.settings())
        [w] = router.desk_workers(router.settings())
        folder = router.worker_folder(w)
        env = (folder / "etc" / "action.env").read_text()
        self.assertIn("FSLA_SANDBOX='filesystem network'\n", env)
        #: no card of its own: its cards, each a GPU step's to hold (uuid:arch:model), of 2 GPU-lock slots each
        self.assertIn("FSLA_GPU=''\n", env)
        self.assertIn(f"FSLA_CARDS={CARD['uuid']}:sm_86:rtx_3080_ti\n", env)
        self.assertIn("FSLA_GPU_CAPACITY=2\n", env)
        relays = json.loads((folder / "etc" / "relays.json").read_text())
        agent = config.machine("agent.agent_dir")
        self.assertEqual(relays, {"sock": router.WORKER_STATE + "/sock", "dial": [router.DEFAULT_PORT + 9],
                                  "expose": {"50082": router.DEFAULT_PORT + router.DESK_OWN_OFFSET},
                                  "agent": {"listen": "/run/fsla-agent-door/agent.sock",
                                            "target": f"{agent}/agent.sock"}})
        self.assertIn("FSLA_AGENT_DOOR=/run/fsla-agent-door\n", env)
        host = json.loads((folder / "host-relays.json").read_text())
        self.assertEqual(host["sock"], str(folder / "state" / "sock"))
        spec = router.worker_spec(router.settings(), w, "img")
        self.assertEqual((spec.gpu, spec.ipc_host, spec.cpus), (CARD["uuid"], True, os.cpu_count()))
        #: a desk's own sandbox features
        self.host(remote="router", router={**self.everyone(), "desk": {**self.everyone()["desk"], "sandbox": []}})
        self.assertEqual(router.desk_workers(router.settings())[0]["sandbox"], [])
        self.assertIn("sandbox is a list of the features",
                      router.invalid({**self.everyone(), "desk": {**self.everyone()["desk"], "sandbox": ["pid"]}}))

    def test_the_desk_s_one_worker_s_memory_is_its_one_part_of_the_machine_s_memory_budget(self):
        """Blake, 2026-12-02: one machine memory budget split across the build slice and the desk's worker container,
        and the desk runs one worker, one memory part: its container's limit is the part (`build_limit.split`), its
        entrypoint holds each action's memory need against it (`FSLA_MEMORY_MB`, the need `EstimatedMemory` handed as
        `FSLA_MEMORY`, a slot's share the part over its actions at once), and the placer counts the same part
        (`placed`'s `memory_mb`); an older pin's card part (`gpu_memory_gb`) is taken and never read."""
        desk = {**self.everyone()["desk"], "memory_gb": 8, "gpu_memory_gb": 6, "gpu_cpus": 4, "cpus": 12}
        self.host(gpu_platforms=[H100, POOL], remote="router", router={**self.everyone(), "desk": desk},
                  devices=[CARD], remote_exec_properties={"OSFamily": "Linux",
                                                          "container-image": f"docker://{router.box_image()}"})
        settings = router.settings()
        [w] = router.desk_workers(settings)
        self.assertEqual((w["memory_mb"], w["memory_gb"], w["cpus"], w["slots"], w["inflight"]), (8192, 8.0, 12, 3, 5))
        self.assertEqual({e["scheduler"]: e["memory_mb"] for e in router.placed(settings) if "memory_mb" in e},
                         {"DESK": 8192})
        argv = " ".join(__import__("fsla_devtools.graph.container", fromlist=["x"]).Docker("docker").run_argv(
            router.worker_spec(settings, w, "img")))
        self.assertIn("--memory=8192m", argv)
        self.assertIn("--cpus=12", argv)
        self.assertIn(f'--gpus "device={CARD["uuid"]}"', argv)
        router.write_desk(settings)
        env = (router.worker_folder(w) / "etc" / "action.env").read_text()
        self.assertIn("FSLA_MEMORY_MB=8192\n", env)
        self.assertIn("FSLA_SLOTS=5\n", env)
        local = router.desk_worker_config(settings, w)["workers"][0]["local"]
        self.assertEqual(local["additional_environment"]["FSLA_MEMORY"], {"property": "EstimatedMemory"})
        self.assertEqual(local["max_inflight_tasks"], 5)
        #: the default: a third of the budget, whole 256 MiB
        self.host(gpu_platforms=[H100, POOL], remote="router", router=self.everyone(), devices=[CARD],
                  remote_exec_properties={"OSFamily": "Linux", "container-image": f"docker://{router.box_image()}"})
        parts = __import__("fsla_devtools.graph.build_limit", fromlist=["x"]).split(router.settings())
        [w] = router.desk_workers(router.settings())
        self.assertEqual({w["name"]: w["memory_mb"]}, parts.workers)
        self.assertTrue(all(mb % 256 == 0 and mb > 0 for mb in parts.workers.values()))

    def desked(self, devices: list[dict], gpu_platforms: list[dict] | None = None) -> dict:
        self.host(gpu_platforms=[H100, POOL] if gpu_platforms is None else gpu_platforms, remote="router",
                  router=self.everyone(), devices=devices,
                  remote_exec_properties={"OSFamily": "Linux", "container-image": f"docker://{router.box_image()}"})
        return router.nativelink_config(router.settings())

    def test_every_desk_card_is_the_one_worker_s_and_the_desk_every_gpu_route_s_first_candidate(self):
        #: Blake, 2026-11-29: under the router the desk is one more provider offering each card; 2026-12-02: the desk
        #: runs one worker, every card offered
        other = {**CARD, "name": "NVIDIA H100 80GB HBM3", "uuid": "GPU-1", "compute_cap": "9.0"}
        cfg = self.desked([CARD, other])
        [w] = router.desk_workers(router.settings())
        self.assertEqual((w["name"], w["worker_port"], w["gpu"]), ("desk", router.DEFAULT_PORT + 9, f"{CARD['uuid']},GPU-1"))
        self.assertEqual([(c["index"], c["arch"], c["card"]) for c in w["cards"]],
                         [(0, "sm_86", "rtx_3080_ti"), (1, "sm_90a", "h100_80gb_hbm3")])
        local = router.desk_worker_config(router.settings(), w)["workers"][0]["local"]
        #: its CPU slots and each card's GPU-lock slots at once
        self.assertEqual(local["max_inflight_tasks"], 3 + 2 + 2)
        self.assertEqual(local["additional_environment"]["FSLA_GPU_EXCLUSIVE"], {"property": "gpu_exclusive"})
        self.assertEqual(local["additional_environment"]["FSLA_GPU_CARD"], {"property": "gpu_card"})
        argv = " ".join(__import__("fsla_devtools.graph.container", fromlist=["x"]).Docker("docker").run_argv(
            router.worker_spec(router.settings(), w, "img")))
        self.assertIn(f'--gpus "device={CARD["uuid"]},GPU-1"', argv)
        schedulers = {s["name"]: s for s in cfg["schedulers"]}
        self.assertFalse([n for n in schedulers if n.startswith("DESK_GPU")])
        self.assertFalse([x for x in cfg["servers"] if x["name"].startswith("worker_api_desk_gpu")])
        routes = schedulers["ROUTER"]["platform_router"]["routes"]
        gpu_routes = [r for r in routes if "gpu_arch" in r["match"]]
        self.assertTrue(gpu_routes)
        for r in gpu_routes:
            self.assertEqual(r["place"][0], "DESK")
        #: the need sets the cards serve that no declared platform holds are routed too (the desk's alone)
        names = [p["name"] for p in router.gpu_platforms_of(router.settings())]
        #: the desk's first: a test whose needs a card serves resolves onto the card, never a box to be started
        #: the cards offer the machine's quiet lock (the host agent's): a quiet host's need set is theirs too
        self.assertEqual(names, ["sm_86", "sm_86_gpu_exclusive", "sm_86_gpu_exclusive_host_quiet", "sm_90a",
                                 "sm_90a_gpu_exclusive", "sm_90a_gpu_exclusive_host_quiet", "h100", "a100"])
        sm86 = [r for r in gpu_routes if r["match"].get("gpu_arch") == "sm_86"]
        self.assertEqual([r["match"] for r in sm86],
                         [{"gpu_arch": "sm_86", "gpu_exclusive": "granted", "gpu_image": router.box_image(),
                           "host_quiet": "granted"},
                          {"gpu_arch": "sm_86", "gpu_exclusive": "granted", "gpu_image": router.box_image()},
                          {"gpu_arch": "sm_86", "gpu_image": router.box_image()}])
        #: the BuildBuddy pool stays its pool's: the desk takes none of its steps
        self.assertFalse([r for r in routes if r["match"].get("Pool") == "bb-a100"])
        #: the checks name the one worker and its cards
        self.assertIn("cards: rtx_3080_ti #0 (2 GPU slots), h100_80gb_hbm3 #1 (2 GPU slots)",
                      next(what for _, what, _ in router.checks() if what.startswith("the desk's worker:")))

    def test_a_card_serves_a_need_set_of_its_architecture_grants_and_card_alone(self):
        self.desked([CARD])
        [card] = router.desk_gpus(router.settings(), offered=["lock_clock"])
        self.assertEqual(card["grants"], ["gpu_exclusive", "gpu_clock_lock"])
        #: every lock the machine's agent offers is a grant of its cards: the quiet lock a quiet host's
        [quiet] = router.desk_gpus(router.settings(), offered=["quiet_lock", "lock_clock"])
        self.assertEqual(quiet["grants"], ["gpu_exclusive", "gpu_clock_lock", "host_quiet"])
        self.assertIsNone(router.card_serves(card, {"arch": "sm_86", "grants": ["gpu_exclusive"]}))
        self.assertIn("is sm_86, the step needs sm_90a", router.card_serves(card, H100))
        self.assertIn("offers no gpu_counters", router.card_serves(card, {"arch": "sm_86", "grants": ["gpu_counters"]}))
        self.assertIn("names the card h100_sxm", router.card_serves(card, {"arch": "sm_86", "card": "h100_sxm"}))
        self.assertIsNone(router.card_serves(card, {"arch": "sm_86", "card": "rtx_3080_ti"}))

    def test_a_provider_whose_outputs_the_desk_cannot_read_is_refused(self):
        value = self.everyone()
        value["desk"] = {**value["desk"], "reads": ["disk", "hdd", "buildbuddy"], "writes": ["hdd"]}
        value["executors"][1]["reads"], value["executors"][1]["writes"] = ["disk", "ssd"], ["disk", "ssd"]
        self.assertIn("none of which the desk reads", router.invalid(value) or "")
        self.assertIn("the desk runs the platforms", router.invalid(
            {**self.everyone(), "desk": {**self.everyone()["desk"], "platforms": ["h100"]}}) or "")


#: a commit the router's owner names (any 40 hex digits: its checkout is made under the test's build cache)
OWNER = "0123456789abcdef0123456789abcdef01234567"


class Owner(Machine):
    """THE ROUTER'S OWNER (`machine.devtools`, T52): every front door starts the router from the owner commit's
    checkout, so NativeLink's config is the machine config's alone and no workspace's pin restarts it; and THE DIRECT
    VIEW: a commit built by its own pins whose devtools would refuse the router's keys reads the machine config without
    them, on the path before the router."""

    stop, start, configure = Lifecycle.stop, Lifecycle.start, Lifecycle.configure

    def setUp(self):
        super().setUp()
        binary = self.root / "tools" / pinned.read_pin("nativelink")["archive_root"] / "nativelink"
        binary.parent.mkdir(parents=True)
        binary.write_text(FAKE.replace("#!/usr/bin/env python3", f"#!{sys.executable}", 1))
        binary.chmod(0o755)
        self.port = free_port()
        self.addCleanup(self.stop)

    def owned(self, commit: str = OWNER) -> Path:
        """The owner's checkout under the build cache, as the stub makes one (files copied, its mark written)."""
        import shutil

        tree = self.root / "cache" / "devtools" / commit
        for part in ("fsla_devtools", "bazel", "pins"):
            shutil.copytree(front_door.CHECKOUT / part, tree / part, ignore=shutil.ignore_patterns("__pycache__"))
        (tree.parent / f"{commit}.complete").touch()
        return tree

    def test_the_owner_is_a_commit(self):
        self.assertIsNone(router.invalid(self.routed(devtools=OWNER)))
        self.assertIn("devtools is the fsla-devtools commit", router.invalid(self.routed(devtools="abc123")) or "")
        self.host(remote="router", router=self.routed(devtools=OWNER))
        self.assertEqual(router.settings()["devtools"], OWNER)
        self.host(remote="router", router=self.routed())
        self.assertNotIn("devtools", router.settings())
        self.assertIsNone(router.owner_checkout(router.settings()))

    def test_another_commit_s_front_door_starts_the_owner_s_router_and_never_restarts_it(self):
        tree = self.owned()
        self.configure(devtools=OWNER)
        self.start()
        state = json.loads((router.state_dir() / "state.json").read_text())
        environ = Path(f"/proc/{state['supervisor']}/environ").read_bytes().split(b"\0")
        self.assertIn(f"PYTHONPATH={tree}".encode(), environ)
        #: the supervisor runs the owner's code, never this checkout's
        cmdline = Path(f"/proc/{state['supervisor']}/cmdline").read_bytes().split(b"\0")
        self.assertIn(b"fsla_devtools.graph.router", cmdline)
        self.start()
        self.assertEqual(json.loads((router.state_dir() / "state.json").read_text())["nativelink"], state["nativelink"])

    def test_an_owner_switched_after_the_command_read_the_config_is_the_one_started(self):
        """T71's hook during the switch to daa5279: a front door read the config naming the old owner, the config moved
        on before its ensure, and the old owner's start refused the new config. Ensure reads the config as it is."""
        tree = self.owned()
        self.configure()
        router.settings()
        #: the machine config switched under the command, which read it before (no reload here)
        doc = json.loads((self.root / "config" / "host.json").read_text())
        doc["router"]["devtools"] = OWNER
        (self.root / "config" / "host.json").write_text(json.dumps(doc))
        self.start()
        state = json.loads((router.state_dir() / "state.json").read_text())
        environ = Path(f"/proc/{state['supervisor']}/environ").read_bytes().split(b"\0")
        self.assertIn(f"PYTHONPATH={tree}".encode(), environ)
        #: the hand-off's mark is its one child's: the supervisor never inherits it (T337)
        self.assertFalse(any(e.startswith(f"{router.OWNER_RUN}=".encode()) for e in environ))

    def test_a_pin_move_that_changes_no_router_file_leaves_the_router_alone(self):
        #: T315: the digest covers the router's own code, never the whole devtools commit
        moved = "fedcba9876543210fedcba9876543210fedcba98"
        self.owned()
        other = self.owned(moved)
        #: files a landing changes that the router does not run: a doc, a test, the front door's retries
        (other / "docs").mkdir()
        (other / "docs" / "page.md").write_text("changed\n")
        with open(other / "fsla_devtools" / "graph" / "front_door.py", "a") as f:
            f.write("\n# a front door edit\n")
        self.configure(devtools=OWNER)
        self.start()
        first = router._state()
        self.configure(devtools=moved)
        self.start()
        self.assertEqual(router._state(), first)
        self.assertFalse((router.state_dir() / "drain.log").exists())

    def test_a_pin_move_that_changes_a_router_file_restarts_the_supervisor_after_its_drain(self):
        moved = "fedcba9876543210fedcba9876543210fedcba98"
        self.owned()
        other = self.owned(moved)
        with open(other / "fsla_devtools" / "graph" / "placement.py", "a") as f:
            f.write("\n# the placer changed\n")
        self.configure(devtools=OWNER)
        self.start()
        first = router._state()
        self.start()
        self.assertEqual(router._state()["nativelink"], first["nativelink"])
        self.configure(devtools=moved)
        self.start()
        #: the drain runs in the owner's process (a subprocess), so it is asserted by its log below
        second = router._state()
        self.assertNotEqual(second["nativelink"], first["nativelink"])
        self.assertNotEqual(second["digest"], first["digest"])
        self.assertFalse(router._alive(first["nativelink"]))
        self.assertIn("no placer drains", (router.state_dir() / "drain.log").read_text())
        self.assertIn(f"PYTHONPATH={self.root / 'cache' / 'devtools' / moved}".encode(),
                      Path(f"/proc/{second['supervisor']}/environ").read_bytes().split(b"\0"))
        self.start()
        self.assertEqual(router._state()["nativelink"], second["nativelink"])

    def test_the_router_s_code_digest_follows_its_own_files_alone(self):
        tree = self.root / "tree"
        for name in router.ROUTER_CODE:
            path = tree / name
            if "." in path.name:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(name)
            else:
                path.mkdir(parents=True, exist_ok=True)
                (path / "m.py").write_text(name)
        base = router.code_digest(tree)
        (tree / "docs").mkdir()
        (tree / "docs" / "x.md").write_text("doc")
        (tree / "tests").mkdir()
        (tree / "tests" / "test_x.py").write_text("t")
        (tree / "fsla_devtools" / "graph" / "front_door.py").write_text("front door")
        (tree / "fsla_devtools" / "graph" / "__pycache__").mkdir()
        (tree / "fsla_devtools" / "graph" / "__pycache__" / "router.pyc").write_text("c")
        self.assertEqual(router.code_digest(tree), base)
        (tree / "fsla_devtools" / "graph" / "worker.py").write_text("changed")
        self.assertNotEqual(router.code_digest(tree), base)
        (tree / "fsla_devtools" / "graph" / "worker.py").write_text("fsla_devtools/graph/worker.py")
        self.assertEqual(router.code_digest(tree), base)
        (tree / "pins" / "devbox_base_pin.json").write_text("moved")
        self.assertNotEqual(router.code_digest(tree), base)

    def test_a_needed_restart_drains_before_it_stops(self):
        #: in this process (no owner): the drain precedes the stop, and a restart is the same call the desk worker's is
        self.configure()
        self.start()
        first = router._state()
        order = []
        real_stop = router._stop
        doc = json.loads((self.root / "config" / "host.json").read_text())
        doc["router"]["cache"][0]["size_gb"] = 3
        (self.root / "config" / "host.json").write_text(json.dumps(doc))
        with mock.patch.object(router, "drain", side_effect=lambda folder: order.append("drain")), \
                mock.patch.object(router, "_stop", side_effect=lambda st: (order.append("stop"), real_stop(st))[1]):
            self.start()
        self.assertEqual(order, ["drain", "stop"])
        self.assertNotEqual(router._state()["nativelink"], first["nativelink"])

    def test_a_start_in_the_owner_that_would_hand_it_on_again_refuses(self):
        self.owned()
        self.configure(devtools=OWNER)
        with mock.patch.dict(os.environ, {router.OWNER_RUN: OWNER}), self.assertRaises(SystemExit) as refused:
            self.start()
        self.assertIn("is not the code the hand-off to it ran", str(refused.exception))
        self.assertNotIn(router.OWNER_RUN, os.environ)

    def test_a_hand_off_whose_owner_moved_meanwhile_hands_on_and_nothing_the_router_starts_inherits_its_mark(self):
        """T337 (nebius-session-7, 2026-12-02): the owner's start ran with the hand-off's mark in its environment, the
        supervisor and the placer inherited it, and once the owner pin moved every box start the placer made refused
        ("the machine config's owner changed during the command"). A start whose mark names another owner than the
        config's now hands the start on; the mark ends with the process that reads it."""
        tree = self.owned()
        self.configure(devtools=OWNER)
        stale = "a3267c4ef822772fb00c0cc4344794794192ed5a"
        with mock.patch.dict(os.environ, {router.OWNER_RUN: stale}):
            self.start()
            self.assertNotIn(router.OWNER_RUN, os.environ)
        state = router._state()
        environ = Path(f"/proc/{state['supervisor']}/environ").read_bytes().split(b"\0")
        self.assertIn(f"PYTHONPATH={tree}".encode(), environ)
        self.assertFalse(any(e.startswith(f"{router.OWNER_RUN}=".encode()) for e in environ))
        self.assertEqual(state["protocol"], router.PROTOCOL)

    def test_a_front_door_newer_than_the_owner_starts_it_and_checks_its_protocol_alone(self):
        """An owner older than this front door (its router writes no protocol: it speaks 1) is started by its own code
        and spoken to; only a router of another protocol is refused, by name -- never for its commit."""
        tree = self.owned()
        code = tree / "fsla_devtools" / "graph" / "router.py"
        text = code.read_text()
        self.assertIn('"protocol": PROTOCOL,', text)
        code.write_text(text.replace('"protocol": PROTOCOL,', ""))
        self.configure(devtools=OWNER)
        self.start()
        self.assertNotIn("protocol", router._state())
        self.assertIsNone(router.speaks(router._state()))
        self.assertIsNone(router.speaks(None))
        with self.assertRaises(SystemExit) as refused:
            router.speaks({**router._state(), "protocol": max(router.PROTOCOLS) + 1})
        self.assertIn(f"the router speaks protocol {max(router.PROTOCOLS) + 1} and this front door "
                      f"{list(router.PROTOCOLS)}", str(refused.exception))

    def test_the_owner_runs_a_front_door_s_router_and_gpu_commands(self):
        """`bazel --router ...` and `bazel --gpu ...` run the owner's code in its checkout (`router.as_owner`), with
        no hand-off mark, in the caller's directory; this code where no owner is named."""
        tree = self.owned()
        self.configure()
        self.assertIsNone(router.as_owner("fsla_devtools.graph.gpu", ["status"]))
        self.configure(devtools=OWNER)
        ran = mock.Mock(returncode=7)
        with mock.patch.dict(os.environ, {router.OWNER_RUN: OWNER}), \
                mock.patch.object(router.subprocess, "run", return_value=ran) as run:
            self.assertEqual(router.as_owner("fsla_devtools.graph.gpu", ["--provider", "nebius", "stop"]), 7)
        argv, env = run.call_args.args[0], run.call_args.kwargs["env"]
        self.assertEqual(argv[3:], [str(tree), "fsla_devtools.graph.gpu", "--provider", "nebius", "stop"])
        self.assertEqual(env["PYTHONPATH"], str(tree))
        self.assertNotIn(router.OWNER_RUN, env)
        self.assertNotIn("cwd", run.call_args.kwargs)
        #: the owner's module, run for real: its sys.path's first entry is the owner's checkout, never the caller's
        out = self.root / "argv.json"
        probe = ("import json, sys; from fsla_devtools.graph import router; "
                 f"open({str(out)!r}, 'w').write(json.dumps([router.__file__, sys.argv[1:]]))")
        (tree / "runpy_probe.py").write_text(probe)
        #: run from this checkout's root, whose own `fsla_devtools` a `python -m` would import first
        done = router.subprocess.run([sys.executable, "-c", router._OWNER_MAIN, str(tree), "runpy_probe", "a", "b"],
                                     env={**os.environ, "PYTHONPATH": str(tree)}, cwd=front_door.CHECKOUT,
                                     capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(out.read_text()), [str(tree / "fsla_devtools" / "graph" / "router.py"), ["a", "b"]])

    def test_no_view_of_the_machine_config_is_kept_for_an_old_pin(self):
        #: amendment 5: a reference is a commit whose own pins read the router's config; the direct view is gone
        self.assertFalse(hasattr(router, "direct_view") or hasattr(router, "config_for"))


class StartWatch(unittest.TestCase):
    """A NativeLink start waits as long as NativeLink works -- its stores' scan of their files' metadata takes as long
    as the disk makes it: only a start that does no work for the stall window is refused, and none waits past the cap."""

    def watch(self, steps: list[tuple[int, ...] | None], stall: float = 60.0, cap: float = 1800.0):
        self.t = 0.0
        seen = iter(steps)
        return router.StartWatch(1, stall=stall, cap=cap, read=lambda pid: next(seen), now=lambda: self.t)

    def test_a_start_that_keeps_working_is_never_refused_however_long_it_takes(self):
        w = self.watch([(i, 0, i * 4096, 0, i, 0, 3 * i) for i in range(400)])
        #: 1700 s of a start that reads all along, 30 times the stall window
        for _ in range(170):
            self.t += 10.0
            self.assertIsNone(w.stalled())
        self.assertIn("1700.0 s, 510 context switches, 170 read syscalls", w.said())

    def test_a_scan_blocked_on_the_disk_is_work_by_its_context_switches(self):
        """A store's scan waits on the disk for each file's metadata: no CPU, no read syscall, only its switches."""
        w = self.watch([(5, 0, 100, 0, 1, 0, n) for n in range(0, 400, 2)])
        for _ in range(150):
            self.t += 10.0
            self.assertIsNone(w.stalled())

    def test_a_start_that_does_nothing_for_the_stall_window_is_refused_saying_so(self):
        w = self.watch([(5, 0, 100, 0, 1, 0, 9)] * 10)
        self.t = 30.0
        self.assertIsNone(w.stalled())
        self.t = 61.0
        self.assertIn("did no work for 60 s", w.stalled())

    def test_no_start_waits_past_the_cap(self):
        w = self.watch([(i, 0, 0, 0, 0, 0, 0) for i in range(10)], cap=100.0)
        self.t = 101.0
        self.assertIn("had not started after 100 s", w.stalled())

    def test_a_process_s_work_is_read_from_its_own_proc_files(self):
        work = router._progress(os.getpid())
        self.assertEqual(len(work), 7)
        self.assertIsNone(router._progress(2 ** 22 + 7))
