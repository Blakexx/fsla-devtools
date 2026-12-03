"""The provider's cache warm-up (fsla_devtools.graph.warmup, warm_store; gpu.warm and cold_start; box_modal.warm): a
workspace's pinned archives are its lock's wheels -- the most specific for CPython at the parse's version on linux x86_64,
by the URLs the pip facts give their digests -- and its pins' archives (the CUDA toolkit's components by its manifest
from Bazel's repository cache, the host toolchain's RPMs, a release); the front door's record is rewritten only when the
locks change and a start warms what was recorded within its days; on the provider each archive is fetched by its URL,
checked against its digest and unpacked, every file a blob at NativeLink's layout, an archive whose blobs are held is
not fetched again, none is fetched past the store's bound, and a failure fails only its archive; the warm-up's window is
out of the cold start's samples; a box warms before its worker starts, Modal its Volume from a sandbox of its own before
the GPU sandbox, none when the Volume's markers name every archive, and the session's end drops a marker whose blob it
evicted. No test reaches a network: the origins are files. `python -m unittest tests.test_warmup`"""
from __future__ import annotations

import hashlib
import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock

import fake_agent

from fsla_devtools import config
from fsla_devtools.graph import box_modal, boxes, gpu, warmup

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_rpm_root import _rpm  # noqa: E402

MODULE = '''
python = use_extension("@rules_python//python/extensions:python.bzl", "python")
python.toolchain(python_version = "3.14", is_default = True)
python.toolchain(python_version = "3.11")
environment.cuda_toolkit(
    name = "cuda_tools",
    pin = "@fsla_devtools//pins:cuda_toolkit_pin.json",
)
environment.pinned(name = "uv", pin = "@fsla_devtools//pins:uv_pin.json")
pip.parse(
    hub_name = "fsla_pypi",
    python_version = "3.11",
    requirements_lock = "//:requirements.lock",
)
'''
LOCK = """torch==2.14.0+cu130 \\
    --hash=sha256:%(torch)s
    # via -r requirements.in
hypothesis==6.1 \\
    --hash=sha256:%(h311)s \\
    --hash=sha256:%(habi3)s \\
    --hash=sha256:%(hany)s
jinja2==3.1.6 \\
    --hash=sha256:%(jinja)s
sdist-only==1.0 \\
    --hash=sha256:%(sdist)s
"""
D = {k: hashlib.sha256(k.encode()).hexdigest() for k in ("torch", "h311", "habi3", "hany", "jinja", "sdist", "other")}
FACTS = {"dist_hashes": {
    "https://download.pytorch.org/whl/cu130": {
        "torch": {"https://download-r2.pytorch.org/whl/cu130/torch-2.14.0%2Bcu130-cp311-cp311-manylinux_2_28_x86_64.whl":
                  "sha256:" + D["torch"],
                  "https://download-r2.pytorch.org/whl/cu130/torch-2.14.0%2Bcu130-cp312-cp312-manylinux_2_28_x86_64.whl":
                  "sha256:" + D["other"]},
        "jinja2": {"/whl/jinja2-3.1.6-py3-none-any.whl": ""}},
    "https://pypi.org/simple": {
        "hypothesis": {"https://files.example/hypothesis-6.1-py3-none-any.whl": "sha256:" + D["hany"],
                       "https://files.example/hypothesis-6.1-cp310-abi3-manylinux_2_17_x86_64.whl": "sha256:" + D["habi3"],
                       "https://files.example/hypothesis-6.1-cp311-cp311-manylinux_2_17_x86_64.whl": "sha256:" + D["h311"],
                       "https://files.example/hypothesis-6.1-cp311-cp311-win_amd64.whl": "sha256:" + D["other"]},
        "sdist-only": {"https://files.example/sdist-only-1.0.tar.gz": "sha256:" + D["sdist"]}}},
    "dist_filenames": {"https://download.pytorch.org/whl/cu130": {"torch": {
        "https://download-r2.pytorch.org/whl/cu130/torch-2.14.0%2Bcu130-cp311-cp311-manylinux_2_28_x86_64.whl":
        "torch-2.14.0+cu130-cp311-cp311-manylinux_2_28_x86_64.whl"}}}}


