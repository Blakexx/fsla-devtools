"""THE PROVIDER'S CACHE WARM-UP (Blake, 2026-11-29: a provider warms its own cache at start -- it reads the pinned
archives' URL and sha256, the list Bazel uses, fetches each from its origin, unpacks it and stores the files by content
hash, so the extracted packages never cross the home link; a step of the provider's start, like its prepared image, not
a build action -- safe because everything is keyed by content).

WHAT A WORKSPACE PINS (`archives`): every archive Bazel downloads by its digest for the files a step on a provider reads
-- the lock's wheels (each `pip.parse` of the workspace's MODULE.bazel: its `requirements_lock`'s hashes, matched to
their URLs by the pip extension's facts in MODULE.bazel.lock -- the URLs and digests Bazel's downloader fetched -- and
selected as rules_python selects them for CPython at the parse's `python_version` on linux x86_64: the most specific
compatible wheel), and the archives of the fsla-devtools pins the MODULE.bazel names (`pin = "@fsla_devtools//pins:..."`):
the CUDA toolkit's components by its redistributable manifest (read from Bazel's repository cache by its digest), the
host toolchain's RPMs, a pinned release's archive. What no lock names -- the workspace's own files and what it builds,
and rules_python's interpreter, whose URL is in rules_python's source, not the workspace's locks -- crosses the link as
before.

THE RECORD (`record`, by the front door in every command of a workspace on a machine whose remote is the router): the
workspace's archives in `machine.build_cache`'s `warm/` (one file a workspace, by its root's digest), rewritten when its
locks change and touched otherwise. A start reads them all (`manifest`): the union of the workspaces' archives recorded
or used within `WARM_DAYS`, each once -- a start placed by the router runs in no workspace, and its box serves every one.

THE WARM-UP ON THE PROVIDER (`program`: `warm_store.py` beside `rpm_root.py`, run by the provider's own `python3`): each
archive fetched from its URLs, checked against its digest, unpacked, every file a blob of the provider's own nearest
store that outlives a box (the Nebius box's disk, the worker's CAS; Modal's Volume), at NativeLink's layout, before its
worker starts; idempotent (an archive whose blobs the store holds is not fetched) and bounded (no archive past the
store's bound). Its time is the start's `warm` window, kept out of the cold-start samples (`fsla_devtools.graph.gpu.
cold_start`), so the idle hold never learns it.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
import urllib.parse
import urllib.request
from pathlib import Path

from fsla_devtools import config, pinned

#: a workspace's record is warmed while it was recorded or used within this many days
WARM_DAYS = 7
#: where the records are, under `machine.build_cache`
FOLDER = "warm"
#: the pip extension's facts in MODULE.bazel.lock (rules_python's: each index's URLs and their digests)
PIP_FACTS = "@@rules_python+//python/extensions:pip.bzl%pip"
#: the provider's platform the wheels are selected for
PLATFORM = "x86_64"
#: the record's form; a record of another is rewritten
FORM = 1
#: the bake's form (`bake_key`); a change of it makes every baked image stale
BAKE_FORM = 1

_NAME = re.compile(r"[-_.]+")
_REQUIREMENT = re.compile(r"^([A-Za-z0-9][A-Za-z0-9_.\-]*)==([^ \\;]+)")
_HASH = re.compile(r"--hash=sha256:([0-9a-f]{64})")
_PIN = re.compile(r"pin\s*=\s*\"(?:@fsla_devtools)?//pins:([A-Za-z0-9_]+)_pin\.json\"")


def _normal(name: str) -> str:
    return _NAME.sub("-", name).lower()


# -- the wheels ------------------------------------------------------------------------------------------------------


def _calls(module: str, call: str) -> list[dict[str, str]]:
    """Each `call(...)` of a MODULE.bazel's text: its string and boolean attributes (a boolean as "True"/"False")."""
    found = []
    for m in re.finditer(r"(?m)^\s*" + re.escape(call) + r"\(", module):
        depth, at, quoted = 1, m.end(), False
        while at < len(module) and depth:
            c = module[at]
            if c == '"':
                quoted = not quoted
            elif not quoted:
                depth += {"(": 1, ")": -1}.get(c, 0)
            at += 1
        body = module[m.end():at - 1]
        found.append({k: s if s else b for k, s, b in
                      re.findall(r"(\w+)\s*=\s*(?:\"([^\"]*)\"|(True|False)\b)", body)})
    return found


def _label_path(root: Path, label: str) -> Path:
    package, _, name = label.removeprefix("//").partition(":")
    return root / package / name


