"""THE RECORD OF A BUILD OUTPUT: what a `results_store` target makes of each file of its source -- a sample directory
(`fsla_devtools.results.store_step`) its store step stores at the store target's label, unless the store already holds
that outcome.

    bazel build //measure:store_static_manifest      # record each static manifest, or nothing where the store holds it
    bazel build //measure:static_manifest            # the output alone, stored nowhere
    python -m fsla_devtools.record --record PATH --out DIR NAME=PATH...   # the action that writes the sample directories

`bazel/defs.bzl`'s `results_store` builds `<name>.record.json`: the source's label, the store target's own label
(which keys its samples), the digest of every input the source's output depends on (the `inputs` it names, and an
instrument's tool, files and environment), each output file of the source, and the workspace's stamp. Each output
file is one sample: its SEMANTICS are the source, the file's name, the inputs' digests (and an instrument's arguments),
so the same output of the same inputs has the same key; its PROVENANCE is the stamped commit; its run is the store
step's. The store step stores it `unless_stored`: when a sample of that key already holds the outcome nothing is
stored, so a second build stores nothing, into whatever store the machine mounts. An instrument's refusal (`{"refused":
WHY}`) is a failed sample naming why. An instrument on the device is a device action (`instrument(needs = ...)`), its
output an ordinary build output, recorded as any other.
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

from .instrument import REFUSED
from .results.store_step import write_sample


def semantics(record: dict, output: dict) -> dict:
    """What one output file is: its source, its name, the digests of what it depends on, an instrument's arguments."""
    blob = {"source": record["source"], "file": output["name"], "inputs": record["inputs"]}
    if record.get("instrument") is not None:
        blob["args"] = record["instrument"]["args"]
    return blob


def refusal(record: dict, path: Path) -> str | None:
    """An instrument's refusal of one output file, as the failed sample's error; None where the file is its output."""
    if record.get("instrument") is not None:
        produced = json.loads(path.read_text())
        if isinstance(produced, dict) and REFUSED in produced:
            return f"refused: {produced[REFUSED]}"
    return None


def samples(record: dict, files: dict[str, Path], out: Path) -> list[Path]:
    """Each output file of the record as a sample directory under `out` (one a file, in the record's order): a copy of
    the file and its `sample.json`, stored unless the store holds it."""
    provenance = {"checkouts": {record["source"]: record["stamp"]}}
    made = []
    for i, output in enumerate(record["outputs"]):
        directory = out / f"{i:04d}"
        directory.mkdir(parents=True)
        source = files[output["name"]]
        why = refusal(record, source)
        name = None
        if why is None:
            name = "output" + Path(output["name"]).suffix
            shutil.copyfile(source, directory / name)
        write_sample(directory, label=record["label"], semantics=semantics(record, output), provenance=provenance,
                     output=name, error=why, unless_stored=True)
        made.append(directory)
    return made


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="python -m fsla_devtools.record")
    ap.add_argument("--record", type=Path, required=True, help="the record's description (`<name>.record.json`)")
    ap.add_argument("--out", type=Path, required=True, help="the directory of sample directories (the action's output)")
    ap.add_argument("files", nargs="*", help="each output file as NAME=PATH, its name in the record and its path")
    a = ap.parse_args(argv)
    record = json.loads(a.record.read_text())
    files = dict(f.split("=", 1) for f in a.files)
    missing = sorted({o["name"] for o in record["outputs"]} - set(files))
    if missing:
        raise SystemExit(f"record: the outputs {missing} were handed no file")
    a.out.mkdir(parents=True, exist_ok=True)
    samples(record, {name: Path(path) for name, path in files.items()}, a.out)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))


__all__ = ["main", "refusal", "samples", "semantics"]
