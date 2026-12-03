"""The host agent (fsla_devtools.agent): its protocol, the GPU lock and the clock lock it holds, proven on an
agent of this checkout, run as the test's user, whose clock backend is the stub (each lock and unlock a line in a file,
never the driver), its holders small child processes that hold a lock and wait to be told to release.

- hello names the protocol, root or not, and the offers: the GPU and quiet locks always, `lock_clock` only where a
  clock backend can run; an operation off the list is refused, and the stub backend is never sudo's.
- The GPU lock: shared holders share a fixed pool; an exclusive request waits for every shared holder and holds back a
  shared one queued behind it; a holder that dies releases the lock with its connection. The quiet lock, the same
  queue with no pool: tests/test_locks.py; the two are apart, a holder of one holding back no request of the other.
- Every lock is taken through `hold`, every action's entrypoint (fsla_devtools.graph.worker): a waiter is told what it
  waits for and who holds it (each holder by the name its request gives).
- The clock lock: the first holder locks at the card's default (`--level`), a second joins at that level and one at
  another waits while it is held (an older client's request asking no wait is refused), a holder leaving does not
  unlock under another, the last one out does; a holder that dies holding is reset at once; an agent that dies holding
  leaves its mark and the next agent resets the clock before it serves; the step sees the level it was locked at.
- A need the agent can never grant -- no clock backend, no default level, a lock the backend refuses -- is refused at
  once, exit `REFUSED`, a routing bug.
- The agent exits after its idle bound with no connection and stays while one is open; a retirement is refused while
  something is held. `ensure` starts one where none answers.
`python -m unittest tests.test_agent`"""
from __future__ import annotations

import json
import os
import select
import subprocess
import sys
import time
import unittest
from pathlib import Path

import fake_agent

from fsla_devtools import agent, config
from fsla_devtools.agent import server

TIMEOUT_S = 10.0
#: a remote executor runs the tests as root, which starts the agent as its own caller (no sudo)
ROOT = os.geteuid() == 0
WHO = "root" if ROOT else "unprivileged"

#: a step that announces it holds and blocks on stdin until told to let go, printing the clock it was locked at
HELD = ("import json, os, sys\n"
        "mhz = os.environ.get('FSLA_GPU_CLOCK_MHZ')\n"
        "print('ACQUIRED' + (' ' + json.dumps({'mhz': int(mhz), 'ghz': int(mhz) / 1000}) if mhz else ''), flush=True)\n"
        "sys.stdin.readline()\n")


class AgentCase(unittest.TestCase):
    def setUp(self):
        self.root = fake_agent.short_dir(self)

    def agent(self, **kw) -> fake_agent.Agent:
        return fake_agent.Agent(self, self.root, **kw)

    def env(self, host: dict | None = None, clock: dict | None = None) -> dict:
        where = self.root / f"config{len(list(self.root.glob('config*')))}"
        where.mkdir()
        (where / "host.json").write_text(json.dumps({"agent_dir": str(self.root / "agent"), "nice": False,
                                                     "scratch": str(self.root / "scratch")} | (host or {})))
        if clock is not None:
            (where / "clock.json").write_text(json.dumps(clock))
        return fake_agent.env_for(where)

    def spawn(self, source: str, env: dict, *args: str) -> subprocess.Popen:
        proc = subprocess.Popen([sys.executable, "-c", source, *args], env=env, stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, bufsize=1)
        self.addCleanup(self.reap, proc)
        return proc

    def hold(self, *flags: str, quiet: str = "shared", holder: str | None = None, run: str = HELD) -> subprocess.Popen:
        """A step under `fsla-host-agent hold` (every action's entrypoint): `flags` its locks, then the quiet lock in
        `quiet`'s mode, running `run` until told to end."""
        proc = subprocess.Popen([sys.executable, "-I", str(server.__file__), "hold", "--dir", str(self.root / "agent"),
                                 *(["--holder", holder] if holder else []), *flags, "--quiet", quiet, "--",
                                 sys.executable, "-c", run], stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, bufsize=1)
        self.addCleanup(self.reap, proc)
        return proc

    def gpu(self, mode: str, card: str | None = None, **kw) -> subprocess.Popen:
        return self.hold("--gpu", mode, *(["--card", card] if card else []), **kw)

    def clock(self, level: str = "default", **kw) -> subprocess.Popen:
        return self.hold("--clock", level, **kw)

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

    def release(self, proc: subprocess.Popen) -> str:
        """The step told to end, its exit 0; its stderr."""
        proc.stdin.write("\n")
        proc.stdin.close()
        code, err = proc.wait(timeout=TIMEOUT_S), proc.stderr.read()
        self.assertEqual(code, 0, err)
        return err

    def connect(self) -> agent.Connection:
        conn = agent.connect(self.root / "agent" / server.SOCKET)
        self.addCleanup(conn.close)
        return conn

    def settle(self, check, what: str) -> None:
        """Wait for the agent to have seen a connection's end."""
        deadline = time.monotonic() + TIMEOUT_S
        while not check():
            if time.monotonic() > deadline:
                self.fail(what)
            time.sleep(0.02)