class _Machine(unittest.TestCase):
    """A dev config of its own: a build cache (the records, Bazel's repository cache) under a temporary directory."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        config.write({"build_cache": str(self.root / "cache"),
                                                          "repository_cache": str(self.root / "cache/bazel/repository"),
                                                          "agent_dir": fake_agent.locks_agent(self)}, self.root)
        patcher = mock.patch.dict(os.environ, {config.POINTER: str(self.root)})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(config.reload)
        self.addCleanup(self.tmp.cleanup)
        config.reload()

    def workspace(self, name: str = "ws", lock: str | None = None) -> Path:
        ws = self.root / name
        ws.mkdir(exist_ok=True)
        (ws / "MODULE.bazel").write_text(MODULE)
        (ws / "MODULE.bazel.lock").write_text(json.dumps({"facts": {warmup.PIP_FACTS: FACTS}}))
        (ws / "requirements.lock").write_text(lock or LOCK % D)
        return ws

    def cached(self, data: bytes) -> str:
        sha = hashlib.sha256(data).hexdigest()
        path = self.root / "cache" / "bazel" / "repository" / "content_addressable" / "sha256" / sha / "file"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return sha


class Archives(_Machine):
    def test_each_package_s_most_specific_wheel_for_the_parse_s_python_on_linux(self):
        ws = self.workspace()
        got = {w["name"]: w for w in warmup.wheels(ws, MODULE, FACTS)}
        #: the parse's 3.11: torch's cp311 wheel by the name the facts give it, never the cp312 one
        self.assertIn("torch-2.14.0+cu130-cp311-cp311-manylinux_2_28_x86_64.whl", got)
        #: its own ABI over the stable ABI over none; never another platform's
        self.assertIn("hypothesis-6.1-cp311-cp311-manylinux_2_17_x86_64.whl", got)
        self.assertEqual(sum(n.startswith("hypothesis") for n in got), 1)
        #: an index's relative URL is its host's, and a wheel it names with no digest takes the lock's one
        jinja = got["jinja2-3.1.6-py3-none-any.whl"]
        self.assertEqual((jinja["urls"], jinja["sha256"]), (["https://download.pytorch.org/whl/jinja2-3.1.6-py3-none-any.whl"],
                                                            D["jinja"]))
        #: a package with no wheel (an sdist) is no archive
        self.assertEqual(len(got), 3)
        self.assertTrue(all(w["kind"] == "zip" for w in got.values()))

    def test_the_rank_of_a_wheel_s_tags(self):
        rank = warmup.wheel_rank
        self.assertGreater(rank("a-1-cp311-cp311-manylinux_2_17_x86_64.manylinux2014_x86_64.whl", "3.11"),
                           rank("a-1-cp310-abi3-manylinux_2_17_x86_64.whl", "3.11"))
        self.assertGreater(rank("a-1-cp310-abi3-manylinux_2_17_x86_64.whl", "3.11"),
                           rank("a-1-py2.py3-none-manylinux_2_17_x86_64.whl", "3.11"))
        self.assertGreater(rank("a-1-py3-none-manylinux_2_28_x86_64.whl", "3.11"), rank("a-1-py3-none-any.whl", "3.11"))
        for unfit in ("a-1-cp312-cp312-manylinux_2_17_x86_64.whl", "a-1-cp312-abi3-manylinux_2_17_x86_64.whl",
                      "a-1-cp311-cp311-manylinux_2_17_aarch64.whl", "a-1-cp311-cp311-win_amd64.whl", "a-1.tar.gz"):
            self.assertIsNone(rank(unfit, "3.11"), unfit)

    def test_a_pin_s_archives_by_its_shape(self):
        redist = json.dumps({"cuda_nvcc": {"linux-x86_64": {"relative_path": "cuda_nvcc/linux-x86_64/nvcc.tar.xz",
                                                             "sha256": D["other"]}}}).encode()
        sha = self.cached(redist)
        pin = {"manifest_url": "https://nv.example/redist/redistrib.json", "manifest_sha256": sha,
               "components": ["cuda_nvcc", "absent"]}
        self.assertEqual(warmup.pin_archives("cuda_toolkit", pin), [
            {"sha256": D["other"], "urls": ["https://nv.example/redist/cuda_nvcc/linux-x86_64/nvcc.tar.xz"],
             "kind": "tar", "name": "cuda_toolkit:cuda_nvcc"}])
        #: a manifest whose bytes are not its digest's is no manifest
        self.assertEqual(warmup.pin_archives("cuda_toolkit", {**pin, "manifest_sha256": D["torch"],
                                                              "manifest_url": "file:///nonexistent"}), [])
        rpms = warmup.pin_archives("host_toolchain", {"rpms": [{"name": "gcc", "sha256": D["h311"], "urls": ["u1", "u2"]}]})
        self.assertEqual((rpms[0]["kind"], rpms[0]["urls"]), ("rpm", ["u1", "u2"]))
        release = warmup.pin_archives("mold", {"release_url": "https://x/mold.tar.gz", "asset_sha256": D["hany"],
                                               "release_asset": "mold.tar.gz", "mirror_urls": ["https://m/mold.tar.gz"]})
        self.assertEqual((release[0]["kind"], len(release[0]["urls"])), ("tar", 2))
        self.assertEqual(warmup.pin_archives("tool", {"release_url": "u", "asset_sha256": D["hany"],
                                                      "asset_kind": "binary"}), [])

    def test_the_workspace_s_archives_are_its_wheels_and_its_pins_each_once(self):
        found = warmup.archives(self.workspace())
        names = [a["name"] for a in found]
        #: the pins the MODULE.bazel names, read from this checkout's pins/ (uv's wheel; the toolkit's manifest is not in
        #: this machine's repository cache, and its URL is not reached: its components are none)
        self.assertIn("uv", names)
        self.assertEqual(len({a["sha256"] for a in found}), len(found))


class Record(_Machine):
    def test_a_record_is_rewritten_when_the_locks_change_and_touched_otherwise(self):
        ws = self.workspace()
        path = warmup.record(ws)
        first = json.loads(path.read_text())
        self.assertEqual(first["workspace"], str(ws.resolve()))
        os.utime(path, (time.time() - 3 * 86400,) * 2)
        with mock.patch.object(warmup, "archives", side_effect=AssertionError("re-read")):
            self.assertEqual(warmup.record(ws), path)
        #: touched: a start warms it again, and nothing was recomputed
        self.assertLess(time.time() - path.stat().st_mtime, 60)
        (ws / "requirements.lock").write_text((LOCK % D).replace("jinja2==3.1.6 \\\n    --hash=sha256:" + D["jinja"] + "\n",
                                                                 ""))
        warmup.record(ws)
        self.assertNotEqual(json.loads(path.read_text())["locks"], first["locks"])
        self.assertNotIn("jinja2-3.1.6-py3-none-any.whl", [a["name"] for a in json.loads(path.read_text())["archives"]])

    def test_a_start_warms_the_union_of_the_workspaces_recorded_within_its_days(self):
        a, b = warmup.record(self.workspace("a")), warmup.record(self.workspace("b"))
        both = warmup.manifest()
        self.assertEqual(len(both["workspaces"]), 2)
        self.assertEqual(len({x["sha256"] for x in both["archives"]}), len(both["archives"]))
        os.utime(a, (time.time() - (warmup.WARM_DAYS + 1) * 86400,) * 2)
        os.utime(b, (time.time() - (warmup.WARM_DAYS + 1) * 86400,) * 2)
        self.assertEqual(warmup.manifest()["archives"], [])

    def test_a_workspace_with_no_locks_records_nothing(self):
        (self.root / "empty").mkdir()
        self.assertIsNone(warmup.record(self.root / "empty"))


def _zip(files: dict[str, bytes]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in files.items():
            z.writestr(name, data)
        z.writestr("pkg/", b"")
    return out.getvalue()


def _tar(files: dict[str, bytes]) -> bytes:
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:xz") as t:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            t.addfile(info, io.BytesIO(data))
        link = tarfile.TarInfo("comp/link")
        link.type, link.linkname = tarfile.SYMTYPE, "bin/tool"
        t.addfile(link)
    return out.getvalue()


def _blob(cas: Path, data: bytes) -> Path:
    return cas / "d2" / f"{hashlib.sha256(data).hexdigest()}-{len(data)}-0"


class WarmStore(unittest.TestCase):
    """The provider's warm-up, run here as a provider runs it: the program (`warmup.program`) by bash, the origins files."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)
        self.cas = self.root / "box" / "cas"
        self.files = {"wheel": {"pkg/a.py": b"print(1)\n", "pkg/lib.so": b"\x7fELF" * 300, "pkg/same.py": b"print(1)\n"},
                      "tar": {"comp/bin/tool": b"tool" * 100, "comp/empty": b""},
                      "rpm": {"./usr/lib64/libz.so.1": b"zlib" * 50}}
        self.archives = []
        for kind, data in (("zip", _zip(self.files["wheel"])), ("tar", _tar(self.files["tar"])),
                           ("rpm", _rpm([(n, 0o100644, i + 1, 1, d) for i, (n, d) in
                                         enumerate(self.files["rpm"].items())] +
                                        [("./usr/lib64/libz.so", 0o120777, 9, 1, b"libz.so.1")]))):
            path = self.root / f"origin.{kind}"
            path.write_bytes(data)
            self.archives.append({"sha256": hashlib.sha256(data).hexdigest(), "urls": [path.as_uri()], "kind": kind})

    def run_warm(self, archives: list[dict], max_bytes: int = 1 << 30) -> dict:
        text = warmup.program({"archives": archives}, str(self.cas), max_bytes, str(self.root / "prog"))
        done = subprocess.run(["bash", "-s"], input=text, capture_output=True, text=True, timeout=120)
        self.assertEqual(done.returncode, 0, done.stderr)
        return warmup.report(done.stdout)

    def test_every_file_is_a_blob_at_nativelink_s_layout_and_every_archive_marked(self):
        out = self.run_warm(self.archives)
        self.assertEqual((out["archives"], out["fetched"], out["failed"]), (3, 3, 0))
        for data in [*self.files["wheel"].values(), self.files["tar"]["comp/bin/tool"], *self.files["rpm"].values()]:
            self.assertTrue(_blob(self.cas, data).is_file(), data[:8])
            self.assertEqual(_blob(self.cas, data).read_bytes(), data)
        #: a content two files share is one blob; an empty file, a link and a directory are none
        self.assertEqual(out["blobs_written"], 4)
        self.assertEqual(len(list((self.cas / "d2").iterdir())), 4)
        self.assertEqual(sorted(p.stem for p in (self.root / "box" / "warm").iterdir()),
                         sorted(a["sha256"] for a in self.archives))
        self.assertEqual(list((self.root / "box" / "warm-tmp").iterdir()), [])

    def test_a_held_archive_is_not_fetched_again_and_a_lost_blob_fetches_its_archive(self):
        self.run_warm(self.archives)
        again = self.run_warm(self.archives)
        self.assertEqual((again["skipped"], again["fetched"], again["fetched_bytes"], again["blobs_written"]), (3, 0, 0, 0))
        _blob(self.cas, self.files["tar"]["comp/bin/tool"]).unlink()
        third = self.run_warm(self.archives)
        self.assertEqual((third["skipped"], third["fetched"], third["blobs_written"]), (2, 1, 1))

    def test_a_blob_the_store_holds_is_never_written_again(self):
        data = self.files["wheel"]["pkg/lib.so"]
        held = self.cas / "d2" / f"{hashlib.sha256(data).hexdigest()}-{len(data)}-7"
        held.parent.mkdir(parents=True)
        held.write_bytes(data)
        out = self.run_warm(self.archives[:1])
        self.assertEqual(out["blobs_written"], 1)
        self.assertFalse(_blob(self.cas, data).exists())

    def test_a_wrong_digest_or_no_origin_fails_its_archive_alone(self):
        bad = {**self.archives[0], "sha256": "0" * 64}
        gone = {**self.archives[1], "urls": [(self.root / "nowhere").as_uri()]}
        #: the second URL answers when the first does not
        mirrored = {**self.archives[2], "urls": [(self.root / "nowhere").as_uri(), *self.archives[2]["urls"]]}
        out = self.run_warm([bad, gone, mirrored])
        self.assertEqual((out["failed"], out["fetched"]), (2, 1))
        self.assertIn("sha256", [f for f in out["failures"] if f["sha256"] == "0" * 64][0]["why"])
        self.assertFalse((self.root / "box" / "warm" / ("0" * 64 + ".json")).exists())

    def test_no_archive_is_fetched_once_the_store_holds_its_bound(self):
        (self.cas / "d2").mkdir(parents=True)
        (self.cas / "d2" / f"{'a' * 64}-5000-1").write_bytes(b"x" * 5000)
        out = self.run_warm(self.archives, max_bytes=4096)
        self.assertEqual((out["bound"], out["fetched"], out["fetched_bytes"]), (3, 0, 0))


