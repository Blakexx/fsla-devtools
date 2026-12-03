"""THE BUNDLES AS THEIR OWN CACHED BUILDS: another workspace's timing entries, clock readers and diff sides, built there by
its own front door -- an ordinary cached build of that workspace, whose actions hit the shared disk cache -- and kept by
CONTENT in the machine's bundle cache, which a workspace's `bundle` repository rule only reads. Standard library only:
the front door imports it, and the repository rule runs it as a script on a standard-library interpreter.

    bazel --bundle NAME [PATH]        # the front door: build the workspace's bundle NAME (a local checkout's at PATH)
    python3 bundle.py read --name NAME --pointer FILE --cache DIR --out REPO [--commit SHA | --checkout PATH]

THE BUILD (`build`). A COMMIT is checked out once under the cache (`<cache>/checkouts/<sha>`: a shallow fetch of the
commit) and built by its own front door with its own pins (`FSLA_GRAPH_OWN_PINS`: no module overridden with the
machine's checkout), its server shut down after; a CHECKOUT is built in place, incrementally, with the machine's
overrides. Either way `bazel cquery` reads each `_timing_entry` target of the packages (`bundle.cquery`: its description
and its runfiles), `bazel build` builds them, and the bundle is:
- `tree/`, every runfile copied at its runfiles path (a link into another output base dangles once it is cleaned);
- its ENVIRONMENT by what composes it, never by a path: the lock its `py_environment` reads (`requirements.lock`; the
  target found by `environment.cquery` from the root its descriptions' mark names) and its source packages' files at
  their import paths (`fsla_devtools/` at the bundle's own pin), which the reading workspace composes into an
  environment of its own from the same wheels, stored once in the repository cache;
- `exports.BUILD` (one `exported_entry` a target, on the reading workspace's environment `VENV`) and `exports.bzl`
  (`ENTRIES`: each target's kind, executor, parameters and cells by name);
- `manifest.json`, every file's sha256 and the source's commit and uncommitted diff's digest. The bundle's directory is
  `<cache>/<sha256 of manifest.json>`, written whole through a rename, so a bundle built twice is stored once.

It then writes the workspace's POINTER, `.bazel/bundles/<name>.json`: the digest and the source it was built from (the
commit, the diff's digest, the checkout or the remote), and bounds the cache (oldest first, to `front_door.bundles_max_gb`).

THE READ (`read`, the repository rule's). It refuses, naming the command that builds the bundle, when there is no
pointer, when the pointer's source is not the tag's commit or the checkout as it is now (its HEAD and diff), and when
the cache does not hold the manifest the pointer names or a file the manifest names; else it copies the bundle in.
"""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

#: files that would make a directory of the repository a package of its own, which its globs cannot reach
PACKAGE_FILES = ("BUILD", "BUILD.bazel", "WORKSPACE", "WORKSPACE.bazel", "REPO.bazel", "MODULE.bazel")
#: the main repository's directory in a runfiles tree
MAIN = "_main"
#: the bundle's own files beside its packages, which no package may be named
RESERVED = ("tree", "requirements.lock", "exports.BUILD", "exports.bzl", "manifest.json")
#: set for a commit's build: the workspace builds by ITS OWN pins (the front door's `OWN_PINS`)
OWN_PINS = "FSLA_GRAPH_OWN_PINS"
#: the pointers, in the reading workspace's output-link directory (ignored)
POINTERS = Path(".bazel") / "bundles"
#: the dev config's directory variable (fsla_devtools.config.POINTER)
CONFIG_POINTER = "FSLA_DEV_CONFIG"
HERE = Path(__file__).resolve().parent


class Refused(SystemExit):
    """A bundle that cannot be read or built, and why."""


def command(name: str, worktree: bool) -> str:
    """The command that builds the bundle `name`."""
    return f"bazel --bundle {name}" + (" PATH" if worktree else "")


# ---- the source's state ---------------------------------------------------------------------------------------------