class Protocol(AgentCase):
    def test_hello_names_the_protocol_and_the_offers_and_an_unlisted_operation_is_refused(self):
        self.agent()
        conn = self.connect()
        self.assertEqual((conn.hello["protocol"], conn.hello["root"], conn.offers()),
                         (server.PROTOCOL, ROOT, ["gpu_lock", "quiet_lock", "file_lock", "memory_lock", "gpu_lock_any",
                                                    "lock_clock"]))
        self.assertEqual(conn.hello["clock"]["default_mhz"], 1500)
        reply = conn.request("shell", command="id")
        self.assertFalse(reply["ok"])
        self.assertIn("no operation 'shell'", reply["error"])

    def test_an_agent_with_no_clock_backend_offers_the_gpu_quiet_file_and_memory_locks_alone(self):
        self.agent(clock="none")
        self.assertEqual(self.connect().offers(), ["gpu_lock", "quiet_lock", "file_lock", "memory_lock",
                                                   "gpu_lock_any"])

    def test_the_stub_backend_is_never_sudos_and_under_sudo_the_agent_serves_its_own_directory_alone(self):
        with self.assertRaisesRegex(SystemExit, "never sudo's"):
            server.backend("stub:/dev/null", root=True, sudo=True)
        self.assertEqual(server.backend("stub:/dev/null", root=True).name, "stub")
        self.assertEqual(server.DEFAULT_DIR, config.MACHINE["agent"]["agent_dir"].default)

    def test_a_second_agent_on_the_directory_leaves_the_first_serving(self):
        first = self.agent()
        done = subprocess.run([sys.executable, "-I", str(fake_agent.SERVER), "serve", "--dir", str(first.dir), "--clock",
                               "none"], capture_output=True, text=True, timeout=TIMEOUT_S)
        self.assertEqual(done.returncode, 0)
        self.assertIn("another agent serves", done.stderr)
        self.assertEqual(self.connect().hello["pid"], first.proc.pid)


