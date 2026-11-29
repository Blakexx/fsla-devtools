"""The timing session's memory pass, which reads the device: it runs on a platform with a device (`//:device_tests`, which
needs `gpu_device`): in the hermetic sandbox with the driver mounted, here.
`python -m unittest discover -s tests -p 'device_*.py'`"""
from __future__ import annotations

import unittest

from test_session import STAMP, SessionCase

from fsla_devtools.timing import session


class MemoryPass(SessionCase):
    def test_the_memory_pass_takes_each_member_alone_and_records_one_that_cannot_set_up(self):
        manifest = {"session": "//measure:memory", "mode": "memory", "calls": 5, "label": "@ws//measure:memory",
                    "entries": [self.entry("fast", "fixed", params={"ms": 1.0}), self.entry("unbuilt", "unbuilt")]}
        out, semantics, provenance = self.measure(manifest)
        self.assertEqual([(r["owner"], r["status"]) for r in out["rows"]],
                         [("//measure:fast", "ok"), ("//measure:unbuilt", "failed")])
        self.assertEqual((out["rows"][0]["calls"], semantics["calls"], semantics["mode"]), (5, 5, "memory"))
        self.assertEqual(provenance["checkouts"]["//measure:fast"], STAMP)
        with self.assertRaisesRegex(session.Refused, "no member"):
            self.measure({**manifest, "entries": [manifest["entries"][1]]})


if __name__ == "__main__":
    unittest.main()
