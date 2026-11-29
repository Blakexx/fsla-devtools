"""The machine's locks, proven with fake children: small driver processes that hold a lock and wait to be told to
release, never a compile or a GPU kernel, every lock file under a throwaway directory (moved from fsla's
tests/unit/test_locks_accounting.py and test_lock_priority.py).

- The quiet lock: builds hold it shared, any number at once; a measurement's exclusive hold waits for every one, and a
  build queued behind it waits too.
- A nested hold under an ancestor's marker is a no-op that opens no lock file.
- The GPU lock's modes: shared holders share a fixed pool; an exclusive acquire waits for every shared holder, and a
  shared acquire queued behind it waits too.
- A shared GPU holder lowers its priority, so a child it starts runs at nice 10, unless `host.nice` is false; an
  exclusive holder (a measurement) never does.
- The clock lock is the machine's: the first holder engages it, a second process leaving does not release it, the last
  one out does, and a holder that died is not counted: its clock is reset (`-rgc`) before the next GPU holder runs,
  unless it held in an earlier boot; a lock the host does not grant is refused naming the sudoers rule.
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
#: the same for the GPU lock: argv[1] the lock path, argv[2] the mode
HOLD_GPU_LOCK = ("import sys\n"
                 "from fsla_devtools.locks.gpu import gpu_lock\n"
                 "with gpu_lock(sys.argv[1], mode=sys.argv[2]):\n"
                 "    print('ACQUIRED', flush=True)\n"
                 "    sys.stdin.readline()\n")
#: field 19 of /proc/self/stat (proc(5)) is the nice value; `comm` may hold spaces, so read past its closing paren
READ_NICE = ("import pathlib, sys\n"
             "raw = pathlib.Path('/proc/self/stat').read_text()\n"
             "sys.stdout.write(raw[raw.rindex(')') + 2:].split()[19 - 3])\n")
NICE_UNDER_GPU_LOCK = ("import subprocess, sys\n"
                       "from fsla_devtools.locks.gpu import gpu_lock\n"
                       "with gpu_lock(sys.argv[1], mode=sys.argv[2]):\n"
                       f"    sys.stdout.write(subprocess.run([sys.executable, '-c', {READ_NICE!r}], capture_output=True, "
                       "text=True, check=True).stdout)\n")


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


class GpuLockCommand(Configured):
    def test_a_command_runs_under_the_lock_and_its_children_see_it_held(self):
        env = self.env(host={"lock_dir": str(self.tmp), "gpu_lock": str(self.tmp / "gpu.lock"), "nice": False})
        done = subprocess.run([sys.executable, "-m", "fsla_devtools.locks.gpu", "--", sys.executable, "-c",
                               "import os; print(os.environ['FSLA_GPU_LOCK_HELD'])"], env=env, cwd=ROOT,
                              capture_output=True, text=True, timeout=TIMEOUT_S)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertTrue(done.stdout.strip().isdigit(), done.stdout)
        self.assertTrue((self.tmp / "gpu.lock.rw").exists())


class LockPath(Configured):
    def test_every_lock_lives_in_one_directory_made_on_first_use(self):
        self.assertEqual(Path(config.MACHINE["host"]["gpu_lock"].default).parent,
                         Path(config.MACHINE["host"]["lock_dir"].default))
        locks = self.tmp / "fresh" / "locks"
        env = self.env(host={"lock_dir": str(locks), "gpu_lock": str(locks / "gpu.lock"), "nice": False})
        gpu = self.spawn(HOLD_GPU_LOCK, env, str(locks / "gpu.lock"), "exclusive")
        self.assertEqual(self.line(gpu, TIMEOUT_S), "ACQUIRED\n")
        self.release(gpu)
        held = self.spawn(HOLD_QUIET, env, "shared")
        self.assertEqual(self.line(held, TIMEOUT_S), "ACQUIRED\n")
        self.release(held)
        self.assertTrue(any(locks.iterdir()))


class GpuLock(Configured):
    def test_the_shared_pool_admits_two_and_blocks_a_third(self):
        path = str(self.tmp / "gpu.lock")
        env = self.env(host={"gpu_shared_slots": 2, "nice": False})
        a, b = (self.spawn(HOLD_GPU_LOCK, env, path, "shared") for _ in range(2))
        self.assertEqual(self.line(a, TIMEOUT_S), "ACQUIRED\n")
        self.assertEqual(self.line(b, TIMEOUT_S), "ACQUIRED\n")
        c = self.spawn(HOLD_GPU_LOCK, env, path, "shared")
        self.assertIsNone(self.line(c, 1.0))
        self.release(a)
        self.assertEqual(self.line(c, TIMEOUT_S), "ACQUIRED\n")
        self.release(c)
        self.release(b)

    def test_exclusive_waits_for_every_shared_holder_and_a_queued_exclusive_holds_back_shared(self):
        path = str(self.tmp / "gpu.lock")
        env = self.env(host={"gpu_shared_slots": 2, "nice": False})
        shared = self.spawn(HOLD_GPU_LOCK, env, path, "shared")
        self.assertEqual(self.line(shared, TIMEOUT_S), "ACQUIRED\n")
        exclusive = self.spawn(HOLD_GPU_LOCK, env, path, "exclusive")
        self.assertIsNone(self.line(exclusive, 1.0))
        other = self.spawn(HOLD_GPU_LOCK, env, path, "shared")
        self.assertIsNone(self.line(other, 1.0))
        other.kill()
        other.wait(timeout=TIMEOUT_S)
        self.release(shared)
        self.assertEqual(self.line(exclusive, TIMEOUT_S), "ACQUIRED\n")
        self.release(exclusive)

    def test_a_shared_holder_lowers_its_childrens_priority_unless_nice_is_off_and_a_measurement_never(self):
        """By 10 from where the holder started (capped at 19): a process that already held a lock is niced already."""
        path = str(self.tmp / "gpu.lock")
        base = os.nice(0)
        self.assertLess(base, 19, "this process already runs at the lowest priority: a lowered child is unobservable")
        for mode, nice, expected in (("shared", True, min(base + 10, 19)), ("shared", False, base),
                                     ("exclusive", True, base)):
            out = subprocess.run([sys.executable, "-c", NICE_UNDER_GPU_LOCK, path, mode],
                                 env=self.env(host={"nice": nice}), capture_output=True, text=True, check=True, timeout=30)
            self.assertEqual(int(out.stdout.strip().splitlines()[-1]), expected, (mode, nice, out.stderr))


#: holds the clock lock, announces it, and blocks on stdin until told to let go
HOLD_CLOCK = ("import sys\n"
              "from fsla_devtools.locks import clock\n"
              "with clock.held():\n"
              "    print('ACQUIRED', flush=True)\n"
              "    sys.stdin.readline()\n")


class ClockLock(Configured):
    """The lock and unlock commands append a line to a ledger, so a test sees when the machine's clock was locked."""

    def clock_env(self) -> tuple[dict, Path]:
        ledger = self.tmp / "ledger"
        append = [sys.executable, "-c", f"open({str(ledger)!r}, 'a').write(__import__('sys').argv[1] + '\\n')"]
        env = self.env(host={"lock_dir": str(self.tmp / "locks"), "nice": False},
                       clock={"ghz": 1.5, "lock": [*append, "lock"], "unlock": [*append, "unlock"]})
        return env, ledger

    @staticmethod
    def lines(ledger: Path) -> list[str]:
        return ledger.read_text().split() if ledger.exists() else []

    def test_the_last_holder_out_unlocks_and_another_leaving_does_not(self):
        env, ledger = self.clock_env()
        first = self.spawn(HOLD_CLOCK, env)
        self.assertEqual(self.line(first, TIMEOUT_S), "ACQUIRED\n")
        second = self.spawn(HOLD_CLOCK, env)
        self.assertEqual(self.line(second, TIMEOUT_S), "ACQUIRED\n")
        self.assertEqual(self.lines(ledger), ["lock"])
        self.release(first)
        self.assertEqual(self.lines(ledger), ["lock"], "a holder leaving unlocked the clock under another")
        self.release(second)
        self.assertEqual(self.lines(ledger), ["lock", "unlock"])

    def test_a_holder_that_died_is_not_counted(self):
        env, ledger = self.clock_env()
        dead = self.spawn(HOLD_CLOCK, env)
        self.assertEqual(self.line(dead, TIMEOUT_S), "ACQUIRED\n")
        dead.kill()
        dead.wait(timeout=TIMEOUT_S)
        alive = self.spawn(HOLD_CLOCK, env)
        self.assertEqual(self.line(alive, TIMEOUT_S), "ACQUIRED\n")
        self.release(alive)
        #: the dead holder never released; the next holder counted nobody, engaged, and was the last one out
        self.assertEqual(self.lines(ledger), ["lock", "lock", "unlock"])

    def test_a_killed_holders_clock_is_reset_before_the_next_gpu_holder_runs(self):
        env, ledger = self.clock_env()
        dead = self.spawn(HOLD_CLOCK, env)
        self.assertEqual(self.line(dead, TIMEOUT_S), "ACQUIRED\n")
        dead.kill()
        dead.wait(timeout=TIMEOUT_S)
        #: a GPU holder that never locks the clock: its acquire resets the clock the dead holder left locked
        gpu = self.spawn(HOLD_GPU_LOCK, env, str(self.tmp / "locks" / "gpu.lock"), "shared")
        self.assertEqual(self.line(gpu, TIMEOUT_S), "ACQUIRED\n")
        self.assertEqual(self.lines(ledger), ["lock", "unlock"])
        self.assertIn(f"holder pid {dead.pid} died holding the clock lock", gpu.stderr.readline())
        self.release(gpu)
        self.assertEqual(list((self.tmp / "locks" / "fsla_clock").glob("holder.*")), [])

    def test_a_dead_holder_of_an_earlier_boot_is_removed_and_its_clock_left_to_the_boot(self):
        env, ledger = self.clock_env()
        where = self.tmp / "locks" / "fsla_clock"
        where.mkdir(parents=True)
        (where / "holder.1").write_text(json.dumps({"pid": 1, "boot": "an-earlier-boot"}))
        done = subprocess.run([sys.executable, "-c", "from fsla_devtools.locks import clock\n"
                               "print(clock.reset_orphaned())\n"], env=env, capture_output=True, text=True,
                              timeout=TIMEOUT_S, check=True)
        self.assertEqual(done.stdout.strip(), "[]")
        self.assertEqual(self.lines(ledger), [])
        self.assertFalse((where / "holder.1").exists())

    def test_a_lock_the_host_does_not_grant_is_refused_naming_the_rule(self):
        refuse = [sys.executable, "-c", "import sys; sys.stderr.write('sudo: a password is required'); sys.exit(1)"]
        env = self.env(host={"lock_dir": str(self.tmp / "locks"), "nice": False},
                       clock={"ghz": 1.98, "lock": refuse, "unlock": refuse})
        done = subprocess.run([sys.executable, "-c", HOLD_CLOCK], env=env, input="\n", capture_output=True,
                              text=True, timeout=TIMEOUT_S)
        self.assertNotEqual(done.returncode, 0)
        self.assertNotIn("ACQUIRED", done.stdout)
        self.assertIn("sudo: a password is required", done.stderr)
        self.assertIn("a sudoers rule allowing the step's user exactly `nvidia-smi -lgc *` and `nvidia-smi -rgc`",
                      done.stderr)
        self.assertEqual(list((self.tmp / "locks" / "fsla_clock").glob("holder.*")), [])

    def test_a_host_without_a_clock_holds_nothing(self):
        env = self.env(host={"lock_dir": str(self.tmp / "locks"), "nice": False})
        done = subprocess.run([sys.executable, "-c", "from fsla_devtools.locks import clock\n"
                               "with clock.held() as cfg:\n    print(cfg)\n"], env=env, capture_output=True, text=True,
                              timeout=TIMEOUT_S, check=True)
        self.assertEqual(done.stdout.strip(), "None")
        self.assertFalse((self.tmp / "locks").exists())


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
            self.read(self.env(host={"nice": "yes"}), config.MACHINE, owns_directory=False)

    def test_an_undeclared_file_is_refused_only_by_the_directorys_owner(self):
        env = self.env(host={}, toolchain={"cuda_home": "/usr/local/cuda"})
        self.assertIn("host", self.read(env, config.MACHINE, owns_directory=False))
        with self.assertRaises(SystemExit):
            self.read(env, config.MACHINE, owns_directory=True)


if __name__ == "__main__":
    unittest.main()