class GpuLock(AgentCase):
    def test_the_shared_pool_admits_two_and_blocks_a_third(self):
        self.agent(slots=2)
        a, b = (self.gpu("shared") for _ in range(2))
        self.assertEqual(self.line(a, TIMEOUT_S), "ACQUIRED\n")
        self.assertEqual(self.line(b, TIMEOUT_S), "ACQUIRED\n")
        c = self.gpu("shared")
        self.assertIsNone(self.line(c, 1.0))
        self.release(a)
        self.assertEqual(self.line(c, TIMEOUT_S), "ACQUIRED\n")
        self.release(c)
        self.release(b)

    def test_exclusive_waits_for_every_shared_holder_and_a_queued_exclusive_holds_back_shared(self):
        self.agent(slots=2)
        shared = self.gpu("shared")
        self.assertEqual(self.line(shared, TIMEOUT_S), "ACQUIRED\n")
        exclusive = self.gpu("exclusive")
        self.assertIsNone(self.line(exclusive, 1.0))
        other = self.gpu("shared")
        self.assertIsNone(self.line(other, 1.0), "a shared request walked past a pending exclusive one")
        self.release(shared)
        self.assertEqual(self.line(exclusive, TIMEOUT_S), "ACQUIRED\n")
        self.assertIsNone(self.line(other, 0.5))
        self.release(exclusive)
        self.assertEqual(self.line(other, TIMEOUT_S), "ACQUIRED\n")
        self.release(other)

    def test_a_holder_that_dies_releases_the_lock_with_its_connection(self):
        self.agent()
        dead = self.gpu("exclusive")
        self.assertEqual(self.line(dead, TIMEOUT_S), "ACQUIRED\n")
        waiting = self.gpu("exclusive")
        self.assertIsNone(self.line(waiting, 0.5))
        dead.kill()
        self.assertEqual(self.line(waiting, TIMEOUT_S), "ACQUIRED\n")
        self.release(waiting)

    def test_a_waiter_that_dies_is_dropped_from_the_queue(self):
        self.agent()
        holder = self.gpu("exclusive")
        self.assertEqual(self.line(holder, TIMEOUT_S), "ACQUIRED\n")
        gone = self.gpu("exclusive")
        self.assertIsNone(self.line(gone, 0.5))
        gone.kill()
        conn = self.connect()
        self.settle(lambda: conn.call("status")["gpu"]["waiting"] == 0, "a dead waiter stayed queued")
        self.release(holder)
        self.assertEqual(conn.call("status")["gpu"], {"exclusive": False, "shared": 0, "waiting": 0})

    def test_a_waiter_is_told_what_it_waits_for_and_who_holds_it(self):
        self.agent()
        holder = self.gpu("exclusive", holder="the desk's gpu0 worker action op-1")
        self.assertEqual(self.line(holder, TIMEOUT_S), "ACQUIRED\n")
        waiter = self.gpu("exclusive", holder="the desk's gpu0 worker action op-2")
        self.assertIsNone(self.line(waiter, 1.0))
        self.assertEqual(self.connect().call("status")["holders"]["gpu *"], ["the desk's gpu0 worker action op-1"])
        self.release(holder)
        self.assertEqual(self.line(waiter, TIMEOUT_S), "ACQUIRED\n")
        self.assertIn("the desk's gpu0 worker action op-2 waits for the GPU lock, held by the desk's gpu0 worker "
                      "action op-1", self.release(waiter))

    def test_a_device_test_holds_the_quiet_lock_shared_beside_a_cpu_tier_and_a_quiet_step_waits_for_both(self):
        """Every step but the quiet one holds it shared: a GPU holder takes it after the GPU."""
        self.agent()
        device = self.gpu("shared")
        self.assertEqual(self.line(device, TIMEOUT_S), "ACQUIRED\n")
        cpu = self.hold()
        self.assertEqual(self.line(cpu, TIMEOUT_S), "ACQUIRED\n")
        quiet_step = self.hold(quiet="exclusive")
        self.assertIsNone(self.line(quiet_step, 1.0))
        status = self.connect().call("status")
        self.assertEqual((status["gpu"]["shared"], status["quiet"]), (1, {"exclusive": False, "shared": 2, "waiting": 1}))
        self.release(device)
        self.assertIsNone(self.line(quiet_step, 0.5), "the quiet step ran beside a CPU tier")
        self.release(cpu)
        self.assertEqual(self.line(quiet_step, TIMEOUT_S), "ACQUIRED\n")
        self.assertEqual(self.connect().call("status")["quiet"], {"exclusive": True, "shared": 0, "waiting": 0})
        self.release(quiet_step)

    def test_a_step_on_a_desk_card_holds_the_gpu_in_its_mode_and_the_quiet_lock_shared(self):
        """A desk card's entrypoint holds the quiet lock shared after the GPU even exclusive, so a quiet step (a
        measurement) waits for it; a second exclusive step on the card waits for the first."""
        self.agent()
        first = self.gpu("exclusive")
        self.assertEqual(self.line(first, TIMEOUT_S), "ACQUIRED\n")
        status = self.connect().call("status")
        self.assertEqual((status["gpu"]["exclusive"], status["quiet"]["shared"]), (True, 1))
        second = self.gpu("exclusive")
        self.assertIsNone(self.line(second, 1.0), "two exclusive steps ran on the card at once")
        self.assertEqual(self.connect().call("status")["gpu"]["waiting"], 1)
        self.release(first)
        self.assertEqual(self.line(second, TIMEOUT_S), "ACQUIRED\n")
        self.release(second)

    def test_a_box_s_entrypoint_holds_the_quiet_lock_through_the_agent_s_own_file(self):
        """`fsla-host-agent hold` (a box has no fsla_devtools): shared for a step, exclusive for a quiet host's."""
        self.agent()
        hold = ("import sys; print('RUNNING', flush=True); sys.stdin.readline()")
        argv = [sys.executable, "-I", str(server.__file__), "hold", "--dir", str(self.root / "agent"), "--quiet"]
        step = subprocess.Popen([*argv, "shared", "--", sys.executable, "-c", hold], stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, bufsize=1)
        self.addCleanup(self.reap, step)
        self.assertEqual(self.line(step, TIMEOUT_S), "RUNNING\n")
        self.assertEqual(self.connect().call("status")["quiet"], {"exclusive": False, "shared": 1, "waiting": 0})
        quiet = subprocess.Popen([*argv, "exclusive", "--", sys.executable, "-c", hold], stdin=subprocess.PIPE,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, bufsize=1)
        self.addCleanup(self.reap, quiet)
        self.assertIsNone(self.line(quiet, 1.0), "the quiet step ran beside another step")
        self.release(step)
        self.assertEqual(self.line(quiet, TIMEOUT_S), "RUNNING\n")
        self.release(quiet)
        #: the command's exit code is the step's
        done = subprocess.run([*argv, "shared", "--", "sh", "-c", "exit 7"], capture_output=True, text=True,
                              timeout=TIMEOUT_S)
        self.assertEqual(done.returncode, 7, done.stderr)
        #: never under sudo: it runs a command
        sudo = subprocess.run([*argv, "shared", "--", "true"], capture_output=True, text=True, timeout=TIMEOUT_S,
                              env={**os.environ, "SUDO_UID": "1000"})
        self.assertIn("never under sudo", sudo.stderr)

    def test_the_gpu_lock_and_the_quiet_lock_are_apart(self):
        """A measurement holds the GPU exclusive and waits for the quiet lock; a build's quiet hold waits on no GPU."""
        self.agent()
        gpu, quiet = self.connect(), self.connect()
        gpu.call("gpu_lock", mode="exclusive")
        quiet.call("quiet_lock", mode="shared")
        status = self.connect().call("status")
        self.assertEqual((status["gpu"]["exclusive"], status["quiet"]["shared"]), (True, 1))
        self.assertIn("holds the quiet lock already", quiet.request("quiet_lock", mode="shared")["error"])


class FileLock(AgentCase):
    HOLD = ("import sys\nfrom fsla_devtools.locks import host\nwith host.file_lock(sys.argv[1]):\n"
            "    print('ACQUIRED', flush=True)\n    sys.stdin.readline()\n")

    def test_one_holder_a_name_another_name_apart_and_a_killed_holder_frees_it(self):
        self.agent()
        env = self.env()
        first = self.spawn(self.HOLD, env, "router")
        self.assertEqual(self.line(first, TIMEOUT_S), "ACQUIRED\n")
        second = self.spawn(self.HOLD, env, "router")
        self.assertIsNone(self.line(second, 1.0), "two holders of one name")
        other = self.spawn(self.HOLD, env, "worktrees")
        self.assertEqual(self.line(other, TIMEOUT_S), "ACQUIRED\n", "another name waited on this one")
        self.assertEqual(self.connect().call("status")["files"]["router"], {"exclusive": True, "shared": 0, "waiting": 1})
        first.kill()
        self.assertEqual(self.line(second, TIMEOUT_S), "ACQUIRED\n")
        self.release(second)
        self.release(other)
        self.settle(lambda: self.connect().call("status")["files"] == {}, "a free name stayed in the agent's state")

    def test_a_name_is_a_word_never_a_path_and_a_holder_starts_the_agent_where_none_answers(self):
        self.agent()
        self.assertIn("a file lock's name is a word", self.connect().request("file_lock", name="../etc")["error"])
        done = subprocess.run([sys.executable, "-c", self.HOLD, "gpu"], env=self.env({"agent_dir": str(self.root / "a2"),
                                                                                       "agent_idle_secs": 1}),
                              input="\n", capture_output=True, text=True, timeout=60)
        self.assertEqual((done.returncode, done.stdout), (0, "ACQUIRED\n"), done.stderr)