class ColdStart(unittest.TestCase):
    def test_the_warm_up_s_window_is_out_of_the_cold_start(self):
        now = time.time()
        marks = gpu.read_marks(f"{int(now) - 10} 150\n{int(now) - 10}\n\n{int(now)}\n")
        state = {"start": {"asked": now - 400, "billing_begins": now - 380}, "registered_at": now - 325}
        plain = gpu.cold_start(state, marks)
        state["start"]["warm"] = {"began": now - 370, "ended": now - 340}
        warmed = gpu.cold_start(state, marks)
        self.assertAlmostEqual(plain["secs"] - warmed["secs"], 30.0, delta=0.2)
        self.assertAlmostEqual(plain["billed_secs"] - warmed["billed_secs"], 30.0, delta=0.2)
        self.assertAlmostEqual(warmed["warm_secs"], 30.0, delta=0.2)
        #: a warm-up before billing began (Modal's, before its sandbox) is out of the wait alone
        state["start"]["warm"] = {"began": now - 399, "ended": now - 381}
        before = gpu.cold_start(state, marks)
        self.assertAlmostEqual(plain["secs"] - before["secs"], 18.0, delta=0.2)
        self.assertAlmostEqual(before["billed_secs"], plain["billed_secs"], delta=0.2)
        self.assertNotIn("warm_secs", plain)

    def test_outside_takes_only_the_overlap(self):
        self.assertEqual(warmup.outside(0, 100, None), 100)
        self.assertEqual(warmup.outside(0, 100, {"began": 90, "ended": 130}), 90)
        self.assertEqual(warmup.outside(0, 100, {"began": 200, "ended": 230}), 100)


