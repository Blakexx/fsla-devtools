"""THE REPRODUCIBILITY CHECK, every FSLA repository's nightly (`.github/workflows/nightly-repro.yml`): the same targets
built twice, each on a fresh output base with no disk or remote cache, and every executed spawn's outputs compared by
path and digest. A difference names the mnemonic and the path; any difference fails.

    python -m fsla_devtools.graph.repro digests EXEC_LOG.json OUT.json   # one build's executed outputs, by path
    python -m fsla_devtools.graph.repro compare A.json B.json            # the two builds' outputs, compared

`digests` reads Bazel's JSON execution log (`--execution_log_json_file`, a stream of spawn objects) and keeps, for each
spawn that ran (no cache hit), each output's path, digest and the spawn's mnemonic: a few megabytes, so the build's
output base and its log are deleted before the second build and the runner holds one build's disk at a time. Standard
library only.
"""
from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Iterator
from pathlib import Path


def spawns(path: Path) -> Iterator[dict]:
    """The spawn objects of a JSON execution log, which Bazel writes one after another with no list around them."""
    decoder, text, i = json.JSONDecoder(), path.read_text(), 0
    while True:
        while i < len(text) and text[i].isspace():
            i += 1
        if i >= len(text):
            return
        obj, i = decoder.raw_decode(text, i)
        yield obj


def executed(spawn: dict) -> bool:
    """A spawn that ran here: neither a cache hit nor a remote cache's."""
    return not (spawn.get("cacheHit") or spawn.get("remoteCacheHit") or "cache hit" in spawn.get("runner", ""))


def digests(log: Path) -> dict[str, list[str]]:
    """Every executed spawn's outputs: path -> [digest, mnemonic]."""
    out: dict[str, list[str]] = {}
    for spawn in spawns(log):
        if not executed(spawn):
            continue
        for f in spawn.get("actualOutputs", []):
            digest = (f.get("digest") or {}).get("hash")
            if digest:
                out[f["path"]] = [digest, spawn.get("mnemonic", "?")]
    return out


def compare(a: dict[str, list[str]], b: dict[str, list[str]]) -> list[str]:
    """The differences between two builds' outputs: a path both produced with two digests, and a path only one
    produced (a spawn that ran in one build and not the other is a difference of its own)."""
    found = []
    for path in sorted(set(a) | set(b)):
        if path in a and path in b:
            if a[path][0] != b[path][0]:
                found.append(f"{a[path][1]}: {path} differs ({a[path][0][:12]} then {b[path][0][:12]})")
        else:
            mnemonic, which = (a[path][1], "first") if path in a else (b[path][1], "second")
            found.append(f"{mnemonic}: {path} was produced only by the {which} build")
    return found


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="command", required=True)
    d = sub.add_parser("digests", help="one build's executed outputs, from its JSON execution log")
    d.add_argument("log", type=Path)
    d.add_argument("out", type=Path)
    c = sub.add_parser("compare", help="two builds' outputs, compared by path and digest")
    c.add_argument("a", type=Path)
    c.add_argument("b", type=Path)
    a = ap.parse_args(argv)
    if a.command == "digests":
        found = digests(a.log)
        a.out.write_text(json.dumps(found, sort_keys=True) + "\n")
        print(f"repro: {len(found)} outputs of executed spawns -> {a.out}")
        return 0
    first, second = json.loads(a.a.read_text()), json.loads(a.b.read_text())
    found = compare(first, second)
    for line in found:
        print(line)
    print(f"repro: {len(set(first) | set(second))} outputs compared; {len(found)} difference(s)")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
