"""The hermetic sandbox's shell layer (`fsla_devtools.shell_layer`) on hand-made layers: a file (its execute bit kept, a
set-id bit dropped), a link to an absolute path kept as written, a hard link, a lower layer's file removed by a whiteout
and a directory's by an opaque whiteout (never the same layer's), a device node not made, a path that leaves the root
refused; the set composed of exact files -- a program, a package's programs, each link it passes through, the loader
and every library an ELF file needs, closed over, and nothing else of the image; the rc's mount pairs read into the
sets they name and the mount set's digest; and a set made once, linked at its path, found there again without its
blobs, and refused for a key its entries do not make. The real image is the front door's fetch.
`python -m unittest tests.test_shell_layer`"""
from __future__ import annotations

import gzip
import io
import os
import stat
import struct
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fsla_devtools import shell_layer

DIGEST = "ab" * 32


def _layer(path: Path, entries: list[tuple[str, str, object]]) -> Path:
    """A gzip layer of (name, kind, data): kind `f` (data: (bytes, mode)), `d`, `l` (a symbolic link to data), `h` (a
    hard link to data), `c` (a character device)."""
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w") as tar:
        for name, kind, data in entries:
            info = tarfile.TarInfo(name)
            if kind == "f":
                body, info.mode = data
                info.size = len(body)
                tar.addfile(info, io.BytesIO(body))
                continue
            info.type, info.mode = {"d": (tarfile.DIRTYPE, 0o755), "l": (tarfile.SYMTYPE, 0o777),
                                    "h": (tarfile.LNKTYPE, 0o755), "c": (tarfile.CHRTYPE, 0o666)}[kind]
            info.linkname = data or ""
            tar.addfile(info)
    path.write_bytes(gzip.compress(raw.getvalue()))
    return path


class Unpack(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.root = self.tmp / "root"

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp)

    def test_files_links_and_whiteouts_land_as_the_image_has_them(self):
        lower = _layer(self.tmp / "1.tgz", [
            ("usr", "d", None), ("usr/bin", "d", None), ("bin", "l", "usr/bin"),
            ("usr/bin/env", "f", (b"env", 0o4755)), ("usr/bin/gone", "f", (b"x", 0o644)),
            ("usr/lib64", "d", None), ("usr/lib64/ld.so", "l", "/lib/ld.so"),
            ("usr/bin/cat", "h", "usr/bin/env"), ("etc", "d", None), ("etc/old", "f", (b"o", 0o644)),
            ("dev", "d", None), ("dev/null", "c", None)])
        upper = _layer(self.tmp / "2.tgz", [
            ("usr/bin/.wh.gone", "f", (b"", 0o644)), ("etc/.wh..wh..opq", "f", (b"", 0o644)),
            ("etc/new", "f", (b"n", 0o644))])
        shell_layer.unpack([lower, upper], self.root)
        env = self.root / "usr/bin/env"
        self.assertEqual(env.read_bytes(), b"env")
        self.assertEqual(stat.S_IMODE(env.stat().st_mode), 0o755)
        self.assertEqual(os.readlink(self.root / "bin"), "usr/bin")
        self.assertEqual(os.readlink(self.root / "usr/lib64/ld.so"), "/lib/ld.so")
        self.assertEqual((self.root / "usr/bin/cat").stat().st_ino, env.stat().st_ino)
        self.assertFalse(os.path.lexists(self.root / "usr/bin/gone"))
        self.assertEqual(sorted(p.name for p in (self.root / "etc").iterdir()), ["new"])
        self.assertEqual(list((self.root / "dev").iterdir()), [])

    def test_a_path_that_leaves_the_root_is_refused(self):
        for name in ("../escape", "usr/../../escape"):
            with self.subTest(name), self.assertRaises(SystemExit):
                shell_layer.unpack([_layer(self.tmp / "bad.tgz", [(name, "f", (b"x", 0o644))])], self.root)
        out = _layer(self.tmp / "out.tgz", [("up", "l", str(self.tmp)), ("up/escape", "f", (b"x", 0o644))])
        with self.assertRaises(SystemExit):
            shell_layer.unpack([out], self.root)
        self.assertFalse((self.tmp / "escape").exists())