def _git(checkout: Path, *args: str, **kwargs) -> subprocess.CompletedProcess:
    """git in `checkout` and never in the repository a git hook's environment names: a commit hook's build runs the bundles'
    reads inside another repository's hook, whose GIT_DIR and GIT_INDEX_FILE would make every command here that
    repository's (the variables git itself lists as a repository's, `git rev-parse --local-env-vars`)."""
    local = subprocess.run(["git", "rev-parse", "--local-env-vars"], capture_output=True, text=True, check=True)
    env = {k: v for k, v in os.environ.items() if k not in local.stdout.split()}
    return subprocess.run(["git", "-C", str(checkout), *args], env=env, **kwargs)


def state(checkout: Path) -> dict:
    """A checkout as a bundle is built from it: its HEAD and the sha256 of its uncommitted tracked diff (None when clean),
    so an edit, a staged change or a new commit is another state."""
    head = _git(checkout, "rev-parse", "HEAD", capture_output=True, text=True)
    if head.returncode:
        raise Refused(f"{checkout} is no git checkout: {head.stderr.strip()}")
    diff = _git(checkout, "diff", "HEAD", "--binary", "--no-color", "--no-ext-diff", "--ignore-submodules",
                capture_output=True, check=True).stdout
    return {"commit": head.stdout.strip(), "diff_sha256": hashlib.sha256(diff).hexdigest() if diff else None}


