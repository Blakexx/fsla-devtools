"""THE CACHE TIERS (Blake, 2026-11-29 "its cache our own (on the E: drive, with an SSD hot tier)"; 2026-12-02 "finish it
as designed"): the machine's caches sit on two tiers, and this module holds them to it.

- THE COLD TIER, the cache disk (`host.cold_cache`, the mount point of E:\\wsl\\fsla-cache.vhdx at /mnt/wsl/fslacache):
  Bazel's download cache and its extracted repositories (`host.repository_cache`, by default `<cold>/repository`, and its
  `contents/`: one copy) and the router's slowest local tier (NativeLink's store). Large, slower.
- THE WARM TIER, the fast disk (WSL's root), small and bounded by `host.warm_cache_max_gb` (20): Bazel's disk cache
  (`host.disk_cache_max_gb`), the desk worker's store (`host.router.desk.work_gb`) and the router's local tiers outside
  the cold disk. Each part evicts least recently used first under its own bound (NativeLink's filesystem store
  `max_bytes`, Bazel's `--experimental_disk_cache_gc_max_size`); the bounds' sum is held to the limit.

A MISSING COLD DISK IS REFUSED BY NAME (`require_cold`): E: that is not attached after a reboot leaves its mount point an
empty directory of the root filesystem, and Bazel would fill that silently; a build through the front door is refused
instead, saying how to attach it. THE MACHINE CHECK (`rows`, in `router.checks`, fsla's `bazel run //:check`) fails, naming
the path, where a cache that belongs on the cold disk stands on the fast one, where the warm bounds add up past the
limit, and where the warm tier's size on disk is past it (a tenth over is a write in flight: NativeLink evicts as it
inserts, Bazel collects once a server has idled).

Standard library only: the front door runs under the machine's `python3` before any environment exists. Docs:
docs/specs/machine/disk.md#the-cache-tiers.
"""
from __future__ import annotations

import os
import subprocess
from collections.abc import Callable
from pathlib import Path

from fsla_devtools import config

GIB = 1024**3
#: the share of the limit the warm tier's size on disk may pass before the check fails (writes in flight)
SLACK = 1.1


def cold() -> Path | None:
    """The cold cache disk's mount point, `host.cold_cache` (null: no cold tier)."""
    path = config.machine("host.cold_cache")
    return Path(path) if path else None


def attached(path: Path, ismount: Callable[[str], bool] = os.path.ismount) -> bool:
    """Whether the cold disk is mounted at `path`: a mount point of its own, not a directory of the root filesystem."""
    return ismount(str(path))


def missing(ismount: Callable[[str], bool] = os.path.ismount) -> str | None:
    """Why the cold tier is not there (None: it is, or the machine has none): the disk, by name, and the way to attach it."""
    path = cold()
    if path is None or attached(path, ismount):
        return None
    return (f"the cache disk is not attached: {path} (host.cold_cache, E:\\wsl\\fsla-cache.vhdx under WSL) is not a mount "
            f"point, and the caches that belong on it (Bazel's download cache, its extracted repositories, "
            f"NativeLink's store) are never written to the fast disk in its place. Attach it (WSL: "
            f"`wsl.exe --mount --vhd E:\\wsl\\fsla-cache.vhdx --bare` then mount its partition at {path}), "
            f"or set host.cold_cache to null for a machine with none")


def require_cold(ismount: Callable[[str], bool] = os.path.ismount) -> None:
    """Refuse (SystemExit) the command while the cold disk is not attached."""
    why = missing(ismount)
    if why:
        raise SystemExit(f"refusing: {why}")


def under(path: Path, root: Path) -> bool:
    path, root = Path(os.path.abspath(path)), Path(os.path.abspath(root))
    return path == root or root in path.parents


def du(path: Path) -> int:
    """A tree's size in bytes (`du -s --block-size=1`, what the disk holds); 0 where there is none."""
    if not path.exists():
        return 0
    out = subprocess.run(["du", "-s", "--block-size=1", str(path)], capture_output=True, text=True)
    try:
        return int(out.stdout.split()[0])
    except (IndexError, ValueError):
        return 0