A, B = fake_agent.CARD_A, fake_agent.CARD_B
#: a step that runs until told to end
RUN = "import sys; print('RUNNING', flush=True); sys.stdin.readline()"
SMI = "/usr/bin/nvidia-smi"


class PerCard(AgentCase):
    """THE GPU LOCK A CARD (T138; protocol 2), on an agent of two fake cards (`--uuid`, no driver asked): this desk has
    one card, so a second is the agent's own."""

    def two(self, **kw) -> fake_agent.Agent:
        return self.agent(uuids=(A, B), **kw)

    def step(self, env: dict, mode: str, card: str | None = None) -> subprocess.Popen:
        """A card's step under the entrypoint's `hold` naming `card` (none: every card), running until told to end."""
        return self.gpu(mode, card, run=RUN)

    def cards(self) -> dict:
        return {card: held["gpu"] for card, held in self.connect().call("status")["cards"].items()}

    def raw(self):
        """An older client's connection (protocol 1): its hello names no protocol, its GPU requests no card."""
        import socket

        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.connect(str(self.root / "agent" / server.SOCKET))
        self.addCleanup(sock.close)
        reader = sock.makefile("r", encoding="utf-8")
        self.addCleanup(reader.close)

        def ask(req: dict) -> dict:
            sock.sendall((json.dumps(req) + "\n").encode())
            return json.loads(reader.readline())
        return sock, ask

    def test_hello_reports_the_protocol_each_client_speaks_and_the_machine_s_cards(self):
        self.two()
        hello = self.connect().hello
        self.assertEqual((hello["protocol"], hello["protocols"], hello["cards"], hello["clock"]["per_card"]),
                         (2, [1, 2], [{"uuid": A, "name": fake_agent.CARD}, {"uuid": B, "name": fake_agent.CARD}], True))
        _, ask = self.raw()
        self.assertEqual(ask({"op": "hello"})["protocol"], 1, "an older client, naming none, is answered in its own")
        self.assertEqual(ask({"op": "hello", "protocol": 9})["protocol"], 2, "one this agent does not speak: its own")

    def test_two_exclusive_steps_on_two_cards_run_at_once(self):
        self.two()
        env = self.env()
        on_a, on_b = self.step(env, "exclusive", A), self.step(env, "exclusive", B)
        self.assertEqual(self.line(on_a, TIMEOUT_S), "RUNNING\n")
        self.assertEqual(self.line(on_b, TIMEOUT_S), "RUNNING\n", "a step on one card waited on another card's")
        held = {"exclusive": True, "shared": 0, "waiting": 0}
        self.assertEqual(self.cards(), {A: held, B: held})
        self.assertEqual(self.connect().call("status")["quiet"]["shared"], 2)
        self.release(on_a)
        self.release(on_b)

    def test_two_exclusive_steps_on_one_card_queue(self):
        self.two()
        env = self.env()
        first = self.step(env, "exclusive", A)
        self.assertEqual(self.line(first, TIMEOUT_S), "RUNNING\n")
        second = self.step(env, "exclusive", A)
        self.assertIsNone(self.line(second, 1.0), "two exclusive steps ran on one card at once")
        self.assertEqual(self.cards()[A], {"exclusive": True, "shared": 0, "waiting": 1})
        self.release(first)
        self.assertEqual(self.line(second, TIMEOUT_S), "RUNNING\n")
        self.release(second)

    def test_a_caller_naming_no_card_waits_for_both_and_holds_both(self):
        self.two()
        env = self.env()
        on_a, on_b = self.step(env, "exclusive", A), self.step(env, "exclusive", B)
        self.assertEqual(self.line(on_a, TIMEOUT_S), "RUNNING\n")
        self.assertEqual(self.line(on_b, TIMEOUT_S), "RUNNING\n")
        whole = self.step(env, "exclusive")
        self.assertIsNone(self.line(whole, 1.0), "a caller naming no card ran beside a card's holder")
        self.release(on_a)
        self.assertIsNone(self.line(whole, 1.0), "a caller naming no card ran beside card B's holder")
        self.release(on_b)
        self.assertEqual(self.line(whole, TIMEOUT_S), "RUNNING\n")
        self.assertEqual(self.cards(), {c: {"exclusive": True, "shared": 0, "waiting": 0} for c in (A, B)})
        #: every card's lock is the whole machine's: a step on either card waits for it, and a shared one too
        later = self.step(env, "exclusive", B)
        shared = self.gpu("shared", A)
        self.assertIsNone(self.line(later, 1.0))
        self.assertIsNone(self.line(shared, 0.5))
        self.release(whole)
        self.assertEqual(self.line(later, TIMEOUT_S), "RUNNING\n")
        self.assertEqual(self.line(shared, TIMEOUT_S), "ACQUIRED\n")
        self.release(later)
        self.release(shared)

    def test_a_step_offered_several_cards_holds_the_first_free_and_is_pinned_to_it(self):
        """THE DESK'S ONE WORKER (Blake, 2026-12-02: every card offered, GPU actions serialized per card by the GPU
        lock): a step naming several cards holds the first whose lock grants it and sees that card alone; with every one
        held it waits, and takes the first freed."""
        self.two()
        pinned = ("import os, sys\nprint('ON ' + os.environ.get('CUDA_VISIBLE_DEVICES', ''), flush=True)\n"
                  "sys.stdin.readline()\n")
        first = self.hold("--gpu", "exclusive", "--card", A, "--card", B, run=pinned)
        self.assertEqual(self.line(first, TIMEOUT_S), f"ON {A}\n")
        second = self.hold("--gpu", "exclusive", "--card", A, "--card", B, run=pinned)
        self.assertEqual(self.line(second, TIMEOUT_S), f"ON {B}\n", "a step waited on a held card with another free")
        third = self.hold("--gpu", "exclusive", "--card", A, "--card", B, run=pinned)
        self.assertIsNone(self.line(third, 1.0), "a third exclusive step ran beside two on two cards")
        self.release(second)
        self.assertEqual(self.line(third, TIMEOUT_S), f"ON {B}\n")
        self.release(first)
        self.release(third)
        #: the protocol's own form names the card granted; a card it does not know is refused
        conn = self.connect()
        self.assertIn("gpu_lock_any", conn.hello["offers"])
        self.assertEqual(conn.call("gpu_lock", mode="shared", cards=[B, A])["card"], B)
        with self.assertRaisesRegex(SystemExit, "no card 'GPU-x'"):
            conn.call("gpu_lock", mode="shared", cards=["GPU-x"])

    def test_a_waiting_exclusive_holds_back_new_shared_holders_on_its_card_alone(self):
        self.two()
        shared_a = self.gpu("shared", A)
        self.assertEqual(self.line(shared_a, TIMEOUT_S), "ACQUIRED\n")
        exclusive_a = self.gpu("exclusive", A)
        self.assertIsNone(self.line(exclusive_a, 1.0))
        late_a = self.gpu("shared", A)
        self.assertIsNone(self.line(late_a, 1.0), "a shared request walked past a pending exclusive one on its card")
        shared_b = self.gpu("shared", B)
        self.assertEqual(self.line(shared_b, TIMEOUT_S), "ACQUIRED\n", "card A's pending exclusive held back card B")
        self.release(shared_a)
        self.assertEqual(self.line(exclusive_a, TIMEOUT_S), "ACQUIRED\n")
        self.release(exclusive_a)
        self.assertEqual(self.line(late_a, TIMEOUT_S), "ACQUIRED\n")
        self.release(late_a)
        self.release(shared_b)

    def test_an_older_client_still_works_its_lock_the_whole_machine_s(self):
        """Protocol 1's client, byte for byte: a hello naming no protocol (it refuses any answer but 1), a GPU request
        naming no card -- every card's -- and the unlock."""
        self.two()
        _, ask = self.raw()
        hello = ask({"op": "hello"})
        self.assertEqual((hello["ok"], hello["protocol"], hello["offers"][:3]),
                         (True, 1, ["gpu_lock", "quiet_lock", "file_lock"]))
        self.assertTrue(ask({"op": "gpu_lock", "mode": "exclusive"})["ok"])
        self.assertEqual(self.cards(), {c: {"exclusive": True, "shared": 0, "waiting": 0} for c in (A, B)})
        on_b = self.step(self.env(), "exclusive", B)
        self.assertIsNone(self.line(on_b, 1.0), "a card's step ran beside an older client's whole-machine hold")
        self.assertTrue(ask({"op": "gpu_unlock"})["ok"])
        self.assertEqual(self.line(on_b, TIMEOUT_S), "RUNNING\n")
        self.release(on_b)
        #: its status reads as it did: the GPU lock as one lock
        self.assertEqual(set(ask({"op": "status"})["gpu"]), {"exclusive", "shared", "waiting"})

    def test_a_card_the_agent_does_not_know_is_refused_and_one_with_no_card_has_the_machine_s_lock(self):
        self.two()
        self.assertIn(f"its cards are ['{A}', '{B}']",
                      self.connect().request("gpu_lock", mode="exclusive", card="GPU-ffffffff-0")["error"])
        self.root = fake_agent.short_dir(self)
        self.agent()
        conn = self.connect()
        self.assertEqual(conn.hello["cards"], [])
        self.assertIn("knows no card", conn.request("gpu_lock", mode="exclusive", card=A)["error"])
        conn.call("gpu_lock", mode="exclusive")
        self.assertEqual(self.connect().call("status")["gpu"], {"exclusive": True, "shared": 0, "waiting": 0})

    def test_a_box_s_hold_names_its_card(self):
        """`fsla-host-agent hold --gpu MODE --card UUID`: the card's GPU lock, then the quiet lock, on one connection."""
        self.two()
        argv = [sys.executable, "-I", str(server.__file__), "hold", "--dir", str(self.root / "agent")]
        step = subprocess.Popen([*argv, "--gpu", "exclusive", "--card", A, "--quiet", "shared", "--", sys.executable,
                                 "-c", RUN], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, bufsize=1)
        self.addCleanup(self.reap, step)
        self.assertEqual(self.line(step, TIMEOUT_S), "RUNNING\n")
        status = self.connect().call("status")
        self.assertEqual((status["cards"][A]["gpu"]["exclusive"], status["cards"][B]["gpu"]["exclusive"],
                          status["quiet"]["shared"]), (True, False, 1))
        self.release(step)
        done = subprocess.run([*argv, "--card", A, "--quiet", "shared", "--", "true"], capture_output=True, text=True,
                              timeout=TIMEOUT_S)
        self.assertIn("names the card of the GPU lock `--gpu` asks for", done.stderr)

    def test_a_card_s_clock_is_its_own_where_the_backend_locks_one_card(self):
        """The stub, as nvidia-smi (`-i <uuid>`): each card counted apart, a request naming none on every card."""
        fake = self.two()
        on_a, on_b, whole = self.connect(), self.connect(), self.connect()
        self.assertEqual(on_a.call("lock_clock", mhz=None, card=A)["mhz"], 1500)
        self.assertEqual(on_b.call("lock_clock", mhz=1400, card=B)["mhz"], 1400, "card B waited on card A's level")
        self.assertEqual(fake.lines(), [f"lock 1500 {A}", f"lock 1400 {B}"])
        self.assertIn(f"the clock of {B} at 1400 MHz is held by 1", whole.request("lock_clock", mhz=1500)["error"])
        on_b.call("unlock_clock")
        self.assertEqual(whole.call("lock_clock", mhz=1500)["mhz"], 1500)
        self.assertEqual(fake.lines(), [f"lock 1500 {A}", f"lock 1400 {B}", f"unlock {B}", f"lock 1500 {B}"])
        on_a.call("unlock_clock")
        self.assertEqual(len(fake.lines()), 4, "a holder leaving unlocked a card another holds")
        self.assertTrue((fake.dir / server.CLOCK_MARK).exists())
        whole.close()
        self.settle(lambda: fake.lines()[4:] == [f"unlock {A}", f"unlock {B}"], str(fake.lines()))
        self.settle(lambda: not (fake.dir / server.CLOCK_MARK).exists(), "the mark stayed with nothing held")

    def test_a_machine_s_clock_is_one_whatever_card_a_step_names(self):
        """WSL's scheduled tasks (`windows-task`): `nvidia-smi -lgc` with no `-i`, every card's at once."""
        calls = []

        class MachineClock:
            name, per_card = "windows-task", False

            def fixed(self):
                return None

            def lock(self, mhz, card=None):
                calls.append(("lock", mhz, card))

            def unlock(self, card=None):
                calls.append(("unlock", card))

        held = server.Agent(self.root, MachineClock(), {fake_agent.CARD: 1500},
                            [(A, fake_agent.CARD), (B, fake_agent.CARD)], 2, False)
        self.assertEqual((held.lock_clock(1, None, A), held.lock_clock(2, None, B)), (1500, 1500))
        self.assertEqual(calls, [("lock", 1500, None)])
        with self.assertRaisesRegex(server.Refused, "the clock at 1500 MHz is held by 2"):
            held.lock_clock(3, 1400, B)
        held.unlock_clock(1)
        self.assertEqual(calls, [("lock", 1500, None)])
        held.unlock_clock(2)
        self.assertEqual(calls, [("lock", 1500, None), ("unlock", None)])
        self.assertFalse(held.hello()["clock"]["per_card"])

    def test_nvidia_smi_locks_one_card_by_its_uuid_and_every_card_without(self):
        ran = []
        saved, server._run = server._run, lambda argv, timeout=60: ran.append(argv) or ""
        self.addCleanup(setattr, server, "_run", saved)
        smi = server.NvidiaSmi(SMI)
        smi.lock(1500, A)
        smi.unlock(A)
        smi.lock(1500)
        smi.unlock()
        self.assertEqual(ran, [[SMI, "-i", A, "-lgc", "1500,1500"], [SMI, "-i", A, "-rgc"], [SMI, "-lgc", "1500,1500"],
                               [SMI, "-rgc"]])


