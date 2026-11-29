"""Every carry cell and the layer and qkv cells realize on the device, hold the GPU lock shared with the machine's lock
settings but `host.nice` off (so this process's priority is left for the lock tests to observe), and reproduce from their
names. Needs torch and a CUDA device -- a missing device fails rather than skips -- so it runs on a platform with a device
(`//:device_tests`, which needs `gpu_device`): in the hermetic sandbox with the driver mounted, here.
`python -m unittest discover -s tests -p 'device_*.py'`"""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

import torch

from fsla_devtools import config
from fsla_devtools.cells import build, carry, cell, central, layer, qkv
from fsla_devtools.locks.gpu import gpu_lock


class Realized(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.config = tempfile.TemporaryDirectory()
        host = {name: config.machine(f"host.{name}") for name in config.MACHINE["host"]}
        (Path(cls.config.name) / "host.json").write_text(json.dumps(dict(host, nice=False)))
        cls.pointer = os.environ.get(config.POINTER)
        os.environ[config.POINTER] = cls.config.name
        config.reload()

    @classmethod
    def tearDownClass(cls):
        os.environ.pop(config.POINTER) if cls.pointer is None else os.environ.__setitem__(config.POINTER, cls.pointer)
        config.reload()
        cls.config.cleanup()

    def test_every_carry_cell_realizes_in_its_regime_and_reproduces_from_its_name(self):
        with gpu_lock(mode="shared"):
            for c in map(build, central().cells.values()):
                if c.kind != "carry":
                    continue
                with self.subTest(c.name):
                    drawn = carry.realize(c)
                    self.assertEqual([tuple(x.shape) for x in drawn.read],
                                     [(1, c.tokens, c.H * c.group, w) for w in c.routing.topology])
                    self.assertEqual([tuple(x.shape) for x in drawn.write],
                                     [(1, c.tokens, c.H, w) for w in c.routing.topology])
                    self.assertEqual(drawn.entry is not None, c.state == "carried")
                    del drawn
                    torch.cuda.empty_cache()
            cold = cell("carry-cold-64x64-T1024-sup0.125-carried")
            first, again = carry.realize(cold), carry.realize(cold)
            self.assertTrue(all(torch.equal(a, b) for a, b in zip(first.write, again.write, strict=True)))
            self.assertTrue(torch.equal(first.entry, again.entry))

    def test_a_layer_cell_and_a_qkv_cell_realize_their_shapes(self):
        with gpu_lock(mode="shared"):
            drawn = layer.realize(cell("layer-alt-entmax1.5-16x16-T128-h2-dec8-fp32"))
            self.assertEqual((tuple(drawn.x.shape), tuple(drawn.v.shape)), ((2, 136, 128), (2, 136, 2, 64)))
            self.assertEqual(tuple(drawn.prefill[1].shape), (2, 128, 2, 64))
            q, k, v = qkv.realize(cell("qkv-L256-dv64"))
            self.assertEqual({tuple(t.shape) for t in (q, k, v)}, {(1, 1, 256, 64)})
            self.assertFalse(torch.equal(q, k))


if __name__ == "__main__":
    unittest.main()
