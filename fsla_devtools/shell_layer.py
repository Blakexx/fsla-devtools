"""THE HERMETIC SANDBOX'S SHELL LAYER: the programs a sandboxed action runs on without declaring them -- the shell,
coreutils, `env` -- and the dynamic loader and libraries they load are the pinned dev box base's
(`pins/devbox_base_pin.json`, fsla's `devbox_base`: buildpack-deps:jammy by digest), never the machine's, so a local
action runs on the same shell and C library as a remote one on any host OS (the ruling of 2026-11-29: Ubuntu 26.04's
coreutils live outside the directories a host mount names). And they are EXACT FILES: the programs fsla-devtools'
allowlist names (`bazel/hermetic.json`'s `mounts`, by path or `dpkg:<package>` for a package's programs) and the
libraries their ELF files need (the loader each names, every `DT_NEEDED` resolved in the image, closed over), never a
whole directory of the image -- an action that runs anything else declares it.

The image is unpacked, its layers in order, into the build cache (`host.build_cache`'s `shell/image/<digest>`); the SET
is composed from it -- each file hard-linked at its path, each link as the image writes it -- into `shell/<key>`, and
linked at one FIXED PATH, `ROOT/<key>`, the same on every machine, so a workspace's `.bazelrc` names it in static lines,
one per directory a sandbox sees (`DIRECTORIES`):

    build --sandbox_add_mount_pair=/var/tmp/fsla-shell/<key>/usr/bin:/usr/bin

The KEY (`key`) is the digest of the image, its platform, the allowlist's program entries and this composition's
`FORM`: a change to any of them is another path, so every rc line and every action's cache key (the front door's
`--remote_default_exec_properties=fsla-sandbox=<the mount set's digest>`, `mount_set`) moves with it. The front door
makes every set a workspace's rc names before a build, test or run (`ensure_named`): an existing one costs a stat; a
missing one is composed, the image first fetched by its digest when it is not unpacked -- the index, its platform's
manifest, each layer, every blob checked against the digest that names it, read from Bazel's repository cache when there
(fsla's `oci.pull` of the same image stores them) and written into it when fetched. The set's `MANIFEST` lists each file
and why it is there. The hermetic check (`fsla_devtools.hermetic`) holds each rc line to the key.

    python3 -m fsla_devtools.shell_layer   # make the pinned set, print its path

Unpacking is the files: directories, regular files (their execute bits kept, never a set-id bit), symbolic links as
written (an absolute link resolves inside the sandbox, against the other mounts), hard links; an OCI whiteout
(`.wh.<name>`, `.wh..wh..opq`) removes what a lower layer wrote. Device nodes and FIFOs are not made; a path that would
leave the root is refused. Standard library only: it runs in the front door before any environment exists.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
import re
import shutil
import struct
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path, PurePosixPath

#: THE FIXED PATH every machine's sets are linked at: outside any home directory, so one rc line names it on every
#: machine; under /var/tmp, which every Linux machine has and no boot clears (a link the machine's cleaner removes is
#: made again by the next command)
ROOT = Path("/var/tmp/fsla-shell")
CHECKOUT = Path(__file__).resolve().parents[1]
PIN = CHECKOUT / "pins" / "devbox_base_pin.json"
#: fsla-devtools' allowlist, whose `mounts` name the set's programs
ALLOWLIST = CHECKOUT / "bazel" / "hermetic.json"
#: THE DIRECTORIES a sandbox sees of the set, each mounted at itself: Bazel's action path and the loader's search path
DIRECTORIES = ("/bin", "/usr/bin", "/lib64", "/lib/x86_64-linux-gnu", "/usr/lib/x86_64-linux-gnu")
#: the composition's form, in the key: a change to what a set holds for the same entries is a new key
FORM = 1
#: a mount pair's source in a set: `ROOT/<key>/<path>`
_SOURCE = re.compile(rf"^{re.escape(str(ROOT))}/([0-9a-f]{{64}})(/[^:]*)$")
#: the file a finished unpacking or composition holds: a directory without it is not one
MARK = ".fsla-shell-layer"
_MANIFESTS = ("application/vnd.oci.image.index.v1+json, application/vnd.docker.distribution.manifest.list.v2+json, "
              "application/vnd.oci.image.manifest.v1+json, application/vnd.docker.distribution.manifest.v2+json")
ATTEMPTS = 5
#: the loader's search path for a library a file needs by name (glibc's multiarch default, no ld.so.cache in a sandbox)
_SEARCH = ("/lib/x86_64-linux-gnu", "/usr/lib/x86_64-linux-gnu", "/lib64", "/usr/lib64", "/lib", "/usr/lib")


def pin(path: Path = PIN) -> dict:
    """The pin: `image` (registry/repository), `digest` (the index, `sha256:<hex>`), `platform` (`os/arch`)."""
    return json.loads(path.read_text())


def hex_of(digest: str) -> str:
    algorithm, _, value = digest.partition(":")
    if algorithm != "sha256" or not re.fullmatch(r"[0-9a-f]{64}", value):
        raise SystemExit(f"shell layer: {digest} is no sha256 digest")
    return value


def programs(mounts: dict[str, str]) -> list[str]:
    """An allowlist's `mounts` entries that are the set's programs: every one but a host input (`host:...`)."""
    return sorted(entry for entry in mounts if not entry.startswith("host:"))


def key(the_pin: dict, entries: list[str]) -> str:
    """The set's key: the image, its platform, the program entries and the composition's form."""
    text = json.dumps({"form": FORM, "image": f"{the_pin['image']}@{the_pin['digest']}", "platform": the_pin["platform"],
                       "programs": sorted(entries)}, sort_keys=True)
    return hashlib.sha256(text.encode()).hexdigest()


def lines(set_key: str) -> list[str]:
    """The rc's mount pairs for the set of `set_key`: each of `DIRECTORIES` at itself."""
    return [f"--sandbox_add_mount_pair={ROOT}/{set_key}{d}:{d}" for d in DIRECTORIES]


