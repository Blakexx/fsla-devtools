"""THE PROVIDER'S WARM-UP, run on the provider (fsla_devtools.graph.warmup ships it there with `rpm_root.py` beside it;
standard library only, any Python 3.8 on): every archive of a manifest fetched from its origin by its URLs, checked
against its sha256, unpacked, and each file stored by its content's digest in a NativeLink filesystem store, so a step's
inputs that come from those archives are on the provider before its worker asks the router for them.

    python3 -I warm_store.py CAS MAX_BYTES < manifest.json        # one JSON line: what it did

The manifest is `{"archives": [{"sha256", "urls": [...], "kind": "zip" | "tar" | "rpm"}]}`. CAS is the store's
`content_path`: a blob is the file `d2/<sha256>-<size>-<generation>` (NativeLink's layout; a warmed one is generation
0, which the store loads at its start like any of its own), so the warm-up runs before the worker starts. Beside it, in
CAS's parent: `warm/<archive sha256>.json`, each archive's marker (the blobs it gave), and `warm-tmp/`, the downloads and
blobs in flight.

IDEMPOTENT: an archive whose marker is there and every one of whose blobs the store still holds is skipped without a
fetch; a blob the store holds is never written again. BOUNDED: no archive is fetched once the store holds MAX_BYTES (its
bound, which its own eviction or its provider's sweep keeps); the warm-up adds to the store, the store's bound evicts.
A failed archive (no URL answered with its digest) is reported and the others go on: what it would have given comes
over the link as before.
"""
from __future__ import annotations

import hashlib
import json
import os
import stat
import sys
import tarfile
import threading
import time
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor

#: archives fetched and unpacked at once (their downloads, inflates and hashes release the interpreter's lock)
PARALLEL = 8
#: a download's tries a URL, and the seconds a read may stall
TRIES, TIMEOUT = 2, 120
CHUNK = 1 << 20


class Store:
    """The filesystem store's blobs by `<sha256>-<size>`, its bytes, and the warm-up's own folders beside it."""

    def __init__(self, cas: str, max_bytes: int):
        self.cas, self.max_bytes = cas, max_bytes
        self.d2 = os.path.join(cas, "d2")
        top = os.path.dirname(os.path.abspath(cas))
        self.marks, self.tmp = os.path.join(top, "warm"), os.path.join(top, "warm-tmp")
        for d in (self.d2, self.marks, self.tmp):
            os.makedirs(d, exist_ok=True)
        for name in os.listdir(self.tmp):
            os.remove(os.path.join(self.tmp, name))
        self.held: set[str] = set()
        self.bytes = 0
        for name in os.listdir(self.d2):
            key = name.rsplit("-", 1)[0]
            if key not in self.held:
                self.held.add(key)
                self.bytes += int(key.rsplit("-", 1)[1]) if key.count("-") == 1 else 0
        self.lock = threading.Lock()
        self.written = self.written_bytes = 0

    def temp(self, what: str) -> str:
        return os.path.join(self.tmp, f"{what}-{threading.get_ident()}-{time.monotonic_ns()}")

    def put(self, stream, size_hint: int | None = None) -> tuple[str, int]:
        """One file's bytes stored by their digest (`<sha256>`, size); a blob the store holds is not written again."""
        path, digest, size = self.temp("blob"), hashlib.sha256(), 0
        with open(path, "wb") as out:
            while True:
                chunk = stream.read(CHUNK)
                if not chunk:
                    break
                digest.update(chunk)
                out.write(chunk)
                size += len(chunk)
        key = f"{digest.hexdigest()}-{size}"
        with self.lock:
            if size == 0 or key in self.held:
                os.remove(path)
            else:
                os.replace(path, os.path.join(self.d2, f"{key}-0"))
                self.held.add(key)
                self.bytes += size
                self.written += 1
                self.written_bytes += size
        return digest.hexdigest(), size

    def marked(self, sha256: str) -> bool:
        """The archive's marker is there and the store holds every blob it names."""
        try:
            with open(os.path.join(self.marks, f"{sha256}.json")) as f:
                blobs = json.load(f)["blobs"]
        except (OSError, ValueError, KeyError):
            return False
        with self.lock:
            return all(f"{h}-{s}" in self.held for h, s in blobs if s)

    def mark(self, sha256: str, blobs: list) -> None:
        path = self.temp("mark")
        with open(path, "w") as f:
            json.dump({"blobs": sorted(set(map(tuple, blobs))), "at": round(time.time(), 1)}, f)
        os.replace(path, os.path.join(self.marks, f"{sha256}.json"))