def _elf(interp: str | None, needed: list[str]) -> bytes:
    """A 64-bit ELF of one load segment holding its loader's path, a dynamic section and its string table."""
    strings = b"\0" + b"".join(n.encode() + b"\0" for n in needed)
    interp_bytes = (interp.encode() + b"\0") if interp else b""
    phnum = 3 if interp else 2
    base = 64 + 56 * phnum
    dyn = [(1, 1 + sum(len(n) + 1 for n in needed[:i])) for i in range(len(needed))] + [(5, 0), (0, 0)]
    dyn_bytes_len = 16 * len(dyn)
    interp_at, dyn_at = base, base + len(interp_bytes)
    str_at = dyn_at + dyn_bytes_len
    dyn = [(t, v) if t != 5 else (5, 0x400000 + str_at) for t, v in dyn]
    head = b"\x7fELF\x02\x01\x01" + b"\0" * 9 + struct.pack("<HHIQQQIHHHHHH", 3, 62, 1, 0, 64, 0, 0, 64, 56, phnum, 0, 0, 0)
    end = str_at + len(strings)
    ph = struct.pack("<IIQQQQQQ", 1, 5, 0, 0x400000, 0x400000, end, end, 0x1000)
    ph += struct.pack("<IIQQQQQQ", 2, 6, dyn_at, 0x400000 + dyn_at, 0, dyn_bytes_len, dyn_bytes_len, 8)
    if interp:
        ph += struct.pack("<IIQQQQQQ", 3, 4, interp_at, 0, 0, len(interp_bytes), len(interp_bytes), 1)
    return head + ph + interp_bytes + b"".join(struct.pack("<qQ", t, v) for t, v in dyn) + strings