def warm_parts(router: dict, state: Path) -> list[tuple[str, Path, float | None]]:
    """The warm tier's parts, each `(what, path, bound in GiB or None where unbounded)`: Bazel's disk cache, the desk
    worker's store (under the router's state, `state`) and every local router tier outside the cold disk."""
    bazel = Path(config.machine("host.build_cache")) / "bazel" / "disk"
    root = cold()
    parts: list[tuple[str, Path, float | None]] = [("Bazel's disk cache", bazel, config.machine("host.disk_cache_max_gb"))]
    if router["desk"].get("platforms"):
        parts.append(("the desk worker's store", state / "desk" / "workers", router["desk"]["work_gb"]))
    for t in router["cache"]:
        if "path" in t and not (root and under(Path(t["path"]), root)):
            parts.append((f"router tier {t['name']}", Path(t["path"]), t["size_gb"]))
    return parts


def rows(router: dict, state: Path, measure: Callable[[Path], int] = du,
         ismount: Callable[[str], bool] = os.path.ismount) -> list[tuple[bool, str, str]]:
    """The machine check's rows for the tiers (`(ok, what, fix)`); none on a machine with no cold tier."""
    root = cold()
    if root is None:
        return []
    out: list[tuple[bool, str, str]] = []
    why = missing(ismount)
    out.append((why is None, f"cold tier: the cache disk is mounted at {root}" if why is None else why,
                f"attach the cache disk at {root}"))
    if why:
        return out
    #: a cache that belongs on the cold disk, found on the fast one
    belong = [("Bazel's download cache", config.repository_cache()),
              ("Bazel's repo contents cache", config.repo_contents_cache())]
    local = [t for t in router["cache"] if "path" in t]
    if local:
        belong.append((f"router tier {local[-1]['name']} (the slowest local tier)", Path(local[-1]["path"])))
    for what, path in belong:
        ok = under(path, root)
        out.append((ok, f"{what} is on the cold disk: {path}" if ok else f"{what} stands on the fast disk, not under "
                    f"{root}: {path}", f"point it under {root}" if ok else f"move it under {root} (host.json)"))
    old = Path(config.machine("host.build_cache")) / "bazel" / "repository"
    for what, path in (("Bazel's download cache", old / "content_addressable"),
                       ("Bazel's repo contents cache", old / "contents")):
        if path.exists() and not under(path, root):
            out.append((False, f"a leftover of {what} stands on the fast disk: {path} ({measure(path) / GIB:.1f} GiB)",
                        f"rm -rf {path}"))
    #: the warm tier
    limit = config.machine("host.warm_cache_max_gb")
    parts = warm_parts(router, state)
    unbounded = [w for w, _p, b in parts if b is None]
    bounds = sum(b for _w, _p, b in parts if b is not None)
    ok = not unbounded and bounds <= limit
    out.append((ok, "warm tier bounds: " + " + ".join(f"{w} {b if b is not None else 'unbounded'} GiB" for w, _p, b in parts)
                + f" = {bounds} GiB of the {limit} GiB limit (host.warm_cache_max_gb)"
                + (f"; unbounded: {unbounded}" if unbounded else ""),
                "lower disk_cache_max_gb, router.desk.work_gb or a local router tier's size_gb (host.json) until they fit"
                if not ok else ""))
    used = [(w, p, measure(p)) for w, p, _b in parts]
    total = sum(u for _w, _p, u in used)
    ok = total <= limit * GIB * SLACK
    out.append((ok, f"warm tier on disk: {total / GIB:.1f} GiB of {limit} GiB (" + ", ".join(
        f"{p} {u / GIB:.1f}" for _w, p, u in used) + ")",
                "" if ok else f"its bounds evict on use; clear the largest of {[str(p) for _w, p, _u in used]}"))
    return out
