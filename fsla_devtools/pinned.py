"""THE PINNED RELEASES A MACHINE INSTALLS OUTSIDE THE GRAPH, and the bootstrap: the one step every FSLA repository's
machine takes before `bazel` exists, run through a repository's front door stub by the machine's own `python3`:

    python3 bazel/bazel --bootstrap            # the pinned bazelisk in machine.tools_dir, `bazel` linked (front_door.bazel)
    python3 bazel/bazel --bootstrap --bin-dir   # the directory `bazel`'s link is in, for a PATH that lacks it

A release is a pin of `pins/` (`read_pin`), installed in its own versioned folder under `machine.tools_dir` (`installed`:
its pin's `archive_root`, the binary at `binary_path`), downloaded from its release URL or a mirror and verified
against the pin's digest, which fixes its bytes (`install`); `ensure` installs one that is missing or reports another
version (`version`). A repository's own setup installs its developer tools through `ensure` (fsla's `bazel run //:init`
its Nsight releases). Standard library only: it runs before any environment exists.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

from fsla_devtools import config

PINS = Path(__file__).resolve().parents[1] / "pins"
#: a release host's transient failures (a gateway timeout, a dropped connection): the same artifact asked again, from
#: the release's URL and then its mirrors (`mirror_urls`), 2, 4, 8, ... s apart, the digest still the check
DOWNLOAD_ATTEMPTS = 6


def read_pin(name: str) -> dict:
    """The pin `pins/<name>_pin.json` of this checkout."""
    return json.loads((PINS / f"{name}_pin.json").read_text())


def installed(name: str) -> Path:
    """Where a pin's binary is installed: its folder under `machine.tools_dir` (`archive_root`, which carries the
    version), the binary in it (`binary_path`)."""
    pin = read_pin(name)
    return Path(config.machine("machine.tools_dir")) / pin["archive_root"] / pin["binary_path"]


def _bazelisk(path: str) -> str:
    """The pin's version string when the binary is the pinned release, by its digest: bazelisk prints no version
    without downloading a Bazel."""
    pin = read_pin("bazelisk")
    got = hashlib.sha256(Path(path).read_bytes()).hexdigest()
    return pin["version_string"] if got == pin["asset_sha256"] else f"bazelisk sha256 {got}"


def _member(name: str):
    """A release member's reader (`asset_kind` "zip_member": a file the release holds, Bazel's linux-sandbox): its
    pin's version string when the installed file is the pinned member, by its digest; it has no `--version`."""
    def read(path: str) -> str:
        pin = read_pin(name)
        got = hashlib.sha256(Path(path).read_bytes()).hexdigest()
        return pin["version_string"] if got == pin["member_sha256"] else f"{name} sha256 {got}"
    return read


#: a pinned tool's own version reader, where its `--version` cannot say its pin's version string
VERSION_OF = {"bazelisk": _bazelisk, "linux_sandbox": _member("linux_sandbox")}


def version(name: str, path: str) -> str:
    """What the binary at `path` reports, as its pin's `version_string` is written: its own reader's answer, else the
    pin's text when a line of its `--version` says it; "" for a binary that is not there or says neither."""
    try:
        if name in VERSION_OF:
            if not Path(path).is_file():
                return ""
            return VERSION_OF[name](path)
        said = subprocess.run([path, "--version"], capture_output=True, text=True, timeout=60).stdout
    except OSError:
        return ""
    want = read_pin(name)["version_string"]
    return want if want in said.strip().splitlines() else ""


def _download(urls: list[str], to: Path) -> None:
    """Fetch the first of `urls` that answers to `to`, asking again after a server error or a dropped connection. An
    API asset URL serves the file's bytes under `Accept: application/octet-stream`."""
    for attempt in range(1, DOWNLOAD_ATTEMPTS + 1):
        for url in urls:
            try:
                request = urllib.request.Request(url, headers={"Accept": "application/octet-stream"})
                with urllib.request.urlopen(request, timeout=300) as response, open(to, "wb") as out:
                    shutil.copyfileobj(response, out)
                return
            except (urllib.error.HTTPError, urllib.error.URLError, ConnectionError, TimeoutError) as ex:
                if isinstance(ex, urllib.error.HTTPError) and ex.code < 500:
                    raise
                print(f"{url}: {ex}; asking again ({attempt}/{DOWNLOAD_ATTEMPTS})", file=sys.stderr)
        if attempt < DOWNLOAD_ATTEMPTS:
            time.sleep(2 ** attempt)
    raise SystemExit(f"none of {urls} answered in {DOWNLOAD_ATTEMPTS} attempts")


