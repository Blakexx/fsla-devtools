"""The machine's devices from the dev config (`fsla_devtools.graph.devices`): the key's form, the rc line the front door
writes, and the machine check's row against what nvidia-smi names."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

from fsla_devtools import config
from fsla_devtools.graph import devices

CARD = {"name": "NVIDIA GeForce RTX 3080 Ti", "uuid": "GPU-2c48d680", "driver": "610.88", "compute_cap": "8.6",
        "memory_mib": 12288}


class Devices(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old = os.environ.get(config.POINTER)
        os.environ[config.POINTER] = self.tmp.name
        config.reload()

    def tearDown(self):
        if self.old is None:
            os.environ.pop(config.POINTER, None)
        else:
            os.environ[config.POINTER] = self.old
        config.reload()
        self.tmp.cleanup()

    def host(self, value):
        Path(self.tmp.name, "host.json").write_text(json.dumps({"devices": value}))
        config.reload()

    def test_the_key_takes_devices_and_refuses_a_malformed_one(self):
        self.host([CARD])
        self.assertEqual(devices.configured(), [CARD])
        self.host([{**CARD, "memory_mib": "12288"}])
        with self.assertRaises(SystemExit):
            devices.configured()
        self.host([{k: v for k, v in CARD.items() if k != "uuid"}])
        with self.assertRaises(SystemExit):
            devices.configured()

    def test_no_devices_by_default(self):
        self.assertEqual(devices.configured(), [])

    def test_the_rc_line_is_one_quoted_token(self):
        line = devices.rc_line([CARD])
        self.assertTrue(line.startswith("common '--repo_env=FSLA_HOST_DEVICES=[") and line.endswith("]'\n"))
        self.assertEqual(json.loads(line.split("=", 2)[2].rstrip("'\n")), [CARD])

    def test_the_check_holds_the_config_to_the_machine(self):
        self.host([CARD])
        [(ok, _what, fix)] = devices.checks([CARD])
        self.assertTrue(ok)
        self.assertEqual(fix, "")
        moved = {**CARD, "driver": "620.01"}
        [(ok, _what, fix)] = devices.checks([moved])
        self.assertFalse(ok)
        self.assertIn('"driver": "620.01"', fix)

    def test_no_driver_holds_only_a_config_naming_no_device(self):
        [(ok, _w, _f)] = devices.checks("no nvidia-smi on PATH")
        self.assertTrue(ok)
        self.host([CARD])
        [(ok, _w, _f)] = devices.checks("no nvidia-smi on PATH")
        self.assertFalse(ok)


if __name__ == "__main__":
    unittest.main()