class ClockLock(AgentCase):
    def test_the_first_holder_locks_at_the_default_a_second_joins_and_the_last_one_out_unlocks(self):
        fake = self.agent()
        first = self.clock(holder="step one")
        self.assertEqual(self.line(first, TIMEOUT_S), 'ACQUIRED {"mhz": 1500, "ghz": 1.5}\n')
        second = self.clock("1500", holder="step two")
        self.assertEqual(self.line(second, TIMEOUT_S), 'ACQUIRED {"mhz": 1500, "ghz": 1.5}\n')
        self.assertEqual(fake.lines(), ["lock 1500"])
        #: another level waits for every holder of this one, told who they are
        other = self.clock("1400", holder="step three")
        self.assertIsNone(self.line(other, 1.0))
        self.release(first)
        self.assertEqual(fake.lines(), ["lock 1500"], "a holder leaving unlocked the clock under another")
        self.assertIsNone(self.line(other, 0.5))
        self.release(second)
        self.assertEqual(self.line(other, TIMEOUT_S), 'ACQUIRED {"mhz": 1400, "ghz": 1.4}\n')
        self.assertEqual(fake.lines(), ["lock 1500", "unlock", "lock 1400"])
        self.assertIn("step three waits for the clock at 1500 MHz, held by step one, step two", self.release(other))
        self.settle(lambda: fake.lines()[-1] == "unlock", f"the last one out did not unlock: {fake.lines()}")

    def test_a_holder_that_dies_holding_is_reset_at_once(self):
        fake = self.agent()
        dead = self.clock()
        self.assertEqual(self.line(dead, TIMEOUT_S)[:8], "ACQUIRED")
        dead.kill()
        self.settle(lambda: fake.lines() == ["lock 1500", "unlock"], f"a dead holder's clock stayed: {fake.lines()}")
        self.settle(lambda: not (fake.dir / server.CLOCK_MARK).exists(), "the mark stayed with nothing held")

    def test_an_agent_that_dies_holding_leaves_its_mark_and_the_next_resets_before_it_serves(self):
        fake = self.agent()
        holder = self.clock()
        self.assertEqual(self.line(holder, TIMEOUT_S)[:8], "ACQUIRED")
        fake.kill()
        self.assertTrue((fake.dir / server.CLOCK_MARK).exists())
        self.agent()
        self.assertEqual(fake.lines(), ["lock 1500", "unlock"])
        self.assertFalse((fake.dir / server.CLOCK_MARK).exists())

    def test_a_card_with_no_default_locks_only_at_an_asked_level(self):
        fake = self.agent(levels={})
        refused = self.clock()
        self.assertEqual(refused.wait(timeout=TIMEOUT_S), server.REFUSED)
        self.assertIn("no default for this card", refused.stderr.read())
        asked = self.clock("1200")
        self.assertEqual(self.line(asked, TIMEOUT_S), 'ACQUIRED {"mhz": 1200, "ghz": 1.2}\n')
        self.release(asked)
        self.settle(lambda: fake.lines() == ["lock 1200", "unlock"], str(fake.lines()))

    def test_a_lock_the_backend_refuses_fails_the_step_and_holds_nothing(self):
        fake = self.agent()
        Path(str(fake.calls) + ".refuse").touch()
        refused = self.clock()
        self.assertEqual(refused.wait(timeout=TIMEOUT_S), server.REFUSED)
        self.assertNotIn("ACQUIRED", refused.stdout.read())
        self.assertIn("stub refuses: lock 1500", refused.stderr.read())
        self.assertEqual(self.connect().call("status")["clock"], {"mhz": None, "holders": 0})

    def test_a_need_a_host_s_agent_can_never_grant_is_refused_at_once_as_a_routing_bug(self):
        """No clock backend: the step is refused before it runs, and holds nothing (no GPU, no quiet lock)."""
        self.agent(clock="none")
        refused = self.hold("--gpu", "exclusive", "--clock", "default")
        self.assertEqual(refused.wait(timeout=TIMEOUT_S), server.REFUSED)
        self.assertEqual(refused.stdout.read(), "")
        self.assertIn("ROUTING BUG", refused.stderr.read())
        status = self.connect().call("status")
        self.assertEqual((status["gpu"]["exclusive"], status["quiet"]["shared"]), (False, 0))
        #: a card it does not know, the same
        unknown = self.gpu("exclusive", "GPU-ffffffff-0")
        self.assertEqual(unknown.wait(timeout=TIMEOUT_S), server.REFUSED)