class Compose(unittest.TestCase):
    def test_the_set_is_the_programs_and_what_they_load_and_nothing_else(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            image = tmp / "image"
            loader = "/lib64/ld-linux-x86-64.so.2"
            shell_layer.unpack([_layer(tmp / "l.tgz", [
                ("usr", "d", None), ("usr/bin", "d", None), ("usr/lib", "d", None), ("usr/lib64", "d", None),
                ("usr/lib/x86_64-linux-gnu", "d", None), ("bin", "l", "usr/bin"), ("lib", "l", "usr/lib"),
                ("lib64", "l", "usr/lib64"), ("usr/bin/bash", "f", (_elf(loader, ["libtinfo.so.6", "libc.so.6"]), 0o755)),
                ("usr/bin/sh", "l", "dash"), ("usr/bin/dash", "f", (_elf(loader, ["libc.so.6"]), 0o755)),
                ("usr/bin/cat", "f", (_elf(loader, ["libc.so.6"]), 0o755)),
                ("usr/bin/grep", "f", (_elf(loader, ["libpcre.so.3"]), 0o755)),
                ("usr/lib64/ld-linux-x86-64.so.2", "l", "/lib/x86_64-linux-gnu/ld-linux-x86-64.so.2"),
                ("usr/lib/x86_64-linux-gnu/ld-linux-x86-64.so.2", "f", (_elf(None, []), 0o755)),
                ("usr/lib/x86_64-linux-gnu/libc.so.6", "f", (_elf(None, []), 0o644)),
                ("usr/lib/x86_64-linux-gnu/libtinfo.so.6", "l", "libtinfo.so.6.3"),
                ("usr/lib/x86_64-linux-gnu/libtinfo.so.6.3", "f", (_elf(None, ["libc.so.6"]), 0o644)),
                ("usr/lib/x86_64-linux-gnu/libpcre.so.3", "f", (_elf(None, []), 0o644)),
                ("var", "d", None), ("var/lib", "d", None), ("var/lib/dpkg", "d", None), ("var/lib/dpkg/info", "d", None),
                ("var/lib/dpkg/info/coreutils.list", "f", (b"/.\n/bin\n/bin/cat\n/usr/share/doc/x\n", 0o644))])],
                image)
            why = shell_layer.compose(shell_layer.Image(image), ["/bin/bash", "/bin/sh", "dpkg:coreutils"], tmp / "set")
            self.assertEqual(sorted(why), [
                "/usr/bin/bash", "/usr/bin/cat", "/usr/bin/dash", "/usr/bin/sh",
                "/usr/lib/x86_64-linux-gnu/ld-linux-x86-64.so.2", "/usr/lib/x86_64-linux-gnu/libc.so.6",
                "/usr/lib/x86_64-linux-gnu/libtinfo.so.6", "/usr/lib/x86_64-linux-gnu/libtinfo.so.6.3",
                "/usr/lib64/ld-linux-x86-64.so.2"])
            self.assertEqual(why["/usr/lib/x86_64-linux-gnu/libtinfo.so.6"], "needed by /usr/bin/bash")
            self.assertEqual(os.readlink(tmp / "set/usr/lib64/ld-linux-x86-64.so.2"),
                             "/lib/x86_64-linux-gnu/ld-linux-x86-64.so.2")
            self.assertEqual(os.readlink(tmp / "set/bin"), "usr/bin")
            self.assertEqual(os.readlink(tmp / "set/lib"), "usr/lib")
            self.assertFalse(os.path.lexists(tmp / "set/usr/bin/grep"))
            self.assertEqual((tmp / "set/usr/bin/bash").stat().st_ino, (image / "usr/bin/bash").stat().st_ino)
            with self.assertRaises(SystemExit):  # outside the set's directories
                shell_layer.compose(shell_layer.Image(image), ["/var/lib/dpkg/info/coreutils.list"], tmp / "set2")


class Rc(unittest.TestCase):
    def test_the_rc_s_mount_pairs_name_their_sets(self):
        layer = f"{shell_layer.ROOT}/{DIGEST}"
        rc = (f"build --sandbox_add_mount_pair={layer}/usr/bin:/usr/bin\n"
              f"build --sandbox_add_mount_pair={layer}/bin:/bin\nbuild --sandbox_add_mount_pair=/dev/nvidia0\n")
        self.assertEqual(shell_layer.named(rc), [DIGEST])
        self.assertEqual(shell_layer.mount_set(rc), shell_layer.mount_set("".join(reversed(rc.splitlines(True)))))
        self.assertNotEqual(shell_layer.mount_set(rc), shell_layer.mount_set(rc.replace("nvidia0", "nvidia1")))
        self.assertIsNone(shell_layer.mount_set("build --spawn_strategy=local\n"))
        self.assertEqual(shell_layer.lines(DIGEST)[1], f"--sandbox_add_mount_pair={layer}/usr/bin:/usr/bin")
        self.assertEqual(shell_layer.split(f"{layer}/usr/bin:/usr/bin"), (DIGEST, "/usr/bin", "/usr/bin"))
        self.assertEqual(shell_layer.split("/dev/nvidia0"), (None, "/dev/nvidia0", "/dev/nvidia0"))
        with self.assertRaises(SystemExit):
            shell_layer.hex_of("sha512:" + DIGEST)


class Redirect(unittest.TestCase):
    def test_the_token_goes_to_the_registry_never_to_the_host_a_blob_is_redirected_to(self):
        import urllib.request

        req = urllib.request.Request("https://registry-1.docker.io/v2/x/blobs/sha256:a",
                                     headers={"Authorization": "Bearer t"})
        handler = shell_layer._SameHostAuth()
        away = handler.redirect_request(req, None, 307, "", {}, "https://s3.example.com/blob?X-Amz-Signature=s")
        home = handler.redirect_request(req, None, 307, "", {}, "https://registry-1.docker.io/v2/x/blobs/other")
        self.assertFalse(away.has_header("Authorization"))
        self.assertEqual(home.get_header("Authorization"), "Bearer t")


class Ensure(unittest.TestCase):
    PIN = {"image": "example/image", "digest": f"sha256:{DIGEST}", "platform": "linux/amd64"}

    def test_a_set_is_made_once_and_linked_at_its_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            blob = _layer(tmp / "l.tgz", [("usr", "d", None), ("usr/bin", "d", None), ("usr/bin/sh", "f", (b"sh", 0o755))])
            entries = ["/usr/bin/sh"]
            key = shell_layer.key(self.PIN, entries)
            with mock.patch.object(shell_layer, "ROOT", tmp / "fixed"), \
                    mock.patch.object(shell_layer, "layers", return_value=[blob]) as fetch:
                link = shell_layer.ensure(key, entries, self.PIN, tmp / "store", None)
                self.assertEqual(link, tmp / "fixed" / key)
                self.assertEqual((link / "usr/bin/sh").read_bytes(), b"sh")
                self.assertIn("/usr/bin/sh\t/usr/bin/sh", (link / "MANIFEST").read_text())
                link.unlink()  # a cleaner took the link: the next run links the same tree again, fetching nothing
                self.assertEqual(shell_layer.ensure(key, entries, self.PIN, tmp / "store", None), link)
                self.assertEqual(fetch.call_count, 1)
                self.assertEqual(os.readlink(link), str(tmp / "store" / key))
                with self.assertRaises(SystemExit):  # the rc names a set these entries do not make
                    shell_layer.ensure(key, ["/usr/bin/sh", "/usr/bin/cat"], self.PIN, tmp / "store", None)
        self.assertNotEqual(shell_layer.key(self.PIN, entries), shell_layer.key(self.PIN | {"digest": "sha256:" + "c" * 64},
                                                                                 entries))


if __name__ == "__main__":
    unittest.main()
