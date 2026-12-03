"""THE BAKE, run on the Modal warm-up's sandbox (fsla_devtools.graph.warmup ships it; standard library only): the blobs
of a manifest's archives -- which `warm_store.py` stored on the Volume -- copied onto the sandbox's own disk at
NativeLink's layout, each with its executable variant, so the sandbox's filesystem snapshot (the image a GPU sandbox
starts from) holds a worker's store whole and its first action links where it would have copied.

    python3 -I bake_store.py VOLUME_CAS LOCAL_CAS < manifest.json        # one JSON line: what it did

VOLUME_CAS and LOCAL_CAS are stores' `content_path`: a blob is the file `d2/<sha256>-<size>-<generation>`. The Volume's
markers (`warm/<archive sha256>.json`, in VOLUME_CAS's parent) name each archive's blobs. For each blob the Volume
holds: the file copied to LOCAL_CAS/d2 under its own name (NativeLink indexes it at the worker's start), and its
executable variant `LOCAL_CAS.exec/d2/<sha256>-<size>`, a copy of its bytes of mode 0o555, which is what NativeLink's
filesystem store writes for an executable input and keeps across a restart when its name is a digest, its length is
the size the name states, its mode is 0o555 and its blob is indexed (it drops any other: a stale variant never serves).
A blob the Volume lacks is counted missing (the worker asks for it over its tiers, as without the bake).
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import time
from concurrent.futures import ThreadPoolExecutor

PARALLEL = 16


def bake(volume_cas: str, local_cas: str, shas: list[str]) -> dict:
    began = time.time()
    marks = os.path.join(os.path.dirname(os.path.abspath(volume_cas)), "warm")
    d2 = os.path.join(volume_cas, "d2")
    on_volume = {}
    for name in os.listdir(d2) if os.path.isdir(d2) else []:
        on_volume.setdefault(name.rsplit("-", 1)[0], name)
    want, unmarked = {}, 0
    for sha in shas:
        try:
            with open(os.path.join(marks, f"{sha}.json")) as f:
                blobs = json.load(f)["blobs"]
        except (OSError, ValueError, KeyError):
            unmarked += 1
            continue
        for h, s in blobs:
            if s:
                want[f"{h}-{s}"] = int(s)
    out_d2 = os.path.join(local_cas, "d2")
    var_d2 = os.path.join(local_cas + ".exec", "d2")
    os.makedirs(out_d2, exist_ok=True)
    os.makedirs(var_d2, exist_ok=True)

    def one(key: str) -> int:
        name = on_volume.get(key)
        if name is None:
            return -1
        blob = os.path.join(out_d2, name)
        shutil.copyfile(os.path.join(d2, name), blob)
        if os.path.getsize(blob) != want[key]:
            os.remove(blob)
            return -1
        variant = os.path.join(var_d2, key)
        shutil.copyfile(blob, variant)
        os.chmod(variant, 0o555)
        os.chmod(blob, 0o444)
        return want[key]

    with ThreadPoolExecutor(PARALLEL) as pool:
        sizes = list(pool.map(one, sorted(want)))
    return {"baked": sum(s >= 0 for s in sizes), "bytes": sum(s for s in sizes if s >= 0),
            "missing": sum(s < 0 for s in sizes), "unmarked": unmarked, "secs": round(time.time() - began, 1)}


def main(argv: list[str]) -> int:
    shas = [a["sha256"] for a in json.load(sys.stdin)["archives"]]
    print(json.dumps({"bake": bake(argv[0], argv[1], shas)}))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