class MemoryLock(AgentCase):
    """A WORKER'S MEMORY (Blake, 2026-12-02: actions declare a memory need that the router places on and the worker
    enforces): every action's entrypoint holds its need -- its `EstimatedMemory`, else its slot's share -- of its
    worker's part of the machine's memory budget first, granted in order while it fits beside the holders, a need
    past the whole part refused at once."""

    POOL = "the desk's cpu worker"

    def memory(self, need: str, budget: int = 1000, pool: str | None = None, **kw) -> subprocess.Popen:
        return self.hold("--memory", need, "--memory-budget", str(budget), "--memory-slots", "4", "--memory-pool",
                         pool or self.POOL, **kw)

    def test_what_fits_runs_at_once_and_a_large_need_waits_holding_back_the_smaller_after_it(self):
        self.agent()
        big = self.memory("600MB", holder="op-big")
        self.assertEqual(self.line(big, TIMEOUT_S), "ACQUIRED\n")
        #: a step stating none: its slot's share, 250 MB of 1000
        share = self.memory("", holder="op-share")
        self.assertEqual(self.line(share, TIMEOUT_S), "ACQUIRED\n")
        status = self.connect().call("status")
        self.assertEqual(status["memory"][self.POOL], {"budget_mb": 1000, "held_mb": 850, "holders": 2, "waiting": 0})
        self.assertEqual(status["holders"][f"memory {self.POOL}"], ["op-big", "op-share"])
        large = self.memory("400MB", holder="op-large")
        self.assertIsNone(self.line(large, 1.0))
        #: 100 MB would fit beside the holders, but the larger request ahead of it is never starved
        small = self.memory("100MB", holder="op-small")
        self.assertIsNone(self.line(small, 1.0), "a smaller request walked past a waiting larger one")
        self.release(share)
        self.assertEqual(self.line(large, TIMEOUT_S), "ACQUIRED\n")
        self.assertIsNone(self.line(small, 0.5))
        self.release(big)
        self.assertEqual(self.line(small, TIMEOUT_S), "ACQUIRED\n")
        self.assertIn(f"op-large waits for 400 MB of {self.POOL}'s memory (850 of 1000 MB held), held by op-big, "
                      "op-share", self.release(large))
        self.release(small)
        self.settle(lambda: self.connect().call("status")["memory"] == {}, "the pool stayed after its last holder")

    def test_a_need_past_the_worker_s_whole_part_is_refused_at_once_and_holds_nothing(self):
        self.agent()
        for need, why in (("2GB", "it needs 2048 MB of memory (EstimatedMemory 2GB), more than this worker's"),
                          ("lots", "its memory need (EstimatedMemory) is a size")):
            refused = self.memory(need)
            self.assertEqual(refused.wait(timeout=TIMEOUT_S), server.REFUSED)
            self.assertEqual(refused.stdout.read(), "")
            err = refused.stderr.read()
            self.assertIn("ROUTING BUG", err)
            self.assertIn(why, err)
        status = self.connect().call("status")
        self.assertEqual((status["memory"], status["quiet"]["shared"]), ({}, 0))
        #: the agent refuses it too, whatever client asks
        reply = self.connect().request("memory_lock", pool=self.POOL, mb=2000, budget_mb=1000)
        self.assertFalse(reply["ok"])
        self.assertIn("more than the desk's cpu worker's whole budget", reply["error"])

    def test_each_worker_s_memory_is_its_own(self):
        self.agent()
        a = self.memory("800MB", pool="the desk's cpu worker")
        b = self.memory("800MB", pool="the desk's gpu0 worker")
        self.assertEqual(self.line(a, TIMEOUT_S), "ACQUIRED\n")
        self.assertEqual(self.line(b, TIMEOUT_S), "ACQUIRED\n")
        self.release(a)
        self.release(b)

    def test_a_memory_need_s_size_reads_as_the_router_s(self):
        """The entrypoint's reading of `EstimatedMemory` (this file imports nothing of fsla_devtools) is the router's
        (fsla_devtools.needs.memory_mb), and a desk worker's part is whole placer units."""
        from fsla_devtools import needs
        from fsla_devtools.graph import build_limit, placement

        for value in ("3400MB", "3400 mb", "8GB", "8GiB", "1.5G", "1048576", "1048577", "512K", "", None, "lots", "0",
                      "-3GB", 7 * 2**20):
            self.assertEqual(server.memory_mb(value), needs.memory_mb(value), value)
        self.assertEqual((needs.memory_mb("3400MB"), needs.memory_mb("8GB"), needs.memory_mb("1048577")),
                         (3400, 8192, 2))
        self.assertEqual(server._MEMORY_UNITS, needs._UNITS)
        self.assertEqual(placement.MEMORY_UNIT_MB, build_limit.UNIT_MB)


