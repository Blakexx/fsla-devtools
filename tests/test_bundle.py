"""The bundles as their own cached builds (`fsla_devtools.graph.bundle`) without a Bazel: a file's runfiles path and its
source in the build, the generated `exported_entry` on the reading workspace's environment, the environment's source
packages picked from its links, a checkout's state, the bundle stored by its manifest's digest and read back through
the workspace's pointer -- refused, naming its build, when the pointer is missing, its source moved, or the cache lost
a file -- the cache's bound, and the front door's reading of a module's bundle tags and its pre-step. The build itself
-- a commit checked out under the cache and built by its own pins, a checkout built in place -- is the bench's.
`python -m unittest tests.test_bundle`"""
from __future__ import annotations

import ast
import json
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fsla_devtools.graph import bundle

IDENTITY = ["-c", "user.name=t", "-c", "user.email=t@example.org"]
DESCRIPTION = {"owner": "//measure:solve_c", "kind": "timed", "executor": "measure.provider:timed",
               "params": {"arm": "entmax_solve"}, "binds": ["fsla", "fsla_cu13._C"],
               "cells": ["fsla_devtools++environment+fsla_cells/c.json"],
               "bundle": {"root": "_main", "manifest": "_main/measure/bundle.bundle.json",
                          "venv": "fsla_env.venv/pyvenv.cfg"}}
MODULE = '''
environment = use_extension("@fsla_devtools//bazel:extensions.bzl", "environment")
#: the candidate (a comment with a paren ")")
environment.bundle(
    name = "candidate",
    environment = "candidate_env",
    worktree_env = "FSLA_CANDIDATE",
)
environment.bundle(
    name = "reference",
    commit = "abc",
    environment = "reference_env",
    packages = ["//measure:all", "//tests:sides"],
    remote = "https://example.org/fsla.git",
)
environment.bundle(
    name = "baseline",
    environment = "baseline_env",
    ref = "main",
    remote = "https://example.org/fsla.git",
    worktree_env = "FSLA_BASELINE",
)
'''


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(cwd), *IDENTITY, *args], check=True, capture_output=True,
                          text=True).stdout.strip()


def repository(at: Path) -> Path:
    at.mkdir()
    git(at, "init", "-q")
    (at / "a.py").write_text("x = 1\n")
    git(at, "add", "-A")
    git(at, "commit", "-q", "-m", "a")
    return at


class Paths(unittest.TestCase):
    def test_the_entries_are_read_in_the_target_configuration_once_a_session_s_program_configures_them_again(self):
        """A device_session's program is built for its executor (exec configuration), so its entries appear twice in a
        cquery; the bundle reads them in the target configuration only (T165: fsla's //measure:memory)."""
        self.assertEqual(bundle.entries_query("//measure:all + //lab:all"),
                         'config(kind("_timing_entry rule", //measure:all + //lab:all), target)')

    def test_a_file_is_found_by_its_place_in_the_build_and_laid_at_its_runfiles_path(self):
        root, execroot, base = Path("/c"), Path("/x/execroot/_main"), Path("/x")
        self.assertEqual(bundle.source("bazel-out/k8/bin/m/a.json", root, execroot, base),
                         execroot / "bazel-out/k8/bin/m/a.json")
        self.assertEqual(bundle.source("external/r+/c.json", root, execroot, base), base / "external/r+/c.json")
        self.assertEqual(bundle.source("measure/a.py", root, execroot, base), root / "measure/a.py")
        self.assertEqual(bundle.runfiles_path("../r+/c.json"), "r+/c.json")
        self.assertEqual(bundle.runfiles_path("measure/a.py"), "_main/measure/a.py")

    def test_an_exported_entry_names_its_paths_in_the_repository_and_runs_on_the_reader_s_environment(self):
        text = bundle.exported("solve_c", "//measure:solve_c", DESCRIPTION, "tree")
        call = ast.parse(text).body[0].value  #: a Starlark call of plain literals is a Python one
        fields = {k.arg: k.value for k in call.keywords}
        self.assertEqual(ast.literal_eval(fields["root"]), "tree/_main")
        self.assertEqual(ast.literal_eval(fields["manifest"]), "tree/_main/measure/bundle.bundle.json")
        self.assertEqual(ast.literal_eval(fields["cells"]), ["tree/fsla_devtools++environment+fsla_cells/c.json"])
        self.assertEqual(ast.literal_eval(fields["params"]), '{"arm": "entmax_solve"}')
        #: the environment is the reading workspace's, named by the BUILD file's VENV, never a path
        self.assertEqual(fields["venv"].id, "VENV")
        self.assertIs(ast.literal_eval(fields["device"]), False)
        self.assertEqual(bundle.starlark({"b": [True, None], "a": "true"}), '{"a": "true", "b": [True, None]}')

    def test_the_environment_s_packages_are_at_their_paths_in_their_repositories(self):
        paths = ["external/fsla_devtools++environment+fsla_env/fsla_devtools/x.py",
                 "external/+http_archive+zoology/zoology/y.py", "mypkg/z.py"]
        self.assertEqual(bundle.package_files(paths), {"fsla_devtools/x.py": paths[0], "zoology/y.py": paths[1],
                                                       "mypkg/z.py": paths[2]})
        with self.assertRaisesRegex(SystemExit, "collide"):
            bundle.package_files(["external/r/tree/a.py"])


