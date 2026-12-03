"""THE MACHINE CONFIGURATION IS ONE FILE A READER (T406; docs/specs/router/router.md#configuration): a test a reader --
the front door, the router and its gpu tool, the host agent and the locks' clients, the machine check -- that it reads
its own file and no other: the directory holds only that reader's file, every other reader's file is one that this
code could not read (not JSON), and the reader still works."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

from fsla_devtools import agent, config
from fsla_devtools.disk import floor, worktrees
from fsla_devtools.graph import build_limit, devices, front_door, gpu, placement, router
from fsla_devtools.locks import host

CARD = {"name": "NVIDIA GeForce RTX 3080 Ti", "uuid": "GPU-1", "driver": "576.88", "compute_cap": "8.6", "memory_mib": 12288}
ROUTER = {"cache": [{"name": "ssd", "path": "/x/ssd", "size_gb": 10}], "desk": {"reads": ["ssd"], "writes": ["ssd"],
                                                                                "platforms": ["host"]}, "executors": []}


class OneFile(unittest.TestCase):
    def only(self, section: str, values: dict, **also: dict) -> None:
        """A config directory whose `readers/` holds `section`'s file and `also`'s, and a file that is not JSON for every
        other reader's."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / config.SPLIT_DIR).mkdir()
        for other in config.OWNERS:
            wanted = {section: values, **also}
            (root / config.SPLIT_DIR / f"{other}.json").write_text(json.dumps(wanted[other]) if other in wanted
                                                                   else "{this reader's file: it reads no other's")
        self.addCleanup(config.reload)
        saved = os.environ.get(config.POINTER)
        os.environ[config.POINTER] = str(root)
        self.addCleanup(lambda: os.environ.pop(config.POINTER) if saved is None
                        else os.environ.__setitem__(config.POINTER, saved))
        config.reload()
        self.root = root

    def test_the_front_door_reads_front_door_json_and_the_shared_coordinates(self):
        self.only("front_door", {"worktree_cap": 5, "free_floor_gb": 7, "server_idle_secs": 99,
                                 "server_gc_interval_secs": 10, "server_heap_max_free_percent": 20,
                                 "server_heap_min_free_percent": 5, "disk_cache": str(Path("/x/disk")),
                                 "disk_cache_gc_max_size": 3, "repository_cache": "/x/repo",
                                 "repo_contents_cache": "/x/contents", "repo_contents_cache_gc_max_age": 2},
                  machine={"build_cache": "/x/cache"})
        self.assertEqual(config.machine("front_door.worktree_cap"), 5)
        self.assertEqual(config.machine("front_door.free_floor_gb"), 7)
        self.assertEqual(front_door.server_jvm_flags(),
                         ["-XX:G1PeriodicGCInterval=10000", "-XX:MaxHeapFreeRatio=20", "-XX:MinHeapFreeRatio=5"])
        self.assertEqual(config.repository_cache(), Path("/x/repo"))
        self.assertEqual(worktrees.config.machine("front_door.worktree_cap"), 5)
        self.assertEqual(floor.config.machine("front_door.free_floor_gb"), 7)

    def test_a_front_door_does_not_read_the_routers_file_where_it_has_an_owner(self):
        from unittest import mock

        from fsla_devtools import services

        self.only("front_door", {"worktree_cap": 5}, machine={"devtools": "c" * 40},
                  router={"remote_jobs": 4, "a_key_this_pin_does_not_know": 1})
        owner = self.root / "owner"
        (owner / "fsla_devtools").mkdir(parents=True)
        (owner / "fsla_devtools" / "__init__.py").write_text("")
        (owner / "fsla_devtools" / "config.py").write_text(
            "import json, sys\nprint(json.dumps({'remote': 'router', 'router': {'cache': []}, 'container_runtime': 'docker', "
            "'remote_jobs': 123, 'remote_upload': True, 'remote_exec_properties': None, 'gpu_platforms': None, "
            "'gpu_time_value_dph': 30.0}))\n")
        with mock.patch.object(services, "checkout", return_value=owner):
            #: this code would refuse the router's file (an unknown key); the owner's answers it
            self.assertEqual(config.machine("router.remote_jobs"), 123)
        self.assertEqual(config.machine("front_door.worktree_cap"), 5)

    def test_the_router_reads_router_json_and_the_coordinates_it_shares_and_no_front_door_file(self):
        self.only("router", {"router": ROUTER, "remote_jobs": 12, "gpu_time_value_dph": 5},
                  machine={"build_cache": "/x/cache"}, agent={"agent_dir": "/x/agent"})
        routing = router.settings()
        self.assertEqual(routing["cache"][0]["name"], "ssd")
        self.assertEqual(router.state_dir(), Path("/x/cache/router"))
        self.assertEqual(config.machine("router.remote_jobs"), 12)
        self.assertEqual(config.file("router"), self.root / "readers" / "router.json")
        self.assertEqual(placement.config.file("router"), self.root / "readers" / "router.json")
        #: the owner commit is the machine's, not the router's: the router's value refuses it
        self.only("router", {"router": {**ROUTER, "devtools": "e" * 40}}, machine={})
        with self.assertRaises(SystemExit) as refused:
            router.settings()
        self.assertIn("machine.json's devtools", str(refused.exception))

    def test_the_gpu_tool_reads_the_routers_file_and_the_coordinates(self):
        provider = {"name": "h100", "arch": "sm_90a", "backend": "executor", "grants": ["gpu_exclusive"],
                    "exec_properties": {"Pool": "x"}}
        self.only("router", {"router": ROUTER, "gpu_platforms": [provider]}, machine={"build_cache": "/x/cache"},
                  agent={})
        self.assertEqual(gpu.grants_of(["h100"]), {"gpu_exclusive"})

    def test_the_host_agent_and_the_locks_read_agent_json_the_clock_and_the_scratch(self):
        self.only("agent", {"agent_idle_secs": 9, "gpu_shared_slots": 4, "nice": False, "agent_dir": "/x/agent"},
                  machine={"scratch": "/x/scratch"})
        (self.root / "clock.json").write_text(json.dumps({"levels": {"NVIDIA H100 80GB HBM3": 1500}}))
        config.reload()
        self.assertEqual(agent.serve_args(), ["serve", "--idle-secs", "9", "--gpu-slots", "4",
                                              "--level=NVIDIA H100 80GB HBM3=1500"])
        host.lower_priority("test")  # `nice` is false: returns at once, reading agent.json and nothing else

    def test_the_machine_check_reads_the_coordinates_the_front_door_file_and_the_routers_answer(self):
        self.only("machine", {"devices": [CARD], "build_limit": "server"}, front_door={"worktree_cap": 5},
                  router={"router": ROUTER}, agent={"gpu_shared_slots": 2})
        rows = devices.checks([CARD])
        self.assertTrue(all(ok for ok, _, _ in rows), rows)
        self.assertIn(str(self.root / "readers" / "machine.json"), "".join(
            fix for _, _, fix in devices.checks([{**CARD, "uuid": "GPU-2"}])))
        self.assertEqual(config.machine("machine.build_limit"), "server")
        self.assertIsNotNone(build_limit.split(meminfo=self._meminfo()))

    def _meminfo(self) -> Path:
        path = self.root / "meminfo"
        path.write_text("MemTotal:       32768000 kB\nSwapTotal:      8388608 kB\n")
        return path


if __name__ == "__main__":
    unittest.main()
