"""The machine's quiet lock, the host agent's (fsla_devtools.agent), proven on an agent of this checkout run as the
test's user (tests/fake_agent.py), its holders small driver processes that hold a lock and wait to be told to release,
never a compile or a GPU kernel (moved from fsla's tests/unit/test_locks_accounting.py and test_lock_priority.py).

- The quiet lock: builds hold it shared, any number at once; a measurement's exclusive hold waits for every one, and a
  build queued behind it waits too; a holder killed while holding frees it with its connection.
- A nested hold under an ancestor's marker is a no-op that asks the agent nothing.
- A test on an executor (Bazel's test environment, no agent's directory) holds nothing; anywhere else an absent agent
  fails naming the start, and an agent an older checkout started that offers no quiet lock is refused naming why.
- The CLI runs a command its children see under the lock.
- The GPU lock and the clock lock: tests/test_agent.py.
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

import fake_agent

from fsla_devtools import agent, config
from fsla_devtools.locks import host

ROOT = Path(__file__).resolve().parents[1]
TIMEOUT_S = 10.0

#: holds the quiet lock in argv[1]'s mode (shared or exclusive), announces it, and blocks on stdin until told to let go
HOLD_QUIET = ("import sys\n"
              "from fsla_devtools.locks import host\n"
              "with host.quiet(exclusive=sys.argv[1] == 'exclusive', label='test-hold'):\n"
              "    print('ACQUIRED', flush=True)\n"
              "    sys.stdin.readline()\n")
#: an agent an older checkout started, of protocol 1: it offers the GPU lock alone (or argv[2]'s, a JSON list), and
#: retires when asked
OLD_AGENT = ("import json, os, socket, sys\n"
             "path = sys.argv[1]\n"
             "offers = json.loads(sys.argv[2]) if sys.argv[2:] else ['gpu_lock']\n"
             "s = socket.socket(socket.AF_UNIX)\n"
             "s.bind(path)\n"
             "s.listen(4)\n"
             "print('SERVING', flush=True)\n"
             "while True:\n"
             "    c, _ = s.accept()\n"
             "    for line in c.makefile('r'):\n"
             "        op = json.loads(line)['op']\n"
             "        c.sendall((json.dumps({'ok': True, 'protocol': 1, 'pid': os.getpid(), 'offers': offers}"
             " if op == 'hello' else {'ok': op == 'retire'}) + '\\n').encode())\n"
             "        if op == 'retire':\n"
             "            os.unlink(path)\n"
             "            sys.exit(0)\n")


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
    def setUp(self):
        super().setUp()
        self.fake = fake_agent.Agent(self, fake_agent.short_dir(self), clock="none")
        self.quiet_env = self.env(host={"agent_dir": str(self.fake.dir), "nice": False})

    def status(self) -> dict:
        conn = agent.connect(self.fake.dir / "agent.sock")
        try:
            return conn.call("status")["quiet"]
        finally:
            conn.close()

    def test_builds_share_it_and_a_measurement_waits_for_them_and_holds_back_the_next_build(self):
        env = self.quiet_env
        builds = [self.spawn(HOLD_QUIET, env, "shared") for _ in range(3)]
        for b in builds:
            self.assertEqual(self.line(b, TIMEOUT_S), "ACQUIRED\n")
        measurement = self.spawn(HOLD_QUIET, env, "exclusive")
        self.assertIsNone(self.line(measurement, 1.0))
        late = self.spawn(HOLD_QUIET, env, "shared")
        self.assertIsNone(self.line(late, 1.0), "a build walked past a waiting measurement")
        self.assertEqual(self.status(), {"exclusive": False, "shared": 3, "waiting": 2})
        for b in builds:
            self.release(b)
        self.assertEqual(self.line(measurement, TIMEOUT_S), "ACQUIRED\n")
        self.assertIsNone(self.line(late, 0.5))
        self.release(measurement)
        self.assertEqual(self.line(late, TIMEOUT_S), "ACQUIRED\n")
        self.release(late)

    def test_a_holder_killed_while_holding_frees_it(self):
        env = self.quiet_env
        dead = self.spawn(HOLD_QUIET, env, "shared")
        self.assertEqual(self.line(dead, TIMEOUT_S), "ACQUIRED\n")
        measurement = self.spawn(HOLD_QUIET, env, "exclusive")
        self.assertIsNone(self.line(measurement, 1.0))
        dead.kill()
        self.assertEqual(self.line(measurement, TIMEOUT_S), "ACQUIRED\n")
        self.release(measurement)
        self.assertEqual(self.status(), {"exclusive": False, "shared": 0, "waiting": 0})

    def test_a_nested_hold_under_an_ancestors_marker_asks_the_agent_nothing(self):
        env = self.env(host={"agent_dir": str(self.tmp / "no-agent"), "nice": False}) | {host.QUIET_MARKER: "999999"}
        env.pop("TEST_TMPDIR", None)
        done = subprocess.run([sys.executable, "-c", HOLD_QUIET, "exclusive"], env=env, input="\n",
                              capture_output=True, text=True, timeout=TIMEOUT_S)
        self.assertEqual((done.returncode, done.stdout), (0, "ACQUIRED\n"), done.stderr)

    def test_a_test_on_an_executor_holds_nothing_and_elsewhere_an_absent_agent_fails_naming_the_start(self):
        env = self.env(host={"agent_dir": str(self.tmp / "no-agent"), "nice": False})
        env.pop("TEST_TMPDIR", None)
        done = subprocess.run([sys.executable, "-c", HOLD_QUIET, "shared"], env=env | {"TEST_TMPDIR": str(self.tmp)},
                              input="\n", capture_output=True, text=True, timeout=TIMEOUT_S)
        self.assertEqual((done.returncode, done.stdout), (0, "ACQUIRED\n"), done.stderr)
        done = subprocess.run([sys.executable, "-c", HOLD_QUIET, "shared"], env=env, input="\n", capture_output=True,
                              text=True, timeout=TIMEOUT_S)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("bazel --agent start", done.stderr)
        #: the agent's directory present and nothing answering is no executor: it fails there too
        (self.tmp / "no-agent").mkdir()
        done = subprocess.run([sys.executable, "-c", HOLD_QUIET, "shared"], env=env | {"TEST_TMPDIR": str(self.tmp)},
                              input="\n", capture_output=True, text=True, timeout=TIMEOUT_S)
        self.assertIn("bazel --agent start", done.stderr)

    def test_an_agent_an_older_checkout_started_is_refused_and_ensure_replaces_it_once_idle(self):
        where = fake_agent.short_dir(self) / "agent"
        where.mkdir()
        old = self.spawn(OLD_AGENT, self.env(), str(where / "agent.sock"))
        self.assertEqual(self.line(old, TIMEOUT_S), "SERVING\n")
        env = self.env(host={"agent_dir": str(where), "nice": False, "agent_idle_secs": 1,
                             "scratch": str(self.tmp / "scratch")})
        done = subprocess.run([sys.executable, "-c", HOLD_QUIET, "shared"], env=env, input="\n", capture_output=True,
                              text=True, timeout=TIMEOUT_S)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("offers no quiet_lock", done.stderr)
        done = subprocess.run([sys.executable, "-c", "from fsla_devtools import agent\n"
                               "c = agent.ensure()\nprint(c.offers())\nc.close()\n"], env=env, capture_output=True,
                              text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("'quiet_lock'", done.stdout)
        self.assertEqual(old.wait(timeout=TIMEOUT_S), 0)

    def test_an_agent_of_protocol_1_offering_every_lock_is_replaced_by_one_whose_gpu_lock_is_a_card_s(self):
        """T138: the GPU lock a card is protocol 2's; an older agent, though it offers every lock, is replaced."""
        where = fake_agent.short_dir(self) / "agent"
        where.mkdir()
        old = self.spawn(OLD_AGENT, self.env(), str(where / "agent.sock"), json.dumps(list(agent.NEEDED)))
        self.assertEqual(self.line(old, TIMEOUT_S), "SERVING\n")
        env = self.env(host={"agent_dir": str(where), "nice": False, "agent_idle_secs": 1,
                             "scratch": str(self.tmp / "scratch")})
        done = subprocess.run([sys.executable, "-c", "from fsla_devtools import agent\n"
                               "c = agent.ensure()\nprint(c.protocol, agent.lacking(c))\nc.close()\n"], env=env,
                              capture_output=True, text=True, timeout=60)
        self.assertEqual((done.returncode, done.stdout), (0, "2 []\n"), done.stderr)
        self.assertEqual(old.wait(timeout=TIMEOUT_S), 0)

    def test_the_cli_runs_a_command_under_the_lock_its_children_see_held(self):
        done = subprocess.run([sys.executable, "-m", "fsla_devtools.locks.host", "--", sys.executable, "-c",
                               "import os; print(os.environ['FSLA_QUIET_HELD'])"], env=self.quiet_env, cwd=ROOT,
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