def check_out(root: Path, commit: str, remote: str) -> Path:
    """The commit's checkout under `root`, made once (a lock beside it: two fetches of one commit wait on each other)."""
    root.mkdir(parents=True, exist_ok=True)
    checkout, done = root / commit, root / f"{commit}.complete"
    with open(root / f"{commit}.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not done.is_file():
            shutil.rmtree(checkout, ignore_errors=True)
            checkout.mkdir()
            for step in (["init", "-q"], ["fetch", "-q", "--depth", "1", remote, commit],
                         ["checkout", "-q", "--detach", "FETCH_HEAD"]):
                _git(checkout, *step, check=True)
            if state(checkout)["commit"] != commit:
                raise Refused(f"{remote} served another commit for {commit}: a bundle's commit is named in full")
            done.touch()
    return checkout


# ---- the build ------------------------------------------------------------------------------------------------------

#: THE OUTER REPOSITORY'S GIT ENVIRONMENT (`git rev-parse --local-env-vars`): what a git command run by the outer one -- a
#: commit hook -- carries naming ITS repository; a build in another checkout drops it. A commit hook's GIT_INDEX_FILE,
#: inherited by a bundle's build, had the tree's listing read the outer workspace's index in the bundle's checkout
#: (T155, 2026-11-29: a reference bundle of fsla listed the bench's bazel/private files as //bazel's, every label invalid)
GIT_LOCAL = ("GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_CONFIG", "GIT_CONFIG_PARAMETERS", "GIT_CONFIG_COUNT",
             "GIT_OBJECT_DIRECTORY", "GIT_DIR", "GIT_WORK_TREE", "GIT_IMPLICIT_WORK_TREE", "GIT_GRAFT_FILE",
             "GIT_INDEX_FILE", "GIT_NO_REPLACE_OBJECTS", "GIT_REPLACE_REF_BASE", "GIT_PREFIX",
             "GIT_INTERNAL_SUPER_PREFIX", "GIT_SHALLOW_FILE", "GIT_COMMON_DIR")


def outer_free(environ) -> dict[str, str]:
    """The environment of a Bazel run in another workspace, from inside this one's front door: bazelisk's marks of the
    outer run gone (`BAZEL_REAL`, `BAZELISK_SKIP_WRAPPER`, and the outer wrapper's directory it put first on PATH), so
    the `bazel` on PATH is bazelisk again and runs that workspace's own front door; `OWN_PINS` set by no outer run; and
    no git variable of the outer repository's (`GIT_LOCAL`: a commit hook's index), so the other checkout's git is its own."""
    env = {k: v for k, v in environ.items() if k not in ("BAZEL_REAL", "BAZELISK_SKIP_WRAPPER", OWN_PINS, *GIT_LOCAL)}
    env["PATH"] = os.pathsep.join(d for d in environ.get("PATH", "").split(os.pathsep)
                                  if not (Path(d).name == "bazel" and (Path(d).parent / ".bazeliskrc").is_file()))
    return env


#: A COMMIT BUILT BY ITS OWN PINS reads this machine's config (amendment 5: no config view for old pins): its pinned
#: fsla-devtools must read the router's config, so a reference is a commit whose own pins do (one whose devtools refuses
#: a key of it fails its build naming the key); an older commit is built by hand through its own front door with a dev
#: config of its own era (`FSLA_DEV_CONFIG`), never through a bundle (docs/specs/measurement/bundles.md#bundles)


def _bazel(checkout: Path, command: str, *args: str, own_pins: bool) -> str:
    """`bazel COMMAND ARGS` in the checkout, through its own front door (the `bazel` on PATH, bazelisk), its lockfile
    held as it is (`--lockfile_mode=error`): Bazel never rewrites the checkout's lock mid-build, so the bundle is the
    checkout as its state names it, and a lock the checkout's pins have moved past is refused, not updated."""
    env = outer_free(os.environ)
    bazel = shutil.which("bazel", path=env["PATH"])
    if bazel is None:
        raise Refused("no `bazel` on PATH: a bundle is built through its workspace's front door")
    if own_pins:
        env[OWN_PINS] = "1"
    held = [] if command == "shutdown" else ["--lockfile_mode=error"]
    done = subprocess.run([bazel, command, *held, *args], cwd=checkout, env=env, stdout=subprocess.PIPE, text=True,
                          check=False)
    if done.returncode:
        raise Refused(f"`bazel {command}` in {checkout} exited {done.returncode}")
    return done.stdout


def runfiles_path(short_path: str) -> str:
    """A file's path in a runfiles tree."""
    return short_path[3:] if short_path.startswith("../") else f"{MAIN}/{short_path}"


def source(path: str, checkout: Path, execroot: Path, output_base: Path) -> Path:
    """A file of the build, by its path there: an output under the execution root, another repository's file under the
    output base's `external/`, the workspace's own in the checkout."""
    if path.startswith("bazel-out/"):
        return execroot / path
    if path.startswith("external/"):
        return output_base / path
    return checkout / path


def starlark(value) -> str:
    """A JSON value as a Starlark literal."""
    if value is None or isinstance(value, bool):
        return {None: "None", True: "True", False: "False"}[value]
    if isinstance(value, dict):
        return "{" + ", ".join(f"{json.dumps(k)}: {starlark(v)}" for k, v in sorted(value.items())) + "}"
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(starlark(v) for v in value) + "]"
    return json.dumps(value)


def exported(name: str, label: str, d: dict, tree: str) -> str:
    """One `exported_entry` of the generated BUILD file, its paths the repository's, on the reading workspace's
    environment (`VENV`, which the repository's BUILD file defines)."""
    here = [f"{tree}/{c}" for c in d["cells"]]
    fields = [("name", starlark(name)), ("source", starlark(label)), ("kind", starlark(d["kind"])),
              ("device", starlark(bool(d.get("device")))), ("executor", starlark(d["executor"])),
              ("params", starlark(json.dumps(d["params"], sort_keys=True))), ("binds", starlark(d["binds"])),
              ("cells", starlark(here)), ("root", starlark(f"{tree}/{d['bundle']['root']}")),
              ("manifest", starlark(f"{tree}/{d['bundle']['manifest']}")), ("venv", "VENV"),
              ("tree", starlark(":tree"))]
    return "exported_entry(\n" + "".join(f"    {k} = {v},\n" for k, v in fields) + ")\n"


def package_files(paths: list[str]) -> dict[str, str]:
    """The environment's source packages' files by their import path -- each file's path in its own repository, as
    `py_environment` places it -- from their paths in the build (`labels(packages, ...)` by `--output=files`)."""
    files = {}
    for path in paths:
        site = path.split("/", 2)[2] if path.startswith("external/") else path
        if site.split("/", 1)[0] in RESERVED or Path(site).name in PACKAGE_FILES:
            raise Refused(f"the environment's package file {site} would collide with the bundle's own files")
        files[site] = path
    return files


#: the longest one `--remote_download_regex` argument, in bytes: the paths of a bundle go in as many alternations as hold them
REGEX_MAX = 32_000


def download(paths: list[str]) -> list[str]:
    """THE BUNDLE'S BYTES under the router (its cache): the front door builds without them
    (`--remote_download_outputs=toplevel`, which downloads the targets asked for and not their runfiles), and the bundle
    reads exactly the outputs the build names -- every runfile, each description, the environment's lock and packages --
    so those paths, and nothing else, are `--remote_download_regex` (each escaped and anchored, in as many
    alternations as fit one argument: a path's siblings stay in the cache). Not the entries' targets as top-level
    outputs, which would download each target's default outputs and still not its runfiles. Without a remote the flag
    changes nothing."""
    escaped = sorted(re.escape(p) for p in set(paths) if p.startswith("bazel-out/"))
    flags, group = [], []
    for e in escaped:
        if group and sum(map(len, group)) + len(group) + len(e) > REGEX_MAX:
            flags.append(f"--remote_download_regex=^(?:{'|'.join(group)})$")
            group = []
        group.append(e)
    if group:
        flags.append(f"--remote_download_regex=^(?:{'|'.join(group)})$")
    return flags


def entries_query(pattern: str) -> str:
    """The cquery of `pattern`'s exported entries, each once: in the target configuration only. A device_session's
    program (`<name>.program`) is the session's tool, built for its executor, so every entry it names is configured a
    second time, in the exec configuration -- the same label twice, which the bundle would read as two packages' one
    name (T165: fsla's //measure:memory)."""
    return f'config(kind("_timing_entry rule", {pattern}), target)'


def collect(checkout: Path, packages: list[str], *, own_pins: bool) -> tuple[dict[str, Path], dict[str, str], list[str]]:
    """Build the bundle in its workspace: (every file by its path in the bundle and its source in the build, the
    generated texts, the environment's top-level packages)."""
    pattern = " + ".join(packages)
    lines = _bazel(checkout, "cquery", "--noshow_progress", entries_query(pattern), "--output=starlark",
                   f"--starlark:file={HERE / 'bundle.cquery'}", own_pins=own_pins).splitlines()
    targets = [json.loads(line) for line in lines if line.strip()]
    if not targets:
        raise Refused(f"{checkout} declares no timing entry, clock reader or diff side in {pattern}")
    labels = [t["label"] for t in targets]
    names = [label.rsplit(":", 1)[1] for label in labels]
    twice = sorted({n for n in names if names.count(n) > 1})
    if twice:
        raise Refused(f"{pattern} names {twice} in two packages: an exported entry is named by its target")
    #: the one build downloads exactly what the query named: every runfile and each description (`download`)
    wanted = [t["description"] for t in targets] + [path for t in targets for _, path in t["files"]] + [
        target for t in targets for _, target in t["symlinks"]]
    _bazel(checkout, "build", "--noshow_progress", *download(wanted), *labels, own_pins=own_pins)
    execroot = Path(_bazel(checkout, "info", "execution_root", own_pins=own_pins).strip())
    output_base = Path(_bazel(checkout, "info", "output_base", own_pins=own_pins).strip())
    files: dict[str, Path] = {}
    for t in targets:
        for short_path, path in t["files"]:
            files[f"tree/{runfiles_path(short_path)}"] = source(path, checkout, execroot, output_base)
        for path, target in t["symlinks"]:
            files[f"tree/{MAIN}/{path}"] = source(target, checkout, execroot, output_base)
    for path in files:
        if Path(path).name in PACKAGE_FILES:
            raise Refused(f"the bundle carries {path}, which would make its directory a package of its own")

    build, entries, roots = [], {}, set()
    for t, name in zip(targets, names, strict=True):
        d = json.loads(source(t["description"], checkout, execroot, output_base).read_text())
        roots.add(d["bundle"]["venv"].split("/", 1)[0])
        label = "//" + t["label"].split("//", 1)[1]
        build.append(exported(name, label, d, "tree"))
        cells = [json.loads(files[f"tree/{c}"].read_text())["name"] for c in d["cells"]]
        entries[name] = {"source": label, "kind": d["kind"], "device": bool(d.get("device")), "executor": d["executor"],
                         "params": d["params"], "cells": cells}
    if len(roots) != 1:
        raise Refused(f"the entries of {pattern} run on {sorted(roots)}: a bundle carries one environment")
    root = roots.pop()

    #: THE ENVIRONMENT: the py_environment whose root the descriptions' mark names, its lock and its source packages
    deps = f'kind("py_environment rule", deps(set({" ".join(labels)})))'
    found = set()
    for line in _bazel(checkout, "cquery", "--noshow_progress", deps, "--output=starlark",
                       f"--starlark:file={HERE / 'environment.cquery'}", own_pins=own_pins).splitlines():
        if line.strip() and (env := json.loads(line))["root"] == root:
            found.add(env["label"])
    if len(found) != 1:
        raise Refused(f"the entries' environment {root} is {len(found)} py_environment targets, not one")
    label = found.pop()

    def outputs(attribute: str) -> list[str]:
        return [p for p in _bazel(checkout, "cquery", "--noshow_progress", f"labels({attribute}, {label})",
                                  "--output=files", own_pins=own_pins).splitlines() if p.strip()]

    locks, sources = outputs("lock"), outputs("packages")
    if len(locks) != 1:
        raise Refused(f"{label} names {len(locks)} locks, not one")
    if more := download(locks + sources):
        #: the environment's own outputs, when the build made them rather than the checkout or a repository holding them
        _bazel(checkout, "build", "--noshow_progress", *more, label, own_pins=own_pins)
    files["requirements.lock"] = source(locks[0], checkout, execroot, output_base)
    site = package_files(sources)
    for path, target in site.items():
        files[path] = source(target, checkout, execroot, output_base)
    texts = {"exports.BUILD": "\n".join(build),
             "exports.bzl": '"""GENERATED by the bundle (fsla_devtools.graph.bundle): every exported target by name, its '
                            'kind, executor, parameters and cells."""\n\nENTRIES = ' + starlark(entries) + "\n"}
    return files, texts, sorted({p.split("/", 1)[0] for p in site})


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def manifest(files: dict[str, Path], texts: dict[str, str], origin: dict, packages: list[str]) -> bytes:
    """The bundle's manifest: every file's sha256, the source it was built from, its environment's packages."""
    sums = {path: _sha256(src) for path, src in files.items()}
    sums |= {path: hashlib.sha256(text.encode()).hexdigest() for path, text in texts.items()}
    return (json.dumps({"files": sums, "source": origin, "packages": packages}, indent=1, sort_keys=True) + "\n").encode()


def put(cache: Path, files: dict[str, Path], texts: dict[str, str], body: bytes) -> str:
    """The bundle in the cache, by its manifest's digest: written into a staging directory and renamed whole, or, held
    already, its directory touched (the bound sweeps the least recently built first)."""
    digest = hashlib.sha256(body).hexdigest()
    final = cache / digest
    if (final / "manifest.json").is_file():
        os.utime(final)
        return digest
    cache.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(dir=cache, prefix=".staging-"))
    try:
        for path, src in sorted(files.items()):
            dest = staging / path
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dest)
            shutil.copymode(src, dest)
        for path, text in texts.items():
            (staging / path).write_text(text)
        (staging / "manifest.json").write_bytes(body)
        try:
            os.rename(staging, final)
        except OSError:
            if not (final / "manifest.json").is_file():
                raise
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    return digest


