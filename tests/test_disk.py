"""The machine's disk (fsla_devtools.disk), on throwaway git repositories with linked worktrees and a fake output user
root: the cap counts every repository's live worktrees together and its refusal names the clean, merged ones oldest
first; a removal expunges the output base before the checkout, refuses a dirty, unmerged or main checkout unless forced
by name (a main one never); the floor refuses under a fake free-space reader, naming each filesystem and what the
worktree tool would free, and its override says why."""
from __future__ import annotations

import io
import os
import shutil
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

import fake_agent

from fsla_devtools import config
from fsla_devtools.disk import contents, downloads, floor, worktrees
from fsla_devtools.graph import front_door

GIB = 1024**3
IDENTITY = ["-c", "user.name=t", "-c", "user.email=t@example.org"]


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(cwd), *IDENTITY, *args], check=True, capture_output=True,
                          text=True).stdout.strip()


class Machine(unittest.TestCase):
    """A temporary machine: two repositories beside each other, an output user root, a lock directory, its config."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name).resolve()
        self.a, self.b = self.repo("alpha"), self.repo("beta")
        self.outputs = self.root / "outputs"
        self.outputs.mkdir()
        self.host({})
        self._saved = os.environ.get(config.POINTER)
        os.environ[config.POINTER] = str(self.root / "config")
        config.reload()

    def tearDown(self):
        if self._saved is None:
            os.environ.pop(config.POINTER, None)
        else:
            os.environ[config.POINTER] = self._saved
        config.reload()
        self._tmp.cleanup()

    def host(self, keys: dict) -> None:
        (self.root / "config").mkdir(exist_ok=True)
        config.write({
            "repositories": [str(self.a), str(self.b)], "worktree_cap": 3, "agent_dir": fake_agent.locks_agent(self),
            "bazel_output_roots": [str(self.outputs)], **keys}, self.root / "config")
        config.reload()

    def repo(self, name: str) -> Path:
        path = self.root / name
        path.mkdir()
        git(path, "init", "-q", "-b", "master")
        (path / "README").write_text("r\n")
        git(path, "add", "-A")
        git(path, "commit", "-q", "-m", "c")
        return path

    def worktree(self, repo: Path, name: str, age_days: float = 0) -> Path:
        path = self.root / "worktrees" / name
        git(repo, "worktree", "add", "-q", "--detach", str(path), "master")
        when = 1_700_000_000 - age_days * 86400
        index = Path(git(path, "rev-parse", "--absolute-git-dir")) / "index"
        os.utime(index, (when, when))
        return path

    def output_base(self, workspace: Path, name: str) -> Path:
        base = self.outputs / name
        (base / "execroot" / "out").mkdir(parents=True)
        (base / worktrees.MARKER).write_text(f"{workspace}\n")
        (base / "execroot" / "out" / "lib.so").write_bytes(b"x" * 4096)
        #: Bazel's outputs are read-only
        os.chmod(base / "execroot" / "out", 0o555)
        return base

    def fake_expunge(self, workspace: Path) -> None:
        self.expunged.append(workspace)
        for base in worktrees.output_bases(workspace):
            for d, _dirs, _files in os.walk(base):
                os.chmod(d, 0o755)
            shutil.rmtree(base)


class Cap(Machine):
    def test_the_cap_counts_every_repository_s_worktrees_together_and_names_the_clean_merged_ones_oldest_first(self):
        old = self.worktree(self.a, "old", 30)
        dirty = self.worktree(self.b, "dirty", 40)
        (dirty / "scratch.txt").write_text("untracked\n")
        new = self.worktree(self.b, "new", 2)
        with self.assertRaises(SystemExit) as refused:
            worktrees.add(self.a, self.root / "worktrees" / "fourth", "master")
        text = str(refused.exception)
        self.assertIn("holds 3 live linked worktrees", text)
        self.assertIn("cap of 3", text)
        self.assertIn(worktrees.REMOVE, text)
        self.assertLess(text.index(str(old)), text.index(str(new)))
        self.assertNotIn(str(dirty), text)
        self.assertFalse((self.root / "worktrees" / "fourth").exists())

    def test_an_unmerged_worktree_is_not_named_and_under_the_cap_an_add_creates(self):
        ahead = self.worktree(self.a, "ahead", 10)
        git(ahead, "commit", "-q", "--allow-empty", "-m", "ahead")
        made = worktrees.add(self.b, self.root / "worktrees" / "made", "master", branch="topic")
        self.assertEqual(git(made, "branch", "--show-current"), "topic")
        states = {t.path.name: t for t in worktrees.census()}
        self.assertFalse(states["ahead"].merged)
        self.assertTrue(states["made"].removable)
        self.worktree(self.a, "third", 1)
        with self.assertRaises(SystemExit) as refused:
            worktrees.add(self.a, self.root / "worktrees" / "fourth", "master")
        self.assertNotIn(str(ahead), str(refused.exception))

    def test_an_added_worktree_runs_the_hooks_its_repository_s_main_checkout_runs(self):
        #: beta sets its hooks path per worktree (as fsla-bench does), alpha in its shared config
        git(self.b, "config", "extensions.worktreeConfig", "true")
        git(self.b, "config", "--worktree", "core.hooksPath", ".githooks")
        git(self.a, "config", "core.hooksPath", ".githooks")
        per_worktree = worktrees.add(self.b, self.root / "worktrees" / "per", "master", branch="per")
        shared = worktrees.add(self.a, self.root / "worktrees" / "shared", "master", branch="shared")
        self.assertEqual(git(per_worktree, "config", "--get", "core.hooksPath"), ".githooks")
        self.assertEqual(git(shared, "config", "--get", "core.hooksPath"), ".githooks")
        #: the shared one inherits it: nothing was written for that worktree
        self.assertFalse((Path(git(shared, "rev-parse", "--absolute-git-dir")) / "config.worktree").exists())

    def test_a_repository_with_no_hooks_path_gets_none(self):
        made = worktrees.add(self.a, self.root / "worktrees" / "plain", "master", branch="plain")
        self.assertEqual(subprocess.run(["git", "-C", str(made), "config", "--get", "core.hooksPath"],
                                        capture_output=True, text=True).stdout, "")

    def test_a_folder_gone_is_not_live_and_the_main_checkouts_never_count(self):
        gone = self.worktree(self.a, "gone")
        shutil.rmtree(gone)
        self.assertEqual(worktrees.census(), [])

    def test_an_add_in_a_repository_the_machine_does_not_name_is_refused(self):
        other = self.repo("other")
        with self.assertRaises(SystemExit) as refused:
            worktrees.add(other, self.root / "worktrees" / "x", "master")
        self.assertIn("front_door.repositories", str(refused.exception))

    def test_unnamed_the_repositories_are_the_checkouts_beside_whose_origin_is_an_fsla_repository(self):
        beside = self.root / "beside"
        beside.mkdir()
        for folder, url in (("fsla-standalone", "https://example.org/owner/fsla.git"),
                            ("fsla-bench", "git@example.org:owner/fsla-bench.git"),
                            ("paper", "https://example.org/owner/fsla_paper.git"),
                            ("zoology", "https://example.org/other/zoology.git"), ("loose", None)):
            git(beside, "init", "-q", folder)
            if url:
                git(beside / folder, "remote", "add", "origin", url)
        (beside / "notes").mkdir()
        self.assertEqual([p.name for p in worktrees.discover(beside)],
                         ["fsla-bench", "fsla-standalone", "paper"])

    def test_unnamed_the_repositories_are_found_beside_the_front_door_s_workspace_not_the_devtools_it_runs(self):
        """A front door runs fsla-devtools from its pinned commit's checkout under the build cache (bazel/bazel), which
        is beside no repository: the workspace's main checkout -- a linked worktree's too -- places them."""
        self.host({"repositories": None})
        beside = self.root / "beside"
        beside.mkdir()
        for folder, url in (("fsla-standalone", "https://example.org/owner/fsla.git"),
                            ("fsla-bench", "https://example.org/owner/fsla-bench.git")):
            git(self.repo(f"beside/{folder}"), "remote", "add", "origin", url)
        tree = self.worktree(beside / "fsla-bench", "bench-tree")
        for workspace in (beside / "fsla-standalone", tree):
            self.assertEqual([p.name for p in worktrees.repositories(workspace)], ["fsla-bench", "fsla-standalone"])
            self.assertEqual([t.path for t in worktrees.census(workspace)], [tree])
        made = worktrees.add(tree, self.root / "worktrees" / "made", "master", branch="made")
        self.assertEqual({t.path for t in worktrees.census(beside / "fsla-bench")}, {tree, made})


class Remove(Machine):
    def setUp(self):
        super().setUp()
        self.expunged: list[Path] = []

    def test_a_clean_merged_worktree_goes_with_its_output_base_expunged_first(self):
        tree = self.worktree(self.a, "done")
        base = self.output_base(tree, "base1")
        other = self.output_base(self.a, "base2")
        with redirect_stdout(io.StringIO()):
            worktrees.remove(tree, expunge=self.fake_expunge)
        self.assertEqual(self.expunged, [tree])
        self.assertFalse(tree.exists() or base.exists())
        self.assertTrue(other.exists())
        self.assertNotIn(str(tree), git(self.a, "worktree", "list"))

    def test_run_in_a_worktree_with_no_argument_it_removes_that_worktree(self):
        tree = self.worktree(self.a, "here")
        with redirect_stdout(io.StringIO()):
            worktrees.remove(tree, named=False, expunge=self.fake_expunge)
        self.assertFalse(tree.exists())
        self.assertEqual(self.expunged, [], "a worktree never built has no output base to expunge")

    def test_a_dirty_or_unmerged_worktree_is_refused_unless_named_with_force(self):
        dirty = self.worktree(self.a, "dirty")
        (dirty / "README").write_text("changed\n")
        ahead = self.worktree(self.b, "ahead")
        git(ahead, "commit", "-q", "--allow-empty", "-m", "ahead")
        for tree, why in ((dirty, "changes or untracked files"), (ahead, "not merged into master")):
            with self.assertRaises(SystemExit) as refused:
                worktrees.remove(tree, expunge=self.fake_expunge)
            self.assertIn(why, str(refused.exception))
            self.assertIn("--force", str(refused.exception))
            with self.assertRaises(SystemExit):
                worktrees.remove(tree, force=True, named=False, expunge=self.fake_expunge)
            self.assertTrue(tree.exists())
        self.output_base(dirty, "base")
        with redirect_stdout(io.StringIO()):
            worktrees.remove(dirty, force=True, expunge=self.fake_expunge)
            worktrees.remove(ahead, force=True, expunge=self.fake_expunge)
        self.assertFalse(dirty.exists() or ahead.exists())
        self.assertEqual(self.expunged, [dirty])

    def test_a_main_checkout_is_never_removed_even_forced(self):
        with self.assertRaises(SystemExit) as refused:
            worktrees.remove(self.a, force=True, expunge=self.fake_expunge)
        self.assertIn("main checkout", str(refused.exception))
        self.assertTrue((self.a / "README").exists())

    def test_an_output_base_the_expunge_leaves_keeps_the_worktree(self):
        tree = self.worktree(self.a, "kept")
        self.output_base(tree, "stubborn")
        with self.assertRaises(SystemExit) as refused:
            worktrees.remove(tree, expunge=lambda w: None)
        self.assertIn("still there", str(refused.exception))
        self.assertTrue(tree.exists())

    def test_the_front_door_s_flag_is_the_tool_and_names_this_checkout(self):
        tree = self.worktree(self.a, "door")
        out = io.StringIO()
        with redirect_stdout(out):
            front_door.main(["--worktree", "list"], self.a)
        self.assertIn(str(tree), out.getvalue())
        self.assertIn("1 live linked worktrees, cap 3", out.getvalue())


class Sweep(Machine):
    """The sweep removes a landed worktree and nothing else: a commit of its own, all in `origin`'s default branch, clean,
    unoccupied -- never a fresh worktree at master (the one another agent removed as "merged")."""

    def setUp(self):
        super().setUp()
        self.expunged = []
        self.origin = self.root / "origin.git"
        git(self.root, "init", "-q", "--bare", "-b", "master", str(self.origin))
        git(self.a, "remote", "add", "origin", str(self.origin))
        git(self.a, "push", "-q", "origin", "master")
        git(self.a, "fetch", "-q", "origin")
        git(self.a, "branch", "-q", "--set-upstream-to=origin/master", "master")

    def made(self, name: str, commit: bool = True) -> Path:
        tree = worktrees.add(self.a, self.root / "worktrees" / name, "master", branch=name)
        if commit:
            (tree / name).write_text(name)
            git(tree, "add", "-A")
            git(tree, "commit", "-q", "-m", name)
        return tree

    def land(self, tree: Path) -> None:
        """Push the worktree's commits to the default branch the way an agent does, then the tracking ref moves."""
        git(tree, "fetch", "-q", str(self.origin), "master")
        git(tree, "rebase", "-q", "FETCH_HEAD")
        git(tree, "push", "-q", str(self.origin), "HEAD:master")

    def sweep(self, workspace=None, **kw):
        out = io.StringIO()
        with redirect_stdout(out):
            gone = worktrees.sweep(workspace or self.a, occupied=kw.pop("occupied", lambda p: False),
                                   expunge=self.fake_expunge, now=kw.pop("now", None), **kw)
        return gone, out.getvalue()

    def test_a_worktree_with_a_commit_all_in_origin_s_default_branch_is_removed_with_its_output_base(self):
        tree = self.made("done")
        base = self.output_base(tree, "ob-done")
        self.land(tree)
        gone, text = self.sweep()
        self.assertEqual(gone, [tree])
        self.assertFalse(tree.exists())
        self.assertFalse(base.exists())
        self.assertEqual(self.expunged, [tree])
        self.assertIn(f"removed {tree}", text)

    def test_a_fresh_worktree_at_master_is_never_removed_though_it_is_merged(self):
        fresh = self.made("fresh", commit=False)
        self.assertTrue(next(t for t in worktrees.census() if t.path == fresh).merged)
        self.assertEqual(self.sweep()[0], [])
        self.assertTrue(fresh.is_dir())

    def test_a_worktree_with_a_commit_not_pushed_is_kept(self):
        tree = self.made("ahead")
        self.assertEqual(self.sweep()[0], [])
        self.assertTrue(tree.is_dir())

    def test_a_worktree_with_a_further_unpushed_commit_is_kept(self):
        tree = self.made("more")
        self.land(tree)
        (tree / "later").write_text("x")
        git(tree, "add", "-A")
        git(tree, "commit", "-q", "-m", "later")
        self.assertEqual(self.sweep()[0], [])
        self.assertTrue(tree.is_dir())

    def test_a_landed_worktree_with_uncommitted_changes_or_untracked_files_is_kept(self):
        tree = self.made("dirty")
        self.land(tree)
        (tree / "dirty").write_text("changed")
        untracked = self.made("untracked")
        self.land(untracked)
        (untracked / "new").write_text("n")
        self.assertEqual(self.sweep()[0], [])
        self.assertTrue(tree.is_dir() and untracked.is_dir())

    def test_a_landed_worktree_a_process_works_in_is_kept(self):
        tree = self.made("busy")
        self.land(tree)
        self.assertEqual(self.sweep(occupied=lambda p: True)[0], [])
        self.assertTrue(tree.is_dir())

    def test_the_checkout_the_front_door_runs_in_is_kept(self):
        tree = self.made("here")
        self.land(tree)
        self.assertEqual(self.sweep(workspace=tree)[0], [])

    def test_a_worktree_with_no_recorded_base_is_kept(self):
        tree = self.root / "worktrees" / "plain"
        git(self.a, "worktree", "add", "-q", "-b", "plain", str(tree), "master")
        (tree / "f").write_text("f")
        git(tree, "add", "-A")
        git(tree, "commit", "-q", "-m", "f")
        self.land(tree)
        self.assertIsNone(worktrees.own_commits(tree))
        self.assertEqual(self.sweep()[0], [])

    def test_a_worktree_reset_to_its_base_has_no_commit_of_its_own_and_is_kept(self):
        tree = self.made("reset")
        self.land(tree)
        git(tree, "reset", "-q", "--hard", "master~0")
        git(tree, "reset", "-q", "--hard", git(self.a, "rev-list", "--max-parents=0", "HEAD"))
        self.assertEqual(worktrees.own_commits(tree), 0)
        self.assertEqual(self.sweep()[0], [])

    def test_a_task_s_worktree_is_never_swept_even_when_master_merged_into_it_makes_it_landed(self):
        """The repin the merge queue makes (master merged into a clean fresh worktree) moves HEAD past the base, all of
        it in origin's default branch: a landed look-alike. A worktree named for a task is kept; any other is swept."""
        self.host({"worktree_cap": 20})
        helper = self.made("helper")
        self.land(helper)
        for name in ("t428", "t428b", "T428-pin", "wt-t12", "t7_x", "plainwork"):
            tree = self.made(name, commit=False)
            git(tree, "fetch", "-q", str(self.origin), "master")
            git(tree, "merge", "-q", "FETCH_HEAD")
            self.assertTrue(worktrees.own_commits(tree), name)
        gone, _ = self.sweep()
        self.assertEqual(sorted(p.name for p in gone), ["helper", "plainwork"])
        for name in ("t428", "t428b", "T428-pin", "wt-t12", "t7_x"):
            self.assertTrue((self.root / "worktrees" / name).is_dir(), name)

    def test_a_task_s_worktree_is_not_offered_by_the_cap_or_listed_removable(self):
        tree = self.worktree(self.a, "t428c", 5)
        plain = self.worktree(self.a, "scratch", 1)
        census = {t.path: t for t in worktrees.census()}
        self.assertTrue(census[tree].clean and census[tree].merged)
        self.assertFalse(census[tree].removable)
        self.assertTrue(census[plain].removable)
        text = worktrees.cap_refusal(list(census.values()), 2)
        self.assertNotIn(str(tree), text)
        self.assertIn(str(plain), text)

    def test_the_sweep_fetches_at_most_once_in_a_few_minutes(self):
        tree = self.made("late")
        git(tree, "push", "-q", str(self.origin), "HEAD:master")
        #: origin has the commit, the repository's remote-tracking ref does not until a fetch
        self.assertEqual(self.sweep(now=1_000_000.0)[0], [tree])
        again = self.made("again")
        self.land(again)
        self.assertEqual(self.sweep(now=1_000_000.0 + worktrees.FETCH_EVERY - 1)[0], [], "no fetch inside the interval")
        self.assertEqual(self.sweep(now=1_000_000.0 + worktrees.FETCH_EVERY + 1)[0], [again])

    def test_a_sweep_with_nothing_landed_prints_nothing(self):
        self.made("quiet")
        self.assertEqual(self.sweep(), ([], ""))

    def test_a_removal_that_refuses_is_reported_and_does_not_stop_the_sweep(self):
        stuck, fine = self.made("stuck"), self.made("fine")
        self.land(fine)
        self.output_base(stuck, "ob-stuck")
        self.land(stuck)
        keep = lambda w: None  # an expunge that leaves the base: the removal refuses  # noqa: E731
        out = io.StringIO()
        with redirect_stdout(out):
            gone = worktrees.sweep(self.a, occupied=lambda p: False, expunge=keep, now=None)
        self.assertEqual(gone, [fine])
        self.assertIn(f"landed worktree {stuck} left", out.getvalue())

    def test_a_worktree_another_process_removes_during_the_sweep_is_gone_not_an_error(self):
        gone_by_then, fine = self.made("vanishing"), self.made("fine")
        self.land(gone_by_then)
        self.land(fine)
        real = worktrees._fetch

        def fetch_then_vanish(repository, now):
            real(repository, now)
            shutil.rmtree(gone_by_then)  # the listing named it; another process removes it before the state is read

        with mock.patch.object(worktrees, "_fetch", fetch_then_vanish):
            gone, _ = self.sweep()
        self.assertEqual(gone, [fine])

    def test_a_state_read_of_a_vanished_checkout_is_none(self):
        tree = self.made("vanishing")
        shutil.rmtree(tree)
        self.assertIsNone(worktrees._state(tree, self.a, "0" * 40, "vanishing", False, ["refs/heads/master"]))