def locked(text: str) -> dict[str, set[str]]:
    """A requirements lock's packages: {normalized name: the sha256 digests it allows}."""
    found: dict[str, set[str]] = {}
    current = None
    for line in text.splitlines():
        m = _REQUIREMENT.match(line)
        if m:
            current = _normal(m.group(1))
            found[current] = set()
        elif line and not line[0].isspace():
            current = None
        if current:
            found[current].update(_HASH.findall(line))
    return found


def _tags(filename: str) -> tuple[list[str], str, list[str]] | None:
    if not filename.endswith(".whl"):
        return None
    parts = filename[:-4].split("-")
    if len(parts) < 5:
        return None
    python, abi, platform = parts[-3:]
    return python.split("."), abi, platform.split(".")


def wheel_rank(filename: str, version: str) -> int | None:
    """How specific a wheel is for CPython `version` (`3.11`) on linux x86_64, higher first, as rules_python prefers
    them (its own ABI over the stable ABI over none, a platform's build over `any`); None where it does not fit."""
    tags = _tags(filename)
    if tags is None:
        return None
    pythons, abi, platforms = tags
    major, minor = version.split(".")[:2]
    cp = f"cp{major}{minor}"
    stable = [t for t in pythons if t.startswith(f"cp{major}") and t[2:].isdigit() and int(t[3:] or 0) <= int(minor)]
    if abi == cp and cp in pythons:
        abi_rank = 3
    elif abi == "abi3" and stable:
        abi_rank = 2
    elif abi == "none" and any(t in (f"py{major}", f"py{major}{minor}", cp) for t in pythons):
        abi_rank = 1
    else:
        return None
    if any(p == "linux_" + PLATFORM or (p.startswith("manylinux") and p.endswith("_" + PLATFORM)) for p in platforms):
        return abi_rank * 2 + 1
    return abi_rank * 2 if "any" in platforms else None


def wheels(root: Path, module: str, facts: dict) -> list[dict]:
    """The lock's wheels of each `pip.parse` (its requirements lock, its `python_version`, else the default
    toolchain's), by the URLs the pip extension's facts give their digests: one wheel a package, the most specific."""
    toolchains = _calls(module, "python.toolchain")
    default = next((t.get("python_version") for t in toolchains if t.get("is_default") == "True"),
                   toolchains[0].get("python_version") if len(toolchains) == 1 else None)
    hashes = facts.get("dist_hashes", {})
    names = facts.get("dist_filenames", {})
    out = []
    for parse in _calls(module, "pip.parse"):
        version = parse.get("python_version") or default
        lock = _label_path(root, parse.get("requirements_lock", "//:requirements.lock"))
        if not version or not lock.is_file():
            continue
        allowed = locked(lock.read_text())
        for index, packages in hashes.items():
            host = urllib.parse.urlsplit(index)
            for package, urls in packages.items():
                digests = allowed.get(_normal(package))
                if not digests:
                    continue
                for url, digest in urls.items():
                    sha = digest.split(":")[-1]
                    if url.startswith("/"):
                        url = f"{host.scheme}://{host.netloc}{url}"
                    filename = (names.get(index, {}).get(package, {}).get(url)
                                or urllib.parse.unquote(url.rsplit("/", 1)[-1]))
                    rank = wheel_rank(filename, version)
                    if rank is None:
                        continue
                    if not sha and len(digests) == 1:
                        #: an index that names a wheel without its digest: the lock's one digest of the package
                        sha = next(iter(digests))
                    if sha in digests:
                        out.append({"package": _normal(package), "rank": rank, "sha256": sha, "urls": [url],
                                    "kind": "zip", "name": filename})
    best: dict[str, dict] = {}
    for w in out:
        held = best.get(w["package"])
        if held is None or w["rank"] > held["rank"]:
            best[w["package"]] = w
        elif w["rank"] == held["rank"] and w["sha256"] == held["sha256"]:
            held["urls"] += [u for u in w["urls"] if u not in held["urls"]]
    return [{k: v for k, v in w.items() if k not in ("package", "rank")} for _, w in sorted(best.items())]


# -- the pins ----------------------------------------------------------------------------------------------------------


def _cached(sha256: str) -> Path:
    """Bazel's repository cache's copy of a download by its digest (the machine's one `--repository_cache`)."""
    return config.repository_cache() / "content_addressable" / "sha256" / sha256 / "file"


def _manifest_of(pin: dict) -> dict | None:
    """The CUDA toolkit's redistributable manifest by its pin's digest: Bazel's cached copy, else its URL."""
    sha = pin["manifest_sha256"]
    cached = _cached(sha)
    data = cached.read_bytes() if cached.is_file() else None
    if data is None:
        try:
            with urllib.request.urlopen(pin["manifest_url"], timeout=60) as reply:
                data = reply.read()
        except OSError:
            return None
    return json.loads(data) if hashlib.sha256(data).hexdigest() == sha else None