def point(workspace: Path, name: str, digest: str, origin: dict, checkout: Path | None, remote: str | None) -> Path:
    """The workspace's pointer to its bundle `name`, replaced through a rename."""
    pointer = workspace / POINTERS / f"{name}.json"
    pointer.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps({"digest": digest, **origin, "checkout": str(checkout) if checkout else None, "remote": remote},
                      indent=1, sort_keys=True) + "\n"
    fd, tmp = tempfile.mkstemp(dir=pointer.parent, prefix=f".{pointer.name}.")
    with os.fdopen(fd, "w") as out:
        out.write(text)
    os.replace(tmp, pointer)
    return pointer


def _size(path: Path) -> int:
    return sum(f.stat().st_size for f in path.rglob("*") if f.is_file() and not f.is_symlink())


def sweep(cache: Path, max_bytes: int, keep: str) -> list[str]:
    """The cache's bundles held to `max_bytes`, the least recently built or reused first, never `keep`; a pointer to a
    swept bundle is a miss, whose refusal names the build."""
    held = [(p.stat().st_mtime, p) for p in cache.iterdir() if re.fullmatch(r"[0-9a-f]{64}", p.name)]
    sizes = {p: _size(p) for _, p in held}
    total, swept = sum(sizes.values()), []
    for _, p in sorted(held):
        if total <= max_bytes:
            break
        if p.name == keep:
            continue
        shutil.rmtree(p)
        total -= sizes[p]
        swept.append(p.name)
    return swept


