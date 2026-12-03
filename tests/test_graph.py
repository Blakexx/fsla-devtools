"""The build graph's shared machinery (`fsla_devtools.graph`): the front door overrides a workspace's `fsla_devtools` pin
with this checkout only where the workspace depends on the module, since Bazel refuses an override of a module the
graph does not hold; and the environment's store key follows a local package's content, its leftovers aside."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fsla_devtools import config
from fsla_devtools.graph import front_door, platforms, router


class FrontDoor(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        (root / "config").mkdir()
        #: the host agent's directory, the test's own, which the sandbox mounts: the real allowlist and an entry for it
        (root / "agent").mkdir()
        config.write({"build_cache": str(root / "cache"),
                                                               "agent_dir": str(root / "agent")}, root / "config")
        allow = json.loads(platforms.ALLOWLIST.read_text())
        allow["mounts"][f"host:{root}/agent"] = "test"
        (root / "hermetic.json").write_text(json.dumps(allow))
        patch = mock.patch.object(platforms, "ALLOWLIST", root / "hermetic.json")
        patch.start()
        self.addCleanup(patch.stop)
        self._saved = os.environ.get(config.POINTER)
        os.environ[config.POINTER] = str(root / "config")
        config.reload()
        self.root = root

    def tearDown(self):
        if self._saved is None:
            os.environ.pop(config.POINTER, None)
        else:
            os.environ[config.POINTER] = self._saved
        config.reload()
        self._tmp.cleanup()

    def _workspace(self, module: str) -> Path:
        workspace = self.root / "workspace"
        workspace.mkdir(exist_ok=True)
        (workspace / "MODULE.bazel").write_text(module)
        return workspace

    def test_router_and_gpu_commands_run_the_owner_s_code_and_a_start_by_hand_starts_the_router_first(self):
        """T337: `bazel --router ...` and `bazel --gpu ...` run the router's owner's code (`router.as_owner`), never this
        front door's where the owner is another; a box's start by hand first starts the router (by the owner's code)."""
        from fsla_devtools.graph import gpu

        calls = []
        with mock.patch.object(router, "as_owner", side_effect=lambda module, argv: calls.append((module, argv)) or 5), \
                mock.patch.object(router, "ensure", side_effect=lambda: calls.append("ensure")), \
                mock.patch.object(gpu, "main", side_effect=AssertionError("this front door's box code ran")), \
                mock.patch.object(router, "main", side_effect=AssertionError("this front door's router code ran")):
            self.assertEqual(front_door.main(["--gpu", "--provider", "nebius", "start", "--minutes", "5"], self.root), 5)
            self.assertEqual(front_door.main(["--gpu", "status"], self.root), 5)
            self.assertEqual(front_door.main(["--router", "stop"], self.root), 5)
        self.assertEqual(calls, ["ensure", ("fsla_devtools.graph.gpu", ["--provider", "nebius", "start", "--minutes", "5"]),
                                 ("fsla_devtools.graph.gpu", ["status"]), ("fsla_devtools.graph.router", ["stop"])])
        #: no owner named (a scratch config): this front door's own code runs
        with mock.patch.object(router, "as_owner", return_value=None), mock.patch.object(gpu, "main", return_value=3):
            self.assertEqual(front_door.main(["--gpu", "boxes"], self.root), 3)
        self.assertEqual(front_door.gpu_action(["--provider", "start", "stop"]), "stop")
        self.assertEqual(front_door.gpu_action(["--provider=modal", "start"]), "start")

    def test_a_workspace_that_depends_on_the_module_gets_this_checkout_as_its_override(self):
        workspace = self._workspace('module(name = "w")\nbazel_dep(name = "fsla_devtools", version = "0.1.0")\n')
        rc = front_door.workspace_rc(workspace)
        self.assertIsNotNone(rc)
        self.assertIn(f"--override_module=fsla_devtools={front_door.CHECKOUT}", rc.read_text())

    def test_a_workspace_that_depends_on_the_module_is_stamped_by_this_checkout_s_status_script(self):
        workspace = self._workspace('module(name = "w")\nbazel_dep(name = "fsla_devtools", version = "0.1.0")\n')
        self.assertIn(f"--workspace_status_command={front_door.CHECKOUT}/bazel/status.sh",
                      front_door.workspace_rc(workspace).read_text())
        self.assertTrue(front_door.STATUS.is_file())

    def test_a_build_by_its_own_pins_is_stamped_but_overrides_nothing(self):
        workspace = self._workspace('module(name = "w")\nbazel_dep(name = "fsla_devtools", version = "0.1.0")\n')
        with mock.patch.dict(os.environ, {front_door.OWN_PINS: "1"}):
            text = front_door.workspace_rc(workspace).read_text()
        self.assertIn("--workspace_status_command=", text)
        self.assertNotIn("--override_module", text)

    def test_no_mount_set_keys_an_action_any_more(self):
        #: the plain sandbox and its shell layer are gone: what an action sees is its worker's image, in its key by digest
        workspace = self._workspace('module(name = "w")\nbazel_dep(name = "fsla_devtools", version = "0.1.0")\n')
        (workspace / ".bazelrc").write_text("build --sandbox_add_mount_pair=/bin\n")
        self.assertNotIn("fsla-sandbox", front_door.workspace_rc(workspace).read_text())

    def test_a_workspace_that_does_not_gets_no_override(self):
        self.assertIsNone(front_door.workspace_rc(self._workspace('module(name = "w")\nbazel_dep(name = "other")\n')))

    def test_the_machine_rc_names_the_machine_s_caches_where_the_config_places_them(self):
        text = front_door.machine_rc().read_text()
        base = Path.home() / ".cache" / "fsla" / "build" / "bazel"
        self.assertIn(f"--disk_cache={base / 'disk'}", text)
        self.assertIn(f"--repository_cache={base / 'repository'}", text)
        self.assertIn(f"--repo_contents_cache={base / 'repository' / 'contents'}", text)
        self.assertIn("--experimental_disk_cache_gc_max_size=8G", text)
        self.assertIn("--repo_contents_cache_gc_max_age=3d", text)
        self.assertNotIn("FSLA_GRAPH_STORE", text)
        self.assertNotIn("FSLA_NVCC_THREADS", text)
        self._host(disk_cache=str(self.root / "d"), disk_cache_gc_max_size=None, repository_cache=str(self.root / "r"),
                   repo_contents_cache=str(self.root / "c"), repo_contents_cache_gc_max_age=None)
        text = front_door.machine_rc().read_text()
        self.assertIn(f"--disk_cache={self.root / 'd'}", text)
        self.assertIn(f"--repository_cache={self.root / 'r'}", text)
        self.assertIn(f"--repo_contents_cache={self.root / 'c'}", text)
        self.assertNotIn("gc_max", text)

    def test_the_machine_rc_hands_the_config_s_devices_to_the_repositories(self):
        text = front_door.machine_rc().read_text()
        self.assertIn("common '--repo_env=FSLA_HOST_DEVICES=[]'", text)

    def _host(self, **keys):
        keys["build_cache"] = str(self.root / "cache")
        config.write(keys, self.root / "config")
        config.reload()

    def test_the_machine_rc_uploads_local_results_unless_the_config_says_not(self):
        self.assertNotIn("--noremote_upload_local_results", front_door.machine_rc().read_text())
        self._host(remote_upload=True)
        self.assertNotIn("--noremote_upload_local_results", front_door.machine_rc().read_text())
        self._host(remote_upload=False)
        self.assertIn("build --noremote_upload_local_results\n", front_door.machine_rc().read_text())

    def test_the_machine_rc_exits_an_idle_server_after_the_configured_seconds(self):
        self.assertIn("startup --max_idle_secs=180\n", front_door.machine_rc().read_text())
        self._host(server_idle_secs=1200)
        self.assertIn("startup --max_idle_secs=1200\n", front_door.machine_rc().read_text())
        self._host(server_idle_secs=None)
        self.assertNotIn("max_idle_secs", front_door.machine_rc().read_text())

    def test_the_machine_rc_has_every_server_return_its_free_heap(self):
        text = front_door.machine_rc().read_text()
        for flag in ("-XX:G1PeriodicGCInterval=60000", "-XX:MaxHeapFreeRatio=30", "-XX:MinHeapFreeRatio=10"):
            self.assertIn(f"startup --host_jvm_args={flag}\n", text)
        self._host(server_gc_interval_secs=30, server_heap_max_free_percent=20, server_heap_min_free_percent=50)
        text = front_door.machine_rc().read_text()
        self.assertIn("startup --host_jvm_args=-XX:G1PeriodicGCInterval=30000\n", text)
        #: the JVM refuses a minimum above the maximum
        self.assertIn("startup --host_jvm_args=-XX:MinHeapFreeRatio=20\n", text)
        self._host(server_gc_interval_secs=None, server_heap_max_free_percent=None, server_heap_min_free_percent=None)
        self.assertNotIn("host_jvm_args", front_door.machine_rc().read_text())

    def test_the_machine_rc_builds_without_runfile_links(self):
        self.assertIn("build --nobuild_runfile_links\n", front_door.machine_rc().read_text())

    def test_the_machine_rc_builds_without_the_bytes_on_the_local_only_router_s_workers_by_default(self):
        #: the default machine config is the local-only router: the desk's workers run every action, in the action
        #: environment's image, which is the platform's one property
        lines = front_door.machine_rc().read_text().splitlines()
        self.assertIn("common --remote_download_outputs=toplevel", lines)
        self.assertIn("common --experimental_remote_cache_eviction_retries=5", lines)
        #: the retry outlasts a router restart (T313)
        self.assertIn("common --remote_retries=25", lines)
        self.assertIn("common --remote_retry_max_delay=10s", lines)
        self.assertIn("build --remote_executor=grpc://localhost:50051", lines)
        self.assertIn("build --jobs=80", lines)
        self.assertIn(f"build {front_door.REMOTE_STRATEGY}", lines)
        self.assertEqual([line for line in lines if "exec_properties" in line],
                         [f"build --remote_default_exec_properties=container-image=docker://{router.box_image()}"])

    def test_the_configured_platform_and_jobs_are_the_executor_s(self):
        self._host(remote_jobs=12, remote_exec_properties={"container-image": "docker://example/base@sha256:00",
                                                           "OSFamily": "Linux"})
        lines = front_door.machine_rc().read_text().splitlines()
        self.assertIn("build --jobs=12", lines)
        self.assertEqual([line for line in lines if "exec_properties" in line],
                         ["build --remote_default_exec_properties=OSFamily=Linux",
                          "build --remote_default_exec_properties=container-image=docker://example/base@sha256:00"])

    def test_the_direct_executor_is_gone(self):
        self._host()
        (self.root / "config" / "readers" / "router.json").write_text('{"remote_executor": "grpcs://executor.example"}')
        config.reload()
        with self.assertRaises(SystemExit):
            front_door.machine_rc()

    def test_a_platform_property_is_an_object_of_strings(self):
        self._host(remote_exec_properties={"cores": 8})
        with self.assertRaises(SystemExit):
            front_door.machine_rc()


if __name__ == "__main__":
    unittest.main()
