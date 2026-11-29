"""THE STORE STEP: the one program that writes a result into the store, run as a sandboxed action whose only host input
is the results mount (bazel/private/build/store.bzl).

    python -m fsla_devtools.results.store_step --records DIR --receipt OUT SAMPLES...

What it stores is a SAMPLE DIRECTORY, the contract every measuring action writes its result in (a device session, a
build output's record, a lab's run): `sample.json` (`SAMPLE`) beside the files it names --

    label          the producing target's label, which the sample is filed under (`@<workspace>//<package>:<name>`)
    semantics      what it is a measurement of; their digest is the key
    provenance     the checkouts and commits it ran (`checkout()`, a bundle's stamp), the run that measured it, the host
                   it ran on where that is not the machine that stores it
    run            the run that measured it (`run_id()`), or null: the store step names it (one run an invocation,
                   `<run>.<i>` after it where the invocation stores several)
    output         the file of the directory that is its output -- or null, with `error` the failure it stored
    parts          the files of the directory the same execution wrote beside its output, by their names
    extra          what the sample keeps as given (a session's `summary`)
    timing         a timing, which names the commit of every checkout it ran (`Store.put(timing=True)`)
    unless_stored  store nothing when a sample of these semantics already holds this outcome (a build output's
                   record); else a sample whose run the label already holds is the one stored before

-- written by `write_sample`. A directory holding no `sample.json` is a set of them: each of its directories that holds
one, in name order. The step reads each, copies its files out of the action's inputs (a link is never moved into the
store), and puts it at its label in `--records` (the results mount, `fsla_devtools.graph.platforms.RESULTS_RECORDS`),
then writes the receipt: per sample its label, its run and whether it was stored now. A record carries no machine path
(`Store.put` refuses one), so a sample's files and fields are what the measuring action made them, never the store
step's paths.
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
from pathlib import Path

from .store import Store, run_id

#: a sample directory's description, beside the files it names
SAMPLE = "sample.json"
#: its fields, the required ones first
REQUIRED = ("label", "semantics", "provenance")
OPTIONAL = ("run", "output", "error", "parts", "extra", "timing", "unless_stored")


def write_sample(directory: Path, *, label: str, semantics: dict, provenance: dict, run: str | None = None,
                 output: str | None = None, error: str | None = None, parts: list[str] | None = None,
                 extra: dict | None = None, timing: bool = False, unless_stored: bool = False) -> Path:
    """`directory/sample.json`, describing a sample whose files the measuring action wrote into `directory` (`output`
    and `parts` by their names in it); the directory is made where it is missing."""
    if (output is None) == (error is None):
        raise ValueError(f"{label}: a sample is exactly one of an output or an error")
    for name in [output, *(parts or [])]:
        if name is not None and not (directory / name).is_file():
            raise ValueError(f"{label}: {name} is no file of the sample's directory")
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / SAMPLE
    path.write_text(json.dumps({"label": label, "semantics": semantics, "provenance": provenance, "run": run,
                                "output": output, "error": error, "parts": sorted(parts or []), "extra": extra or {},
                                "timing": timing, "unless_stored": unless_stored}, indent=1, sort_keys=True) + "\n")
    return path


def samples(directories: list[Path]) -> list[Path]:
    """Each sample directory of `directories`: one that holds `sample.json`, else each of its directories that does."""
    found = []
    for d in directories:
        if (d / SAMPLE).is_file():
            found.append(d)
            continue
        inner = sorted(p for p in d.iterdir() if (p / SAMPLE).is_file()) if d.is_dir() else []
        if not inner:
            raise SystemExit(f"store step: {d} holds no {SAMPLE}, nor does any directory in it")
        found += inner
    return found


def read(directory: Path) -> dict:
    """A sample directory's description, its fields checked."""
    blob = json.loads((directory / SAMPLE).read_text())
    missing, unknown = [k for k in REQUIRED if k not in blob], sorted(set(blob) - set(REQUIRED + OPTIONAL))
    if missing or unknown:
        raise SystemExit(f"store step: {directory / SAMPLE} " + (f"lacks {missing}" if missing else f"holds {unknown}"))
    return blob


def store(directory: Path, records: Path, run: str) -> dict:
    """One sample directory put at its label in `records` (`run` names it where the sample does not): its receipt row,
    `stored` False where the store held it already."""
    sample = read(directory)
    label = sample["label"]
    named = sample.get("run") or run
    target = Store(label, records)
    if not sample.get("unless_stored") and (target.dir / f"{named}.json").is_file():
        return {"label": label, "run": named, "stored": False, "why": "the label holds this run"}
    with tempfile.TemporaryDirectory(prefix="store-step-") as scratch:
        #: the action's inputs are links into Bazel's tree, never moved: each file is copied, its link followed
        def copied(name: str) -> Path:
            dest = Path(scratch) / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(directory / name, dest)
            return dest

        outcome = ({"output_file": copied(sample["output"])} if sample.get("output") is not None
                   else {"error": sample["error"]})
        parts = {name: copied(name) for name in sample.get("parts") or []}
        put = target.put(sample["semantics"], provenance=sample["provenance"], run=named, parts=parts or None,
                         timing=bool(sample.get("timing")), unless_stored=bool(sample.get("unless_stored")),
                         **outcome, **(sample.get("extra") or {}))
    if put is None:
        return {"label": label, "run": named, "stored": False, "why": "the label holds this outcome"}
    return {"label": label, "run": put["run"], "stored": True, "ok": put["ok"]}


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="python -m fsla_devtools.results.store_step")
    ap.add_argument("--records", type=Path, required=True, help="the store's records directory: the results mount")
    ap.add_argument("--receipt", type=Path, required=True, help="what was stored, as JSON (the action's output)")
    ap.add_argument("samples", nargs="+", type=Path, help="sample directories, or directories of them")
    a = ap.parse_args(argv)
    if not a.records.is_dir():
        raise SystemExit(f"store step: {a.records} is no directory: the results mount is missing (the dev config names "
                         "no store, or its checkout has no records/)")
    found = samples(a.samples)
    run = run_id()
    rows = [store(d, a.records, run if len(found) == 1 else f"{run}.{i}") for i, d in enumerate(found)]
    for row in rows:
        print(f"stored: {row['label']} sample {row['run']}" + ("" if row["ok"] else " (a failure)") if row["stored"]
              else f"already stored: {row['label']} ({row['why']})")
    a.receipt.write_text(json.dumps(rows, indent=1, sort_keys=True) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))


__all__ = ["OPTIONAL", "REQUIRED", "SAMPLE", "main", "read", "samples", "store", "write_sample"]
