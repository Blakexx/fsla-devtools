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
from fsla_devtools.graph import front_door


class FrontDoor(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        (root / "config").mkdir()
        #: the host agent's directory, the test's own, which the sandbox mounts: the real allowlist and an entry for it
        (root / "agent").mkdir()
        (root / "config" / "host.json").write_text(json.dumps({"build_cache": str(root / "cache"),
                                                               "agent_dir": str(root / "agent")}))
        from fsla_devtools import shell_layer

        allow = json.loads(shell_layer.ALLOWLIST.read_text())
        allow["mounts"][f"host:{root}/agent"] = "test"
        (root / "hermetic.json").write_text(json.dumps(allow))
        patch = mock.patch.object(shell_layer, "ALLOWLIST", root / "hermetic.json")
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

    def test_the_sandbox_s_mount_set_is_in_every_action_s_key_and_moves_with_it(self):
        workspace = self._workspace('module(name = "w")\nbazel_dep(name = "fsla_devtools", version = "0.1.0")\n')
        self.assertNotIn(front_door.SANDBOX_PROPERTY, front_door.workspace_rc(workspace).read_text())
        texts = []
        for target in ("/bin", "/usr/bin"):
            (workspace / ".bazelrc").write_text(f"build --sandbox_add_mount_pair={target}\n")
            texts.append(front_door.workspace_rc(workspace).read_text())
            self.assertIn(f"build --remote_default_exec_properties={front_door.SANDBOX_PROPERTY}=", texts[-1])
        self.assertNotEqual(texts[0], texts[1])

    def test_a_workspace_that_does_not_gets_no_override(self):
        self.assertIsNone(front_door.workspace_rc(self._workspace('module(name = "w")\nbazel_dep(name = "other")\n')))

    def test_a_workspace_that_does_not_still_keys_its_actions_on_its_mount_set(self):
        workspace = self._workspace('module(name = "fsla_devtools")\n')
        (workspace / ".bazelrc").write_text("build --sandbox_add_mount_pair=/bin\n")
        text = front_door.workspace_rc(workspace).read_text()
        self.assertIn(f"--remote_default_exec_properties={front_door.SANDBOX_PROPERTY}=", text)
        self.assertNotIn("--override_module", text)

    def test_the_machine_rc_names_the_machine_s_caches(self):
        text = front_door.machine_rc().read_text()
        self.assertIn(f"--disk_cache={self.root / 'cache' / 'bazel' / 'disk'}", text)

    def test_the_machine_rc_hands_the_config_s_devices_to_the_repositories(self):
        text = front_door.machine_rc().read_text()
        self.assertIn("common '--repo_env=FSLA_HOST_DEVICES=[]'", text)

    def _host(self, **keys):
        keys["build_cache"] = str(self.root / "cache")
        (self.root / "config" / "host.json").write_text(json.dumps(keys))
        config.reload()

    def test_the_machine_rc_uploads_local_results_unless_the_config_says_not(self):
        self.assertNotIn("--noremote_upload_local_results", front_door.machine_rc().read_text())
        self._host(remote_upload=True)
        self.assertNotIn("--noremote_upload_local_results", front_door.machine_rc().read_text())
        self._host(remote_upload=False)
        self.assertIn("build --noremote_upload_local_results\n", front_door.machine_rc().read_text())

    def test_the_machine_rc_exits_an_idle_server_after_the_configured_seconds(self):
        self.assertIn("startup --max_idle_secs=1200\n", front_door.machine_rc().read_text())
        self._host(server_idle_secs=600)
        self.assertIn("startup --max_idle_secs=600\n", front_door.machine_rc().read_text())
        self._host(server_idle_secs=None)
        self.assertNotIn("max_idle_secs", front_door.machine_rc().read_text())

    def test_the_machine_rc_builds_without_runfile_links(self):
        self.assertIn("build --nobuild_runfile_links\n", front_door.machine_rc().read_text())

    def test_the_machine_rc_builds_without_the_bytes_and_executes_here_by_default(self):
        text = front_door.machine_rc().read_text()
        self.assertIn("common --remote_download_outputs=toplevel\n", text)
        self.assertIn("common --experimental_remote_cache_eviction_retries=5\n", text)
        self.assertNotIn("--remote_executor", text)
        self.assertNotIn("--jobs", text)
        self.assertNotIn("--spawn_strategy", text)

    def test_a_configured_executor_runs_the_build_remotely_with_its_jobs_and_platform(self):
        self._host(remote_executor="grpcs://executor.example", remote_exec_properties={
            "container-image": "docker://example/base@sha256:00", "OSFamily": "Linux"})
        lines = front_door.machine_rc().read_text().splitlines()
        self.assertIn("build --remote_executor=grpcs://executor.example", lines)
        self.assertIn("build --jobs=80", lines)
        self.assertIn(f"build {front_door.REMOTE_STRATEGY}", lines)
        self.assertEqual([line for line in lines if "exec_properties" in line],
                         ["build --remote_default_exec_properties=OSFamily=Linux",
                          "build --remote_default_exec_properties=container-image=docker://example/base@sha256:00"])

    def test_the_executor_s_jobs_are_the_config_s(self):
        self._host(remote_executor="grpcs://executor.example", remote_jobs=12)
        self.assertIn("build --jobs=12", front_door.machine_rc().read_text().splitlines())

    def test_a_platform_property_is_an_object_of_strings(self):
        self._host(remote_executor="grpcs://executor.example", remote_exec_properties={"cores": 8})
        with self.assertRaises(SystemExit):
            front_door.machine_rc()


if __name__ == "__main__":
    unittest.main()