def build(workspace: Path, name: str, cache: Path, max_gb: int, *, packages: list[str], checkout: Path | None = None,
          commit: str | None = None, remote: str | None = None) -> str:
    """Build the workspace's bundle `name` -- a local checkout's, or a commit's by its own pins -- into the cache, and
    point the workspace at it; its digest."""
    if commit:
        checkout = check_out(cache / "checkouts", commit, remote)
    else:
        checkout = checkout.expanduser().resolve()
        if not (checkout / "MODULE.bazel").is_file():
            raise Refused(f"{checkout} is no Bazel workspace")
    #: the source's state BEFORE the build: an edit during it makes the pointer stale, which the read refuses
    origin = state(checkout)
    if commit and origin["diff_sha256"]:
        raise Refused(f"the checkout of {commit} under the cache has uncommitted changes: remove {checkout}")
    files, texts, top = collect(checkout, packages, own_pins=bool(commit))
    if commit:
        #: a commit's server has nothing more to build: its memory goes back to the machine now
        _bazel(checkout, "shutdown", own_pins=True)
    digest = put(cache, files, texts, manifest(files, texts, origin, top))
    point(workspace, name, digest, origin, None if commit else checkout, remote)
    sweep(cache, max_gb * 1024**3, digest)
    return digest


# ---- the read -------------------------------------------------------------------------------------------------------

