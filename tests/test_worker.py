"""The one worker (fsla_devtools.graph.worker, worker_program): every action's entrypoint runs its command in its own
directory with a fresh HOME and TMPDIR, in a process group killed whole at its end, its exit code the action's, under the
host agent's locks its declared needs name -- the quiet lock shared, exclusive under host_quiet; a GPU worker's card
lock exclusive where the action asks the card to itself, shared else; the clock lock at the card's default or a stated
level; first, on a desk worker, its memory need (`EstimatedMemory`, else its slot's share) of the worker's part of
the machine's memory budget, one that does not fit waiting and one past the whole part refused -- a need the worker
can never grant refused at once (a routing bug), and inside linux-sandbox with exactly its
provider's features; the worker's relays carry a connection through a socket
folder both ways; the layer's identity is its pins' and its files'. Run here with a fake agent and no linux-sandbox."""
from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

import fake_agent

from fsla_devtools.graph import worker, worker_program

#: a host agent's `hold` that records its arguments and runs the command after `--`
FAKE_AGENT = """#!/bin/bash
echo "$*" >> "$(dirname "$0")/../held.log"
while [ "$1" != -- ]; do shift; done; shift
exec "$@"
"""
#: a linux-sandbox that records its arguments and runs the command after `--`
FAKE_SANDBOX = """#!/bin/bash
echo "$*" >> "$(dirname "$0")/../sandboxed.log"
while [ "$1" != -- ]; do shift; done; shift
exec "$@"
"""