def split(pair: str) -> tuple[str | None, str, str]:
    """A `--sandbox_add_mount_pair` value as (the set's key or None for a machine path, the source's path in the set or
    on the machine, the target)."""
    src, _, target = pair.partition(":")
    target = target or src
    m = _SOURCE.match(src)
    return (m.group(1), m.group(2), target) if m else (None, src, target)


def _pairs(bazelrc: str) -> list[str]:
    return [m.group(1).strip("'\"") for m in re.finditer(r"--sandbox_add_mount_pair=(\S+)", bazelrc)]


def named(bazelrc: str) -> list[str]:
    """The sets' keys an rc's mount pairs name, in order."""
    found = []
    for pair in _pairs(bazelrc):
        set_key = split(pair)[0]
        if set_key and set_key not in found:
            found.append(set_key)
    return found


def mount_set(bazelrc: str) -> str | None:
    """THE MOUNT SET's digest, every action's cache key part: the rc's mount pairs, sorted (a set's path carries its
    key, so its content is in it); None for an rc that mounts nothing."""
    pairs = sorted(set(_pairs(bazelrc)))
    return hashlib.sha256("\n".join(pairs).encode()).hexdigest() if pairs else None


class _SameHostAuth(urllib.request.HTTPRedirectHandler):
    """A redirect that carries the registry's token only to the registry's own host: Docker Hub sends a blob to a CDN or
    to S3 by a signed URL, and S3 refuses a request that carries a second credential (HTTP 400)."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None and urllib.parse.urlsplit(newurl).netloc != urllib.parse.urlsplit(req.full_url).netloc:
            new.remove_header("Authorization")
        return new


_OPENER = urllib.request.build_opener(_SameHostAuth)


class _Registry:
    """An OCI registry's blobs and manifests of one repository, anonymous, by digest."""

    def __init__(self, image: str):
        host, _, self.repository = image.partition("/")
        self.base = f"https://{'registry-1.docker.io' if host in ('index.docker.io', 'docker.io') else host}/v2"
        self.token: str | None = None

    def _authorize(self, challenge: str) -> None:
        fields = dict(re.findall(r'(\w+)="([^"]*)"', challenge))
        query = f"service={fields.get('service', '')}&scope=repository:{self.repository}:pull"
        with _OPENER.open(f"{fields['realm']}?{query}", timeout=60) as r:
            body = json.load(r)
        self.token = body.get("token") or body.get("access_token")

    def get(self, kind: str, digest: str, sink) -> None:
        url = f"{self.base}/{self.repository}/{kind}/{digest}"
        for attempt in range(ATTEMPTS):
            headers = {"Accept": _MANIFESTS} | ({"Authorization": f"Bearer {self.token}"} if self.token else {})
            try:
                with _OPENER.open(urllib.request.Request(url, headers=headers), timeout=300) as r:
                    shutil.copyfileobj(r, sink, 1 << 20)
                return
            except urllib.error.HTTPError as e:
                if e.code == 401 and "Bearer" in e.headers.get("WWW-Authenticate", ""):
                    self._authorize(e.headers["WWW-Authenticate"])
                    continue
                if (e.code < 500 and e.code != 429) or attempt == ATTEMPTS - 1:  # a rate limit is waited out
                    raise SystemExit(f"shell layer: {url}: HTTP {e.code}") from None
            except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
                if attempt == ATTEMPTS - 1:
                    raise SystemExit(f"shell layer: {url}: {e}") from None
            sink.seek(0)
            sink.truncate()
            time.sleep(2 ** attempt)


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _blob(registry: _Registry, kind: str, digest: str, cache: Path | None, scratch: Path) -> Path:
    """The blob of `digest`, checked: from Bazel's repository cache (`cache`'s `content_addressable/sha256/<hex>/file`)
    when there, else fetched into it (or into `scratch` without a cache)."""
    value = hex_of(digest)
    cached = cache / "content_addressable" / "sha256" / value / "file" if cache else None
    if cached and cached.is_file() and _sha256(cached) == value:
        return cached
    fd, tmp = tempfile.mkstemp(dir=scratch, prefix=f".{value[:12]}.")
    with os.fdopen(fd, "w+b") as out:
        registry.get(kind, digest, out)
    if _sha256(Path(tmp)) != value:
        os.unlink(tmp)
        raise SystemExit(f"shell layer: {registry.repository}'s {kind} {digest} came back with another digest")
    if not cached:
        return Path(tmp)
    cached.parent.mkdir(parents=True, exist_ok=True)
    os.replace(tmp, cached)
    return cached