class RuleAndCheck(AgentCase):
    def test_the_sudoers_rule_names_the_installed_copy_alone_and_its_install_is_checked_by_visudo(self):
        self.assertEqual(agent.rule("blake"), f"blake ALL=(root) NOPASSWD: {agent.INSTALLED}")
        text = agent.install_text("blake")
        self.assertIn(f"sudo install -o root -g root -m 0755 {agent.server_file()} {agent.INSTALLED}\n", text)
        self.assertIn(f"sudo visudo -cf {agent.SUDOERS}.new", text)
        self.assertNotIn("nvidia-smi", text)

    def test_the_machine_check_reports_the_running_agent_and_its_offers(self):
        fake = self.agent()
        env = self.env({"devices": [{"name": fake_agent.CARD, "uuid": "GPU-0", "driver": "1", "compute_cap": "8.6",
                                     "memory_mib": 1}]})
        done = subprocess.run([sys.executable, "-c", "from fsla_devtools import agent\n"
                               "for ok, what, fix in agent.checks(): print(ok, what)\n"], env=env, capture_output=True,
                              text=True, timeout=60)
        self.assertIn(f"True host agent at {fake.dir / server.SOCKET}: pid {fake.proc.pid}, protocol 2, {WHO}, offers "
                      "gpu_lock (2 shared a card, 0 card(s)), quiet_lock, lock_clock (stub, NVIDIA GeForce RTX 3080 Ti, "
                      "default 1500 MHz)",
                      done.stdout, done.stderr)
        #: a machine with no device (CI) runs one too: its quiet lock is every build's
        done = subprocess.run([sys.executable, "-c", "from fsla_devtools import agent\n"
                               "for ok, what, fix in agent.checks(): print(ok, what)\n"], env=self.env(),
                              capture_output=True, text=True, timeout=60)
        self.assertIn(f"True host agent at {fake.dir / server.SOCKET}: pid {fake.proc.pid}", done.stdout, done.stderr)