class Floor(Machine):
    def readings(self, **free_gb: float):
        by_path = {Path(p): int(g * GIB) for p, g in free_gb.items()}
        return lambda path: by_path[Path(path)]

    def test_under_the_floor_a_build_is_refused_naming_each_filesystem_and_what_the_worktree_tool_frees(self):
        self.host({"watched_filesystems": [str(self.root / "wsl"), str(self.root / "c")], "free_floor_gb": 30})
        tree = self.worktree(self.a, "done", 5)
        self.output_base(tree, "base")
        free = self.readings(**{str(self.root / "wsl"): 12.5, str(self.root / "c"): 80})
        with self.assertRaises(SystemExit) as refused:
            floor.hold("build", free=free)
        text = str(refused.exception)
        self.assertIn("refusing bazel build", text)
        self.assertIn("30 GiB (front_door.free_floor_gb)", text)
        self.assertIn(f"{self.root / 'wsl'}", text)
        self.assertIn("12.5 GiB free  BELOW THE FLOOR", text)
        self.assertIn("80.0 GiB free", text)
        self.assertIn(str(tree), text)
        self.assertIn("1 clean, merged worktrees", text)
        self.assertIn('DISK_FLOOR_OVERRIDE="<why>"', text)

    def test_above_the_floor_nothing_is_refused_and_the_override_says_why(self):
        self.host({"watched_filesystems": ["/"], "free_floor_gb": 30})
        floor.hold("test", free=lambda p: 31 * GIB)
        os.environ[floor.OVERRIDE] = "a gate run while the drive is compacted"
        try:
            err = io.StringIO()
            with redirect_stderr(err):
                floor.hold("test", free=lambda p: GIB)
            self.assertIn("overridden (a gate run while the drive is compacted)", err.getvalue())
        finally:
            del os.environ[floor.OVERRIDE]

    def test_unnamed_the_watched_filesystems_are_the_root_and_the_windows_drive_that_holds_system32(self):
        self.host({"windows_system32": "/mnt/q/Windows/System32"})
        found = floor.watched(ismount=lambda p: Path(p) in (Path("/"), Path("/mnt/q")))
        self.assertEqual([p for p, _ in found], [Path("/"), Path("/mnt/q")])
        self.assertIn("Windows drive", found[1][1])
        self.host({})
        self.assertEqual([p for p, _ in floor.watched()], [Path("/")])

    def test_a_windows_drive_under_the_floor_says_wsl_s_freed_space_returns_only_after_compaction(self):
        readings = [(Path("/"), "WSL's root", 100 * GIB),
                    (Path("/mnt/q"), "the Windows drive WSL's virtual disk lives on", 10 * GIB)]
        text = floor.refusal("run", readings, 30, [], 0)
        self.assertIn("returns to /mnt/q only once WSL's virtual disk is compacted", text)
        self.assertIn("would free nothing", text)

    def test_only_a_command_that_builds_is_floored(self):
        self.assertEqual(floor.FLOORED, ("build", "test", "run"))


