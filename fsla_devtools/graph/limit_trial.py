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

`start`: THE ROUTER'S START UNDER A LOAD THAT FILLS MEMORY (the 2026-11-30 OOM), on a SPARE port (never the live
router's) and a store of its own: NativeLink, the router's pinned release, on one filesystem store of `--files` small
files (the router's tiers hold ~132,000), its start timed by the router's own `StartWatch` while a load of the trial's
own fills a parent cgroup that stands for the machine (a delegated scope in the build's slice: `--high-mb` its
MemoryHigh, 256 MB more its MemoryMax, `--swap-mb` its swap). Each arm: a warm start and stop (the store's metadata
cached, as after the router's last run; each run in a leaf of its own, removed after, as the router's scope is at an
idle stop), the load for `--load-secs`, then the start that is measured, the load still running. The arms: "before"
(the load beside the router, nothing protected: the machine as it was), "after" (the load in a build cgroup whose
MemoryHigh is the parent's less `--reserve-mb`, MemoryMax 256 MB above, and the router's cgroup and its run's
MemoryLow `--low-mb`), "low only" (the load unbounded beside the router's MemoryLow: a load outside the build's
slice), "swap cap" ("after" with the load's swap capped at `--load-swap-mb`, the builds' MemorySwapMax). The
parent is the reclaim's root, so its children's MemoryLow holds there without one on the machine's own ancestors;
against a reclaim across the whole machine it holds only with `--slice fsla-router.slice` (the parent holding
`--low-mb` itself, in the router's protected slice). One JSON document on stdout, a line an arm on stderr; refused
on the live router's port, or where the machine lacks the room (`MemAvailable`, `SwapFree`).
"""
from __future__ import annotations

import argparse
import contextlib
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


#: the trial's load: `mb` MB of its own memory, every page written again each pass (a compile's working set), until killed
LOAD = ("import sys, time\nmb = int(sys.argv[1])\nbuf = bytearray(mb * 1024 * 1024)\nn = len(buf[::4096])\n"
        "while True:\n    buf[::4096] = b'\\x01' * n\n    time.sleep(0.05)\n")
#: set in the trial's own process inside its delegated scope
INSIDE = "FSLA_LIMIT_TRIAL_INSIDE"
#: each arm: whether the router's cgroup and its runs hold `--low-mb`, whether the load's holds the parent's less
#: `--reserve-mb` as its MemoryHigh, and whether its swap is capped at `--load-swap-mb` (the builds' swap cap)
ARMS = {"before": (False, False, False), "after": (True, True, False), "low only": (True, False, False),
        "swap cap": (True, True, True)}
#: the trial's store, filled inside the trial (in a leaf of the router's, removed after), so its metadata is charged
#: there, as a router's own writes and scans charge it: `files` entries of the store's naming
#: (`d2/<sha256>-<size>-<generation>`), 64 bytes each
FILL = ("import hashlib, os, sys\nd2 = os.path.join(sys.argv[1], 'cas', 'd2')\nos.makedirs(d2)\n"
        "for i in range(int(sys.argv[2])):\n"
        "    with open(os.path.join(d2, hashlib.sha256(str(i).encode()).hexdigest() + '-64-0'), 'wb') as f:\n"
        "        f.write(b'x' * 64)\n")


def _trial_config(store: Path, port: int) -> dict:
    """The trial's NativeLink: one CAS on the filesystem (the router's tiers' kind), the health service it waits on."""
    return {"stores": [{"name": "CAS", "filesystem": {"content_path": str(store / "cas"), "temp_path": str(store / "tmp"),
                                                      "eviction_policy": {"max_bytes": 100 * 2**30}}}],
            "servers": [{"name": "trial", "listener": {"http": {"socket_address": f"127.0.0.1:{port}"}},
                         "services": {"cas": [{"instance_name": "", "cas_store": "CAS"}],
                                      "capabilities": [{"instance_name": ""}], "health": {}}}]}


class _Tree:
    """The trial's cgroups in its delegated scope: `harness` (this process), `load`, `router` (each run a leaf of it)."""

    def __init__(self):
        here = Path("/proc/self/cgroup").read_text().splitlines()[0].split("::", 1)[1]
        self.top = Path("/sys/fs/cgroup") / here.lstrip("/")
        (self.top / "harness").mkdir(exist_ok=True)
        (self.top / "harness" / "cgroup.procs").write_text(str(os.getpid()))
        (self.top / "cgroup.subtree_control").write_text("+memory")
        for name in ("load", "router"):
            (self.top / name).mkdir(exist_ok=True)
        (self.top / "router" / "cgroup.subtree_control").write_text("+memory")

    def set(self, name: str, **limits: str) -> None:
        for k, v in limits.items():
            (self.top / name / f"memory.{k}").write_text(v)

    def read(self, name: str, what: str) -> str:
        return (self.top / name / what).read_text().strip()

    def counts(self, name: str, what: str) -> dict[str, int]:
        return {k: int(v) for k, v in (line.split() for line in self.read(name, what).splitlines())}

    def spawn(self, name: str, cmd: list[str], **kw) -> subprocess.Popen:
        procs = self.top / name / "cgroup.procs"
        return subprocess.Popen(cmd, preexec_fn=lambda: procs.write_text(str(os.getpid())), **kw)


def _end(proc: subprocess.Popen) -> None:
    """A process of the trial's own ended by its PID."""
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


def _one_start(tree: _Tree, run: str, low: str, binary: str, config: Path, a) -> dict:
    """One NativeLink start in the router's leaf `run`: its seconds, the router's StartWatch line, the router's memory."""
    from fsla_devtools.graph import router

    leaf = tree.top / "router" / run
    leaf.mkdir()
    tree.set(f"router/{run}", low=low)
    began = time.monotonic()
    with open(config.parent / f"{run}.log", "w") as log:
        proc = tree.spawn(f"router/{run}", [binary, str(config)], stdin=subprocess.DEVNULL, stdout=log,
                          stderr=subprocess.STDOUT, env={"PATH": os.environ.get("PATH", ""), "RUST_LOG": "warn"})
    try:
        watch = router.StartWatch(proc.pid, cap=a.cap_secs)
        why = None
        while not router.healthy(a.port, timeout=1.0):
            why = watch.stalled() or (f"NativeLink exited {proc.returncode}" if proc.poll() is not None else None)
            if why:
                break
            time.sleep(0.2)
        secs = time.monotonic() - began
        rss = 0
        with contextlib.suppress(OSError, StopIteration):
            rss = next(int(x.split()[1]) for x in Path(f"/proc/{proc.pid}/status").read_text().splitlines()
                       if x.startswith("VmRSS:")) // 1024
        st = tree.counts("router", "memory.stat")
        out = {"run": run, "ready": why is None, "seconds": round(secs, 2),
               "start_watch": f"router: NativeLink ready ({watch.said()})" if why is None else f"refused: {why}",
               "nativelink_rss_mb": rss, "router_cgroup_mb": int(tree.read("router", "memory.current")) // 2**20,
               **{f"router_{k}_mb": st.get(k, 0) // 2**20 for k in ("anon", "file", "slab_reclaimable")}}
    finally:
        _end(proc)
    for _ in range(100):
        try:
            leaf.rmdir()
            break
        except OSError:
            time.sleep(0.1)
    return out


def _start_arm(tree: _Tree, name: str, a, binary: str, config: Path) -> dict:
    protect, bound, capped = ARMS[name]
    low = str(a.low_mb * 2**20) if protect else "0"
    high = (a.high_mb - a.reserve_mb) * 2**20
    tree.set("router", low=low)
    tree.set("load", high=str(high) if bound else "max", max=str(high + 256 * 2**20) if bound else "max")
    (tree.top / "load" / "memory.swap.max").write_text(str(a.load_swap_mb * 2**20) if capped else "max")
    tag = name.replace(" ", "-")
    warm = _one_start(tree, f"{tag}-warm", low, binary, config, a)
    before = tree.counts("", "memory.events")
    load = tree.spawn("load", [sys.executable, "-c", LOAD, str(a.high_mb + a.over_mb)], stdin=subprocess.DEVNULL)
    try:
        time.sleep(a.load_secs)
        parent_mb = int(tree.read("", "memory.current")) // 2**20
        load_mb = int(tree.read("load", "memory.current")) // 2**20
        measured = _one_start(tree, f"{tag}-measured", low, binary, config, a)
        alive = load.poll() is None
    finally:
        _end(load)
    after = tree.counts("", "memory.events")
    load_events = tree.counts("load", "memory.events")
    return {"arm": name, "router_low_mb": a.low_mb if protect else 0, "load_swap_max_mb": a.load_swap_mb if capped else None,
            "load_events": load_events,
            "load_high_mb": high // 2**20 if bound else None, "load_asks_mb": a.high_mb + a.over_mb,
            "parent_mb_under_load": parent_mb, "load_mb_under_load": load_mb, "load_lived": alive,
            "warm": warm, "measured": measured, "parent_events": {k: after[k] - before.get(k, 0) for k in after}}


def start(a) -> int:
    from fsla_devtools import pinned
    from fsla_devtools.graph import router

    if a.port == router.settings().get("port"):
        raise SystemExit(f"start: refused -- port {a.port} is the live router's: give the trial a spare one")
    if not os.environ.get(INSIDE):
        info = {k: int(v.split()[0]) // 1024 for k, v in
                (line.split(":", 1) for line in Path("/proc/meminfo").read_text().splitlines())}
        need = a.high_mb + a.over_mb + 2048
        if info["MemAvailable"] < need or info["SwapFree"] < a.swap_mb + 1024:
            raise SystemExit(f"start: refused -- the machine lacks the room (MemAvailable {info['MemAvailable']} MB, "
                             f"needs {need}; SwapFree {info['SwapFree']} MB, needs {a.swap_mb + 1024})")
        if router.listener(a.port) is not None:
            raise SystemExit(f"start: refused -- port {a.port} is held by {router._holder(router.listener(a.port))}")
        cmd = ["systemd-run", "--user", "--scope", "--quiet", "--collect", f"--slice={a.slice}",
               "--property=Delegate=yes", f"--property=MemoryLow={a.low_mb}M", f"--property=MemoryHigh={a.high_mb}M",
               f"--property=MemoryMax={a.high_mb + 256}M", f"--property=MemorySwapMax={a.swap_mb}M", "--",
               sys.executable, "-m", "fsla_devtools.graph.limit_trial", *sys.argv[1:]]
        return subprocess.run(cmd, env={**os.environ, INSIDE: "1"}).returncode
    tree = _Tree()
    binary = str(pinned.installed(router.PIN))
    #: a store of this trial's own, never one an earlier trial filled (its metadata is charged outside this one)
    store = a.store / f"trial-{os.getpid()}"
    store.mkdir(parents=True)
    try:
        return _start_inside(tree, a, binary, store)
    finally:
        shutil.rmtree(store, ignore_errors=True)


def _start_inside(tree: _Tree, a, binary: str, store: Path) -> int:
    began = time.monotonic()
    (tree.top / "router" / "fill").mkdir()
    filled = tree.spawn("router/fill", [sys.executable, "-c", FILL, str(store), str(a.files)]).wait()
    (tree.top / "router" / "fill").rmdir()
    if filled:
        raise SystemExit(f"start: the store's fill failed (exit {filled})")
    print(f"start: {store} filled with {a.files} files in {time.monotonic() - began:.0f} s", file=sys.stderr,
          flush=True)
    config = store / "trial.json"
    config.write_text(json.dumps(_trial_config(store, a.port)))
    doc = {k: getattr(a, k) for k in ("files", "high_mb", "over_mb", "swap_mb", "reserve_mb", "low_mb", "load_secs",
                                      "port")}
    doc.update(nativelink=binary, arms=[])
    for name in a.arms:
        row = _start_arm(tree, name, a, binary, config)
        doc["arms"].append(row)
        m = row["measured"]
        print(f"{name}: warm {row['warm']['seconds']} s; under load {m['seconds']} s -- {m['start_watch']}; router "
              f"cgroup {m['router_cgroup_mb']} MB (slab {m['router_slab_reclaimable_mb']}, file {m['router_file_mb']}), "
              f"load {row['load_mb_under_load']} MB of parent {row['parent_mb_under_load']} MB, events "
              f"{row['parent_events']}", file=sys.stderr, flush=True)
    print(json.dumps(doc, indent=1))
    return 0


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
    s = sub.add_parser("start")
    s.add_argument("--port", type=int, required=True, help="a spare port, never the live router's")
    s.add_argument("--store", type=Path, required=True, help="the trial's own store directory")
    s.add_argument("--files", type=int, default=128000)
    s.add_argument("--high-mb", type=int, default=3072, help="the parent's MemoryHigh: the trial's machine")
    s.add_argument("--over-mb", type=int, default=512, help="how far past it the load reaches")
    s.add_argument("--swap-mb", type=int, default=1536)
    s.add_argument("--reserve-mb", type=int, default=1024, help="what the build cgroup leaves (the \"after\" arm)")
    s.add_argument("--low-mb", type=int, default=768, help="the router's MemoryLow (\"after\" and \"low only\")")
    s.add_argument("--slice", default=bl.SLICE, choices=[bl.SLICE, bl.ROUTER_SLICE],
                   help="where the parent runs: the router's slice gives the trial's router the machine's protection "
                        "against a reclaim across the machine, the build's slice none")
    s.add_argument("--load-swap-mb", type=int, default=512, help="the load's swap cap (the \"swap cap\" arm)")
    s.add_argument("--load-secs", type=float, default=30)
    s.add_argument("--cap-secs", type=float, default=600)
    s.add_argument("--arms", nargs="+", default=list(ARMS), choices=list(ARMS))
    a = ap.parse_args(argv)
    a.args = extra
    return {"place": place, "overload": overload, "compare": compare, "start": start}[a.what](a)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