def pin_archives(name: str, pin: dict) -> list[dict]:
    """The archives a pin's repository unpacks: the CUDA toolkit's components (its manifest's), the host toolchain's
    RPMs, a release's archive; none for a bare binary."""
    if "manifest_sha256" in pin and "components" in pin:
        redist = _manifest_of(pin)
        if redist is None:
            return []
        root = pin["manifest_url"].rsplit("/", 1)[0]
        out = []
        for component in pin["components"]:
            entry = (redist.get(component) or {}).get(f"linux-{PLATFORM}")
            if entry:
                out.append({"sha256": entry["sha256"], "urls": [f"{root}/{entry['relative_path']}"], "kind": "tar",
                            "name": f"{name}:{component}"})
        return out
    if "rpms" in pin:
        return [{"sha256": r["sha256"], "urls": list(r["urls"]), "kind": "rpm", "name": f"{name}:{r['name']}"}
                for r in pin["rpms"]]
    if "release_url" in pin and "asset_sha256" in pin and pin.get("asset_kind") != "binary":
        asset = pin.get("release_asset", pin["release_url"])
        kind = "zip" if asset.endswith((".whl", ".zip")) else "tar"
        return [{"sha256": pin["asset_sha256"], "urls": [pin["release_url"], *pin.get("mirror_urls", [])],
                 "kind": kind, "name": name}]
    return []


def archives(root: Path) -> list[dict]:
    """THE WORKSPACE'S PINNED ARCHIVES (the module docstring): `{sha256, urls, kind, name}` each, once."""
    module = (root / "MODULE.bazel").read_text() if (root / "MODULE.bazel").is_file() else ""
    lock = root / "MODULE.bazel.lock"
    facts = (json.loads(lock.read_text()).get("facts", {}).get(PIP_FACTS, {}) if lock.is_file() else {})
    found = wheels(root, module, facts)
    for name in sorted(set(_PIN.findall(module))):
        try:
            found += pin_archives(name, pinned.read_pin(name))
        except (OSError, ValueError, KeyError):
            continue
    seen, out = set(), []
    for a in found:
        if a["sha256"] not in seen:
            seen.add(a["sha256"])
            out.append(a)
    return out


# -- the record --------------------------------------------------------------------------------------------------------


def folder() -> Path:
    return Path(config.machine("machine.build_cache")) / FOLDER


def locks_digest(root: Path) -> str | None:
    """The digest of what a workspace's archives follow from: its MODULE.bazel, MODULE.bazel.lock and requirements
    locks (`requirements*.lock` at its root), with the fsla-devtools pins this module reads. None where it has none."""
    files = [root / "MODULE.bazel", root / "MODULE.bazel.lock", *sorted(root.glob("requirements*.lock"))]
    files = [f for f in files if f.is_file()]
    if not files:
        return None
    digest = hashlib.sha256(f"form {FORM}\0".encode())
    for f in [*files, *sorted(pinned.PINS.glob("*_pin.json"))]:
        digest.update(f.name.encode() + b"\0" + f.read_bytes() + b"\0")
    return digest.hexdigest()


def record(root: Path) -> Path | None:
    """The workspace's archives recorded for the providers' starts (the module docstring): rewritten when its locks
    change, touched otherwise; None where the workspace pins none."""
    digest = locks_digest(root)
    if digest is None:
        return None
    path = folder() / f"{hashlib.sha256(str(root.resolve()).encode()).hexdigest()[:16]}.json"
    try:
        if json.loads(path.read_text()).get("locks") == digest:
            os.utime(path)
            return path
    except (OSError, ValueError):
        pass
    found = archives(root)
    if not found:
        return None
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps({"workspace": str(root.resolve()), "locks": digest, "recorded": round(time.time(), 1),
                               "archives": found}, indent=1) + "\n")
    tmp.replace(path)
    return path


def manifest(days: float = WARM_DAYS, now: float | None = None) -> dict:
    """What a provider's start warms: the archives of every workspace recorded or used within `days`, each once."""
    now = now or time.time()
    seen, out, workspaces = set(), [], []
    for path in sorted(folder().glob("*.json")) if folder().is_dir() else []:
        try:
            if now - path.stat().st_mtime > days * 86400:
                continue
            held = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        workspaces.append(held.get("workspace"))
        for a in held.get("archives", []):
            if a["sha256"] not in seen:
                seen.add(a["sha256"])
                out.append(a)
    return {"archives": out, "workspaces": workspaces}


