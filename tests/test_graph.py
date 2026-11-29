"""The build graph's shared machinery (`fsla_devtools.graph`): the front door overrides a workspace's `fsla_devtools` pin
with this checkout only where the workspace depends on the module, since Bazel refuses an override of a module the
graph does not hold; and the environment's store key follows a local package's content, its leftovers aside."""
from __future__ import annotations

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
        (root / "config" / "host.json").write_text(f'{{"build_cache": "{root / "cache"}"}}')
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

    def test_a_workspace_that_does_not_gets_no_override(self):
        self.assertIsNone(front_door.workspace_rc(self._workspace('module(name = "w")\nbazel_dep(name = "other")\n')))

    def test_the_machine_rc_names_the_machine_s_caches(self):
        text = front_door.machine_rc().read_text()
        self.assertIn(f"--disk_cache={self.root / 'cache' / 'bazel' / 'disk'}", text)

    def test_the_machine_rc_hands_the_config_s_devices_to_the_repositories(self):
        text = front_door.machine_rc().read_text()
        self.assertIn("common '--repo_env=FSLA_HOST_DEVICES=[]'", text)


if __name__ == "__main__":
    unittest.main()