def layers(image: str, digest: str, platform: str, cache: Path | None, scratch: Path) -> list[Path]:
    """The platform's layers of the image `digest` names (an index, or one manifest), lowest first, each checked."""
    registry = _Registry(image)
    top = json.loads(_blob(registry, "manifests", digest, cache, scratch).read_bytes())
    if "manifests" in top:
        os_, arch = platform.split("/")
        chosen = [m for m in top["manifests"] if m.get("platform", {}).get("os") == os_
                  and m.get("platform", {}).get("architecture") == arch]
        if len(chosen) != 1:
            raise SystemExit(f"shell layer: {image}@{digest} has {len(chosen)} manifests for {platform}")
        top = json.loads(_blob(registry, "manifests", chosen[0]["digest"], cache, scratch).read_bytes())
    for layer in top["layers"]:
        if not layer["mediaType"].endswith(("tar+gzip", "tar.gzip", ".tar")):
            raise SystemExit(f"shell layer: a layer of {layer['mediaType']}, which this unpacker does not read")
    return [_blob(registry, "blobs", layer["digest"], cache, scratch) for layer in top["layers"]]


def _inside(root: Path, name: str) -> Path:
    parts = [p for p in name.split("/") if p not in ("", ".")]
    if ".." in parts:
        raise SystemExit(f"shell layer: {name} leaves the root")
    path = root.joinpath(*parts) if parts else root
    parent = os.path.realpath(path.parent)
    if parent != str(root) and not parent.startswith(str(root) + "/"):
        raise SystemExit(f"shell layer: {name} is written through a link that leaves the root")
    return path