class _Recorded(_Machine):
    def setUp(self):
        super().setUp()
        self.held = {"archives": [{"sha256": D["torch"], "urls": ["https://x/t.whl"], "kind": "zip", "name": "t"},
                                  {"sha256": D["jinja"], "urls": ["https://x/j.whl"], "kind": "zip", "name": "j"}]}
        folder = warmup.folder()
        folder.mkdir(parents=True)
        (folder / "ws.json").write_text(json.dumps({"workspace": "/ws", "locks": "x", **self.held}))
        self.book = boxes.Book(self.root / "book.json")
        self.book.path.write_text(json.dumps({"ceiling": 10.0, "sessions": []}))


class BoxWarm(_Recorded):
    def test_a_box_warms_its_worker_s_store_over_ssh_and_a_failure_fails_no_start(self):
        sent = []
        reply = json.dumps({"archives": 2, "skipped": 0, "fetched": 2, "failed": 0, "fetched_bytes": 10,
                            "bytes_written": 20})

        def ssh(settings, address, command, timeout=600, stdin=None, **k):
            sent.append((command, stdin))
            return subprocess.CompletedProcess([], 0, "log\n" + reply + "\n", "")

        with mock.patch.object(gpu, "ssh", ssh):
            got = gpu.warm("nebius", object(), {}, self.book, "203.0.113.5")
        self.assertEqual((got["fetched"], got["archives"]), (2, 2))
        self.assertGreaterEqual(got["ended"], got["began"])
        command, program = sent[0]
        self.assertEqual(command, "bash -s")
        self.assertIn(f"python3 -I {gpu.WARM_AT}/warm_store.py {gpu.BOX_ROOT}/cas {gpu.BOX_CAS_GB * gpu.GIB}", program)
        self.assertIn(D["torch"], program)
        with mock.patch.object(gpu, "ssh", side_effect=subprocess.TimeoutExpired("ssh", 1)):
            self.assertIn("error", gpu.warm("nebius", object(), {}, self.book, "203.0.113.5"))
        with mock.patch.object(gpu, "ssh", lambda *a, **k: subprocess.CompletedProcess([], 255, "", "refused")):
            self.assertIn("refused", gpu.warm("nebius", object(), {}, self.book, "203.0.113.5")["error"])

    def test_nothing_recorded_warms_nothing(self):
        (warmup.folder() / "ws.json").unlink()
        with mock.patch.object(gpu, "ssh", side_effect=AssertionError("no ssh")):
            self.assertIsNone(gpu.warm("nebius", object(), {}, self.book, "203.0.113.5"))


