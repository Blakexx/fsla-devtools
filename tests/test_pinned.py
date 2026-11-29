"""The pinned releases outside the graph (fsla_devtools.pinned) and the bootstrap: a release is installed in its pin's
folder only when its bytes are the pin's digest, `bazel` is linked to the pinned bazelisk and nothing else at its path is
overwritten, and a binary's version is its pin's only when it is the pinned release. The releases are local files
(file:// URLs), so no test downloads."""
from __future__ import annotations

import hashlib
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from fsla_devtools import config, pinned


class Machine(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.tools, self.link = self.root / "tools", self.root / "bin" / "bazel"
        (self.root / "config").mkdir()
        (self.root / "config" / "host.json").write_text(json.dumps({"tools_dir": str(self.tools),
                                                                    "bazel": str(self.link)}))
        patcher = mock.patch.dict(os.environ, {config.POINTER: str(self.root / "config")})
        patcher.start()
        self.addCleanup(patcher.stop)
        config.reload()
        self.addCleanup(config.reload)

    def release(self, body: bytes, sha256: str | None = None) -> dict:
        """A bare-binary pin of a local release whose digest is `sha256` (by default its own)."""
        asset = self.root / "release" / "tool-linux-amd64"
        asset.parent.mkdir(exist_ok=True)
        asset.write_bytes(body)
        return {"version_string": "tool 1.0", "release_asset": asset.name, "release_url": asset.as_uri(),
                "asset_kind": "binary", "asset_sha256": sha256 or hashlib.sha256(body).hexdigest(),
                "archive_root": "tool-1.0", "binary_path": "tool"}

    def pins(self, **by_name: dict):
        return mock.patch.object(pinned, "read_pin", lambda name: by_name[name])


class Install(Machine):
    def test_a_release_is_installed_in_its_pins_folder_when_its_bytes_are_the_pins_digest(self):
        pin = self.release(b"#!/bin/sh\necho tool 1.0\n")
        with self.pins(tool=pin), redirect_stdout(io.StringIO()):
            pinned.install("tool")
            binary = pinned.installed("tool")
            self.assertEqual(binary, self.tools / "tool-1.0" / "tool")
            self.assertTrue(os.access(binary, os.X_OK))
            self.assertEqual(pinned.version("tool", str(binary)), "tool 1.0")

    def test_a_release_whose_bytes_are_not_the_pins_digest_is_refused_and_not_installed(self):
        pin = self.release(b"#!/bin/sh\necho tool 1.0\n", sha256="0" * 64)
        with self.pins(tool=pin), self.assertRaises(SystemExit) as refused:
            pinned.install("tool")
        self.assertIn("is not the pin's", str(refused.exception))
        self.assertFalse((self.tools / "tool-1.0" / "tool").exists())

    def test_a_tarball_with_no_folder_of_its_own_unpacks_into_its_pins_folder(self):
        """NativeLink's release: the binary, its LICENSE and README at the archive's top."""
        import tarfile

        asset = self.root / "release" / "nativelink-1.9.0-x86_64-unknown-linux-musl.tar.gz"
        asset.parent.mkdir(exist_ok=True)
        with tarfile.open(asset, "w:gz") as tf:
            for name, body, mode in (("nativelink", b"#!/bin/sh\necho nativelink 1.9.0\n", 0o755), ("LICENSE", b"l", 0o644)):
                info = tarfile.TarInfo(name)
                info.size, info.mode = len(body), mode
                tf.addfile(info, io.BytesIO(body))
        pin = {"version_string": "nativelink 1.9.0", "release_asset": asset.name, "release_url": asset.as_uri(),
               "asset_sha256": hashlib.sha256(asset.read_bytes()).hexdigest(), "archive_root": "nativelink-1.9.0",
               "binary_path": "nativelink"}
        with self.pins(nativelink=pin), redirect_stdout(io.StringIO()):
            pinned.ensure("nativelink")
            self.assertEqual(pinned.installed("nativelink"), self.tools / "nativelink-1.9.0" / "nativelink")
            self.assertEqual(pinned.version("nativelink", str(pinned.installed("nativelink"))), "nativelink 1.9.0")
        self.assertTrue((self.tools / "nativelink-1.9.0" / "LICENSE").is_file())

    def test_ensure_installs_only_what_is_missing_or_another_version(self):
        pin = self.release(b"#!/bin/sh\necho tool 1.0\n")
        with self.pins(tool=pin), redirect_stdout(io.StringIO()) as said:
            pinned.ensure("tool")
            pinned.ensure("tool")
        self.assertEqual(said.getvalue().count("installed tool 1.0"), 1)

    def test_bazelisk_is_its_pins_version_only_by_its_digest(self):
        body = b"bazelisk"
        pin = {**self.release(body), "version_string": "bazelisk 1.30.0"}
        other = self.root / "other"
        other.write_bytes(b"another launcher")
        with self.pins(bazelisk=pin):
            self.assertEqual(pinned.version("bazelisk", str(self.root / "release" / "tool-linux-amd64")),
                             "bazelisk 1.30.0")
            self.assertTrue(pinned.version("bazelisk", str(other)).startswith("bazelisk sha256 "))
            self.assertEqual(pinned.version("bazelisk", str(self.root / "absent")), "")


class Bootstrap(Machine):
    def bazelisk(self) -> dict:
        return {**self.release(b"bazelisk"), "version_string": "bazelisk 1.30.0", "archive_root": "bazelisk-1.30.0",
                "binary_path": "bazelisk"}

    def test_the_bootstrap_installs_the_pinned_bazelisk_and_links_bazel_to_it(self):
        with self.pins(bazelisk=self.bazelisk()), redirect_stdout(io.StringIO()):
            self.assertEqual(pinned.main([]), 0)
            self.assertEqual(self.link.resolve(), (self.tools / "bazelisk-1.30.0" / "bazelisk").resolve())
            self.assertEqual(pinned.main([]), 0)

    def test_a_link_to_another_pinned_release_is_replaced(self):
        old = self.tools / "bazelisk-1.29.0" / "bazelisk"
        old.parent.mkdir(parents=True)
        old.write_bytes(b"old")
        self.link.parent.mkdir(parents=True)
        self.link.symlink_to(old)
        with self.pins(bazelisk=self.bazelisk()), redirect_stdout(io.StringIO()):
            pinned.main([])
        self.assertEqual(self.link.resolve(), (self.tools / "bazelisk-1.30.0" / "bazelisk").resolve())

    def test_anything_else_at_the_link_is_refused_and_kept(self):
        self.link.parent.mkdir(parents=True)
        self.link.write_text("a bazel of the person's own\n")
        with self.pins(bazelisk=self.bazelisk()), redirect_stdout(io.StringIO()), \
                self.assertRaises(SystemExit) as refused:
            pinned.main([])
        self.assertIn("is not the bootstrap's link", str(refused.exception))
        self.assertEqual(self.link.read_text(), "a bazel of the person's own\n")

    def test_the_bin_dir_is_the_links_directory(self):
        with redirect_stdout(io.StringIO()) as said:
            self.assertEqual(pinned.main(["--bin-dir"]), 0)
        self.assertEqual(said.getvalue().strip(), str(self.link.parent))


if __name__ == "__main__":
    unittest.main()