class Download(unittest.TestCase):
    def test_a_remote_build_downloads_exactly_the_outputs_the_bundle_reads(self):
        a, b = "bazel-out/k8-fastbuild-ST-1/bin/fsla_cu13/_C.abi3.so", "bazel-out/k8-fastbuild-ST-1/bin/m/a+b.json"
        flags = bundle.download([a, b, a, "measure/a.py", "external/r+/c.json"])
        self.assertEqual(len(flags), 1)
        pattern = re.compile(flags[0].removeprefix("--remote_download_regex="))
        #: the paths themselves, whole: no sibling, no prefix, and the `+` and `.` are literal
        self.assertTrue(pattern.fullmatch(a) and pattern.fullmatch(b))
        for other in (a + "x", a.replace("_C.", "_CX"), b.replace("a+b", "aab"), "x/" + a, a.rsplit("/", 1)[0] + "/"):
            self.assertIsNone(pattern.search(other), other)
        #: a source file and a fetched repository's file are local: nothing to download
        self.assertEqual(bundle.download(["measure/a.py", "external/r+/c.json"]), [])

    def test_the_paths_go_in_as_many_arguments_as_hold_them(self):
        paths = [f"bazel-out/k8/bin/pkg/file_{i:05d}.py" for i in range(2000)]
        flags = bundle.download(paths)
        self.assertGreater(len(flags), 1)
        self.assertTrue(all(len(f) < bundle.REGEX_MAX + 100 for f in flags))
        patterns = [re.compile(f.removeprefix("--remote_download_regex=")) for f in flags]
        self.assertTrue(all(any(p.fullmatch(path) for p in patterns) for path in paths))


