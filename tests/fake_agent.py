"""A host agent for a test (fsla_devtools.agent.server): run from this checkout as the test's user, its clock backend the stub
(each lock and unlock a line in `calls`), its directory under a short path (a unix socket's path holds at most 107
bytes, and a test's temporary directory can be longer)."""
from __future__ import annotations

import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SERVER = ROOT / "fsla_devtools" / "agent" / "server.py"
CARD = "NVIDIA GeForce RTX 3080 Ti"
#: two fake cards of one machine, by uuid as nvidia-smi names them (the agent's lock is one a card)
CARD_A = "GPU-aaaaaaaa-0000-0000-0000-000000000001"
CARD_B = "GPU-bbbbbbbb-0000-0000-0000-000000000002"


def short_dir(case: unittest.TestCase) -> Path:
    """A fresh directory under /tmp, removed after the test."""
    where = Path(tempfile.mkdtemp(prefix="fa.", dir="/tmp"))
    case.addCleanup(lambda: subprocess.run(["rm", "-rf", str(where)], check=False))
    return where


#: the longest a stopped agent is given to exit: a hang guard, never a speed the test asserts
HANG_SECS = 300


class Agent:
    def __init__(self, case: unittest.TestCase, where: Path, *, slots: int = 2, levels: dict | None = None,
                 card: str | None = CARD, clock: str | None = None, idle: int = 0, uuids: tuple[str, ...] = ()):
        self.dir, self.calls = where / "agent", where / "calls"
        levels = {CARD: 1500} if levels is None else levels
        argv = [sys.executable, "-I", str(SERVER), "serve", "--dir", str(self.dir), "--gpu-slots", str(slots),
                "--clock", clock or f"stub:{self.calls}", "--idle-secs", str(idle),
                *(f"--level={k}={v}" for k, v in levels.items()), *(["--card", card] if card else []),
                *(f"--uuid={u}" for u in uuids)]
        with open(where / "agent.log", "a") as log:
            self.proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=log, stderr=log)
        case.addCleanup(self.stop)
        #: no clock on the start (a loaded CI runner took over 10 s, T270): ready, or the agent exited; a hung one is the
        #: test's own timeout
        while True:
            try:
                with socket.socket(socket.AF_UNIX) as s:
                    s.connect(str(self.dir / "agent.sock"))
                break
            except OSError:
                if self.proc.poll() is not None:
                    raise RuntimeError(f"the agent did not start: {(where / 'agent.log').read_text()}") from None
                time.sleep(0.02)

    def lines(self) -> list[str]:
        return self.calls.read_text().splitlines() if self.calls.exists() else []

    def stop(self) -> None:
        """SIGTERM ends the agent (its handler exits); the wait is no assertion of speed (T371: 10 s failed a gate at load
        average 38-144), only a guard against a hung agent, which is killed and then fails the test."""
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=HANG_SECS)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
                log = (self.dir.parent / "agent.log").read_text()
                raise RuntimeError(f"the agent ignored SIGTERM for {HANG_SECS} s: {log}") from None

    def kill(self) -> None:
        self.proc.kill()
        self.proc.wait()


def env_for(config_dir: Path) -> dict:
    """The environment of a child that reads `config_dir`, with no lock held above it."""
    from fsla_devtools import config

    env = {k: v for k, v in os.environ.items() if k not in ("FSLA_QUIET_HELD", "FSLA_GPU_LOCK_HELD")}
    env[config.POINTER] = str(config_dir)
    env["PYTHONPATH"] = str(ROOT)
    return env


def locks_agent(case: unittest.TestCase) -> str:
    """The directory of a host agent of the test's own, for the locks the code under test takes (its named file locks):
    started once a test, stopped after it, so no test takes a lock of the machine's agent."""
    found = getattr(case, "_locks_agent", None)
    if found is None:
        found = Agent(case, short_dir(case), clock="none")
        case._locks_agent = found
    return str(found.dir)
