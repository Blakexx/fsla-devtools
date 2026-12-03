"""THE CONTENTS CAP (2026-11-29): the front door trims the repo contents cache (`front_door.repo_contents_cache`)
least recently used first to under `front_door.repo_contents_max_gb` (20) before a build, beside
Bazel's own age bound (`--repo_contents_cache_gc_max_age`, `front_door.repo_contents_cache_gc_max_age`).

An entry is `contents/<predeclared inputs hash>/<uuid>/` (the extracted repository) with its `<uuid>.recorded_inputs`
beside it; Bazel touches the `.recorded_inputs` on every use, so its modification time is the entry's last use. Never
trimmed: an entry a live Bazel server's output base links to -- each live output base's `external/` symlinks name the
entries its repositories are extracted in, and a server is live when its `server/server.pid.txt` names a running
process. An entry a server does not link to is safe to delete: the next fetch that needs it extracts it again.

Cheap when nothing is due: a stamp's time is all a build reads, and the walk runs at most once an `EVERY`, under a lock
a second trimmer does not wait for. Null `front_door.repo_contents_max_gb` trims nothing.
"""
from __future__ import annotations

import contextlib
import fcntl
import os
import shutil
import stat
import sys
import time
from pathlib import Path

from fsla_devtools import config
from fsla_devtools.disk import worktrees

#: how often a build looks: one walk of the cache's tree
EVERY = 3600
GIB = 1024**3


def _bazel() -> Path:
    return Path(config.machine("machine.build_cache")) / "bazel"


def _running(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def live_bases(roots: list[Path]) -> list[Path]:
    """The output bases under `roots` whose server runs; a pid file that cannot be read counts as running."""
    found = []
    for root in roots:
        for base in sorted(root.iterdir()) if root.is_dir() else []:
            pid_file = base / "server" / "server.pid.txt"
            if not pid_file.exists():
                continue
            try:
                pid = int(pid_file.read_text().strip())
            except (OSError, ValueError):
                found.append(base)
                continue
            if _running(pid):
                found.append(base)
    return found


def in_use(contents: Path, bases: list[Path]) -> set[Path]:
    """The entries (`contents/<hash>/<uuid>`) the `external/` symlinks of `bases` point into."""
    root = os.path.realpath(contents)
    used = set()
    for base in bases:
        try:
            names = os.listdir(base / "external")
        except OSError:
            continue
        for name in names:
            try:
                target = os.readlink(base / "external" / name)
            except OSError:
                continue
            parts = Path(os.path.join(base / "external", target)).parts
            rootparts = Path(root).parts
            if parts[:len(rootparts)] == rootparts and len(parts) >= len(rootparts) + 2:
                used.add(Path(*parts[:len(rootparts) + 2]))
    return used


def disk_bytes(path: Path, seen: set[tuple[int, int]]) -> int:
    """The bytes `path` and everything under it holds on disk as `du --block-size=1` counts them: `st_blocks` x 512 of
    every inode (files, directories, symlinks; no link followed), each inode once across `seen` (a hardlink by its
    `(st_dev, st_ino)`), which this adds the inodes it counted to."""
    total = 0

    def count(p: str) -> None:
        nonlocal total
        try:
            st = os.lstat(p)
        except OSError:
            return
        key = (st.st_dev, st.st_ino)
        if key not in seen:
            seen.add(key)
            total += st.st_blocks * 512

    count(str(path))
    for here, dirs, files in os.walk(path):
        for name in (*dirs, *files):
            count(os.path.join(here, name))
    return total


def entries(contents: Path, seen: set[tuple[int, int]] | None = None) -> list[tuple[float, Path, int]]:
    """Every entry as (last use, its directory, bytes), least recently used first; its bytes are its directory tree's
    and its `.recorded_inputs`' own inodes (`disk_bytes`), an inode shared with an earlier entry counted there. The last
    use is the `.recorded_inputs`' time; an entry without one is a write in progress and is not listed."""
    seen = set() if seen is None else seen
    found = []
    for group in sorted(contents.glob("*")):
        if not group.is_dir():
            continue
        for entry in sorted(group.iterdir()):
            if not entry.is_dir() or entry.is_symlink():
                continue
            recorded = entry.with_name(entry.name + ".recorded_inputs")
            try:
                used = recorded.stat().st_mtime
            except OSError:
                continue
            found.append((used, entry, disk_bytes(entry, seen) + disk_bytes(recorded, seen)))
    return sorted(found)


def measure(contents: Path) -> tuple[list[tuple[float, Path, int]], int]:
    """The entries, and the bytes of the cache's inodes no entry holds (the root, the hash directories, a lock): the
    entries and that remainder add up to `du -s --block-size=1 contents`."""
    seen: set[tuple[int, int]] = set()
    listed = entries(contents, seen)
    return listed, disk_bytes(contents, seen)


def _remove(entry: Path) -> None:
    entry.with_name(entry.name + ".recorded_inputs").unlink(missing_ok=True)

    def writable(func, path, _exc):
        os.chmod(path, stat.S_IRWXU)
        func(path)
    shutil.rmtree(entry, onerror=writable)
    with contextlib.suppress(OSError):
        entry.parent.rmdir()


def trim(contents: Path, max_gb: float, bases: list[Path]) -> tuple[int, int, int]:
    """Delete the least recently used entries no live output base links to until the cache is under `max_gb`; returns
    (how many went, their bytes, the bytes left)."""
    listed, rest = measure(contents)
    total = rest + sum(size for _used, _entry, size in listed)
    cap = max_gb * GIB
    if total <= cap:
        return 0, 0, total
    used = in_use(contents, bases)
    count = freed = 0
    for _when, entry, size in listed:
        if total <= cap:
            break
        if Path(os.path.realpath(entry)) in used:
            continue
        _remove(entry)
        total -= size
        freed += size
        count += 1
    return count, freed, total


def trim_if_due(now: float | None = None) -> None:
    """The front door's cap: at most once an `EVERY`, under a lock nobody waits for, one line when it deleted any."""
    cap = config.machine("front_door.repo_contents_max_gb")
    bazel = _bazel()
    contents = config.repo_contents_cache()
    stamp = bazel / "contents-trimmed.stamp"
    now = time.time() if now is None else now
    if cap is None or not contents.is_dir():
        return
    if stamp.is_file() and stamp.stat().st_mtime > now - EVERY:
        return
    with open(bazel / ".contents-trim.lock", "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        if stamp.is_file() and stamp.stat().st_mtime > now - EVERY:
            return
        count, freed, left = trim(contents, cap, live_bases(worktrees.output_roots()))
        stamp.touch()
        os.utime(stamp, (now, now))
    if count:
        print(f"contents cap: {count} least recently used repositories deleted from {contents} ({freed / GIB:.2f} GiB, "
              f"{left / GIB:.2f} GiB left, cap {cap} GiB; each is extracted again when a fetch needs it)",
              file=sys.stderr)