class State(unittest.TestCase):
    def test_a_checkout_s_state_is_its_head_and_its_diff(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = repository(Path(tmp) / "r")
            clean = bundle.state(repo)
            self.assertEqual(clean, {"commit": git(repo, "rev-parse", "HEAD"), "diff_sha256": None})
            (repo / "a.py").write_text("x = 2\n")
            edited = bundle.state(repo)
            self.assertEqual(edited["commit"], clean["commit"])
            self.assertIsNotNone(edited["diff_sha256"])
            (repo / "a.py").write_text("x = 3\n")
            self.assertNotEqual(bundle.state(repo)["diff_sha256"], edited["diff_sha256"])

    def test_a_checkout_is_read_as_itself_inside_another_repository_s_hook(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo, other = repository(Path(tmp) / "r"), repository(Path(tmp) / "bench")
            (other / "b.py").write_text("y = 1\n")
            git(other, "add", "b.py")
            git(other, "commit", "-q", "-m", "two")
            hook = {"GIT_DIR": str(other / ".git"), "GIT_INDEX_FILE": str(other / ".git/index"),
                    "GIT_WORK_TREE": str(other)}
            with mock.patch.dict(os.environ, hook):
                held = bundle.state(repo)
                watched = bundle.watched(repo)
            self.assertEqual(held, {"commit": git(repo, "rev-parse", "HEAD"), "diff_sha256": None})
            self.assertEqual(watched, [str(repo / ".git/index"), str(repo / ".git/HEAD"), str(repo / "a.py")])


class Cache(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.cache, self.workspace = self.dir / "bundles", self.dir / "bench"
        self.workspace.mkdir()
        self.checkout = repository(self.dir / "fsla")
        self.lib = self.dir / "lib.so"
        self.lib.write_bytes(b"\x7fELF")
        os.chmod(self.lib, 0o755)

    def tearDown(self):
        self.tmp.cleanup()

    def built(self, name="candidate"):
        files = {"tree/_main/lib.so": self.lib, "requirements.lock": self.checkout / "a.py",
                 "fsla_devtools/x.py": self.checkout / "a.py"}
        texts = {"exports.BUILD": "exported_entry()\n", "exports.bzl": "ENTRIES = {}\n"}
        origin = bundle.state(self.checkout)
        digest = bundle.put(self.cache, files, texts, bundle.manifest(files, texts, origin, ["fsla_devtools"]))
        return digest, bundle.point(self.workspace, name, digest, origin, self.checkout, None)

    def test_a_bundle_is_stored_by_its_manifest_s_digest_once_and_read_back_whole(self):
        digest, pointer = self.built()
        self.assertEqual(self.built()[0], digest)
        self.assertEqual([p.name for p in self.cache.iterdir()], [digest])
        out = self.dir / "repo"
        result = bundle.read("candidate", pointer, self.cache, out, checkout=self.checkout)
        self.assertEqual(result["packages"], ["fsla_devtools"])
        self.assertEqual(result["checkout"], str(self.checkout.resolve()))
        self.assertEqual(result["watch"], bundle.watched(self.checkout.resolve()))
        self.assertEqual((out / "tree/_main/lib.so").read_bytes(), b"\x7fELF")
        self.assertTrue(os.access(out / "tree/_main/lib.so", os.X_OK))
        self.assertEqual((out / "exports.bzl").read_text(), "ENTRIES = {}\n")

    def test_a_missing_pointer_refuses_naming_the_build(self):
        with self.assertRaisesRegex(SystemExit, r"bazel --bundle candidate PATH"):
            bundle.read("candidate", self.workspace / ".bazel/bundles/candidate.json", self.cache, self.dir / "o")
        with self.assertRaisesRegex(SystemExit, r"bazel --bundle reference$"):
            bundle.read("reference", self.workspace / ".bazel/bundles/reference.json", self.cache, self.dir / "o",
                        commit="abc")

    def test_a_checkout_moved_past_its_bundle_is_refused(self):
        _digest, pointer = self.built()
        (self.checkout / "a.py").write_text("x = 9\n")
        with self.assertRaisesRegex(SystemExit, "changed since its bundle was built"):
            bundle.read("candidate", pointer, self.cache, self.dir / "o", checkout=self.checkout)
        with self.assertRaisesRegex(SystemExit, "the run names"):
            bundle.read("candidate", pointer, self.cache, self.dir / "o", checkout=self.dir)

    def test_another_commit_or_a_damaged_cache_is_refused(self):
        digest, pointer = self.built("reference")
        with self.assertRaisesRegex(SystemExit, "the module names"):
            bundle.read("reference", pointer, self.cache, self.dir / "o", commit="0" * 40)
        commit = bundle.state(self.checkout)["commit"]
        (self.cache / digest / "tree/_main/lib.so").write_bytes(b"changed")
        with self.assertRaisesRegex(SystemExit, "missing or changed in the cache"):
            bundle.read("reference", pointer, self.cache, self.dir / "o", commit=commit)
        (self.cache / digest / "manifest.json").write_text("{}")
        with self.assertRaisesRegex(SystemExit, "holds no manifest"):
            bundle.read("reference", pointer, self.cache, self.dir / "o", commit=commit)

    def test_the_bound_sweeps_the_least_recently_built_first_never_the_new_one(self):
        old, new = self.cache / ("a" * 64), self.cache / ("b" * 64)
        for i, d in enumerate((old, new)):
            d.mkdir(parents=True)
            (d / "f").write_bytes(b"x" * 100)
            os.utime(d, (1000 + i, 1000 + i))
        (self.cache / "checkouts").mkdir()
        self.assertEqual(bundle.sweep(self.cache, 150, keep=old.name), ["b" * 64])
        self.assertEqual(bundle.sweep(self.cache, 0, keep=old.name), [])
        self.assertTrue(old.is_dir() and (self.cache / "checkouts").is_dir())


class FrontDoor(unittest.TestCase):
    def test_a_build_in_another_workspace_runs_bazelisk_again_not_the_outer_run_s_wrapper(self):
        with tempfile.TemporaryDirectory() as tmp:
            wrapper = Path(tmp) / "bench" / "bazel"
            wrapper.mkdir(parents=True)
            (wrapper.parent / ".bazeliskrc").write_text("")
            env = bundle.outer_free({"PATH": f"{wrapper}:/usr/bin", "BAZEL_REAL": "/b", "BAZELISK_SKIP_WRAPPER": "true",
                                     bundle.OWN_PINS: "1", "HOME": "/h"})
        self.assertEqual(env, {"PATH": "/usr/bin", "HOME": "/h"})

    def test_a_module_s_bundle_tags_are_read_with_their_packages(self):
        candidate, reference, baseline = bundle.tags(MODULE)
        self.assertEqual(candidate, {"name": "candidate", "environment": "candidate_env",
                                     "worktree_env": "FSLA_CANDIDATE", "packages": ["//measure:all"]})
        self.assertEqual(reference["commit"], "abc")
        self.assertEqual(reference["packages"], ["//measure:all", "//tests:sides"])
        self.assertEqual(baseline["ref"], "main")

    def test_the_pre_step_builds_the_named_checkout_and_a_commit_on_its_first_miss(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace, cache = Path(tmp) / "bench", Path(tmp) / "bundles"
            workspace.mkdir()
            (workspace / "MODULE.bazel").write_text(MODULE)
            with mock.patch.object(bundle, "build") as build, \
                    mock.patch.object(bundle, "resolve", return_value=("commit", "e" * 40)):
                bundle.first(workspace, ["//measure:session"], cache, 30)
                self.assertEqual([c.kwargs.get("commit") for c in build.call_args_list], ["abc", "e" * 40])
                build.reset_mock()
                (cache / ("d" * 64)).mkdir(parents=True)
                (cache / ("d" * 64) / "manifest.json").write_text("{}")
                (workspace / ".bazel/bundles").mkdir(parents=True)
                (workspace / ".bazel/bundles/reference.json").write_text(json.dumps({"commit": "abc",
                                                                                      "digest": "d" * 64}))
                bundle.first(workspace, ["--repo_env=FSLA_CANDIDATE=/c", "//measure:session"], cache, 30)
                self.assertEqual([(c.args[1], c.kwargs.get("checkout")) for c in build.call_args_list
                                  if c.args[1] == "candidate"], [("candidate", Path("/c"))])

    def test_a_baseline_is_the_named_commit_or_checkout_and_else_the_remote_s_ref_head(self):
        sha = "a" * 40
        self.assertEqual(bundle.resolve(sha, "r", "master"), ("commit", sha))
        self.assertEqual(bundle.resolve("/w/fsla", "r", "master"), ("checkout", "/w/fsla"))
        with tempfile.TemporaryDirectory() as tmp:
            remote = repository(Path(tmp) / "remote")
            git(remote, "branch", "-m", "trunk")
            head = git(remote, "rev-parse", "HEAD")
            self.assertEqual(bundle.resolve(None, str(remote), "trunk"), ("commit", head))
            with self.assertRaises(bundle.Refused):
                bundle.resolve(None, str(remote), "nope")

    def test_a_baseline_with_no_name_is_read_from_the_pointer_the_front_door_wrote_never_a_checkout_s(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache, out, pointer = Path(tmp) / "c", Path(tmp) / "o", Path(tmp) / "p.json"
            digest = bundle.put(cache, {}, {}, json.dumps({"files": {}, "packages": []}).encode())
            point = {"digest": digest, "commit": "f" * 40, "diff_sha256": None, "checkout": None}
            pointer.write_text(json.dumps(point))
            out.mkdir()
            self.assertEqual(bundle.read("baseline", pointer, cache, out, pointed=True)["commit"], "f" * 40)
            pointer.write_text(json.dumps(point | {"checkout": "/w"}))
            with self.assertRaises(bundle.Refused):
                bundle.read("baseline", pointer, cache, out, pointed=True)


if __name__ == "__main__":
    unittest.main()


class OuterGit(unittest.TestCase):
    def test_a_build_in_another_checkout_carries_no_git_variable_of_the_outer_repository(self):
        #: T155: a commit hook's GIT_INDEX_FILE, inherited, had the bundle checkout's tree listed from the bench's index
        env = bundle.outer_free({"PATH": "/usr/bin", "GIT_INDEX_FILE": "/bench/.git/index", "GIT_DIR": "/bench/.git",
                                 "GIT_WORK_TREE": "/bench", "GIT_SSH_COMMAND": "ssh -i k", "HOME": "/h"})
        self.assertEqual(env, {"PATH": "/usr/bin", "GIT_SSH_COMMAND": "ssh -i k", "HOME": "/h"})

    def test_the_tree_listing_in_a_checkout_is_its_own_index_under_a_commit_hook_s_environment(self):
        import subprocess
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            outer, inner = Path(tmp) / "outer", Path(tmp) / "inner"
            for repo, name in ((outer, "outer.txt"), (inner, "inner.txt")):
                repo.mkdir()
                subprocess.run(["git", "init", "-q", str(repo)], check=True)
                (repo / name).write_text("x")
                subprocess.run(["git", "-C", str(repo), "add", name], check=True)
            hook = {**os.environ, "GIT_INDEX_FILE": str(outer / ".git" / "index")}
            leaked = subprocess.run(["git", "-C", str(inner), "ls-files"], env=hook, capture_output=True, text=True)
            self.assertEqual(leaked.stdout.split(), ["outer.txt"])
            own = subprocess.run(["git", "-C", str(inner), "ls-files"], env=bundle.outer_free(hook),
                                 capture_output=True, text=True)
            self.assertEqual(own.stdout.split(), ["inner.txt"])


class OwnPinsConfig(unittest.TestCase):
    def test_a_commit_s_build_reads_the_machine_config_its_pins_must_read(self):
        #: amendment 5: no view of the machine config for an old pin; a commit by its own pins reads the machine's
        with mock.patch.object(bundle.shutil, "which", return_value="/bazel"), \
                mock.patch.object(bundle.subprocess, "run", return_value=mock.Mock(returncode=0, stdout="")) as run, \
                mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(bundle.CONFIG_POINTER, None)
            bundle._bazel(Path("/c"), "build", own_pins=True)
            self.assertNotIn(bundle.CONFIG_POINTER, run.call_args.kwargs["env"])
            self.assertEqual(run.call_args.kwargs["env"][bundle.OWN_PINS], "1")