def install(name: str) -> None:
    """Download the pinned release, verify its sha256, and unpack the whole release under `machine.tools_dir` -- its layout
    is part of the tool. A release is a tarball, a bare binary or one member of a zip (`asset_kind`), installed in its
    pin's folder."""
    pin = read_pin(name)
    root, rel = pin["archive_root"], pin["binary_path"]
    dest, binary = Path(config.machine("machine.tools_dir")), installed(name)
    dest.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=f"fsla_{name}_") as tmp:
        asset = Path(tmp) / pin["release_asset"]
        _download([pin["release_url"], *pin.get("mirror_urls", [])], asset)
        got = hashlib.sha256(asset.read_bytes()).hexdigest()
        if got != pin["asset_sha256"]:
            raise SystemExit(f"{name} release: sha256 {got} is not the pin's {pin['asset_sha256']}")
        if pin.get("asset_kind") == "zip_member":
            import zipfile

            data = zipfile.ZipFile(asset).read(pin["member"])
            got = hashlib.sha256(data).hexdigest()
            if got != pin["member_sha256"]:
                raise SystemExit(f"{name}: the release's {pin['member']} is sha256 {got}, not the pin's "
                                 f"{pin['member_sha256']}")
            binary.parent.mkdir(parents=True, exist_ok=True)
            binary.write_bytes(data)
            binary.chmod(0o755)
        elif pin.get("asset_kind") == "binary":
            binary.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(asset, binary)
            binary.chmod(0o755)
        else:
            with tarfile.open(asset) as tf:
                #: an archive with no folder of its own unpacks into its pin's, so every version has one
                own = all(n == root or n.startswith(root + "/") for n in tf.getnames())
                tf.getmember(f"{root}/{rel}" if own else rel)
                tf.extractall(dest if own else dest / root, filter="tar")
    print(f"installed {pin['version_string']} -> {binary}")


def ensure(name: str) -> None:
    """A pin installed where it is missing or does not report its pin's version."""
    if version(name, str(installed(name))) != read_pin(name)["version_string"]:
        install(name)


def link_bazel() -> None:
    """`front_door.bazel` linked to the pinned bazelisk: `bazel` is the command the docs name, and only the pinned launcher
    reads `.bazeliskrc` and runs a repository's front door. A link it made to another pinned release (under
    `machine.tools_dir`) is replaced; anything else at the path is refused, named, never overwritten."""
    link, bazelisk = Path(config.machine("front_door.bazel")), installed("bazelisk")
    if link.is_symlink() and link.resolve() == bazelisk.resolve():
        return
    tools = Path(config.machine("machine.tools_dir")).resolve()
    if link.exists() or link.is_symlink():
        if not (link.is_symlink() and link.resolve().is_relative_to(tools)):
            raise SystemExit(f"{link} is not the bootstrap's link to a pinned bazelisk ({link.resolve()}): move it, or "
                             "set front_door.bazel to a free path on PATH, then python3 bazel/bazel --bootstrap")
        link.unlink()
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(bazelisk)
    print(f"linked {link} -> {bazelisk}")


def main(argv: list[str]) -> int:
    """The bootstrap (the front door's `--bootstrap ARGS`): the pinned bazelisk and its `bazel` link, or with
    `--bin-dir` the directory the link is in."""
    ap = argparse.ArgumentParser(prog="bazel/bazel --bootstrap", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--bin-dir", action="store_true", help="print the directory `bazel`'s link is in")
    a = ap.parse_args(argv)
    if a.bin_dir:
        print(Path(config.machine("front_door.bazel")).parent)
        return 0
    ensure("bazelisk")
    link_bazel()
    print("bootstrap: `bazel` is the pinned bazelisk")
    return 0
