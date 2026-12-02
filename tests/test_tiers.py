"""The cache tiers (fsla_devtools.disk.tiers) and the desk worker's start (fsla_devtools.graph.worker_program): a cold
disk that is not mounted is refused by name, the check names a cold cache standing on the fast disk, the warm tier's
bounds and size are held to its limit, the cold cache's one copy is the repository cache's `contents/`, and a worker
empties its leftover action folders when it starts."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

from fsla_devtools import config
from fsla_devtools.disk import tiers
from fsla_devtools.graph import router, worker_program

GIB = 1024**3


class Tiers(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name).resolve()
        self.cold = self.root / "cold"
        self.cache = self.root / "cache"
        self.state = self.cache / "router"
        self._saved = os.environ.get(config.POINTER)
        os.environ[config.POINTER] = str(self.root / "config")
        (self.root / "config").mkdir()

    def tearDown(self):
        if self._saved is None:
            os.environ.pop(config.POINTER, None)
        else:
            os.environ[config.POINTER] = self._saved
        config.reload()
        self._tmp.cleanup()

    def host(self, **keys) -> dict:
        keys = {"build_cache": str(self.cache), "cold_cache": str(self.cold), **keys}
        (self.root / "config" / "host.json").write_text(json.dumps(keys))
        config.reload()
        return config.machine("host.router")

    def rows(self, mounted: bool = True, size=lambda p: 0, **keys):
        self.host(**keys)
        return tiers.rows(config.machine("host.router"), self.state, measure=size, ismount=lambda p: mounted)

    def test_unmounted_cold_disk_is_refused_by_name(self):
        self.host()
        with self.assertRaises(SystemExit) as refused:
            tiers.require_cold(lambda p: False)
        self.assertIn(str(self.cold), str(refused.exception))
        self.assertIn("not attached", str(refused.exception))
        tiers.require_cold(lambda p: True)

    def test_no_cold_tier_no_refusal_no_rows(self):
        (self.root / "config" / "host.json").write_text("{}")
        config.reload()
        tiers.require_cold(lambda p: False)
        self.assertEqual(tiers.rows(config.machine("host.router"), self.state), [])

    def test_one_copy_under_the_cold_disk(self):
        self.host()
        self.assertEqual(config.repository_cache(), self.cold / "repository")
        self.assertEqual(config.repo_contents_cache(), self.cold / "repository" / "contents")
        self.host(cold_cache=None)
        self.assertEqual(config.repository_cache(), self.cache / "bazel" / "repository")

    def test_a_cold_cache_on_the_fast_disk_fails_naming_its_path(self):
        rows = self.rows(repository_cache=str(self.cache / "bazel" / "repository"),
                         router={"cache": [{"name": "ssd", "path": str(self.root / "ssd"), "size_gb": 5},
                                           {"name": "e", "path": str(self.root / "elsewhere"), "size_gb": 50}],
                                 "desk": {"reads": ["ssd"], "writes": ["ssd"]}})
        bad = [what for ok, what, _ in rows if not ok]
        self.assertTrue(any(str(self.cache / "bazel" / "repository") in w for w in bad), bad)
        self.assertTrue(any(str(self.root / "elsewhere") in w for w in bad), bad)

    def test_leftover_on_the_fast_disk_fails(self):
        old = self.cache / "bazel" / "repository" / "contents"
        old.mkdir(parents=True)
        bad = [what for ok, what, _ in self.rows() if not ok]
        self.assertEqual([w for w in bad if "leftover" in w and str(old) in w].__len__(), 1)

    def test_healthy_machine_passes_and_overweight_warm_tier_fails(self):
        router_ = {"cache": [{"name": "ssd", "path": str(self.root / "ssd"), "size_gb": 5},
                             {"name": "e", "path": str(self.cold / "nativelink"), "size_gb": 100}],
                   "desk": {"reads": ["ssd"], "writes": ["ssd"], "platforms": ["host"]}}
        self.assertTrue(all(ok for ok, _w, _f in self.rows(router=router_)))
        rows = self.rows(size=lambda p: 30 * GIB, router=router_)
        self.assertEqual([w for ok, w, _ in rows if not ok][0][:19], "warm tier on disk: ")
        rows = self.rows(disk_cache_max_gb=15, router=router_)  # 15 + 6 + 5 > 20
        self.assertTrue(any(not ok and "warm tier bounds" in w for ok, w, _ in rows))
        rows = self.rows(disk_cache_max_gb=None, router=router_)
        self.assertTrue(any(not ok and "unbounded" in w for ok, w, _ in rows))

    def test_missing_disk_is_one_row_naming_it(self):
        rows = self.rows(mounted=False)
        self.assertEqual([ok for ok, _w, _f in rows], [False])
        self.assertIn(str(self.cold), rows[0][1])

    def test_router_check_names_an_unmounted_cold_tier(self):
        self.host()
        cold_tier = self.cold / "nativelink"
        cold_tier.mkdir(parents=True)  # the mount point's directory on the root filesystem
        rows = router._problems({"cache": [{"name": "e", "path": str(cold_tier), "size_gb": 1}], "executors": []}, boxes=False)
        self.assertFalse(rows[0][0])
        self.assertIn("not attached", rows[0][1])


class WorkerStart(unittest.TestCase):
    def test_leftover_action_folders_are_cleared(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp) / "work"
            (work / "a" / "sub").mkdir(parents=True)
            (work / "a" / "sub" / "f").write_text("x")
            os.chmod(work / "a" / "sub", 0o500)
            (work / "stray").write_text("y")
            config_file = Path(tmp) / "worker.json"
            config_file.write_text(json.dumps({"workers": [{"local": {"work_directory": str(work)}}]}))
            gone = worker_program.clear_work(str(config_file))
            self.assertEqual(sorted(Path(g).name for g in gone), ["a", "stray"])
            self.assertEqual(list(work.iterdir()), [])
            self.assertEqual(worker_program.clear_work(str(Path(tmp) / "absent.json".replace("absent", "worker"))), [])


if __name__ == "__main__":
    unittest.main()
