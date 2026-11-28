"""The reproducibility check (`fsla_devtools.graph.repro`): a planted non-reproducible output (a timestamp) fails it,
an identical pair of builds passes, and a cache hit is never compared."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from fsla_devtools.graph import repro


def log(*spawns: dict) -> str:
    return "".join(json.dumps(s, indent=1) + "\n" for s in spawns)


def spawn(path: str, digest: str, mnemonic: str = "CudaCompile", **extra) -> dict:
    return {"mnemonic": mnemonic, "runner": "linux-sandbox", "actualOutputs": [{"path": path, "digest": {"hash": digest}}],
            **extra}


class Repro(unittest.TestCase):
    def run_pair(self, first: str, second: str) -> tuple[int, list[str]]:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            (t / "a.log").write_text(first)
            (t / "b.log").write_text(second)
            self.assertEqual(repro.main(["digests", str(t / "a.log"), str(t / "a.json")]), 0)
            self.assertEqual(repro.main(["digests", str(t / "b.log"), str(t / "b.json")]), 0)
            found = repro.compare(json.loads((t / "a.json").read_text()), json.loads((t / "b.json").read_text()))
            return repro.main(["compare", str(t / "a.json"), str(t / "b.json")]), found

    def test_identical_builds_pass(self):
        same = log(spawn("bazel-out/k8/bin/a.o", "aa"), spawn("bazel-out/k8/bin/b.o", "bb", "Genrule"))
        self.assertEqual(self.run_pair(same, same), (0, []))

    def test_a_timestamp_fails_naming_the_mnemonic_and_the_path(self):
        rc, found = self.run_pair(log(spawn("bazel-out/k8/bin/stamp.txt", "11", "Genrule")),
                                  log(spawn("bazel-out/k8/bin/stamp.txt", "22", "Genrule")))
        self.assertEqual(rc, 1)
        self.assertEqual(len(found), 1)
        self.assertIn("Genrule: bazel-out/k8/bin/stamp.txt differs", found[0])

    def test_a_cache_hit_is_not_compared(self):
        hit = spawn("bazel-out/k8/bin/a.o", "zz", cacheHit=True)
        rc, found = self.run_pair(log(spawn("bazel-out/k8/bin/a.o", "aa"), hit), log(spawn("bazel-out/k8/bin/a.o", "aa")))
        self.assertEqual((rc, found), (0, []))

    def test_an_output_of_one_build_only_is_a_difference(self):
        rc, found = self.run_pair(log(spawn("bazel-out/k8/bin/a.o", "aa")), log())
        self.assertEqual(rc, 1)
        self.assertIn("only by the first build", found[0])


if __name__ == "__main__":
    unittest.main()
