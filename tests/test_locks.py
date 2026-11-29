"""The machine's locks, proven with fake children: small driver processes that hold a lock and wait to be told to
release, never a compile or a GPU kernel, every lock file under a throwaway directory (moved from fsla's
tests/unit/test_locks_accounting.py and test_lock_priority.py).

- The quiet lock: builds hold it shared, any number at once; a measurement's exclusive hold waits for every one, and a
  build queued behind it waits too.
- A nested hold under an ancestor's marker is a no-op that opens no lock file.
- The GPU lock and the clock lock are the host agent's: tests/test_agent.py.
- The dev config reader refuses an undeclared key and an undeclared file, and takes a missing key's default.
`python -m unittest tests.test_locks`"""
from __future__ import annotations

import json
import os
import select
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from fsla_devtools import config
from fsla_devtools.locks import host

ROOT = Path(__file__).resolve().parents[1]
TIMEOUT_S = 5.0

#: holds the quiet lock in argv[1]'s mode (shared or exclusive), announces it, and blocks on stdin until told to let go
HOLD_QUIET = ("import sys\n"
              "from fsla_devtools.locks import host\n"
              "with host.quiet(exclusive=sys.argv[1] == 'exclusive', label='test-hold'):\n"
              "    print('ACQUIRED', flush=True)\n"
              "    sys.stdin.readline()\n")


class Configured(unittest.TestCase):
    """A dev config directory of this test's own, handed to children through `FSLA_DEV_CONFIG`."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

    def env(self, **sections: dict) -> dict:
        root = self.tmp / f"config{len(list(self.tmp.glob('config*')))}"
        root.mkdir()
        for section, values in sections.items():
            (root / f"{section}.json").write_text(json.dumps(values))
        env = {k: v for k, v in os.environ.items() if k not in ("FSLA_QUIET_HELD", "FSLA_GPU_LOCK_HELD")}
        env[config.POINTER] = str(root)
        env["PYTHONPATH"] = str(ROOT)
        return env

    def spawn(self, source: str, env: dict, *args: str) -> subprocess.Popen:
        proc = subprocess.Popen([sys.executable, "-c", source, *args], env=env, stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, bufsize=1)
        self.addCleanup(self.reap, proc)
        return proc

    @staticmethod
    def reap(proc: subprocess.Popen) -> None:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            stream.close()

    @staticmethod
    def line(proc: subprocess.Popen, timeout: float) -> str | None:
        """One line of the child's output, or None when none arrives in time: a blocked acquirer prints nothing."""
        ready, _, _ = select.select([proc.stdout], [], [], timeout)
        return proc.stdout.readline() if ready else None

    def release(self, proc: subprocess.Popen) -> None:
        proc.stdin.write("\n")
        proc.stdin.close()
        self.assertEqual(proc.wait(timeout=TIMEOUT_S), 0, proc.stderr.read())


class QuietLock(Configured):
    def test_builds_share_it_and_a_measurement_waits_for_them_and_holds_back_the_next_build(self):
        env = self.env(host={"lock_dir": str(self.tmp), "nice": False})
        builds = [self.spawn(HOLD_QUIET, env, "shared") for _ in range(3)]
        for b in builds:
            self.assertEqual(self.line(b, TIMEOUT_S), "ACQUIRED\n")
        measurement = self.spawn(HOLD_QUIET, env, "exclusive")
        self.assertIsNone(self.line(measurement, 1.0))
        late = self.spawn(HOLD_QUIET, env, "shared")
        self.assertIsNone(self.line(late, 1.0))
        for b in builds:
            self.release(b)
        self.assertEqual(self.line(measurement, TIMEOUT_S), "ACQUIRED\n")
        self.assertIsNone(self.line(late, 0.5))
        self.release(measurement)
        self.assertEqual(self.line(late, TIMEOUT_S), "ACQUIRED\n")
        self.release(late)

    def test_a_nested_hold_under_an_ancestors_marker_opens_nothing(self):
        locks = self.tmp / "locks"
        locks.mkdir()
        env = self.env(host={"lock_dir": str(locks), "nice": False})
        saved = {k: os.environ.get(k) for k in (config.POINTER, host.QUIET_MARKER)}
        os.environ[config.POINTER] = env[config.POINTER]
        os.environ[host.QUIET_MARKER] = "999999"
        config.reload()
        try:
            with host.quiet(exclusive=True, label="nested"):
                pass
            self.assertEqual(list(locks.iterdir()), [])
        finally:
            for k, v in saved.items():
                os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
            config.reload()

    def test_the_cli_runs_a_command_under_the_lock_its_children_see_held(self):
        env = self.env(host={"lock_dir": str(self.tmp), "nice": False})
        done = subprocess.run([sys.executable, "-m", "fsla_devtools.locks.host", "--", sys.executable, "-c",
                               "import os; print(os.environ['FSLA_QUIET_HELD'])"], env=env, cwd=ROOT,
                              capture_output=True, text=True, timeout=TIMEOUT_S)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertTrue(done.stdout.strip().isdigit(), done.stdout)


class Reader(Configured):
    def read(self, env: dict, schema: dict, owns_directory: bool) -> dict:
        saved = os.environ.get(config.POINTER)
        os.environ[config.POINTER] = env[config.POINTER]
        try:
            return config.read(schema, owns_directory=owns_directory)
        finally:
            os.environ.pop(config.POINTER) if saved is None else os.environ.__setitem__(config.POINTER, saved)

    def test_a_missing_key_takes_its_default_and_names_its_source(self):
        env = self.env(host={"gpu_shared_slots": 3})
        read = self.read(env, config.MACHINE, owns_directory=False)
        self.assertEqual(read["host"]["gpu_shared_slots"], (3, str(Path(env[config.POINTER]) / "host.json")))
        self.assertEqual(read["host"]["nice"], (True, "default"))

    def test_an_undeclared_key_and_a_wrong_kind_are_refused(self):
        with self.assertRaises(SystemExit):
            self.read(self.env(host={"gpu_slots": 3}), config.MACHINE, owns_directory=False)
        with self.assertRaises(SystemExit):
            self.read(self.env(clock={"levels": {"NVIDIA H100 80GB HBM3": "1980"}}), config.MACHINE, owns_directory=False)
        with self.assertRaises(SystemExit):
            self.read(self.env(host={"nice": "yes"}), config.MACHINE, owns_directory=False)

    def test_an_undeclared_file_is_refused_only_by_the_directorys_owner(self):
        env = self.env(host={}, toolchain={"cuda_home": "/usr/local/cuda"})
        self.assertIn("host", self.read(env, config.MACHINE, owns_directory=False))
        with self.assertRaises(SystemExit):
            self.read(env, config.MACHINE, owns_directory=True)


if __name__ == "__main__":
    unittest.main()