def read(name: str, pointer: Path, cache: Path, out: Path, *, commit: str | None = None,
         checkout: Path | None = None, pointed: bool = False) -> dict:
    """The bundle the pointer names, verified and copied into `out`; refused, naming its build, when it misses.
    `pointed`: the bundle is the default ref's, which the front door resolved when it wrote the pointer, so the pointer's
    commit is the commit (never a checkout's)."""
    worktree = commit is None and not pointed
    build_it = f"build it: {command(name, worktree)}"
    if not pointer.is_file():
        raise Refused(f"bundle {name}: none is built for this checkout ({pointer} is missing); {build_it}")
    p = json.loads(pointer.read_text())
    if pointed:
        if p.get("checkout"):
            raise Refused(f"bundle {name}: the one built is of the checkout {p['checkout']}, the run names none; {build_it}")
        commit = p["commit"]
    if commit and p["commit"] != commit:
        raise Refused(f"bundle {name}: the one built is of {p['commit']}, the module names {commit}; {build_it}")
    if worktree:
        at = Path(checkout).expanduser().resolve() if checkout else Path(p["checkout"])
        if p["checkout"] != str(at):
            raise Refused(f"bundle {name}: the one built is of {p['checkout']}, the run names {at}; {build_it}")
        now = state(at)
        if now != {"commit": p["commit"], "diff_sha256": p["diff_sha256"]}:
            raise Refused(f"bundle {name}: {at} changed since its bundle was built (commit {now['commit']}, diff "
                          f"{now['diff_sha256']}); {build_it}")
    here = cache / p["digest"]
    body = (here / "manifest.json").read_bytes() if (here / "manifest.json").is_file() else b""
    if hashlib.sha256(body).hexdigest() != p["digest"]:
        raise Refused(f"bundle {name}: the cache holds no manifest {p['digest']} (swept or damaged); {build_it}")
    held = json.loads(body)
    for path, digest in sorted(held["files"].items()):
        src, dest = here / path, out / path
        if not src.is_file() or _sha256(src) != digest:
            raise Refused(f"bundle {name}: {path} of {p['digest']} is missing or changed in the cache; {build_it}")
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dest)
        shutil.copymode(src, dest)
    return {"packages": held["packages"], "checkout": None if commit else p["checkout"], "commit": p["commit"],
            "watch": None if commit else watched(Path(p["checkout"]))}