class ModalWarm(_Recorded):
    def provider(self, replies: dict) -> tuple[box_modal.Modal, list]:
        (self.root / "key.pub").write_text("ssh-ed25519 AAAA test\n")
        p = box_modal.Modal(boxes.filled(box_modal.SETTINGS, {
            "key_file": str(self.root / "m.toml"), "book": str(self.book.path), "log": str(self.root / "api.log"),
            "ssh_key": str(self.root / "key")}))
        calls = []

        def call(verb, arg, timeout=0):
            calls.append((verb, arg, Path(arg["program_file"]).read_text() if "program_file" in arg else None))
            return replies[verb]

        p.call = call
        return p, calls

    def test_the_volume_is_warmed_by_a_sandbox_of_its_own_for_what_its_markers_lack(self):
        report = {"archives": 1, "skipped": 0, "fetched": 1, "failed": 0, "fetched_bytes": 5}
        p, calls = self.provider({"warmed": (0, {"marks": [D["jinja"]]}, ""),
                                  "warm": (0, {"id": "sb-w", "returncode": 0, "out": json.dumps(report), "secs": 120}, "")})
        got = p.warm(self.held, self.book, "c113")
        self.assertEqual([c[0] for c in calls], ["warmed", "warm"])
        _, arg, program = calls[1]
        #: cores alone, the Volume, the archive its markers lack and nothing else, synced at its end
        self.assertEqual((arg["cpu"], arg["mount"], arg["volume"]), (box_modal.WARM_CPU, box_modal.MOUNT, "fsla-box-cas"))
        self.assertNotIn("gpu", arg)
        self.assertIn(D["torch"], program)
        warming = program.split(f"sync {box_modal.MOUNT}\n")[0]
        self.assertNotIn(D["jinja"], warming)
        #: the Volume synced, then the bake of every archive onto the sandbox's own disk, snapshotted after
        self.assertIn(f"python3 -I {box_modal.WARM_AT}/bake_store.py {box_modal.MOUNT}/cas {box_modal.BAKE_ROOT}/cas", program)
        self.assertIn(D["jinja"], program.split(f"sync {box_modal.MOUNT}\n")[1])
        self.assertTrue(arg["snapshot"])
        self.assertTrue(arg["name"].startswith("fsla-box-modal-warm-"))
        self.assertEqual((got["archives"], got["skipped"], got["fetched"]), (2, 1, 1))
        #: booked as its own session, its cores and memory for its two minutes
        session = json.loads(self.book.path.read_text())["sessions"][-1]
        self.assertEqual((session["purpose"], session["vm"], session["minutes"]), ("warm-up", "sb-w", 2.0))
        rate = box_modal.WARM_CPU * p.s["cpu_dph"] + box_modal.WARM_MEMORY_GIB * p.s["mem_dph"]
        self.assertAlmostEqual(session["dollars"], rate * 2 / 60, places=3)

    def test_a_volume_whose_markers_name_every_archive_and_an_image_baked_for_them_makes_no_sandbox(self):
        p, calls = self.provider({"warmed": (0, {"marks": [D["jinja"], D["torch"]]}, "")})
        p.record_baked(warmup.bake_key(self.held, box_modal.image_spec()), "im-held")
        got = p.warm(self.held, self.book)
        self.assertEqual(([c[0] for c in calls], got["skipped"], got["by"]), (["warmed"], 2, "the Volume's markers"))
        self.assertEqual(p.image_id, "im-held")
        self.assertEqual(json.loads(self.book.path.read_text())["sessions"], [])

    def test_markers_naming_every_archive_with_no_image_baked_for_them_make_the_sandbox_to_bake_alone(self):
        out = json.dumps({"bake": {"baked": 4, "bytes": 9, "missing": 0, "unmarked": 0, "secs": 3.0}})
        p, calls = self.provider({"warmed": (0, {"marks": [D["jinja"], D["torch"]]}, ""),
                                  "warm": (0, {"id": "sb-w", "returncode": 0, "out": out, "secs": 90,
                                               "image_id": "im-new"}, "")})
        got = p.warm(self.held, self.book)
        self.assertEqual([c[0] for c in calls], ["warmed", "warm"])
        #: no archive to fetch: the program is the Volume's sync and the bake
        self.assertNotIn("python3 -I /tmp/fsla-warm/warm_store.py", calls[1][2])
        self.assertEqual((got["skipped"], got["baked"]["baked"], p.image_id), (2, 4, "im-new"))
        self.assertEqual(p.baked_image(warmup.bake_key(self.held, box_modal.image_spec())), "im-new")

    def test_a_warm_up_past_the_book_is_refused_and_fails_no_start(self):
        self.book.path.write_text(json.dumps({"ceiling": 0.0, "sessions": []}))
        p, calls = self.provider({"warmed": (0, {"marks": []}, "")})
        self.assertIn("refused", p.warm(self.held, self.book)["error"])
        self.assertEqual([c[0] for c in calls], ["warmed"])

    def test_the_session_s_end_drops_the_marker_of_an_archive_it_evicted_a_blob_of(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, vol = Path(tmp) / "box", Path(tmp) / "vol"
            (root / "cas" / "d2").mkdir(parents=True)
            (vol / "cas" / "d2").mkdir(parents=True)
            (vol / "warm").mkdir()
            old = time.time() - 30 * 86400
            for name, size, age in (("aaaa-10-0", 10, 2), ("bbbb-20-0", 20, 1)):
                path = vol / "cas" / "d2" / name
                path.write_bytes(b"x" * size)
                os.utime(path, (old - age * 86400,) * 2)
            (vol / "warm" / "old.json").write_text(json.dumps({"blobs": [["aaaa", 10], ["bbbb", 20]]}))
            (vol / "warm" / "kept.json").write_text(json.dumps({"blobs": [["bbbb", 20]]}))
            script = Path(tmp) / "end.py"
            #: a cap of 25 bytes: the sweep evicts the oldest (aaaa) alone
            script.write_text(box_modal.end_script({"cache_max_gb": 0}, str(root), str(vol), worker="true")
                              .replace("0 * 1024**3", "25"))
            done = subprocess.run([sys.executable, "-I", str(script)], capture_output=True, text=True, timeout=60)
            self.assertEqual(done.returncode, 0, done.stderr)
            out = json.loads(done.stdout.strip().splitlines()[-1])
            self.assertEqual((out["evicted"], out["unmarked"]), (1, 1))
            self.assertEqual(sorted(p.name for p in (vol / "warm").iterdir()), ["kept.json"])

    def test_the_bake_copies_each_blob_with_its_executable_variant_and_counts_what_the_volume_lacks(self):
        data, whole = b"x" * 10, hashlib.sha256(b"x" * 10).hexdigest()
        with tempfile.TemporaryDirectory() as tmp:
            top = Path(tmp)
            (top / "vol" / "cas" / "d2").mkdir(parents=True)
            (top / "vol" / "warm").mkdir()
            (top / "vol" / "cas" / "d2" / f"{whole}-10-3").write_bytes(data)
            (top / "vol" / "warm" / "aa.json").write_text(json.dumps({"blobs": [[whole, 10], ["ee" * 32, 5], ["00", 0]]}))
            held = {"archives": [{"sha256": "aa"}, {"sha256": "bb"}]}
            program = warmup.bake_program(held, str(top / "vol" / "cas"), str(top / "box" / "cas"), str(top / "at"))
            done = subprocess.run(["bash", "-s"], input=program, capture_output=True, text=True, timeout=60)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertEqual(warmup.baked(done.stdout), {"baked": 1, "bytes": 10, "missing": 1, "unmarked": 1,
                                                         "secs": warmup.baked(done.stdout)["secs"]})
            blob, variant = top / "box" / "cas" / "d2" / f"{whole}-10-3", top / "box" / "cas.exec" / "d2" / f"{whole}-10"
            self.assertEqual((blob.read_bytes(), variant.read_bytes()), (data, data))
            self.assertEqual(variant.stat().st_mode & 0o777, 0o555)
            self.assertNotEqual(blob.stat().st_ino, variant.stat().st_ino)
            #: the program's own files are not left for the snapshot
            self.assertFalse((top / "at").exists())

    def test_the_bake_key_follows_the_archives_and_the_thin_image(self):
        held = {"archives": [{"sha256": "aa"}, {"sha256": "bb"}]}
        key = warmup.bake_key(held, {"nativelink": 1})
        self.assertEqual(key, warmup.bake_key({"archives": list(reversed(held["archives"]))}, {"nativelink": 1}))
        self.assertNotEqual(key, warmup.bake_key({"archives": held["archives"][:1]}, {"nativelink": 1}))
        self.assertNotEqual(key, warmup.bake_key(held, {"nativelink": 2}))


if __name__ == "__main__":
    unittest.main()
