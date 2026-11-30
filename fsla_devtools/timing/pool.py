"""A SESSION'S POOL: the entry workers of each bundle, started on first use, stopped when the session ends.

A bundle's worker is an interpreter, a directory, an import path and its PROCESS, `instance` (`0` to the session's
`processes_per_bundle` less one); every entry of the bundle shares each of them, so a session holds one device context
per bundle and process, whatever it times. A worker is started when it answers its first `ping`, the seconds that took
its `start_s` (the session's `start` share). A worker of an older bundle's fsla-devtools knows no `ping` and answers it
with an error, which is an answer all the same: a bundle runs the worker of its own pin.
"""
from __future__ import annotations

import contextlib
import json
import os
import selectors
import subprocess
import time

from ..process import stop_tree


class EntryWorker:
    def __init__(self, env: dict) -> None:
        self.env = env
        self.start_s = 0.0
        vars_ = {k: v for k, v in (("PYTHONPATH", env.get("pythonpath")),) if v}
        self.process = subprocess.Popen([env["python"], "-m", "fsla_devtools.timing.entry_worker"], cwd=env["cwd"],
                                        env={**os.environ, **vars_}, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        text=True, start_new_session=True)
        self.selector = selectors.DefaultSelector()
        self.selector.register(self.process.stdout, selectors.EVENT_READ)

    @property
    def alive(self) -> bool:
        return self.process.poll() is None

    def ask(self, request: dict, what: str, answered: bool = False) -> dict:
        """The worker's reply to `request`; its error reply raises, unless `answered` asks only that it answer."""
        try:
            self.process.stdin.write(json.dumps(request) + "\n")
            self.process.stdin.flush()
        except (BrokenPipeError, OSError) as ex:
            raise RuntimeError(f"{what}: the entry worker is gone (exit {self.process.poll()})") from ex
        self.selector.select()
        line = self.process.stdout.readline()
        if not line:
            raise RuntimeError(f"{what}: the entry worker exited (exit {self.process.wait()})")
        reply = json.loads(line)
        if "error" in reply and not answered:
            raise RuntimeError(f"{what}: {request['op']} failed:\n{reply['error']}")
        return reply

    def close(self) -> None:
        with contextlib.suppress(BrokenPipeError, ValueError, OSError):
            self.process.stdin.write(json.dumps({"op": "exit"}) + "\n")
            self.process.stdin.flush()
        try:
            self.process.wait(timeout=120)
        except subprocess.TimeoutExpired:
            stop_tree(self.process)
        self.selector.close()
        for pipe in (self.process.stdin, self.process.stdout):
            with contextlib.suppress(OSError):
                pipe.close()


class Pool:
    def __init__(self) -> None:
        self.workers: dict[tuple, EntryWorker] = {}

    def worker(self, env: dict) -> EntryWorker:
        key = (env["python"], env["cwd"], env.get("pythonpath") or "", env.get("instance", 0))
        worker = self.workers.get(key)
        if worker is None or not worker.alive:
            began = time.perf_counter()
            worker = self.workers[key] = EntryWorker(env)
            worker.ask({"op": "ping"}, "the entry worker's start", answered=True)
            worker.start_s = time.perf_counter() - began
        return worker

    def start_s(self) -> float:
        """The seconds every worker of the session took to start."""
        return sum(worker.start_s for worker in self.workers.values())

    def close(self) -> None:
        for worker in self.workers.values():
            worker.close()
        self.workers.clear()


__all__ = ["EntryWorker", "Pool"]