class Action(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)
        self.layer, self.etc, self.work = self.root / "layer", self.root / "etc", self.root / "work"
        files = {**worker.layer_files(releases=False), "bin/fsla-host-agent": (FAKE_AGENT.encode(), 0o755),
                 "bin/linux-sandbox": (FAKE_SANDBOX.encode(), 0o755)}
        files = {n: (d.replace(worker.LAYER.encode(), str(self.layer).encode()).replace(
            worker.ETC.encode(), str(self.etc).encode()), m) for n, (d, m) in files.items()}
        worker.write_layer(self.layer, files)
        self.etc.mkdir()
        self.action = self.work / "op-1" / "work"
        self.action.mkdir(parents=True)

    def run_action(self, command: list[str], sandbox: list[str], gpu: str | None = None, memory_mb: int | None = None,
                   cards: list[dict] | None = None, **env) -> subprocess.CompletedProcess:
        (self.etc / "action.env").write_text(worker.action_env(str(self.work), sandbox, "/agent", gpu, 2,
                                                               memory_mb=memory_mb, slots=3, cards=cards))
        clean = {"PATH": os.environ["PATH"], **env}
        return subprocess.run([str(self.layer / "bin" / "fsla-action"), *command], cwd=self.action, env=clean,
                              capture_output=True, text=True, timeout=60)

    def test_an_action_runs_in_its_directory_with_its_own_home_and_tmpdir_and_its_exit_code(self):
        done = self.run_action(["bash", "-c", 'echo "$HOME $TMPDIR" > out; echo "$FSLA_QUIET_HELD" > quiet; exit 3'], [])
        self.assertEqual(done.returncode, 3, done.stderr)
        root = self.work / "op-1"
        self.assertEqual((self.action / "out").read_text().split(), [str(root / "home"), str(root / "tmp")])
        #: a tool's own quiet lock inside the step is its own holder of the agent's (shared beside the step's)
        self.assertEqual((self.action / "quiet").read_text(), "\n")
        self.assertTrue((root / "home").is_dir() and (root / "tmp").is_dir())
        held = (self.layer / "held.log").read_text()
        self.assertIn("hold --dir /agent --holder worker action op-1 --quiet shared --", held)
        self.assertNotIn("--gpu", held)
        self.assertNotIn("--clock", held)
        #: the action's own PWD is no part of it (a compile's is the fixed /proc/self/cwd)
        done = self.run_action(["bash", "-c", "pwd -P > where"], [], PWD="/proc/self/cwd")
        self.assertEqual((done.returncode, (self.action / "where").read_text().strip()), (0, str(self.action)), done.stderr)
        outside = subprocess.run([str(self.layer / "bin" / "fsla-action"), "true"], cwd=self.root,
                                 capture_output=True, text=True)
        self.assertEqual(outside.returncode, 125)

    def test_its_process_group_is_killed_at_its_end(self):
        pidfile = self.action / "child.pid"
        done = self.run_action(["bash", "-c", f"sleep 300 & echo $! > {pidfile}; exit 0"], [])
        self.assertEqual(done.returncode, 0, done.stderr)
        pid = int(pidfile.read_text())
        for _ in range(50):
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                break
            time.sleep(0.1)
        else:
            self.fail(f"the action's background child {pid} outlived it")

    def test_a_gpu_worker_s_step_holds_its_card_exclusive_where_asked_and_sees_it_alone(self):
        card = "GPU-1234"
        done = self.run_action(["bash", "-c", 'echo "$CUDA_VISIBLE_DEVICES ${FSLA_GPU_LOCK_HELD:-none}" > out'], [], card)
        self.assertEqual(done.returncode, 0, done.stderr)
        #: no marker: no action takes a lock of its own
        self.assertEqual((self.action / "out").read_text().split(), [card, "none"])
        self.run_action(["true"], [], card, FSLA_GPU_EXCLUSIVE="granted")
        self.run_action(["true"], [], card, FSLA_GPU_SLOTS="2")
        held = (self.layer / "held.log").read_text().splitlines()
        self.assertEqual([line.split("--gpu ")[1].split()[0] for line in held], ["shared", "exclusive", "exclusive"])
        self.assertTrue(all(f"--card {card}" in line for line in held))
        #: "all": every card, none named; a box's machine card: the agent names its one card
        self.run_action(["true"], [], "all")
        self.assertNotIn("--card", (self.layer / "held.log").read_text().splitlines()[-1])
        self.run_action(["true"], [], "machine")
        self.assertIn("--card machine", (self.layer / "held.log").read_text().splitlines()[-1])

    def test_every_declared_need_is_a_lock_its_worker_takes(self):
        card = "GPU-1234"

        def last() -> str:
            return (self.layer / "held.log").read_text().splitlines()[-1]

        self.run_action(["true"], [], card, FSLA_HOST_QUIET="granted")
        self.assertIn("--quiet exclusive", last())
        self.run_action(["true"], [], card, FSLA_GPU_EXCLUSIVE="granted", FSLA_GPU_CLOCK_LOCK="granted")
        self.assertIn("--gpu exclusive --card GPU-1234 --quiet shared --clock default --", last())
        self.run_action(["true"], [], card, FSLA_GPU_EXCLUSIVE="granted", FSLA_GPU_CLOCK_LOCK="granted",
                        FSLA_GPU_CLOCK_MHZ="1410")
        self.assertIn("--clock 1410 --", last())
        #: what the step sees of its needs: nothing (the variables are the entrypoint's)
        count = 'env | grep -c "^FSLA_GPU_CLOCK\\|^FSLA_HOST_QUIET\\|^FSLA_GPU_ARCH" > out || true'
        done = self.run_action(["bash", "-c", count], [], card, FSLA_GPU_CLOCK_LOCK="granted", FSLA_HOST_QUIET="granted",
                               FSLA_GPU_ARCH="sm_86")
        self.assertEqual((done.returncode, (self.action / "out").read_text().strip()), (0, "0"), done.stderr)

    def test_a_desk_worker_s_step_holds_its_memory_need_first_and_its_xml_spawn_a_slot_s_share(self):
        def last() -> str:
            return (self.layer / "held.log").read_text().splitlines()[-1]

        self.run_action(["true"], [], None, 2048, FSLA_MEMORY="3400MB")
        self.assertIn("--memory 3400MB --memory-budget 2048 --memory-slots 3 --memory-pool worker --quiet shared --",
                      last())
        #: a step stating none: the agent holds its slot's share
        self.run_action(["true"], [], None, 2048)
        self.assertIn("--memory  --memory-budget 2048 --memory-slots 3", last())
        #: a test's XML spawn carries its test's properties and needs no more than a slot's share
        self.run_action([str(self.action / "tools/test/generate-xml.sh")], [], None, 2048, FSLA_MEMORY="12GB")
        self.assertIn("--memory  --memory-budget 2048", last())
        #: a worker with no part named (a box's) holds no memory
        self.run_action(["true"], [], None, None, FSLA_MEMORY="3400MB")
        self.assertNotIn("--memory", last())
        #: the step sees none of it
        done = self.run_action(["bash", "-c", 'env | grep -c "^FSLA_MEMORY\\|^FSLA_SLOTS" > out || true'], [], None, 2048,
                               FSLA_MEMORY="1GB")
        self.assertEqual((done.returncode, (self.action / "out").read_text().strip()), (0, "0"), done.stderr)

    def test_the_desk_s_one_worker_offers_a_gpu_step_the_cards_that_serve_it_and_a_cpu_step_none(self):
        """Blake, 2026-12-02: the desk runs one worker, every card offered: a GPU step holds the GPU lock of a card that
        serves its architecture and the card it names -- one card, pinned to it; several, the agent's choice of the
        first free -- a step no card serves is refused at once, and a CPU step holds no card and sees none."""
        from fsla_devtools.agent import server

        cards = [{"uuid": "GPU-a", "arch": "sm_86", "card": "rtx_3080_ti"},
                 {"uuid": "GPU-b", "arch": "sm_86", "card": "rtx_3080_ti"},
                 {"uuid": "GPU-h", "arch": "sm_90a", "card": "h100_80gb_hbm3"}]

        def last() -> str:
            return (self.layer / "held.log").read_text().splitlines()[-1]

        see = ["bash", "-c", 'echo "[${CUDA_VISIBLE_DEVICES-unset}]" > out']
        done = self.run_action(see, [], None, 4096, cards, FSLA_GPU_ARCH="sm_90a", FSLA_GPU_EXCLUSIVE="granted")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("--gpu exclusive --card GPU-h --memory ", last())
        self.assertEqual((self.action / "out").read_text(), "[GPU-h]\n")
        #: two cards of its kind: both offered, the agent's grant pins it
        self.run_action(["true"], [], None, 4096, cards, FSLA_GPU_ARCH="sm_86")
        self.assertIn("--gpu shared --card GPU-a --card GPU-b --memory ", last())
        done = self.run_action(["touch", "ran"], [], None, 4096, cards, FSLA_GPU_ARCH="sm_86",
                               FSLA_GPU_CARD="h100_80gb_hbm3")
        self.assertEqual(done.returncode, server.REFUSED, done.stderr)
        self.assertIn("no card of this worker", done.stderr)
        self.assertFalse((self.action / "ran").exists())
        #: a CPU step and a GPU test's XML spawn: no card held, none seen
        done = self.run_action(see, [], None, 4096, cards)
        self.assertEqual((done.returncode, (self.action / "out").read_text()), (0, "[]\n"), done.stderr)
        self.assertNotIn("--gpu", last())
        self.run_action([str(self.action / "tools/test/generate-xml.sh")], [], None, 4096, cards, FSLA_GPU_ARCH="sm_86")
        self.assertNotIn("--gpu", last())

    def test_a_gpu_need_on_a_worker_with_no_gpu_is_refused_at_once_as_a_routing_bug(self):
        from fsla_devtools.agent import server

        for need in ({"FSLA_GPU_ARCH": "sm_90a"}, {"FSLA_GPU_EXCLUSIVE": "granted"}, {"FSLA_GPU_CLOCK_LOCK": "granted"}):
            done = self.run_action(["touch", "ran"], [], None, **need)
            self.assertEqual(done.returncode, server.REFUSED, done.stderr)
            self.assertIn("ROUTING BUG", done.stderr)
            self.assertFalse((self.action / "ran").exists())
        self.assertFalse((self.layer / "held.log").exists())
        #: a GPU test's XML spawn carries its platform's properties and needs no GPU
        done = self.run_action([str(self.action / "tools/test/generate-xml.sh")], [], None, FSLA_GPU_ARCH="sm_90a")
        self.assertNotEqual(done.returncode, server.REFUSED, done.stderr)

    def test_the_sandbox_runs_with_exactly_its_provider_s_features(self):
        log = self.layer / "sandboxed.log"
        self.run_action(["true"], [])
        self.assertFalse(log.exists())
        self.run_action(["true"], ["filesystem", "network"])
        both = log.read_text().splitlines()[-1]
        root = self.work / "op-1"
        self.assertIn(f"-h {root} -W {self.action} -w {self.action} -w {root}/tmp -w {root}/home -H", both)
        self.assertIn("-M /usr -m /usr", both)
        self.assertIn("-M /etc/passwd -m /etc/passwd", both)
        #: the host agent through the worker's door where it has one, else its own directory
        door = self.root / "door"
        door.mkdir()
        s = socket.socket(socket.AF_UNIX)
        s.bind(str(door / "agent.sock"))
        agent_dir = self.root / "agentdir"
        agent_dir.mkdir()
        (self.etc / "action.env").write_text(worker.action_env(str(self.work), ["filesystem"], str(agent_dir)).replace(
            worker.AGENT_DOOR, str(door)))
        subprocess.run([str(self.layer / "bin" / "fsla-action"), "true"], cwd=self.action, check=True,
                       env={"PATH": os.environ["PATH"]})
        self.assertIn(f"-M {door} -m {agent_dir}", log.read_text().splitlines()[-1])
        s.close()
        self.assertTrue(both.endswith("-N -- true"), both)
        self.run_action(["true"], ["filesystem"])
        self.assertNotIn(" -N", log.read_text().splitlines()[-1])
        self.run_action(["true"], ["network"])
        self.assertEqual(log.read_text().splitlines()[-1], f"-W {self.action} -N -- true")