# -- the program on the provider -----------------------------------------------------------------------------------------

_HERE = Path(__file__).resolve().parent
#: the heredoc delimiter of the program's files (no file it writes holds it)
_EOF = "FSLA_WARM_EOF"


def program(held: dict, cas: str, max_bytes: int, at: str) -> str:
    """The warm-up as one bash script for the provider: `warm_store.py`, `rpm_root.py` and the manifest written under
    `at`, the warm-up run on the store at `cas` (its bound `max_bytes`); its last line the warm-up's JSON."""
    files = {"warm_store.py": (_HERE / "warm_store.py").read_text(), "rpm_root.py": (_HERE / "rpm_root.py").read_text(),
             "manifest.json": json.dumps({"archives": [{k: a[k] for k in ("sha256", "urls", "kind")}
                                                       for a in held["archives"]]})}
    for name, text in files.items():
        if _EOF in text:
            raise ValueError(f"{name} holds the heredoc's delimiter {_EOF}")
    out = ["#!/bin/bash", "set -eu", f"mkdir -p {at}"]
    for name, text in files.items():
        out.append(f"cat > {at}/{name} <<'{_EOF}'\n{text.rstrip()}\n{_EOF}")
    out.append(f"python3 -I {at}/warm_store.py {cas} {int(max_bytes)} < {at}/manifest.json")
    return "\n".join(out) + "\n"


def bake_program(held: dict, volume_cas: str, local_cas: str, at: str) -> str:
    """The bake (`bake_store.py`) as one bash script for the Modal warm-up's sandbox: the archives of `held` whose blobs
    the Volume's store at `volume_cas` holds copied, each with its executable variant, into the sandbox's own store at
    `local_cas`; its files under `at` removed after, so the snapshot holds the store and nothing of the program. Its
    last line is the bake's JSON (`baked`)."""
    manifest = json.dumps({"archives": [{"sha256": a["sha256"]} for a in held["archives"]]})
    text = (_HERE / "bake_store.py").read_text()
    for name, body in {"bake_store.py": text, "bake.json": manifest}.items():
        if _EOF in body:
            raise ValueError(f"{name} holds the heredoc's delimiter {_EOF}")
    return "\n".join([
        "set -eu", f"mkdir -p {at}",
        f"cat > {at}/bake_store.py <<'{_EOF}'\n{text.rstrip()}\n{_EOF}",
        f"cat > {at}/bake.json <<'{_EOF}'\n{manifest}\n{_EOF}",
        f"python3 -I {at}/bake_store.py {volume_cas} {local_cas} < {at}/bake.json", f"rm -rf {at}", "sync", ""])


def baked(text: str) -> dict | None:
    """The bake's JSON (`bake_store.py`'s, the output's last line that is one), or None."""
    for line in reversed(text.strip().splitlines()):
        try:
            found = json.loads(line)
        except ValueError:
            continue
        if isinstance(found, dict) and isinstance(found.get("bake"), dict):
            return found["bake"]
    return None


def bake_key(held: dict, spec: dict) -> str:
    """WHAT A BAKED IMAGE FOLLOWS FROM (content-addressed, so a stale image is never used, only left to expire): the
    archives' digests the bake copies, the thin image's spec it is a snapshot of (`box_modal.image_spec`) and the
    bake's own form. A change of any is another key, which no image answers until a warm-up bakes it."""
    digest = hashlib.sha256(f"bake form {BAKE_FORM}\0".encode())
    digest.update(json.dumps(spec, sort_keys=True).encode() + b"\0")
    for sha in sorted(a["sha256"] for a in held["archives"]):
        digest.update(sha.encode() + b"\0")
    return digest.hexdigest()


def report(text: str) -> dict | None:
    """The warm-up's JSON line (its output's last), or None."""
    for line in reversed(text.strip().splitlines()):
        try:
            found = json.loads(line)
        except ValueError:
            continue
        if isinstance(found, dict) and "archives" in found:
            return found
    return None


def outside(began: float, ended: float, warm: dict | None) -> float:
    """The seconds of [began, ended] outside the warm-up's window (`warm`'s `began`..`ended`): a cold start's span with
    the warm-up taken out."""
    span = max(0.0, ended - began)
    if not warm or warm.get("began") is None or warm.get("ended") is None:
        return span
    overlap = max(0.0, min(ended, warm["ended"]) - max(began, warm["began"]))
    return max(0.0, span - overlap)


__all__ = ["BAKE_FORM", "FOLDER", "WARM_DAYS", "archives", "bake_key", "bake_program", "baked", "locked", "manifest",
           "outside", "pin_archives", "program", "record", "report", "wheel_rank", "wheels"]
