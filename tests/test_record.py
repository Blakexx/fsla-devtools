"""An instrument run and a build output's record (`fsla_devtools.instrument`, `fsla_devtools.record`), on temporary
trees and a temporary store (no GPU): a tool runs in a tree of copies, never the files it was linked from, sees no device
and no machine's home unless it is a device instrument, and its refusal is its output while a crash or a missing JSON
fails; a record makes each output a sample directory, which the store step stores once -- the same outcome again stores
nothing -- and a refusal as a failed sample naming why. `python -m unittest tests.test_record`"""
from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

from fsla_devtools import instrument, record
from fsla_devtools.results import Store, key, store_step

STAMP = {"git_sha": "a" * 40, "branch": "main", "checkout": "tip", "diff_sha256": None}
#: the store target's own label, which keys its samples
LABEL = "@fsla//measure:store_manifest"
#: a tool that reports where it ran and what it saw, or refuses or fails as its first argument says
TOOL = """\
import json, os, sys
from pathlib import Path
out = Path(sys.argv[sys.argv.index("--json") + 1])
how = sys.argv[1]
if how == "crash":
    sys.exit(3)
if how == "silent":
    sys.exit(0)
if how == "refuse":
    out.write_text(json.dumps({"refused": "no such kernel"}))
    sys.exit(0)
if how == "count":
    out.write_text(json.dumps({"data": Path("data.txt").read_text()}))
    sys.exit(0)
if how == "keep":
    kept = Path(sys.argv[sys.argv.index("--dir") + 1])
    kept.mkdir(parents=True, exist_ok=True)
    (kept / "kept.txt").write_text("kept")
    out.write_text(json.dumps({"kept": str(kept)}))
    sys.exit(0)
out.write_text(json.dumps({"here": str(Path(__file__).resolve().parent), "data": Path("data.txt").read_text(),
                           "devices": os.environ.get("CUDA_VISIBLE_DEVICES"), "home": os.environ.get("HOME"),
                           "marker": os.environ.get("RECORD_TEST_MARKER"), "cc": os.environ.get("CC"),
                           "cpath": os.environ.get("CPATH"), "jit_cache": os.environ.get("TRITON_CACHE_DIR")}))
"""


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.source = self.dir / "checkout"
        self.source.mkdir()
        (self.source / "tool.py").write_text(TOOL)
        (self.source / "data.txt").write_text("read")
        #: the files reach the instrument as links into the checkout, as an action's inputs and a run's runfiles do
        self.links = self.dir / "links"
        self.links.mkdir()
        for name in ("tool.py", "data.txt"):
            (self.links / name).symlink_to(self.source / name)
        self.files = [("tool.py", str(self.links / "tool.py")), ("data.txt", str(self.links / "data.txt"))]

    def tearDown(self) -> None:
        self.tmp.cleanup()


