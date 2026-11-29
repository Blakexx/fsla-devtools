"""The host C++ toolchain's libraries (`fsla_devtools.graph.elf_needs`) on hand-made ELF files: a program's needed library
and that library's own linked from the root's library directories, the C library left to the machine, a run path's
`$ORIGIN` read, a script skipped, and a library the root lacks reported. The real root is the `host_toolchain` tag's
fetch. `python -m unittest tests.test_elf_needs`"""
from __future__ import annotations

import struct
import tempfile
import unittest
from pathlib import Path

from fsla_devtools.graph import elf_needs

_BASE = 0x400000


def _elf(needed: list[str], runpath: str | None = None) -> bytes:
    """A 64-bit little-endian ELF file of one load segment and a dynamic section naming `needed` (and `runpath`)."""
    strtab = b"\0"
    offsets = []
    for name in needed + ([runpath] if runpath else []):
        offsets.append(len(strtab))
        strtab += name.encode() + b"\0"
    strtab_at = 64 + 2 * 56
    dynamic_at = strtab_at + len(strtab) + (-(strtab_at + len(strtab)) % 8)
    entries = [(1, offsets[i]) for i in range(len(needed))]
    if runpath:
        entries.append((29, offsets[-1]))
    entries += [(5, _BASE + strtab_at), (0, 0)]
    dynamic = b"".join(struct.pack("<qQ", tag, value) for tag, value in entries)
    total = dynamic_at + len(dynamic)
    head = b"\x7fELF\x02\x01\x01" + b"\0" * 9 + struct.pack("<HHIQQQIHHHHHH", 3, 62, 1, 0, 64, 0, 0, 64, 56, 2, 64, 0, 0)
    load = struct.pack("<IIQQQQQQ", 1, 5, 0, _BASE, _BASE, total, total, 0x1000)
    dyn = struct.pack("<IIQQQQQQ", 2, 6, dynamic_at, _BASE + dynamic_at, _BASE + dynamic_at, len(dynamic), len(dynamic), 8)
    blob = head + load + dyn + strtab
    return blob + b"\0" * (dynamic_at - len(blob)) + dynamic


class ElfNeedsTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        for d in ("bin", "lib64", "usr/lib64", "libs"):
            (self.root / d).mkdir(parents=True)

    def _write(self, path: str, blob: bytes) -> None:
        (self.root / path).write_bytes(blob)

    def _resolve(self) -> list[str]:
        r = self.root
        return elf_needs.resolve([r / "bin"], [r / "lib64"], [r / "usr/lib64"], r / "libs", {"libc.so.6"})

    def test_a_needed_library_and_its_own_are_linked_from_the_root(self):
        self._write("bin/tool", _elf(["libfoo.so.1", "libc.so.6"]))
        self._write("usr/lib64/libfoo.so.1", _elf(["libbar.so.2"]))
        self._write("usr/lib64/libbar.so.2", _elf(["libc.so.6"]))
        self.assertEqual(self._resolve(), [])
        self.assertEqual(sorted(p.name for p in (self.root / "libs").iterdir()), ["libbar.so.2", "libfoo.so.1"])
        self.assertEqual((self.root / "libs/libfoo.so.1").resolve(), (self.root / "usr/lib64/libfoo.so.1").resolve())

    def test_the_search_path_and_the_run_path_are_read_first(self):
        (self.root / "bin/plugins").mkdir()
        self._write("bin/tool", _elf(["libown.so.0", "libnear.so.0"], runpath="$ORIGIN/plugins"))
        self._write("lib64/libown.so.0", _elf([]))
        self._write("bin/plugins/libnear.so.0", _elf([]))
        self.assertEqual(self._resolve(), [])
        self.assertEqual(list((self.root / "libs").iterdir()), [])

    def test_a_library_the_root_lacks_is_reported_and_a_script_is_skipped(self):
        self._write("bin/tool", _elf(["libdebuginfod.so.1"]))
        self._write("bin/wrapper", b"#!/bin/bash\nexec tool\n")
        missing = self._resolve()
        self.assertEqual(len(missing), 1)
        self.assertTrue(missing[0].endswith("bin/tool: libdebuginfod.so.1"), missing)

    def test_a_static_program_needs_nothing(self):
        no_segments = struct.pack("<HHIQQQIHHHHHH", 2, 62, 1, 0, 64, 0, 0, 64, 56, 0, 64, 0, 0)
        self._write("bin/static", b"\x7fELF\x02\x01\x01" + b"\0" * 9 + no_segments)
        self.assertIsNone(elf_needs.dynamic(self.root / "bin/static"))
        self.assertEqual(self._resolve(), [])


if __name__ == "__main__":
    unittest.main()