def _remove(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    elif os.path.lexists(path):
        path.unlink()


def unpack(blobs: list[Path], root: Path) -> None:
    """The layers' files under `root`, lowest layer first, each layer's whiteouts removing what a lower one wrote."""
    root = root.resolve()
    dirs: dict[Path, int] = {}
    for blob in blobs:
        written: set[Path] = set()
        with blob.open("rb") as raw:
            stream = gzip.GzipFile(fileobj=raw) if raw.read(2) == b"\x1f\x8b" else raw
            raw.seek(0)
            with tarfile.open(fileobj=stream, mode="r|") as tar:
                for member in tar:
                    head, _, base = member.name.rstrip("/").rpartition("/")
                    if base == ".wh..wh..opq":
                        folder = _inside(root, head)
                        for child in (folder.iterdir() if folder.is_dir() else ()):
                            if child not in written:
                                _remove(child)
                        continue
                    if base.startswith(".wh."):
                        _remove(_inside(root, f"{head}/{base[4:]}"))
                        continue
                    path = _inside(root, member.name)
                    if member.isdir():
                        if path.is_symlink() or (os.path.lexists(path) and not path.is_dir()):
                            _remove(path)
                        path.mkdir(parents=True, exist_ok=True)
                        dirs[path] = member.mode
                    elif member.isfile() or member.islnk() or member.issym():
                        path.parent.mkdir(parents=True, exist_ok=True)
                        _remove(path)
                        if member.issym():
                            os.symlink(member.linkname, path)
                        elif member.islnk():
                            os.link(_inside(root, member.linkname), path)
                        else:
                            with path.open("wb") as out:
                                shutil.copyfileobj(tar.extractfile(member), out, 1 << 20)
                            os.chmod(path, (member.mode & 0o777) | 0o600)
                    else:
                        continue  # a device node or a FIFO: no build reads one
                    written.add(path)
    for path, mode in dirs.items():
        if path.is_dir() and not path.is_symlink():
            os.chmod(path, (mode & 0o777) | 0o700)


class Image:
    """An unpacked image's paths, as its own root sees them: an absolute link resolves inside it."""

    def __init__(self, root: Path):
        self.root = root

    def at(self, path: str) -> Path:
        return self.root / path.lstrip("/")

    def canonical(self, path: str, follow: bool = False, depth: int = 0) -> str:
        """`path` with every directory link resolved inside the image (the last component too with `follow`)."""
        if depth > 40:
            raise SystemExit(f"shell layer: {path} loops through its links")
        done = PurePosixPath("/")
        parts = PurePosixPath(path).parts[1:]
        for i, part in enumerate(parts):
            here = done / part
            last = i == len(parts) - 1
            if (not last or follow) and self.at(str(here)).is_symlink():
                target = os.readlink(self.at(str(here)))
                here = PurePosixPath(self.canonical(str(PurePosixPath(target) if target.startswith("/")
                                                        else done / target), True, depth + 1))
            done = PurePosixPath(os.path.normpath(str(here)))
        return str(done)

    def package(self, name: str) -> list[str]:
        """A dpkg package's files in the set's directories (never a subdirectory of one: glibc's gconv modules), as the
        image's dpkg lists them."""
        listed = self.at(f"/var/lib/dpkg/info/{name}.list")
        if not listed.is_file():
            listed = self.at(f"/var/lib/dpkg/info/{name}:amd64.list")
        if not listed.is_file():
            raise SystemExit(f"shell layer: the image holds no package {name}")
        return [p for p in listed.read_text().split("\n") if p and _under(self.canonical(p))
                and str(PurePosixPath(self.canonical(p)).parent) in _PLACES and not self.at(self.canonical(p)).is_dir()]


#: the set's directories as the image lays them out (merged /usr: `/bin` is `usr/bin`)
_PLACES = ("/usr/bin", "/usr/lib64", "/usr/lib/x86_64-linux-gnu")


def _under(canonical: str) -> bool:
    return any(canonical.startswith(d + "/") for d in _PLACES)


def elf(path: Path) -> tuple[str | None, list[str], list[str]]:
    """An ELF file's loader (`PT_INTERP`), the libraries it needs (`DT_NEEDED`) and its search path (`DT_RUNPATH`,
    `DT_RPATH`); a file that is no 64-bit little-endian ELF has none."""
    data = path.read_bytes()
    if data[:4] != b"\x7fELF" or data[4] != 2 or data[5] != 1:
        return None, [], []
    phoff, = struct.unpack_from("<Q", data, 0x20)
    phentsize, phnum = struct.unpack_from("<HH", data, 0x36)
    interp, dynamic, loads = None, None, []
    for i in range(phnum):
        kind, _flags, offset, vaddr, _paddr, filesz = struct.unpack_from("<IIQQQQ", data, phoff + i * phentsize)
        if kind == 3:
            interp = data[offset:offset + filesz].split(b"\0", 1)[0].decode()
        elif kind == 2:
            dynamic = (offset, filesz)
        elif kind == 1:
            loads.append((vaddr, offset, filesz))
    if dynamic is None:
        return interp, [], []
    entries = [struct.unpack_from("<qQ", data, dynamic[0] + j) for j in range(0, dynamic[1], 16)]
    strtab = next((v for t, v in entries if t == 5), None)
    base = next(o + strtab - v for v, o, n in loads if v <= strtab < v + n) if strtab is not None else 0

    def string(at: int) -> str:
        return data[base + at:data.index(b"\0", base + at)].decode()

    needed = [string(v) for t, v in entries if t == 1]
    paths = [p for t, v in entries if t in (15, 29) for p in string(v).split(":") if p]
    return interp, needed, paths


def compose(image: Image, entries: list[str], out: Path) -> dict[str, str]:
    """The set under `out`: each entry's files (a path, or `dpkg:<package>`'s files under the set's directories), each
    link they pass through, and every ELF file's loader and needed libraries, closed over -- each file hard-linked from
    the image at its canonical path, each link as written; the image's top-level directory links (`/bin -> usr/bin`)
    kept. Returns {path: why}."""
    why: dict[str, str] = {}
    queue = [(path, entry) for entry in entries
             for path in (image.package(entry[5:]) if entry.startswith("dpkg:") else [entry])]
    while queue:
        path, reason = queue.pop(0)
        place = image.canonical(path)
        if place in why:
            continue
        if not _under(place):
            raise SystemExit(f"shell layer: {path} ({reason}) is outside the set's directories {DIRECTORIES}")
        source = image.at(place)
        if not os.path.lexists(source):
            raise SystemExit(f"shell layer: the image holds no {path} ({reason})")
        why[place] = reason
        target = out / place.lstrip("/")
        target.parent.mkdir(parents=True, exist_ok=True)
        if source.is_symlink():
            link = os.readlink(source)
            os.symlink(link, target)
            queue.append((link if link.startswith("/") else str(PurePosixPath(place).parent / link), f"the link {place}"))
            continue
        os.link(source, target)
        interp, needed, runpath = elf(source)
        if interp:
            queue.append((interp, f"the loader of {place}"))
        for name in needed:
            search = [p.replace("$ORIGIN", str(PurePosixPath(place).parent)) for p in runpath] + list(_SEARCH)
            found = next((f"{d}/{name}" for d in search if os.path.lexists(image.at(image.canonical(f"{d}/{name}")))),
                         None)
            if found is None:
                raise SystemExit(f"shell layer: {place} needs {name}, which the image does not hold")
            queue.append((found, f"needed by {place}"))
    places = [image.canonical(d, True) for d in DIRECTORIES]
    for place in places:
        (out / place.lstrip("/")).mkdir(parents=True, exist_ok=True)
    for top in sorted(image.root.iterdir()):
        resolved = image.canonical(f"/{top.name}", True)
        if top.is_symlink() and any(p == resolved or p.startswith(resolved + "/") for p in places):
            os.symlink(os.readlink(top), out / top.name)
    return why


def _unpacked(digest_hex: str, store: Path, image: str, platform: str, cache: Path | None) -> Path:
    tree = store / "image" / digest_hex
    if (tree / MARK).is_file():
        return tree
    tree.parent.mkdir(parents=True, exist_ok=True)
    scratch = Path(tempfile.mkdtemp(dir=tree.parent, prefix=f".{digest_hex[:12]}."))
    try:
        started = time.monotonic()
        print(f"shell layer: unpacking {image}@sha256:{digest_hex} ({platform}) into {tree}", file=sys.stderr)
        unpack(layers(image, f"sha256:{digest_hex}", platform, cache, scratch), scratch / "root")
        (scratch / "root" / MARK).write_text(f"{image}@sha256:{digest_hex} {platform}\n")
        _publish(scratch / "root", tree)
        print(f"shell layer: unpacked in {time.monotonic() - started:.0f} s", file=sys.stderr)
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    return tree


def _publish(made: Path, tree: Path) -> None:
    """`made` renamed to `tree`, unless another front door's finished one is there; a partial one is replaced."""
    try:
        os.rename(made, tree)
    except OSError:
        if not (tree / MARK).is_file():
            shutil.rmtree(tree, ignore_errors=True)
            os.rename(made, tree)


def ensure(set_key: str, entries: list[str], the_pin: dict, store: Path, cache: Path | None) -> Path:
    """`ROOT/<set_key>`, linked to the set composed under `store` (made when missing, the image unpacked first when it is
    not); refused when the entries and the pin do not make that key. Its link is touched, so a cleaner that ages
    /var/tmp keeps it."""
    if key(the_pin, entries) != set_key:
        raise SystemExit(f"shell layer: the rc mounts the set {set_key[:12]}, but fsla-devtools at {CHECKOUT} composes "
                         f"{key(the_pin, entries)[:12]} from its pin and allowlist: the rc's lines are "
                         f"`fsla_devtools.shell_layer.lines`'s")
    link, tree = ROOT / set_key, store / set_key
    if not (tree / MARK).is_file():
        image = Image(_unpacked(hex_of(the_pin["digest"]), store, the_pin["image"], the_pin["platform"], cache))
        scratch = Path(tempfile.mkdtemp(dir=store, prefix=f".{set_key[:12]}."))
        try:
            why = compose(image, entries, scratch / "set")
            (scratch / "set" / "MANIFEST").write_text("".join(f"{p}\t{w}\n" for p, w in sorted(why.items())))
            (scratch / "set" / MARK).write_text(f"{the_pin['image']}@{the_pin['digest']} {' '.join(entries)}\n")
            _publish(scratch / "set", tree)
            print(f"shell layer: composed {len(why)} paths into {tree}", file=sys.stderr)
        finally:
            shutil.rmtree(scratch, ignore_errors=True)
    if not link.is_symlink() or os.readlink(link) != str(tree):
        ROOT.mkdir(parents=True, exist_ok=True)
        tmp = ROOT / f".{set_key[:12]}.{os.getpid()}"
        tmp.unlink(missing_ok=True)
        tmp.symlink_to(tree)
        os.replace(tmp, link)
    os.utime(link, follow_symlinks=False)
    return link


def pinned_entries() -> list[str]:
    return programs(json.loads(ALLOWLIST.read_text()).get("mounts", {}))


def ensure_named(bazelrc: Path, store: Path, cache: Path | None) -> list[Path]:
    """Every set the workspace's rc names (`named`), from this checkout's pin and allowlist."""
    if not bazelrc.is_file():
        return []
    return [ensure(k, pinned_entries(), pin(), store, cache) for k in named(bazelrc.read_text())]


def main(argv: list[str] | None = None) -> int:
    from fsla_devtools import config

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--lines", action="store_true", help="print the rc's mount lines for the pinned set, making nothing")
    a = ap.parse_args(argv)
    the_pin, entries = pin(), pinned_entries()
    set_key = key(the_pin, entries)
    if a.lines:
        print("".join(f"build {line}\n" for line in lines(set_key)), end="")
        return 0
    build = Path(config.machine("host.build_cache"))
    print(ensure(set_key, entries, the_pin, build / "shell", build / "bazel" / "repository"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