class Downloads(unittest.TestCase):
    """The download trim: the entries whose `file` Bazel last touched before the age go, at most once a day, under a
    lock a second trimmer skips; nothing else of the cache is read."""

    NOW = 1_700_000_000.0

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / "config").mkdir()
        self.write_host({})
        self._saved = os.environ.get(config.POINTER)
        os.environ[config.POINTER] = str(self.root / "config")
        config.reload()
        self.repository = self.root / "cache" / "bazel" / "repository"

    def tearDown(self):
        if self._saved is None:
            os.environ.pop(config.POINTER, None)
        else:
            os.environ[config.POINTER] = self._saved
        config.reload()
        self._tmp.cleanup()

    def write_host(self, keys: dict) -> None:
        config.write(
            {"build_cache": str(self.root / "cache"), "repository_cache": str(self.root / "cache" / "bazel" / "repository"),
             **keys}, self.root / "config")
        config.reload()

    def download(self, digest: str, days: float | None, kind: str = "sha256") -> Path:
        entry = self.repository / "content_addressable" / kind / digest
        entry.mkdir(parents=True)
        (entry / f"id-{digest}").touch()
        if days is not None:
            (entry / "file").write_bytes(b"x" * 1000)
            when = self.NOW - days * 86400
            os.utime(entry / "file", (when, when))
        return entry

    def test_a_download_unused_past_the_age_goes_and_one_used_since_or_still_written_stays(self):
        old, used = self.download("aa", 31), self.download("bb", 29)
        other_kind, writing = self.download("cc", 45, "sha384"), self.download("dd", None)
        contents = self.repository / "contents" / "ee"
        contents.mkdir(parents=True)
        os.utime(contents, (0, 0))
        self.assertEqual(downloads.trim(self.repository, 30, self.NOW), (2, 2000))
        self.assertFalse(old.exists() or other_kind.exists())
        self.assertTrue(used.exists() and writing.exists() and contents.exists())

    def test_the_front_door_trims_at_most_once_a_day_and_says_what_it_deleted(self):
        self.download("aa", 40)
        err = io.StringIO()
        with redirect_stderr(err):
            downloads.trim_if_due(self.NOW)
        self.assertIn("1 downloads unused for 30 days deleted", err.getvalue())
        later = self.download("bb", 40)
        downloads.trim_if_due(self.NOW + downloads.DAY / 2)
        self.assertTrue(later.exists(), "a trim within the day is not due")
        with redirect_stderr(io.StringIO()):
            downloads.trim_if_due(self.NOW + downloads.DAY + 1)
        self.assertFalse(later.exists())

    def test_a_trim_another_holds_is_skipped_and_a_null_age_trims_nothing(self):
        import fcntl

        entry = self.download("aa", 40)
        with open(self.root / "cache" / "bazel" / ".downloads-trim.lock", "w") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            downloads.trim_if_due(self.NOW)
        self.assertTrue(entry.exists())
        self.write_host({"downloads_max_age_days": None})
        downloads.trim_if_due(self.NOW)
        self.assertTrue(entry.exists())