class InstrumentRun(Base):
    def run_tool(self, how: str, device: bool = False) -> dict:
        return instrument.run(self.files, "tool.py", [how], self.dir / "out.json", python=sys.executable, device=device)

    def test_the_tool_runs_in_a_tree_of_copies_and_sees_no_device_or_home(self) -> None:
        out = self.run_tool("report")
        self.assertNotEqual(Path(out["here"]), self.source.resolve())
        self.assertEqual(out["data"], "read")
        self.assertEqual(out["devices"], "")
        self.assertNotEqual(out["home"], os.environ.get("HOME"))
        self.assertIsNone(out["marker"])

    def test_a_tool_keeps_a_directory_beside_its_json_where_it_is_handed_one(self) -> None:
        kept = self.dir / "kept"
        out = instrument.run(self.files, "tool.py", ["keep"], self.dir / "out.json", python=sys.executable, device=False,
                             keep=kept)
        self.assertEqual((Path(out["kept"]), (kept / "kept.txt").read_text()), (kept, "kept"))
        with self.assertRaisesRegex(SystemExit, "left no directory at the path after --dir"):
            instrument.run(self.files, "tool.py", ["count"], self.dir / "out.json", python=sys.executable, device=False,
                           keep=self.dir / "never")

    def test_a_device_instrument_runs_in_the_runs_environment(self) -> None:
        os.environ["RECORD_TEST_MARKER"] = "seen"
        try:
            out = self.run_tool("report", device=True)
        finally:
            del os.environ["RECORD_TEST_MARKER"]
        self.assertEqual(out["marker"], "seen")

    def test_a_device_tool_is_handed_its_jits_compiler_and_headers_and_every_tool_its_own_jit_cache(self) -> None:
        """Triton compiles its driver's C when a kernel first runs: a device tool gets the graph's compiler and the
        interpreter's headers as absolute paths (it runs in the tree, not the action's directory), as a device test
        does, and a JIT cache inside its own scratch, never the home's."""
        here = Path.cwd()
        os.chdir(self.dir)
        try:
            out = instrument.run(self.files, "tool.py", ["report"], self.dir / "out.json", python=sys.executable,
                                 device=True, cc="toolchain/bin/clang", python_include="python/include/python3.11")
        finally:
            os.chdir(here)
        self.assertEqual(out["cc"], str(self.dir / "toolchain/bin/clang"))
        self.assertEqual(out["cpath"], str(self.dir / "python/include/python3.11"))
        bare = self.run_tool("report")
        for seen in (out, bare):
            self.assertEqual(Path(seen["jit_cache"]).name, "triton-cache")
            self.assertEqual(Path(seen["jit_cache"]).parent, Path(seen["here"]).parent)

    def test_a_refusal_is_the_output_and_a_crash_or_a_missing_json_fails(self) -> None:
        self.assertEqual(self.run_tool("refuse"), {"refused": "no such kernel"})
        for how in ("crash", "silent"):
            with self.assertRaises(SystemExit):
                self.run_tool(how)


class Record(Base):
    """A build output's record: each output file a sample directory (`fsla_devtools.record`, the build's action), which
    the store step (`fsla_devtools.results.store_step`, the store target's action) stores once."""

    def setUp(self) -> None:
        super().setUp()
        self.out = self.dir / "out"
        self.out.mkdir()
        self.store_root = self.dir / "records"
        self.store_root.mkdir()
        self.built = 0

    def described(self, outputs: list[str], instrument_args: list[str] | None = None) -> Path:
        blob = {"source": "//:manifest", "label": LABEL, "inputs": {"//:library": "d" * 64},
                "outputs": [{"name": name} for name in outputs],
                "instrument": None if instrument_args is None else {"args": instrument_args}, "stamp": STAMP}
        path = self.dir / "record.json"
        path.write_text(json.dumps(blob))
        return path

    def store(self, record_path: Path, files: dict[str, Path]) -> str:
        """The record's two actions: its samples written, then the store step over them."""
        self.built += 1
        samples = self.dir / f"samples{self.built}"
        self.assertEqual(record.main(["--record", str(record_path), "--out", str(samples),
                                      *(f"{name}={path}" for name, path in files.items())]), 0)
        printed = io.StringIO()
        with contextlib.redirect_stdout(printed):
            self.assertEqual(store_step.main(["--records", str(self.store_root), "--receipt",
                                              str(self.dir / f"receipt{self.built}.json"), str(samples)]), 0)
        return printed.getvalue()

    def samples(self) -> list[dict]:
        return Store(LABEL, self.store_root).samples()

    def test_a_build_output_is_stored_once_keyed_by_what_it_depends_on(self) -> None:
        built = self.out / "m.json"
        built.write_text('{"kernels": 3}\n')
        path = self.described(["out/m.json"])
        self.assertIn(f"stored: {LABEL} sample ", self.store(path, {"out/m.json": built}))
        self.assertIn("already stored", self.store(path, {"out/m.json": built}))
        self.assertTrue(built.exists())
        (sample,) = self.samples()
        self.assertEqual(sample["semantics"],
                         {"source": "//:manifest", "file": "out/m.json", "inputs": {"//:library": "d" * 64}})
        self.assertEqual(sample["key"], key(sample["semantics"]))
        self.assertEqual(sample["provenance"]["checkouts"], {"//:manifest": STAMP})
        self.assertEqual(Store(LABEL, self.store_root).output(sample).read_text(), '{"kernels": 3}\n')
        built.write_text('{"kernels": 4}\n')
        self.store(path, {"out/m.json": built})
        self.assertEqual(len(self.samples()), 2)

    def test_several_outputs_are_samples_of_one_run(self) -> None:
        files = {}
        for name in ("a", "b"):
            files[f"out/{name}.json"] = self.out / f"{name}.json"
            files[f"out/{name}.json"].write_text(json.dumps({name: 1}))
        self.store(self.described(sorted(files)), files)
        runs = sorted(s["run"] for s in self.samples())
        self.assertEqual([r.rsplit(".", 1)[1] for r in runs], ["0", "1"])
        self.assertEqual(len({r.rsplit(".", 1)[0] for r in runs}), 1)

    def test_an_instruments_refusal_is_a_failed_sample_naming_why(self) -> None:
        refused = self.out / "i.json"
        refused.write_text(json.dumps({"refused": "no such kernel"}))
        path = self.described(["out/i.json"], [])
        self.store(path, {"out/i.json": refused})
        self.assertIn("already stored", self.store(path, {"out/i.json": refused}))
        (sample,) = self.samples()
        self.assertFalse(sample["ok"])
        self.assertEqual(sample["error"], "refused: no such kernel")

    def test_an_output_handed_no_file_is_refused(self) -> None:
        with self.assertRaises(SystemExit):
            record.main(["--record", str(self.described(["out/m.json"])), "--out", str(self.dir / "samples")])