def watched(checkout: Path) -> list[str]:
    """What a checkout's bundle is read again on (the `bundle` tag watches each): its index (a file added or removed)
    and HEAD by their absolute paths, and every tracked file that exists -- never the tree, whose output links lead into
    its build's own output base."""
    paths = [_git(checkout, "rev-parse", "--path-format=absolute", "--git-path", name, capture_output=True, text=True,
                  check=True).stdout.strip() for name in ("index", "HEAD")]
    listed = _git(checkout, "ls-files", "-z", capture_output=True, text=True, check=True).stdout.split("\0")
    return paths + [str(checkout / f) for f in listed if f and (checkout / f).exists()]


# ---- the front door's ------------------------------------------------------------------------------------------------

def _call_end(text: str, start: int) -> int:
    """The index past the `)` that closes the call whose `(` is at `start`, strings and comments skipped."""
    depth, i = 0, start
    while i < len(text):
        c = text[i]
        if c == "#":
            i = text.find("\n", i)
            i = len(text) if i < 0 else i
        elif c == '"':
            i = text.index('"', i + 1)
        elif c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    raise Refused("MODULE.bazel: an unclosed bundle tag")


def tags(module: str) -> list[dict]:
    """The `bundle` tags of a module file: each one's string attributes and its `packages`."""
    found = []
    for m in re.finditer(r"^\w+\.bundle\(", module, re.M):
        call = module[m.end() - 1:_call_end(module, m.end() - 1)]
        tag = dict(re.findall(r'(\w+)\s*=\s*"([^"]*)"', call))
        listed = re.search(r"packages\s*=\s*\[([^\]]*)\]", call)
        if tag.get("worktree_env") and tag.get("remote"):
            tag.setdefault("ref", "master")
        tag["packages"] = re.findall(r'"([^"]*)"', listed.group(1)) if listed else ["//measure:all"]
        found.append(tag)
    return found


def _repo_env(args: list[str], name: str) -> str | None:
    for word in args:
        if word.startswith(f"--repo_env={name}="):
            return word.split("=", 2)[2]
    return None


def resolve(value: str | None, remote: str, ref: str) -> tuple[str, str]:
    """What a tag that names a checkout or a commit by its variable (`worktree_env` with a `remote`) is run on: `("commit",
    SHA)` for a full commit sha, `("checkout", PATH)` for a path, and, the variable unset, the head of the remote's `ref`
    as it is now (`git ls-remote`), the default a baseline has when a run names none."""
    if value:
        return ("commit", value) if re.fullmatch(r"[0-9a-f]{40}", value) else ("checkout", value)
    shown = subprocess.run(["git", "ls-remote", remote, f"refs/heads/{ref}"], capture_output=True, text=True,
                           env=outer_free(os.environ))
    line = shown.stdout.split()
    if shown.returncode or not line or not re.fullmatch(r"[0-9a-f]{40}", line[0]):
        raise Refused(f"cannot resolve {ref} of {remote} ({shown.stderr.strip() or 'no such branch'}): name the baseline, "
                      f"its variable a full commit sha or a checkout")
    return "commit", line[0]


def _commit_built(workspace: Path, cache: Path, name: str, commit: str) -> bool:
    pointer = workspace / POINTERS / f"{name}.json"
    p = json.loads(pointer.read_text()) if pointer.is_file() else {}
    return (p.get("commit") == commit and not p.get("checkout")
            and (cache / p.get("digest", "-") / "manifest.json").is_file())


