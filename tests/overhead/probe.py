"""THE OVERHEAD PROBE'S PROGRAM (T404; tests/overhead/probe.bzl): a device action that does no kernel work -- a CUDA
context and one tiny launch in each of its worker processes -- over a synthetic bundle of a real session's size and file
count, stamping where its wall time goes on the box, so the overhead a real round or perf row pays outside its work is
measured alone.

    probe.py --t0 T --bundle DIR --out DIR [--workers N]   # the action (its launcher stamps T before Python starts)
    probe.py --child BUNDLE                                 # one worker process: Python, torch, CUDA, its bundle

Its record (`record.json` in OUT): the stamps on the box's wall clock -- `t0` (the launcher, before the interpreter),
`python` (the program's first line), `spawned`/`ready` per worker with each worker's own `python`, `torch` (imported),
`cuda` (the context made and one launch synchronized), `bundle` (its bundle's files read, its modules compiled) -- then
`written` (the record about to be written); the action directory's birth (`staged_from`: when the worker made it, before
its inputs were staged), the box's uptime and boot id (the first action after a boot), and the page cache before and
after. A worker's failure is recorded, never raised: the probe measures, it does not test.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time

T_PYTHON = time.time()


def _meminfo() -> dict:
    out = {}
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                key, _, rest = line.partition(":")
                if key in ("MemTotal", "MemFree", "Cached", "Buffers"):
                    out[key] = int(rest.split()[0]) * 1024
    except OSError:
        pass
    return out


def _read(path: str) -> str:
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return ""


def child(bundle: str) -> dict:
    """One worker: torch imported, a CUDA context and one launch, then every file of `bundle` read (its `.py` compiled)."""
    stamps = {"python": T_PYTHON}
    import torch

    stamps["torch"] = time.time()
    x = torch.ones(1024, device="cuda")
    (x + 1).sum().item()
    torch.cuda.synchronize()
    stamps["cuda"] = time.time()
    files = nbytes = 0
    for top, _dirs, names in os.walk(bundle):
        for name in sorted(names):
            path = os.path.join(top, name)
            with open(path, "rb") as f:
                data = f.read()
            if name.endswith(".py"):
                compile(data, path, "exec")
            files += 1
            nbytes += len(data)
    stamps["bundle"] = time.time()
    return {"stamps": stamps, "files": files, "bytes": nbytes, "device": torch.cuda.get_device_name(0),
            "torch": torch.__version__}


def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--child")
    p.add_argument("--t0", type=float)
    p.add_argument("--bundle")
    p.add_argument("--out")
    p.add_argument("--workers", type=int, default=4)
    p.add_argument("--birth", default="")
    a = p.parse_args(argv)
    if a.child:
        json.dump(child(a.child), sys.stdout)
        return 0
    record = {"t0": a.t0, "python": T_PYTHON, "cwd": os.getcwd(), "boot_id": _read("/proc/sys/kernel/random/boot_id"),
              "uptime_s": float((_read("/proc/uptime") or "0").split()[0]), "host": os.uname().nodename,
              "mem_before": _meminfo()}
    #: the action directory's birth (the launcher's `stat -c %W`, 0 where the filesystem keeps none): when the worker
    #: made it, before it staged the inputs into it
    births = [int(b) for b in a.birth.split()]
    for up, birth in zip((".", "..", "../.."), (births + [0] * 3)[:3], strict=True):
        record.setdefault("dirs", []).append({"path": os.path.realpath(up), "mtime": os.stat(up).st_mtime,
                                              "birth": birth or None})
    bundles = sorted(os.path.join(a.bundle, d) for d in os.listdir(a.bundle))
    me = os.path.abspath(__file__)
    procs = []
    for i in range(a.workers):
        spawned = time.time()
        procs.append((spawned, subprocess.Popen([sys.executable, "-I", me, "--child", bundles[i % len(bundles)]],
                                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)))
    record["workers"] = []
    for spawned, proc in procs:
        out, err = proc.communicate()
        w = {"spawned": spawned, "ready": time.time(), "exit": proc.returncode}
        try:
            w.update(json.loads(out))
        except ValueError:
            w["error"] = err[-2000:]
        record["workers"].append(w)
    record["mem_after"] = _meminfo()
    record["written"] = time.time()
    os.makedirs(a.out, exist_ok=True)
    with open(os.path.join(a.out, "record.json"), "w") as f:
        json.dump(record, f, indent=1)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