class Contents(unittest.TestCase):
    """The contents cap: least recently used first to under the cap, never an entry a live server's output base links
    to, nothing when under."""

    NOW = 1_700_000_000.0

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name).resolve()
        self.contents = self.root / "cache" / "bazel" / "repository" / "contents"
        self.contents.mkdir(parents=True)
        self.outputs = self.root / "outputs"
        self.outputs.mkdir()
        (self.root / "config").mkdir()
        self._saved = os.environ.get(config.POINTER)
        os.environ[config.POINTER] = str(self.root / "config")
        self.write_host({})

    def tearDown(self):
        if self._saved is None:
            os.environ.pop(config.POINTER, None)
        else:
            os.environ[config.POINTER] = self._saved
        config.reload()
        self._tmp.cleanup()

    def write_host(self, keys: dict) -> None:
        config.write(
            {"build_cache": str(self.root / "cache"), "repository_cache": str(self.root / "cache" / "bazel" / "repository"),
             "repo_contents_cache": str(self.root / "cache" / "bazel" / "repository" / "contents"),
             "bazel_output_roots": [str(self.outputs)], **keys}, self.root / "config")
        config.reload()

    def entry(self, name: str, days_ago: float, blocks: int = 1) -> Path:
        path = self.contents / f"h{name}" / f"u{name}"
        path.mkdir(parents=True)
        (path / "f").write_bytes(b"x" * (blocks * 1024 * 1024))
        recorded = path.with_name(path.name + ".recorded_inputs")
        recorded.write_text("in")
        when = self.NOW - days_ago * 86400
        os.utime(recorded, (when, when))
        return path

    def base(self, name: str, links: list[Path], pid: int | None) -> Path:
        base = self.outputs / name
        (base / "external").mkdir(parents=True)
        for i, target in enumerate(links):
            (base / "external" / f"r{i}").symlink_to(target)
        if pid is not None:
            (base / "server").mkdir()
            (base / "server" / "server.pid.txt").write_text(str(pid))
        return base

    def test_the_least_recently_used_go_first_until_under_the_cap(self):
        old, mid, new = self.entry("a", 9), self.entry("b", 5), self.entry("c", 1)
        each = contents.entries(self.contents)[0][2]
        self.assertEqual([e.name for _w, e, _s in contents.entries(self.contents)], ["ua", "ub", "uc"])
        count, freed, left = contents.trim(self.contents, (each * 1.5) / GIB, [])
        self.assertEqual((count, freed), (2, 2 * each))
        self.assertFalse(old.exists() or mid.exists() or old.parent.exists())
        self.assertTrue(new.exists())
        self.assertTrue(each <= left < each + 65536, "what is left is the entry's bytes and a few directories")

    def test_an_entry_a_live_servers_output_base_links_to_stays_and_a_dead_ones_does_not(self):
        old, mid, new = self.entry("a", 9), self.entry("b", 5), self.entry("c", 1)
        self.base("live", [old], os.getpid())
        self.base("dead", [mid], 2**22 + 12345)
        live = contents.live_bases([self.outputs])
        self.assertEqual([b.name for b in live], ["live"])
        count, _freed, _left = contents.trim(self.contents, 0, live)
        self.assertEqual(count, 2)
        self.assertTrue(old.exists())
        self.assertFalse(mid.exists() or new.exists())

    def test_the_size_is_what_du_counts_with_a_hardlink_once_and_symlinks_and_directories_in(self):
        a, b = self.entry("a", 2), self.entry("b", 1, blocks=3)
        (a / "sub").mkdir()
        os.link(a / "f", a / "sub" / "hard1")
        os.link(a / "f", b / "hard2")
        (a / "link").symlink_to(b)
        listed, rest = contents.measure(self.contents)
        total = rest + sum(size for _w, _e, size in listed)
        du = int(subprocess.run(["du", "-s", "--block-size=1", str(self.contents)], capture_output=True, text=True,
                                check=True).stdout.split()[0])
        self.assertEqual(total, du)
        sizes = {e.name: s for _w, e, s in listed}
        self.assertLess(sizes["ub"], 3 * 1024 * 1024 + 65536, "the file hardlinked into ub is counted in ua only")
        self.assertGreater(sizes["ua"], 1024 * 1024)

    def test_a_cache_under_the_cap_is_left_alone(self):
        entry = self.entry("a", 99)
        self.assertEqual(contents.trim(self.contents, 1, [])[:2], (0, 0))
        self.assertTrue(entry.exists())

    def test_the_front_door_caps_once_an_hour_says_so_and_a_null_cap_trims_nothing(self):
        old = self.entry("a", 9)
        self.write_host({"repo_contents_max_gb": None})
        contents.trim_if_due(self.NOW)
        self.assertTrue(old.exists())
        self.write_host({"repo_contents_max_gb": 0})
        err = io.StringIO()
        with redirect_stderr(err):
            contents.trim_if_due(self.NOW)
        self.assertFalse(old.exists())
        self.assertIn("contents cap: 1 least recently used", err.getvalue())
        later = self.entry("b", 1)
        contents.trim_if_due(self.NOW + 60)
        self.assertTrue(later.exists(), "a cap within the hour is not due")


class PathsKind(unittest.TestCase):
    def test_a_paths_key_expands_each_home(self):
        key = config.Key("paths?", None, "d")
        self.assertEqual(config._check("host", "k", key, ["~/x", "/y"]), [str(Path.home() / "x"), "/y"])
        with self.assertRaises(SystemExit):
            config._check("host", "k", key, "/y")


if __name__ == "__main__":
    unittest.main()