class Relays(unittest.TestCase):
    def test_a_connection_crosses_the_socket_folder_both_ways(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        here = os.getcwd()
        self.addCleanup(os.chdir, here)

        def echo_server() -> int:
            s = socket.socket()
            s.bind(("127.0.0.1", 0))
            s.listen()

            def serve():
                c, _ = s.accept()
                c.sendall(c.recv(100).upper())
                c.close()
            threading.Thread(target=serve, daemon=True).start()
            return s.getsockname()[1]

        def free() -> int:
            with socket.socket() as s:
                s.bind(("127.0.0.1", 0))
                return s.getsockname()[1]

        #: one process holds both ends here: the dial relay's container side listens on a port of its own name
        target = echo_server()
        spec = {"sock": str(root), "dial": [target], "expose": {}}
        host = subprocess.Popen([sys.executable, "-I", worker_program.__file__, "host",
                                 str(self.write(root, "host.json", spec))])
        self.addCleanup(host.kill)
        for _ in range(50):
            if (root / f"dial-{target}.sock").exists():
                break
            time.sleep(0.1)
        c = socket.socket(socket.AF_UNIX)
        c.connect(str(root / f"dial-{target}.sock"))
        c.sendall(b"ping")
        self.assertEqual(c.recv(100), b"PING")
        #: an exposed port: the machine's port reaches the socket the container listens on
        inside, outside = echo_server(), free()
        spec = {"sock": str(root / "x"), "dial": [], "expose": {str(inside): outside}}
        (root / "x").mkdir()
        worker_program.relays(spec, "run")
        exposed = subprocess.Popen([sys.executable, "-I", worker_program.__file__, "host",
                                    str(self.write(root, "exposed.json", spec))])
        self.addCleanup(exposed.kill)
        for _ in range(50):
            try:
                d = socket.create_connection(("127.0.0.1", outside))
                break
            except OSError:
                time.sleep(0.1)
        d.sendall(b"pong")
        self.assertEqual(d.recv(100), b"PONG")

    def test_buildbuddy_is_reached_through_the_remote_relay_alone(self):
        """A0 (GPU session 4): the box's container has no network, so BuildBuddy, its last tier, is a relay to the one
        remote the allowlist names; any other is refused at the start. Here a local server stands in for it."""
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        here = os.getcwd()
        self.addCleanup(os.chdir, here)
        with self.assertRaisesRegex(SystemExit, "remote.buildbuddy.io:443"):
            worker_program.relays({"sock": str(root), "remote": {"443": "example.com:443"}}, "host")
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        s.listen()
        target = s.getsockname()[1]

        def serve():
            c, _ = s.accept()
            c.sendall(c.recv(100)[::-1])
            c.close()
        threading.Thread(target=serve, daemon=True).start()
        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            inside = free.getsockname()[1]
        allowed = f"127.0.0.1:{target}"
        saved = worker_program.ALLOWED_REMOTES
        worker_program.ALLOWED_REMOTES = (allowed,)
        self.addCleanup(setattr, worker_program, "ALLOWED_REMOTES", saved)
        spec = {"sock": str(root), "remote": {str(inside): allowed}}
        worker_program.relays(spec, "host")
        worker_program.relays(spec, "run")
        with socket.create_connection(("127.0.0.1", inside)) as c:
            c.sendall(b"abc")
            self.assertEqual(c.recv(100), b"cba")
        #: the box's relays name it where its entry reads BuildBuddy directly, and its container names it at loopback
        from fsla_devtools.graph import container, gpu

        box = {"kind": "nebius", "buildbuddy": {"endpoint": "grpcs://remote.buildbuddy.io", "key_file": "/k"}}
        self.assertEqual(gpu.buildbuddy_remote(box), {443: "remote.buildbuddy.io:443"})
        self.assertIsNone(gpu.buildbuddy_remote({"kind": "nebius"}))
        with self.assertRaisesRegex(SystemExit, "reaches grpcs://remote.buildbuddy.io alone"):
            gpu.buildbuddy_remote({**box, "buildbuddy": {"endpoint": "grpcs://other.example:443", "key_file": "/k"}})
        self.assertEqual(gpu.worker_spec().hosts, {"remote.buildbuddy.io": "127.0.0.1"})
        self.assertIn("--add-host remote.buildbuddy.io:127.0.0.1",
                      " ".join(container.Docker("docker")._options(gpu.worker_spec())))

    def write(self, root: Path, name: str, spec: dict) -> Path:
        path = root / name
        path.write_text(json.dumps(spec))
        return path


class Layer(unittest.TestCase):
    def test_its_identity_is_its_pins_and_its_files_whatever_is_installed(self):
        files = worker.layer_files(releases=False)
        self.assertEqual(worker.layer_digest(files), worker.layer_digest())
        self.assertNotIn("bin/nativelink", files)
        changed = {**files, "bin/fsla-action": (b"other", 0o755)}
        self.assertNotEqual(worker.layer_digest(changed), worker.layer_digest(files))
        self.assertTrue(worker.image_tag().startswith("fsla-worker:"))

    def test_the_sandbox_value_is_a_list_of_its_features(self):
        self.assertIsNone(worker.invalid_sandbox(["filesystem", "network"]))
        self.assertIsNone(worker.invalid_sandbox([]))
        for bad in (["pid"], "filesystem", ["network", "network"], True):
            self.assertIsNotNone(worker.invalid_sandbox(bad))


#: an action that says it runs, then waits until told to end (its stdin is the worker's, not the test's: a file)
STEP = ("import pathlib, sys, time\n"
        "here = pathlib.Path(sys.argv[1]); (here / (sys.argv[2] + '.running')).touch()\n"
        "while not (here / (sys.argv[2] + '.release')).exists(): time.sleep(0.02)\n"
        "(here / (sys.argv[2] + '.running')).unlink()\n")


class SecondLayer(unittest.TestCase):
    """T258 (Blake, 2026-12-01: the two layers of trust): the router's placing well is the first layer; the worker's own
    holding of each action's declared needs is the second and stays authoritative -- CPU actions run several at once on
    one worker under the quiet lock shared, while a quiet step runs alone and an exclusive step has its card alone.
    The entrypoint with the real host agent (fake_agent's: the stub clock backend), its steps real processes."""

    def setUp(self):
        self.root = fake_agent.short_dir(self)
        self.agent = fake_agent.Agent(self, self.root, slots=2, card=None, uuids=(fake_agent.CARD_A,))
        self.layer, self.etc, self.work = self.root / "layer", self.root / "etc", self.root / "work"
        files = {n: (d.replace(worker.LAYER.encode(), str(self.layer).encode()).replace(
            worker.ETC.encode(), str(self.etc).encode()), m) for n, (d, m) in worker.layer_files(releases=False).items()}
        worker.write_layer(self.layer, files)
        self.etc.mkdir()
        self.marks = self.root / "marks"
        self.marks.mkdir()
        self.procs: list[subprocess.Popen] = []

    def start(self, name: str, gpu: str | None = None, memory_mb: int | None = None, **needs) -> subprocess.Popen:
        #: a worker of its own each: the CPU worker, the card's
        etc = self.etc / (gpu or "cpu")
        entry = self.layer / "bin" / "fsla-action"
        script = self.root / f"fsla-action-{gpu or 'cpu'}"
        if not script.exists():
            etc.mkdir()
            (etc / "action.env").write_text(worker.action_env(str(self.work), [], str(self.agent.dir), gpu, 2,
                                                              door=False, memory_mb=memory_mb, slots=2,
                                                              name=f"the {gpu or 'cpu'} worker"))
            script.write_text(entry.read_text().replace(str(self.etc) + "/action.env", str(etc) + "/action.env"))
            script.chmod(0o755)
        here = self.work / name / "work"
        here.mkdir(parents=True)
        env = {"PATH": os.environ["PATH"], **{f"FSLA_{k.upper()}": v for k, v in needs.items()}}
        proc = subprocess.Popen([str(script), sys.executable, "-c", STEP, str(self.marks), name], cwd=here, env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(lambda: (proc.poll() is None and proc.kill(), proc.wait(), proc.stdout.close(),
                                 proc.stderr.close()))
        self.procs.append(proc)
        return proc

    def running(self) -> set[str]:
        return {m.name.removesuffix(".running") for m in self.marks.glob("*.running")}

    def until(self, names: set[str], why: str) -> None:
        deadline = time.monotonic() + 10
        while self.running() != names:
            if time.monotonic() > deadline:
                ended = {p.args[-1]: (p.returncode, p.stderr.read()) for p in self.procs if p.poll() is not None}
                self.fail(f"{why}: running {sorted(self.running())}, wanted {sorted(names)}; ended {ended}")
            time.sleep(0.02)

    def stays(self, names: set[str], why: str, secs: float = 1.0) -> None:
        deadline = time.monotonic() + secs
        while time.monotonic() < deadline:
            self.assertEqual(self.running(), names, why)
            time.sleep(0.05)

    def end(self, *names: str) -> None:
        for name in names:
            (self.marks / f"{name}.release").touch()

    def test_cpu_actions_run_at_once_and_a_quiet_step_runs_alone(self):
        for name in ("a", "b", "c"):
            self.start(name)
        self.until({"a", "b", "c"}, "the CPU actions did not run at once")
        quiet = self.start("quiet", host_quiet="granted")
        self.stays({"a", "b", "c"}, "the quiet step ran beside CPU actions")
        self.end("a", "b")
        self.until({"c"}, "the CPU actions told to end did not")
        self.stays({"c"}, "the quiet step ran beside a CPU action", 0.5)
        self.end("c")
        self.until({"quiet"}, "the quiet step did not run once the CPU actions ended")
        later = self.start("d")
        self.stays({"quiet"}, "a CPU action ran beside the quiet step")
        self.end("quiet")
        self.until({"d"}, "the CPU action did not run once the quiet step ended")
        self.end("d")
        for proc in (quiet, later):
            self.assertEqual(proc.wait(timeout=10), 0, proc.stderr.read())

    def test_an_exclusive_step_has_its_card_alone_while_cpu_actions_run_beside_it(self):
        card = fake_agent.CARD_A
        self.start("shared", card)
        self.start("cpu1")
        self.until({"shared", "cpu1"}, "a shared card step and a CPU action did not run at once")
        self.start("exclusive", card, gpu_exclusive="granted")
        self.stays({"shared", "cpu1"}, "the exclusive step ran beside a shared one on its card")
        self.end("shared")
        self.until({"exclusive", "cpu1"}, "the exclusive step did not run once its card was free")
        self.start("cpu2")
        self.start("shared2", card)
        self.until({"exclusive", "cpu1", "cpu2"}, "a CPU action waited on the card")
        self.stays({"exclusive", "cpu1", "cpu2"}, "a shared step ran beside the exclusive one")
        self.end("exclusive", "cpu1", "cpu2")
        self.until({"shared2"}, "the shared step did not run once the exclusive one ended")
        self.end("shared2")
        self.until(set(), "the shared step did not end")

    def test_a_step_that_does_not_fit_the_worker_s_memory_waits_and_one_past_its_part_is_refused(self):
        """Blake, 2026-12-02: the worker enforces each action's declared memory need against its part of the machine's
        memory budget -- the second layer, whatever the router placed: of a 1000 MB part, an 800 MB step and a 400 MB
        one run one after the other, and a 2 GB one is refused before it runs."""
        self.start("big", memory_mb=1000, memory="800MB")
        self.until({"big"}, "the step that fits did not run")
        self.start("more", memory="400MB")
        self.stays({"big"}, "a step ran past the worker's memory")
        self.end("big")
        self.until({"more"}, "the waiting step did not run once the memory was free")
        refused = self.start("huge", memory="2GB")
        from fsla_devtools.agent import server

        self.assertEqual(refused.wait(timeout=10), server.REFUSED)
        self.assertIn("more than this worker's (the cpu worker) whole part of the machine's memory budget, 1000 MB",
                      refused.stderr.read())
        self.end("more")
        self.until(set(), "the waiting step did not end")



class OneWorker(SecondLayer):
    """Blake, 2026-12-02: THE DESK RUNS ONE WORKER -- all its cores, one memory part, every card offered; GPU actions
    serialize per card by the GPU lock and CPU actions share by the per-action memory accounting. Its entrypoint with
    the real host agent of two cards: CPU and GPU actions side by side on the one worker, each GPU action on a card that
    frees for it, every action's memory held against the one part."""

    def setUp(self):
        super().setUp()
        (self.root / "two").mkdir()
        self.agent = fake_agent.Agent(self, self.root / "two", slots=2, card=None,
                                      uuids=(fake_agent.CARD_A, fake_agent.CARD_B))
        self.cards = [{"uuid": u, "arch": "sm_86", "card": "rtx_3080_ti"} for u in (fake_agent.CARD_A, fake_agent.CARD_B)]

    def desk(self, name: str, **needs) -> subprocess.Popen:
        """An action of the desk's one worker (a 2000 MB part, 2 CPU slots and each card's 2: a share 333 MB)."""
        etc = self.etc / "desk"
        script = self.root / "fsla-action-desk"
        if not script.exists():
            etc.mkdir()
            (etc / "action.env").write_text(worker.action_env(str(self.work), [], str(self.agent.dir), None, 2,
                                                              door=False, memory_mb=2000, slots=6, cards=self.cards,
                                                              name="the desk's worker"))
            entry = self.layer / "bin" / "fsla-action"
            script.write_text(entry.read_text().replace(str(self.etc) + "/action.env", str(etc) + "/action.env"))
            script.chmod(0o755)
        here = self.work / name / "work"
        here.mkdir(parents=True)
        env = {"PATH": os.environ["PATH"], **{f"FSLA_{k.upper()}": v for k, v in needs.items()}}
        proc = subprocess.Popen([str(script), sys.executable, "-c", STEP, str(self.marks), name], cwd=here, env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(lambda: (proc.poll() is None and proc.kill(), proc.wait(), proc.stdout.close(),
                                 proc.stderr.close()))
        self.procs.append(proc)
        return proc

    def test_gpu_actions_take_a_free_card_each_and_wait_for_one_while_cpu_actions_run_beside_them(self):
        for name in ("x1", "x2"):
            self.desk(name, gpu_arch="sm_86", gpu_exclusive="granted")
        self.desk("cpu1")
        self.until({"x1", "x2", "cpu1"}, "two exclusive GPU actions did not take a card each beside a CPU action")
        holders = self.agent_status()["cards"]
        self.assertEqual({c: held["gpu"]["exclusive"] for c, held in holders.items()},
                         {fake_agent.CARD_A: True, fake_agent.CARD_B: True})
        self.desk("x3", gpu_arch="sm_86", gpu_exclusive="granted")
        self.desk("cpu2")
        self.until({"x1", "x2", "cpu1", "cpu2"}, "a CPU action waited on the cards")
        self.stays({"x1", "x2", "cpu1", "cpu2"}, "a third exclusive action ran beside two on two cards")
        self.end("x2")
        self.until({"x1", "x3", "cpu1", "cpu2"}, "the waiting GPU action did not take the card freed")
        self.end("x1", "x3", "cpu1", "cpu2")
        self.until(set(), "the actions did not end")
        for proc in self.procs:
            self.assertEqual(proc.wait(timeout=10), 0, proc.stderr.read())

    def test_cpu_and_gpu_actions_share_the_one_memory_part(self):
        self.desk("sanitizer", gpu_arch="sm_86", memory="1500MB")
        self.until({"sanitizer"}, "the GPU action that fits did not run")
        self.desk("small")
        self.until({"sanitizer", "small"}, "a CPU action's share did not fit beside it")
        self.desk("big", memory="600MB")
        self.stays({"sanitizer", "small"}, "a CPU action ran past the one part beside a GPU action")
        self.end("sanitizer")
        self.until({"small", "big"}, "the CPU action did not run once the GPU action's memory was free")
        self.end("small", "big")
        self.until(set(), "the actions did not end")

    def agent_status(self) -> dict:
        from fsla_devtools import agent
        from fsla_devtools.agent import server

        conn = agent.connect(self.agent.dir / server.SOCKET)
        try:
            return conn.call("status")
        finally:
            conn.close()

    #: SecondLayer's own cases run against its own workers; this class's are the one worker's alone
    test_cpu_actions_run_at_once_and_a_quiet_step_runs_alone = None
    test_an_exclusive_step_has_its_card_alone_while_cpu_actions_run_beside_it = None
    test_a_step_that_does_not_fit_the_worker_s_memory_waits_and_one_past_its_part_is_refused = None


if __name__ == "__main__":
    unittest.main()
