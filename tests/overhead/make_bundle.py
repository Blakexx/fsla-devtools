"""THE OVERHEAD PROBE'S SYNTHETIC BUNDLES (T404; tests/overhead/probe.bzl): `--bundles` directories each of `--files`
files and about `--mb` MB -- one library-sized binary and the rest small sources (two in three a Python module that
compiles), as an fsla bundle is (652 files, 11.7 MB at fsla 5e311cb9) -- whose bytes are drawn from `--seed`, so a new
seed is a bundle no store holds and the same seed the one it already does.

    make_bundle.py --out DIR --seed S [--bundles 2] [--files 652] [--mb 11.7]
"""
from __future__ import annotations

import argparse
import os
import random
import sys


def source(rng: random.Random, size: int, tag: str) -> bytes:
    lines, n = [f"# {tag}\n"], 0
    while sum(map(len, lines)) < size:
        lines.append(f"def f{n}(x):\n    return x * {rng.random()!r} + {rng.getrandbits(48)}\n\n")
        n += 1
    return "".join(lines).encode()


def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--out", required=True)
    p.add_argument("--seed", required=True)
    p.add_argument("--bundles", type=int, default=2)
    p.add_argument("--files", type=int, default=652)
    p.add_argument("--mb", type=float, default=11.7)
    a = p.parse_args(argv)
    for b in range(a.bundles):
        rng = random.Random(f"{a.seed}/{b}")
        top = os.path.join(a.out, f"bundle{b}")
        small = [min(200_000, int(rng.lognormvariate(8.3, 1.0))) for _ in range(a.files - 1)]
        big = max(1, int(a.mb * 1e6) - sum(small))
        for i, size in enumerate(small):
            folder = os.path.join(top, f"pkg{i % 24}")
            os.makedirs(folder, exist_ok=True)
            tag = f"{a.seed} bundle{b} file{i}"
            if i % 3 != 2:
                data, name = source(rng, size, tag), f"m{i}.py"
            else:
                data, name = (tag + "\n").encode() + rng.randbytes(size), f"d{i}.bin"
            with open(os.path.join(folder, name), "wb") as f:
                f.write(data)
        with open(os.path.join(top, "lib.so"), "wb") as f:
            f.write(rng.randbytes(big))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