def fetch(store: Store, archive: dict) -> tuple[str | None, int, str]:
    """The archive downloaded from the first of its URLs that gives its digest: (its path, bytes read, why not)."""
    why = "no URL"
    read = 0
    for url in archive["urls"]:
        for _ in range(TRIES):
            path, digest, size = store.temp("archive"), hashlib.sha256(), 0
            try:
                request = urllib.request.Request(url, headers={"User-Agent": "fsla-warm/1"})
                with urllib.request.urlopen(request, timeout=TIMEOUT) as reply, open(path, "wb") as out:
                    while True:
                        chunk = reply.read(CHUNK)
                        if not chunk:
                            break
                        digest.update(chunk)
                        out.write(chunk)
                        size += len(chunk)
            except (OSError, ValueError) as failed:
                why = f"{url}: {failed}"
                read += size
                if os.path.exists(path):
                    os.remove(path)
                continue
            read += size
            if digest.hexdigest() == archive["sha256"]:
                return path, read, ""
            why = f"{url}: sha256 {digest.hexdigest()}, the manifest's {archive['sha256']}"
            os.remove(path)
            break
    return None, read, why


def members(path: str, kind: str):
    """Each regular file of the archive as a readable stream (a link or a directory is no blob)."""
    if kind == "zip":
        with zipfile.ZipFile(path) as z:
            for info in z.infolist():
                mode = info.external_attr >> 16
                if info.is_dir() or (mode and stat.S_ISLNK(mode)):
                    continue
                with z.open(info) as f:
                    yield f
    elif kind == "tar":
        with tarfile.open(path, "r:*") as t:
            for m in t:
                if m.isfile():
                    f = t.extractfile(m)
                    if f is not None:
                        yield f
    elif kind == "rpm":
        import io

        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import rpm_root

        with open(path, "rb") as f:
            blob = f.read()
        for _name, mode, _ino, _nlink, data in rpm_root.entries(rpm_root.payload(blob)):
            if stat.S_ISREG(mode) and data:
                yield io.BytesIO(data)
    else:
        raise ValueError(f"an archive of kind {kind!r}: not one this warm-up unpacks (zip, tar, rpm)")


def warm(store: Store, archive: dict) -> dict:
    """One archive: skipped (marked, every blob held), refused (the store at its bound), or fetched and unpacked."""
    sha = archive["sha256"]
    if store.marked(sha):
        return {"sha256": sha, "done": "skipped"}
    with store.lock:
        full = store.bytes >= store.max_bytes
    if full:
        return {"sha256": sha, "done": "bound"}
    path, read, why = fetch(store, archive)
    if not path:
        return {"sha256": sha, "done": "failed", "why": why[-400:], "fetched": read}
    blobs = []
    try:
        for stream in members(path, archive["kind"]):
            blobs.append(store.put(stream))
    except Exception as failed:  # noqa: BLE001 -- an archive that does not unpack is reported; the others go on
        return {"sha256": sha, "done": "failed", "why": f"unpack: {failed!r}"[-400:], "fetched": read}
    finally:
        os.remove(path)
    store.mark(sha, blobs)
    return {"sha256": sha, "done": "fetched", "fetched": read, "files": len(blobs)}


def main(argv: list[str]) -> int:
    began = time.time()
    store = Store(argv[0], int(argv[1]))
    archives = json.load(sys.stdin)["archives"]
    held_before, bytes_before = len(store.held), store.bytes
    with ThreadPoolExecutor(PARALLEL) as pool:
        done = list(pool.map(lambda a: warm(store, a), archives))
    count = {k: sum(d["done"] == k for d in done) for k in ("skipped", "fetched", "failed", "bound")}
    print(json.dumps({
        "archives": len(archives), **count, "fetched_bytes": sum(d.get("fetched", 0) for d in done),
        "blobs_written": store.written, "bytes_written": store.written_bytes, "blobs_before": held_before,
        "bytes_before": bytes_before, "bytes_after": store.bytes, "max_bytes": store.max_bytes,
        "failures": [d for d in done if d["done"] == "failed"][:10], "secs": round(time.time() - began, 1)}))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
