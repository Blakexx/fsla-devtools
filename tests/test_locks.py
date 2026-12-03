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
from unittest import mock

import fake_agent

from fsla_devtools import agent, config
from fsla_devtools.agent import server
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
            #: a reader's file is in `readers/`; `host` is the legacy file every pre-split reader read whole
            where = root / config.SPLIT_DIR if section in config.OWNERS else root
            where.mkdir(exist_ok=True)
            (where / f"{section}.json").write_text(json.dumps(values))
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
        self.quiet_env = self.env(agent={"agent_dir": str(self.fake.dir), "nice": False})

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
        env = self.env(agent={"agent_dir": str(self.tmp / "no-agent"), "nice": False}) | {host.QUIET_MARKER: "999999"}
        env.pop("TEST_TMPDIR", None)
        done = subprocess.run([sys.executable, "-c", HOLD_QUIET, "exclusive"], env=env, input="\n",
                              capture_output=True, text=True, timeout=TIMEOUT_S)
        self.assertEqual((done.returncode, done.stdout), (0, "ACQUIRED\n"), done.stderr)

    def test_an_absent_agent_fails_naming_the_start(self):
        env = self.env(agent={"agent_dir": str(self.tmp / "no-agent"), "nice": False})
        done = subprocess.run([sys.executable, "-c", HOLD_QUIET, "shared"], env=env, input="\n", capture_output=True,
                              text=True, timeout=TIMEOUT_S)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("bazel --agent start", done.stderr)

    def test_an_agent_an_older_checkout_started_is_refused_and_ensure_replaces_it_once_idle(self):
        where = fake_agent.short_dir(self) / "agent"
        where.mkdir()
        old = self.spawn(OLD_AGENT, self.env(), str(where / "agent.sock"))
        self.assertEqual(self.line(old, TIMEOUT_S), "SERVING\n")
        env = self.env(agent={"agent_dir": str(where), "nice": False, "agent_idle_secs": 1},
                       machine={"scratch": str(self.tmp / "scratch")})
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

    def test_an_agent_without_the_memory_lock_lacks_a_lock_this_checkout_takes(self):
        """T299: the memory lock is of `agent.NEEDED`, so the next command replaces an agent that predates it."""
        class Stub:
            protocol = server.PROTOCOL

            def __init__(self, offers):
                self._offers = offers

            def offers(self):
                return self._offers

        self.assertIn("memory_lock", agent.NEEDED)
        self.assertEqual(agent.lacking(Stub(["gpu_lock", "quiet_lock", "file_lock"])), ["memory_lock"])
        self.assertEqual(agent.lacking(Stub(list(agent.NEEDED))), [])

    def test_an_agent_of_protocol_1_offering_every_lock_is_replaced_by_one_whose_gpu_lock_is_a_card_s(self):
        """T138: the GPU lock a card is protocol 2's; an older agent, though it offers every lock, is replaced."""
        where = fake_agent.short_dir(self) / "agent"
        where.mkdir()
        old = self.spawn(OLD_AGENT, self.env(), str(where / "agent.sock"), json.dumps(list(agent.NEEDED)))
        self.assertEqual(self.line(old, TIMEOUT_S), "SERVING\n")
        env = self.env(agent={"agent_dir": str(where), "nice": False, "agent_idle_secs": 1},
                       machine={"scratch": str(self.tmp / "scratch")})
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
        env = self.env(agent={"gpu_shared_slots": 3})
        read = self.read(env, config.MACHINE, owns_directory=False)
        self.assertEqual(read["agent"]["gpu_shared_slots"], (3, str(Path(env[config.POINTER]) / "readers" / "agent.json")))
        self.assertEqual(read["agent"]["nice"], (True, "default"))

    def test_an_undeclared_key_and_a_wrong_kind_are_refused(self):
        with self.assertRaises(SystemExit):
            self.read(self.env(agent={"gpu_slots": 3}), config.MACHINE, owns_directory=False)
        with self.assertRaises(SystemExit):
            self.read(self.env(clock={"levels": {"NVIDIA H100 80GB HBM3": "1980"}}), config.MACHINE, owns_directory=False)
        with self.assertRaises(SystemExit):
            self.read(self.env(agent={"nice": "yes"}), config.MACHINE, owns_directory=False)

    def test_a_key_of_another_readers_file_is_refused_in_this_one(self):
        #: the typo check is the file's own: `max_boxes`-like keys of the router's file are refused in the front door's
        for section, other in (("agent", "disk_cache"), ("front_door", "remote_jobs"), ("machine", "nice"),
                               ("router", "worktree_cap")):
            with self.assertRaises(SystemExit) as refused:
                self.read(self.env(**{section: {other: 1}}), config.MACHINE, owns_directory=False)
            self.assertIn(f"{section}.json", str(refused.exception))

    def test_an_undeclared_file_is_refused_only_by_the_directorys_owner(self):
        env = self.env(machine={}, toolchain={"cuda_home": "/usr/local/cuda"})
        self.assertIn("machine", self.read(env, config.MACHINE, owns_directory=False))
        with self.assertRaises(SystemExit):
            self.read(env, config.MACHINE, owns_directory=True)
        #: the legacy file is declared, and `readers/` is not looked into: the file of a later reader is its own
        env = self.env(host={}, agent={})
        (Path(env[config.POINTER]) / "readers" / "a_later_reader.json").write_text('{"any": 1}')
        self.read(env, config.MACHINE, owns_directory=True)

    def test_each_key_has_one_file_and_a_program_reads_no_other(self):
        owners = [k for keys in config.OWNERS.values() for k in keys]
        self.assertEqual(sorted(owners), sorted(set(owners)))
        self.assertEqual(sorted(owners), sorted({*config._HOST, "devtools"}))
        #: a broken file of one reader never reaches another: `machine(key)` reads the key's own file alone
        env = self.env(agent={"nice": False})
        root = Path(env[config.POINTER]) / "readers"
        for broken in ("front_door", "router", "machine"):
            (root / f"{broken}.json").write_text("{not json")
        saved = os.environ.get(config.POINTER)
        os.environ[config.POINTER] = env[config.POINTER]
        try:
            config.reload()
            self.assertFalse(config.machine("agent.nice"))
            with self.assertRaises(ValueError):
                config.machine("front_door.disk_cache")
        finally:
            config.reload()
            os.environ.pop(config.POINTER) if saved is None else os.environ.__setitem__(config.POINTER, saved)

    def test_the_legacy_file_is_read_key_by_key_until_a_reader_has_its_own(self):
        env = self.env(host={"nice": False, "disk_cache": "/x/disk", "remote_jobs": 7, "router": {
            "cache": [{"name": "ssd", "path": "/x/ssd", "size_gb": 10}], "desk": {"reads": ["ssd"], "writes": ["ssd"]},
            "devtools": "a" * 40}})
        read = self.read(env, config.MACHINE, owns_directory=True)
        legacy = str(Path(env[config.POINTER]) / "host.json")
        self.assertEqual(read["agent"]["nice"], (False, legacy))
        self.assertEqual(read["front_door"]["disk_cache"], ("/x/disk", legacy))
        self.assertEqual(read["router"]["remote_jobs"], (7, legacy))
        #: the owner commit it kept inside the router is the machine's `devtools`
        self.assertEqual(read["machine"]["devtools"], ("a" * 40, legacy))
        #: a reader with a file of its own reads it, not the legacy file
        (Path(env[config.POINTER]) / "readers").mkdir()
        (Path(env[config.POINTER]) / "readers" / "agent.json").write_text(json.dumps({"nice": True}))
        read = self.read(env, config.MACHINE, owns_directory=True)
        self.assertEqual(read["agent"]["nice"][0], True)
        self.assertEqual(read["front_door"]["disk_cache"], ("/x/disk", legacy))
        #: a key no reader declares is refused in the legacy file as it was
        with self.assertRaises(SystemExit):
            self.read(self.env(host={"gpu_slots": 3}), config.MACHINE, owns_directory=False)

    def test_the_migration_writes_each_readers_file_and_leaves_the_legacy_one_as_it_is(self):
        host = {"nice": False, "disk_cache": "/x/disk", "remote_jobs": 7, "build_cache": "/x/cache", "agent_dir": "/x/agent",
                "router": {"cache": [{"name": "ssd", "path": "/x/ssd", "size_gb": 10}],
                           "desk": {"reads": ["ssd"], "writes": ["ssd"]}, "devtools": "b" * 40}}
        env = self.env(host=host)
        root = Path(env[config.POINTER])
        before = self.read(env, config.MACHINE, owns_directory=True)
        legacy_bytes = (root / "host.json").read_bytes()
        saved = os.environ.get(config.POINTER)
        os.environ[config.POINTER] = env[config.POINTER]
        try:
            self.assertIn("dry run", config.migrate(dry_run=True)[0])
            self.assertFalse((root / "readers").exists())
            config.migrate()
            #: each key is in its reader's file and nowhere else; the owner commit left the router's value
            files = {p.stem: json.loads(p.read_text()) for p in (root / "readers").glob("*.json")}
            self.assertEqual(sorted(files), ["agent", "front_door", "machine", "router"])
            self.assertEqual(files["agent"], {"agent_dir": "/x/agent", "nice": False})
            self.assertEqual(files["front_door"], {"disk_cache": "/x/disk"})
            self.assertEqual(files["machine"], {"build_cache": "/x/cache", "devtools": "b" * 40})
            self.assertEqual(sorted(files["router"]), ["remote_jobs", "router"])
            self.assertNotIn("devtools", files["router"]["router"])
            #: the legacy file is byte for byte as it was, with a copy beside it, so a pre-split reader reads it as before
            self.assertEqual((root / "host.json").read_bytes(), legacy_bytes)
            self.assertEqual((root / "host.json.pre-split").read_bytes(), legacy_bytes)
            self.assertEqual([p.name for p in root.glob("*.json")], ["host.json"])
            #: the values every reader sees are what they were
            after = self.read(env, config.MACHINE, owns_directory=True)
            values = {s: {k: v[0] for k, v in keys.items()} for s, keys in before.items()}
            values["router"]["router"] = {k: v for k, v in values["router"]["router"].items() if k != "devtools"}
            self.assertEqual({s: {k: v[0] for k, v in keys.items()} for s, keys in after.items()}, values)
            #: once only
            with self.assertRaises(SystemExit):
                config.migrate()
        finally:
            config.reload()
            os.environ.pop(config.POINTER) if saved is None else os.environ.__setitem__(config.POINTER, saved)

    def test_a_pre_split_reader_is_not_stranded_by_the_new_files(self):
        #: what every earlier devtools did: its `*.json` glob, strict on its sections' keys, and the whole `host.json`
        env = self.env(host={"nice": False, "disk_cache": "/x/disk"})
        root = Path(env[config.POINTER])
        saved = os.environ.get(config.POINTER)
        os.environ[config.POINTER] = env[config.POINTER]
        try:
            config.migrate()
            (root / "readers" / "router.json").write_text(json.dumps({"a_later_router_only_key": 1}))
        finally:
            config.reload()
            os.environ.pop(config.POINTER) if saved is None else os.environ.__setitem__(config.POINTER, saved)
        declared = {"host", "clock", "store", "toolchain", "workspace"}
        self.assertEqual([p.name for p in root.glob("*.json") if p.stem not in declared], [])
        self.assertEqual(sorted(json.loads((root / "host.json").read_text())), ["disk_cache", "nice"])

    def test_the_router_s_keys_are_asked_of_its_owner_by_any_other_code_and_read_by_the_owner_itself(self):
        env = self.env(router={"remote_jobs": 33})
        saved = os.environ.get(config.POINTER)
        os.environ[config.POINTER] = env[config.POINTER]
        owner = self.tmp / "owner"
        owner.mkdir()
        (owner / "fsla_devtools").symlink_to(ROOT / "fsla_devtools")
        try:
            from fsla_devtools import services

            for owner_tree in (ROOT, None, owner):
                config.reload()
                with mock.patch.object(services, "checkout", return_value=owner_tree):
                    value, source = config._section("router")["remote_jobs"]
                self.assertEqual(value, 33)
                self.assertEqual(source, "the router's owner" if owner_tree == owner else
                                 str(Path(env[config.POINTER]) / "readers" / "router.json"))
            #: an owner that predates the files does not answer: refused, naming what to move
            old = self.tmp / "old"
            (old / "fsla_devtools").mkdir(parents=True)
            (old / "fsla_devtools" / "__init__.py").write_text("")
            (old / "fsla_devtools" / "config.py").write_text("")
            config.reload()
            with mock.patch.object(services, "checkout", return_value=old), self.assertRaises(SystemExit) as refused:
                config.machine("router.remote_jobs")
            self.assertIn("devtools", str(refused.exception))
        finally:
            config.reload()
            os.environ.pop(config.POINTER) if saved is None else os.environ.__setitem__(config.POINTER, saved)


if __name__ == "__main__":
    unittest.main()