class Lifetime(AgentCase):
    def test_the_agent_exits_after_its_idle_bound_and_stays_while_a_connection_is_open(self):
        fake = self.agent(idle=1)
        conn = agent.connect(fake.dir / server.SOCKET)
        time.sleep(2.5)
        self.assertIsNone(fake.proc.poll(), "the agent idled out under an open connection")
        conn.close()
        fake.proc.wait(timeout=TIMEOUT_S)
        self.assertFalse((fake.dir / server.SOCKET).exists())

    def test_a_retirement_is_refused_while_something_is_held(self):
        fake = self.agent()
        holder = self.connect()
        holder.call("gpu_lock", mode="shared")
        reply = self.connect().request("retire")
        self.assertFalse(reply["ok"])
        holder.call("gpu_unlock")
        self.assertTrue(self.connect().request("retire")["ok"])
        fake.proc.wait(timeout=TIMEOUT_S)

    def test_ensure_starts_an_agent_where_none_answers(self):
        env = self.env({"agent_idle_secs": 1})
        done = subprocess.run([sys.executable, "-c", "from fsla_devtools import agent\n"
                               "c = agent.ensure()\nprint(c.hello['root'], c.offers()[0])\nc.close()\n"],
                              env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(done.stdout.strip(), f"{ROOT} gpu_lock", done.stderr)
        #: its idle bound from the config: it exits on its own
        self.settle(lambda: not (self.root / "agent" / server.SOCKET).exists(), "the started agent did not idle out")


if __name__ == "__main__":
    unittest.main()
