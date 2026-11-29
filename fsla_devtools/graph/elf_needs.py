"""THE HOST C++ TOOLCHAIN'S LIBRARIES: every library the toolset's programs load, found in its root (bazel/extensions.bzl's
`host_toolchain` tag runs this on the interpreter it is handed, standard library only, once the root is unpacked).

    python3 elf_needs.py --programs DIR... --search DIR... --root-libs DIR... --link LIBS --system SONAME...

Each ELF file under a `--programs` directory (a program, a plugin) names the libraries it loads (its dynamic section's
`DT_NEEDED`). A library is the C library's (`--system`: the machine's, loaded beside the machine's loader), on the
wrappers' search path (`--search`, and the file's own `DT_RUNPATH`/`DT_RPATH`, `$ORIGIN` read), or in the root's library
directories (`--root-libs`), where it is linked into `--link` -- the directory the wrappers put first on the search
path -- and its own libraries are read the same way. A library found nowhere is the toolset's undeclared input: the
program would load the machine's copy, or fail where there is none (a remote executor), so each is printed and the run
exits 1.
"""
from __future__ import annotations

import argparse
import os
import struct
import sys
from pathlib import Path

_ELF_MAGIC = b"\x7fELF"
_PT_LOAD, _PT_DYNAMIC = 1, 2
_DT_NULL, _DT_NEEDED, _DT_STRTAB, _DT_RPATH, _DT_RUNPATH = 0, 1, 5, 15, 29


def dynamic(path: Path) -> tuple[list[str], list[str]] | None:
    """A 64-bit little-endian ELF file's needed libraries and its run paths (`DT_RUNPATH`, else `DT_RPATH`, each split on
    `:`), or None for a file that is not one or has no dynamic section (a static program, an object, a script)."""
    with open(path, "rb") as f:
        blob = f.read()
    if blob[:4] != _ELF_MAGIC or blob[4] != 2 or blob[5] != 1:
        return None
    phoff, phentsize, phnum = struct.unpack_from("<Q", blob, 32)[0], *struct.unpack_from("<HH", blob, 54)
    loads, dyn = [], None
    for i in range(phnum):
        kind, _flags, offset, vaddr, _paddr, filesz = struct.unpack_from("<IIQQQQ", blob, phoff + i * phentsize)
        if kind == _PT_LOAD:
            loads.append((vaddr, offset, filesz))
        elif kind == _PT_DYNAMIC:
            dyn = (offset, filesz)
    if dyn is None:
        return None
    entries = []
    for at in range(dyn[0], dyn[0] + dyn[1], 16):
        tag, value = struct.unpack_from("<qQ", blob, at)
        if tag == _DT_NULL:
            break
        entries.append((tag, value))
    strtab = next((value for tag, value in entries if tag == _DT_STRTAB), None)
    if strtab is None:
        return None
    #: the string table by its address: the file offset of the load segment that holds it
    base = next(offset + strtab - vaddr for vaddr, offset, filesz in loads if vaddr <= strtab < vaddr + filesz)

    def text(value: int) -> str:
        return blob[base + value:blob.index(b"\0", base + value)].decode()

    needed = [text(value) for tag, value in entries if tag == _DT_NEEDED]
    runpath = [text(value) for tag, value in entries if tag == _DT_RUNPATH] or \
              [text(value) for tag, value in entries if tag == _DT_RPATH]
    return needed, [p for entry in runpath for p in entry.split(":") if p]


def resolve(programs: list[Path], search: list[Path], root_libs: list[Path], link: Path,
            system: set[str]) -> list[str]:
    """Every library the programs load, linked into `link` where only the root's library directories hold it; the
    unresolved, each as `<file>: <library>`."""
    files = sorted(p for d in programs for p in d.rglob("*") if p.is_file() and not p.is_symlink())
    todo = [p for p in files if dynamic(p) is not None]
    seen, missing = set(), []
    link.mkdir(parents=True, exist_ok=True)
    while todo:
        path = todo.pop()
        if path.resolve() in seen:
            continue
        seen.add(path.resolve())
        needed, runpath = dynamic(path)
        where = [Path(p.replace("$ORIGIN", str(path.parent)).replace("${ORIGIN}", str(path.parent))) for p in runpath]
        for name in needed:
            if name in system:
                continue
            found = next((d / name for d in where + [link] + search if (d / name).exists()), None)
            if found is None:
                held = next((d / name for d in root_libs if (d / name).exists()), None)
                if held is None:
                    missing.append(f"{path}: {name}")
                    continue
                (link / name).symlink_to(os.path.relpath(held, link))
                found = link / name
            todo.append(found)
    return missing


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="elf_needs.py")
    ap.add_argument("--programs", type=Path, nargs="+", required=True, help="the directories whose ELF files are read")
    ap.add_argument("--search", type=Path, nargs="*", default=[], help="the wrappers' search path beside `--link`")
    ap.add_argument("--root-libs", type=Path, nargs="+", required=True, help="the root's library directories")
    ap.add_argument("--link", type=Path, required=True, help="where a library only the root's directories hold is linked")
    ap.add_argument("--system", nargs="+", required=True, help="the C library's sonames: the machine's")
    a = ap.parse_args(argv)
    missing = resolve(a.programs, a.search, a.root_libs, a.link, set(a.system))
    for line in missing:
        print(f"unresolved: {line}")
    print(f"{len(list(a.link.iterdir()))} libraries linked into {a.link}")
    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
