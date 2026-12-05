"""AN INSTRUMENT RUN: a tool over the files it reads, laid out as a tree, its JSON the instrument's output.

    python -m fsla_devtools.instrument --files LIST --tool PATH --out FILE [--device] -- ARGS...

`bazel/defs.bzl`'s `instrument` rule names a tool, its arguments and the files it reads; this module copies each
file to its path in a fresh tree (links followed, so a tool resolving its own path finds the tree and never the checkout
the files link into), and runs the tool there on the environment's interpreter with the tree as its import path:
`TOOL ARGS... --json OUT`. The tool's contract: it writes its JSON to `OUT` and exits 0; a tool that cannot run on what it
was handed (a binary that lacks what it reads, a host without the device it needs) writes `{"refused": WHY}` and exits 0,
so the refusal is the instrument's recorded output and stops nothing else; a tool that crashes, or exits 0 without its
JSON, fails. The rule's action runs it for an instrument without a device, its output a build output; an instrument on
the device runs in the run phase of the store target that records it (`fsla_devtools.record`), since a build phase holds
the quiet lock and the GPU taken under it deadlocks against a measurement, which takes the GPU first. An instrument
without a device sees none, and no machine's dev config reaches it (its home is the tree's own); a device instrument
runs in the run's environment and takes the machine's locks itself. Every tool keeps its JIT cache in its own scratch
(`TRITON_CACHE_DIR`), and a device tool whose rule names the interpreter's headers is handed the graph's compiler
(`--cc`, its `CC`) and their directory (`--python-include`, its `CPATH`), as a device test is (`bazel/private/build/
device.bzl`'s `device_jit`): Triton compiles its driver's C when a kernel first runs, and the machine's compiler on
`PATH` finds no `Python.h` of the pinned interpreter.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

#: the key of a refusal: `{"refused": WHY}` is an instrument's output when it cannot run
REFUSED = "refused"


def lay_out(files: list[tuple[str, str]], tree: Path) -> None:
    """Each `(path in the tree, source)` copied to its path under `tree`, links followed."""
    for path, source in files:
        dest = tree / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, dest)
        shutil.copymode(source, dest)


def run(files: list[tuple[str, str]], tool: str, args: list[str], out: Path, *, python: str, device: bool,
        cc: str | None = None, python_include: str | None = None, keep: Path | None = None) -> dict:
    """The tool run over `files` in a fresh tree, its JSON written to `out` and returned; `cc` and `python_include` (paths
    from the action's directory) its JIT's compiler and headers; `keep`, a directory the tool writes what it keeps beside its
    JSON into (`--dir`, an action's second output)."""
    out = out.absolute()
    keep = keep.absolute() if keep else None
    out.unlink(missing_ok=True)
    with tempfile.TemporaryDirectory(prefix="instrument-") as scratch:
        tree = Path(scratch) / "tree"
        lay_out(files, tree)
        env = dict(os.environ) if device else {"HOME": str(Path(scratch) / "home"), "CUDA_VISIBLE_DEVICES": ""}
        env.update(PYTHONPATH=str(tree), PYTHONDONTWRITEBYTECODE="1",
                   PATH=os.pathsep.join([str(Path(python).parent), "/usr/bin", "/bin"]),
                   TRITON_CACHE_DIR=str(Path(scratch) / "triton-cache"))
        #: absolute, since the tool runs in the tree, not the action's directory the paths are relative to
        if cc:
            env["CC"] = str(Path(cc).absolute())
        if python_include:
            env["CPATH"] = str(Path(python_include).absolute())
        kept = ["--dir", str(keep)] if keep else []
        done = subprocess.run([python, tool, *args, *kept, "--json", str(out)], cwd=tree, env=env, check=False)
    if done.returncode:
        raise SystemExit(f"instrument: {tool} exited {done.returncode}")
    if not out.is_file():
        raise SystemExit(f"instrument: {tool} exited 0 and wrote no JSON to the path after --json")
    if keep and not keep.is_dir():
        raise SystemExit(f"instrument: {tool} exited 0 and left no directory at the path after --dir")
    return json.loads(out.read_text())


def read_files(listing: Path) -> list[tuple[str, str]]:
    """A file list: alternate lines, a path in the tree and its source."""
    lines = listing.read_text().splitlines()
    return list(zip(lines[0::2], lines[1::2], strict=True))


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="python -m fsla_devtools.instrument")
    ap.add_argument("--files", type=Path, required=True, help="the file list: a path in the tree, then its source")
    ap.add_argument("--tool", required=True, help="the tool's path in the tree")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--device", action="store_true", help="the tool sees the machine's devices")
    ap.add_argument("--cc", help="the compiler the tool's JIT is handed (`CC`)")
    ap.add_argument("--python-include", help="the directory of the interpreter's headers the JIT compiles against (`CPATH`)")
    ap.add_argument("--dir", type=Path, help="a directory the tool writes what it keeps into, handed to it as `--dir`")
    ap.add_argument("args", nargs="*", help="the tool's arguments, after --")
    a = ap.parse_args(argv)
    output = run(read_files(a.files), a.tool, a.args, a.out, python=sys.executable, device=a.device, cc=a.cc,
                 python_include=a.python_include, keep=a.dir)
    if isinstance(output, dict) and REFUSED in output:
        print(f"instrument: {a.tool} refused: {output[REFUSED]}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))


__all__ = ["REFUSED", "lay_out", "main", "read_files", "run"]