def first(workspace: Path, args: list[str], cache: Path, max_gb: int) -> None:
    """THE PRE-STEP of a Bazel command in a workspace with bundles: a local checkout's bundle the command names
    (`--repo_env=<worktree_env>=PATH`) is built first, incrementally, and a commit's bundle the workspace has none of
    (no pointer, another commit, or swept from the cache) is built on that first miss."""
    module = workspace / "MODULE.bazel"
    for tag in tags(module.read_text()) if module.is_file() else []:
        if tag.get("worktree_env") and tag.get("remote"):
            kind, what = resolve(_repo_env(args, tag["worktree_env"]), tag["remote"], tag["ref"])
            if kind == "commit":
                if not _commit_built(workspace, cache, tag["name"], what):
                    print(f"front door: building bundle {tag['name']} of {what}", file=sys.stderr)
                    build(workspace, tag["name"], cache, max_gb, packages=tag["packages"], commit=what,
                          remote=tag["remote"])
            else:
                print(f"front door: building bundle {tag['name']} of {what}", file=sys.stderr)
                build(workspace, tag["name"], cache, max_gb, packages=tag["packages"], checkout=Path(what))
        elif tag.get("worktree_env"):
            path = _repo_env(args, tag["worktree_env"])
            if path:
                print(f"front door: building bundle {tag['name']} of {path}", file=sys.stderr)
                build(workspace, tag["name"], cache, max_gb, packages=tag["packages"], checkout=Path(path))
        elif tag.get("commit"):
            if not _commit_built(workspace, cache, tag["name"], tag["commit"]):
                print(f"front door: building bundle {tag['name']} of {tag['commit']}", file=sys.stderr)
                build(workspace, tag["name"], cache, max_gb, packages=tag["packages"], commit=tag["commit"],
                      remote=tag["remote"])


def main(argv: list[str], workspace: Path, cache: Path, max_gb: int) -> int:
    """`bazel --bundle NAME [PATH|SHA]`: build the workspace's bundle NAME, a local checkout's at PATH (a baseline's: or
    the commit SHA, or, naming neither, the head of its remote's ref)."""
    if not argv or len(argv) > 2:
        raise SystemExit("usage: bazel --bundle NAME [PATH|SHA]")
    named = [t for t in tags((workspace / "MODULE.bazel").read_text()) if t.get("name") == argv[0]]
    if not named:
        raise SystemExit(f"MODULE.bazel declares no bundle {argv[0]}")
    tag = named[0]
    if tag.get("worktree_env") and tag.get("remote"):
        kind, what = resolve(argv[1] if len(argv) == 2 else None, tag["remote"], tag["ref"])
        if kind == "commit":
            digest = build(workspace, argv[0], cache, max_gb, packages=tag["packages"], commit=what,
                           remote=tag["remote"])
        else:
            digest = build(workspace, argv[0], cache, max_gb, packages=tag["packages"], checkout=Path(what))
    elif tag.get("worktree_env"):
        if len(argv) != 2:
            raise SystemExit(f"bundle {argv[0]} is a local checkout's: bazel --bundle {argv[0]} PATH")
        digest = build(workspace, argv[0], cache, max_gb, packages=tag["packages"], checkout=Path(argv[1]))
    else:
        if len(argv) != 1:
            raise SystemExit(f"bundle {argv[0]} is commit {tag['commit']}'s: bazel --bundle {argv[0]}")
        digest = build(workspace, argv[0], cache, max_gb, packages=tag["packages"], commit=tag["commit"],
                       remote=tag["remote"])
    print(f"bundle {argv[0]}: {cache / digest}")
    return 0


def _read_main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="bundle.py read")
    ap.add_argument("--name", required=True)
    ap.add_argument("--pointer", type=Path, required=True)
    ap.add_argument("--cache", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--commit")
    ap.add_argument("--checkout", type=Path)
    ap.add_argument("--pointed", action="store_true")
    a = ap.parse_args(argv)
    started = time.monotonic()
    result = read(a.name, a.pointer, a.cache, a.out, commit=a.commit, checkout=a.checkout, pointed=a.pointed)
    print(json.dumps(result | {"seconds": round(time.monotonic() - started, 3)}))
    return 0


if __name__ == "__main__":
    if sys.argv[1:2] != ["read"]:
        raise SystemExit("bundle.py read ...: the repository rule's read (the build is the front door's --bundle)")
    sys.exit(_read_main(sys.argv[2:]))
