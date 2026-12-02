"""Every carry and decode cell and the layer and qkv cells realize on the device and reproduce from their names. Needs
torch and a CUDA device -- a missing device fails rather than skips -- so it runs on a platform with a device
(`//:device_tests`, which needs `gpu_device`), whose worker holds the card's GPU lock for it (it takes none of its own).
`python -m unittest discover -s tests -p 'device_*.py'`"""
from __future__ import annotations

import unittest

import torch

from fsla_devtools.cells import build, carry, cell, central, decode, layer, qkv


class Realized(unittest.TestCase):
    def test_every_carry_cell_realizes_in_its_regime_and_reproduces_from_its_name(self):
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

    def test_every_decode_cell_realizes_its_shapes_and_reproduces_from_its_name(self):
        for c in map(build, central().cells.values()):
            if c.kind != "decode":
                continue
            with self.subTest(c.name):
                drawn, again = decode.realize(c), decode.realize(c)
                self.assertEqual([tuple(x.shape) for x in drawn.read],
                                 [(c.B, 1, c.H * c.group, w) for w in c.routing.topology])
                self.assertEqual(drawn.entry is not None, c.state == "carried")
                self.assertTrue(all(torch.equal(a, b) for a, b in zip(drawn.read, again.read, strict=True)))
                del drawn, again
                torch.cuda.empty_cache()

    def test_a_layer_cell_and_a_qkv_cell_realize_their_shapes(self):
        drawn = layer.realize(cell("layer-alt-entmax1.5-16x16-T128-h2-dec8-fp32"))
        self.assertEqual((tuple(drawn.x.shape), tuple(drawn.v.shape)), ((2, 136, 128), (2, 136, 2, 64)))
        self.assertEqual(tuple(drawn.prefill[1].shape), (2, 128, 2, 64))
        q, k, v = qkv.realize(cell("qkv-L256-dv64"))
        self.assertEqual({tuple(t.shape) for t in (q, k, v)}, {(1, 1, 256, 64)})
        self.assertFalse(torch.equal(q, k))


if __name__ == "__main__":
    unittest.main()