class StoreStep(unittest.TestCase):
    """The store step over sample directories (`fsla_devtools.results.store_step`): a sample is put at its label, its
    files copied out of the action's inputs (links followed, never moved); a sample whose run the label holds is the
    one stored before; it refuses a records directory that is not there (no results mount)."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.records = self.dir / "records"
        self.records.mkdir()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def step(self, *dirs: Path, records: Path | None = None) -> list[dict]:
        receipt = self.dir / "receipt.json"
        with contextlib.redirect_stdout(io.StringIO()):
            store_step.main(["--records", str(records or self.records), "--receipt", str(receipt),
                             *(str(d) for d in dirs)])
        return json.loads(receipt.read_text())

    def test_a_measured_sample_is_stored_once_by_its_run_its_files_copied_through_links(self) -> None:
        made = self.dir / "made"
        made.mkdir()
        (made / "session.json").write_text('{"samples": [1]}')
        (made / "trace.json").write_text("{}")
        measured = self.dir / "measured"
        measured.mkdir()
        #: an action's inputs are links into Bazel's tree
        for name in ("session.json", "trace.json"):
            (measured / name).symlink_to(made / name)
        provenance = {"host": "box", "checkouts": {"//:a": STAMP}}
        store_step.write_sample(measured, label=LABEL, semantics={"entries": 1}, provenance=provenance,
                                run="20261129T000000Z-abcdef12", output="session.json", parts=["trace.json"],
                                timing=True, extra={"summary": {"samples": 1}})
        (row,) = self.step(measured)
        self.assertEqual(row, {"label": LABEL, "run": "20261129T000000Z-abcdef12", "stored": True, "ok": True})
        (again,) = self.step(measured)
        self.assertFalse(again["stored"])
        (sample,) = Store(LABEL, self.records).samples()
        self.assertEqual((sample["provenance"]["host"], sample["summary"], sample["parts"]),
                         ("box", {"samples": 1}, ["trace.json"]))
        self.assertTrue((made / "session.json").is_file())
        self.assertFalse(Store(LABEL, self.records).output(sample).is_symlink())

    def test_a_sample_is_exactly_one_of_an_output_or_an_error_and_names_files_it_holds(self) -> None:
        with self.assertRaises(ValueError):
            store_step.write_sample(self.dir / "x", label=LABEL, semantics={}, provenance={})
        with self.assertRaises(ValueError):
            store_step.write_sample(self.dir / "x", label=LABEL, semantics={}, provenance={}, output="absent.json")

    def test_no_records_directory_no_sample_or_an_unknown_field_is_refused(self) -> None:
        sample = self.dir / "s"
        store_step.write_sample(sample, label=LABEL, semantics={}, provenance={}, error="failed")
        with self.assertRaises(SystemExit):
            self.step(sample, records=self.dir / "unmounted")
        with self.assertRaises(SystemExit):
            self.step(self.dir / "records")
        blob = json.loads((sample / store_step.SAMPLE).read_text())
        (sample / store_step.SAMPLE).write_text(json.dumps({**blob, "where": "/elsewhere"}))
        with self.assertRaises(SystemExit):
            self.step(sample)


if __name__ == "__main__":
    unittest.main()
