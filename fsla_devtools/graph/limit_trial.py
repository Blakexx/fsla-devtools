"""THE BUILD LIMIT'S TRIAL ON A LIVE MACHINE (`fsla_devtools.graph.build_limit` under "machine"), what its unit tests
cannot hold without systemd; run by hand on a quiet machine, after the slice is set up (`bazel run //:dev_slice`):

    python3 -m fsla_devtools.graph.limit_trial place --config DIR W1 W2 [-- BUILD ARGS]
    python3 -m fsla_devtools.graph.limit_trial overload [--high-mb 3072 --max-mb 4096]
    python3 -m fsla_devtools.graph.limit_trial compare --before-config DIR --before W1 W2 --after-config DIR \\
        --after W3 W4 [--target //:library] [-- BUILD ARGS]

`place`: the checkouts build at once, through their front doors under the config `DIR`, and every second each one's
Bazel server is read where it runs: green when every server ran in its own scope of the slice the whole time.

`overload`: a process of the trial's own inside the slice, never a build -- first to between MemoryHigh and MemoryMax,
which must be throttled (the slice's `memory.events` `high` rises) and live (`oom_kill` unchanged); then past MemoryMax
with no swap of its own and the throttle lifted (a process that cannot swap is throttled past MemoryHigh without end),
which must be killed. Refused while a Bazel server runs
in the slice; `--high-mb`/`--max-mb` set smaller limits for the trial alone (reverted after), where the machine's other
processes would not leave a hog of the slice's own size room.

`compare`: the same cold builds (fetched and analysed first, untimed; then `bazel clean`, each on an empty disk cache of
its own) of `--target` in N checkouts at once, under one config and then the other -- the slot pool's (a commit before
the build limit) and the slice's: each checkout's wall time from its launch (the slot pool's queue before Bazel starts
included), Bazel's own elapsed time, the wait between them, and the machine's peak memory in use (MemTotal -
MemAvailable, sampled every half second), with the slice's `memory.peak` and `memory.events` under the slice. One JSON
document on stdout, a table on stderr.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from fsla_devtools.graph import build_limit as bl

ELAPSED = re.compile(r"INFO: Elapsed time: ([0-9.]+)s")


def _group() -> Path:
    return Path("/sys/fs/cgroup") / bl.slice_cgroup().lstrip("/")


def _events() -> dict[str, int]:
    text = (_group() / "memory.events").read_text()
    return {k: int(v) for k, v in (line.split() for line in text.splitlines())}


def _in_use_mb() -> int:
    info = dict(line.split(":", 1) for line in Path("/proc/meminfo").read_text().splitlines())
    return (int(info["MemTotal"].split()[0]) - int(info["MemAvailable"].split()[0])) // 1024


class Sampler(threading.Thread):
    """The machine's memory in use and each checkout's server cgroup, every `period` s until stopped."""

    def __init__(self, checkouts: list[Path], period: float = 0.5):
        super().__init__(daemon=True)
        self.checkouts, self.period, self.done = checkouts, period, threading.Event()
        self.peak_mb, self.placements = 0, {str(c.resolve()): set() for c in checkouts}

    def run(self):
        while not self.done.is_set():
            self.peak_mb = max(self.peak_mb, _in_use_mb())
            for s in bl.servers():
                key = str(s.workspace.resolve())
                if key in self.placements:
                    self.placements[key].add(s.cgroup)
            self.done.wait(self.period)


def _env(config: Path) -> dict:
    return {**os.environ, "FSLA_DEV_CONFIG": str(config)}


def _builds(config: Path, checkouts: list[Path], args: list[str], cold: bool = False) -> list[dict]:
    """Each checkout's build at once: its launch-to-end wall time, Bazel's elapsed time and its exit. `cold`: each on an
    empty disk cache of its own, deleted after, and no remote cache (a machine's rc may name one): under Bazel 9.3.1
    neither `--disk_cache=` nor `--noremote_accept_cached` refuses the disk cache's hits."""
    procs, caches = [], []
    for c in checkouts:
        own = []
        if cold:
            caches.append(tempfile.mkdtemp(prefix="limit-trial-"))
            own = [f"--disk_cache={caches[-1]}", "--remote_cache="]
        procs.append((c, time.monotonic(), subprocess.Popen(["bazel", "build", *own, *args], cwd=c, env=_env(config),
                                                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)))
    #: each build's output read and its end stamped by a thread of its own: read one after another, a build that ended
    #: first would be stamped when the one before it in the list did
    ended: dict[int, tuple[str, float]] = {}

    def finish(i: int, p: subprocess.Popen) -> None:
        out, _ = p.communicate()
        ended[i] = (out, time.monotonic())

    readers = [threading.Thread(target=finish, args=(i, p)) for i, (_, _, p) in enumerate(procs)]
    for r in readers:
        r.start()
    for r in readers:
        r.join()
    rows = []
    for i, (c, start, p) in enumerate(procs):
        out, end = ended[i]
        wall = end - start
        found = ELAPSED.findall(out)
        elapsed = float(found[-1]) if found else None
        rows.append({"checkout": str(c), "rc": p.returncode, "wall_s": round(wall, 1), "bazel_elapsed_s": elapsed,
                     "wait_s": round(wall - elapsed, 1) if elapsed is not None else None,
                     "tail": out.strip().splitlines()[-3:]})
    for cache in caches:
        shutil.rmtree(cache, ignore_errors=True)
    return rows


def place(a) -> int:
    sampler = Sampler(a.checkouts, period=1.0)
    sampler.start()
    rows = _builds(a.config, a.checkouts, a.args or ["//:library"])
    sampler.done.set()
    sampler.join()
    for c in a.checkouts:
        subprocess.run(["bazel", "clean", "--expunge"], cwd=c, env=_env(a.config), capture_output=True)
    ok = all(r["rc"] == 0 for r in rows)
    for c in a.checkouts:
        seen = sampler.placements[str(c.resolve())]
        want = bl.server_cgroup(c)
        good = seen == {want}
        ok = ok and good
        print(f"{'ok ' if good else 'RED'}  {c}: its server ran in {sorted(seen) or 'nothing seen'} (want {want})")
    print(json.dumps({"builds": rows, "peak_in_use_mb": sampler.peak_mb}, indent=1))
    return 0 if ok else 1


#: a process that holds `mb` of touched memory, a chunk at a time, then holds it for `hold` s
HOG = ("import sys, time\nmb, hold = int(sys.argv[1]), float(sys.argv[2])\nchunks = []\n"
       "for _ in range(mb // 64):\n    chunks.append(bytearray(64 * 1024 * 1024))\n"
       "time.sleep(hold)\nprint('held', mb, flush=True)\n")


def _set(*properties: str) -> None:
    subprocess.run(["systemctl", "--user", "set-property", "--runtime", bl.SLICE, *properties], capture_output=True,
                   check=True)


def _hog(mb: int, *properties: str) -> subprocess.CompletedProcess:
    cmd = ["systemd-run", "--user", "--scope", "--quiet", "--collect", f"--slice={bl.SLICE}",
           *(f"--property={p}" for p in properties), "--", sys.executable, "-c", HOG, str(mb), "3"]
    return subprocess.run(cmd, capture_output=True, text=True, timeout=600)


def overload(a) -> int:
    inside = [s for s in bl.servers() if s.cgroup.startswith(bl.slice_cgroup())]
    if inside:
        raise SystemExit(f"overload: refused -- {len(inside)} Bazel server(s) run in {bl.SLICE} "
                         f"({[str(s.workspace) for s in inside]}), whose memory a hog would take: `bazel shutdown` them")
    limits = [(_group() / name).read_text().strip() for name in ("memory.high", "memory.max")]
    if not all(v.isdigit() for v in limits):
        raise SystemExit(f"overload: refused -- {bl.SLICE} holds no memory limits ({limits}): bazel run //:dev_slice")
    #: the slice's own limits, or smaller ones set for the trial alone (`--runtime`, reverted after): the machine's other
    #: processes hold memory beside the slice, so a hog sized to the machine's limits would press the whole machine
    if a.high_mb:
        _set(f"MemoryHigh={a.high_mb}M", f"MemoryMax={a.max_mb}M")
    high, top = (int((_group() / n).read_text()) // 2**20 for n in ("memory.high", "memory.max"))
    try:
        before = _events()
        throttled = _hog((high + top) // 2)
        mid = _events()
        #: past MemoryHigh a process that cannot swap is throttled without end, never reaching MemoryMax (measured: a
        #: 5 GB hog under a 3 GB MemoryHigh still stalled after 15 minutes), so the kill is shown with the throttle lifted
        _set("MemoryHigh=infinity")
        killed = _hog(top + 1024, "MemorySwapMax=0")
        after = _events()
    finally:
        subprocess.run(["systemctl", "--user", "revert", bl.SLICE], capture_output=True, check=True)
        back = ", ".join(f"{n} {(_group() / n).read_text().strip()}" for n in ("memory.high", "memory.max"))
        print(f"{bl.SLICE}: its unit's limits back ({back})")
    rows = [
        (throttled.returncode == 0, f"a hog of {(high + top) // 2} MB (between MemoryHigh {high} and MemoryMax {top}) "
         f"lived: exit {throttled.returncode}"),
        (mid["high"] > before["high"], f"it was throttled: memory.events high {before['high']} -> {mid['high']}"),
        (mid["oom_kill"] == before["oom_kill"], f"nothing was killed: oom_kill {before['oom_kill']} -> {mid['oom_kill']}"),
        (killed.returncode != 0, f"a hog of {top + 1024} MB with no swap of its own was stopped: exit {killed.returncode}"),
        (after["oom_kill"] > mid["oom_kill"],
         f"killed only past MemoryMax: oom_kill {mid['oom_kill']} -> {after['oom_kill']}, max {mid.get('max')} -> "
         f"{after.get('max')}"),
    ]
    for ok, what in rows:
        print(f"{'ok ' if ok else 'RED'}  {what}")
    return 0 if all(ok for ok, _ in rows) else 1


def _arm(name: str, config: Path, checkouts: list[Path], args: list[str], slice_: bool) -> dict:
    #: every checkout's repositories fetched and its graph analysed first, one at a time and untimed, then its outputs
    #: cleaned (`bazel clean` keeps the fetched repositories): the timed builds are the compiles alone
    for c in checkouts:
        subprocess.run(["bazel", "build", "--nobuild", *args], cwd=c, env=_env(config), capture_output=True, check=True)
        subprocess.run(["bazel", "clean"], cwd=c, env=_env(config), capture_output=True, check=True)
    events = _events() if slice_ else None
    sampler = Sampler(checkouts)
    sampler.start()
    start = time.monotonic()
    rows = _builds(config, checkouts, args, cold=True)
    makespan = time.monotonic() - start
    sampler.done.set()
    sampler.join()
    doc = {"arm": name, "config": str(config), "makespan_s": round(makespan, 1), "peak_in_use_mb": sampler.peak_mb,
           "builds": rows, "placements": {k: sorted(v) for k, v in sampler.placements.items()}}
    if slice_:
        peak = _group() / "memory.peak"
        doc["slice_memory_peak_mb"] = int(peak.read_text()) // 2**20 if peak.exists() else None
        after = _events()
        doc["slice_memory_events"] = {k: after[k] - events.get(k, 0) for k in after}
    #: the arm's output bases go with it: a trial leaves the disk as it found it
    for c in checkouts:
        subprocess.run(["bazel", "clean", "--expunge"], cwd=c, env=_env(config), capture_output=True)
    return doc


def compare(a) -> int:
    args = [a.target, *a.args]
    doc = {"target": a.target, "args": a.args,
           "arms": [_arm("slot pool", a.before_config, a.before, args, False),
                    _arm("slice", a.after_config, a.after, args, True)]}
    print(json.dumps(doc, indent=1))
    for arm in doc["arms"]:
        print(f"{arm['arm']}: makespan {arm['makespan_s']} s, peak in use {arm['peak_in_use_mb']} MB"
              + (f", slice peak {arm.get('slice_memory_peak_mb')} MB, events {arm.get('slice_memory_events')}"
                 if "slice_memory_events" in arm else ""), file=sys.stderr)
        for r in arm["builds"]:
            print(f"  {Path(r['checkout']).name}: rc {r['rc']}, wall {r['wall_s']} s, bazel {r['bazel_elapsed_s']} s, "
                  f"wait {r['wait_s']} s", file=sys.stderr)
    return 0 if all(r["rc"] == 0 for arm in doc["arms"] for r in arm["builds"]) else 1


def main(argv: list[str]) -> int:
    extra = argv[argv.index("--") + 1:] if "--" in argv else []
    argv = argv[:argv.index("--")] if "--" in argv else argv
    ap = argparse.ArgumentParser(prog="python3 -m fsla_devtools.graph.limit_trial")
    sub = ap.add_subparsers(dest="what", required=True)
    p = sub.add_parser("place")
    p.add_argument("--config", type=Path, required=True)
    p.add_argument("checkouts", type=Path, nargs="+")
    o = sub.add_parser("overload")
    o.add_argument("--high-mb", type=int, help="the slice's MemoryHigh for the trial alone (with --max-mb)")
    o.add_argument("--max-mb", type=int, help="its MemoryMax for the trial alone")
    c = sub.add_parser("compare")
    c.add_argument("--before-config", type=Path, required=True)
    c.add_argument("--before", type=Path, nargs="+", required=True)
    c.add_argument("--after-config", type=Path, required=True)
    c.add_argument("--after", type=Path, nargs="+", required=True)
    c.add_argument("--target", default="//:library")
    a = ap.parse_args(argv)
    a.args = extra
    return {"place": place, "overload": overload, "compare": compare}[a.what](a)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
