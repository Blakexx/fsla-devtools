"""The front door stub (`bazel/bazel`, every FSLA repository's copy of it), run as bazelisk runs it, on throwaway
repositories: a checkout runs the fsla-devtools commit its module file pins, never the machine's checkout of
fsla-devtools, from a checkout of that commit under the build cache fetched once (read-only; a fetch that died is made
again; a commit hook's repository variables never reach it); the dev config's `workspace.devtools` is the override that
wins; fsla-devtools runs itself; the pin is the module's `git_override`, and a module with none is refused.
`python -m unittest tests.test_stub`"""
from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from fsla_devtools.graph import front_door

STUB = front_door.CHECKOUT / "bazel" / "bazel"
IDENTITY = ["-c", "user.name=t", "-c", "user.email=t@example.org"]
#: a fake fsla-devtools' front door and content checks: each prints the commit's mark and the file it ran from
FRONT_DOOR = '''from pathlib import Path
MARK = "{mark}"
def main(argv, workspace):
    print(MARK, Path(__file__).resolve(), workspace, *argv)
    return 0
'''
TRIPWIRE = '''from fsla_devtools.graph.front_door import MARK
def main(argv):
    print("tripwire", MARK, *argv)
    return 0
'''


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(cwd), *IDENTITY, *args], check=True, capture_output=True,
                          text=True).stdout.strip()


def load_stub():
    """The stub as a module (it has no `.py` suffix), its main not run."""
    loader = importlib.machinery.SourceFileLoader("front_door_stub", str(STUB))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


class Stub(unittest.TestCase):
    """A machine: a fake fsla-devtools origin with two commits (A, then B on master), the machine's checkout of it at B
    beside a repository's checkout that pins A, and a dev config naming the build cache and no `workspace.devtools`."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name).resolve()
        self.origin = self.root / "origin"
        self.origin.mkdir()
        git(self.origin, "init", "-q", "-b", "master")
        (self.origin / "MODULE.bazel").write_text('module(name = "fsla_devtools", version = "0.1.0")\n')
        (self.origin / "fsla_devtools" / "graph").mkdir(parents=True)
        (self.origin / "fsla_devtools" / "__init__.py").write_text("")
        (self.origin / "fsla_devtools" / "graph" / "__init__.py").write_text("")
        (self.origin / "fsla_devtools" / "tripwire.py").write_text(TRIPWIRE)
        self.commits = {}
        for mark in ("A", "B"):
            (self.origin / "fsla_devtools" / "graph" / "front_door.py").write_text(FRONT_DOOR.format(mark=mark))
            git(self.origin, "add", "-A")
            git(self.origin, "commit", "-q", "-m", mark)
            self.commits[mark] = git(self.origin, "rev-parse", "HEAD")
        #: the machine's checkout of fsla-devtools beside the repository's, at master: what the stub ran before its pin
        self.machine = self.root / "fsla-devtools"
        git(self.root, "clone", "-q", str(self.origin), str(self.machine))
        self.workspace = self.root / "repository"
        (self.workspace / "bazel").mkdir(parents=True)
        shutil.copy(STUB, self.workspace / "bazel" / "bazel")
        self.pin("A")
        self.config = self.root / "config"
        self.config.mkdir()
        self.cache = self.root / "cache"
        (self.config / "host.json").write_text(json.dumps({"build_cache": str(self.cache)}))

    def tearDown(self):
        for folder, _folders, _files in os.walk(self.root):
            os.chmod(folder, 0o755)
        self._tmp.cleanup()

    def pin(self, mark: str, workspace: Path | None = None) -> None:
        (workspace or self.workspace).joinpath("MODULE.bazel").write_text(f'''module(name = "repository")

bazel_dep(name = "fsla_devtools", version = "0.1.0")
git_override(
    module_name = "fsla_devtools",
    #: the module's pin (a comment with a paren ")" and a commit = "{"0" * 40}" in it)
    commit = "{self.commits[mark]}",
    remote = "{self.origin}",
)
''')

    def run_stub(self, *args: str, workspace: Path | None = None, env: dict | None = None) -> subprocess.CompletedProcess:
        environ = {**os.environ, "FSLA_DEV_CONFIG": str(self.config), **(env or {})}
        return subprocess.run([sys.executable, str((workspace or self.workspace) / "bazel" / "bazel"), *args],
                              env=environ, capture_output=True, text=True, check=True)

    def ran(self, done: subprocess.CompletedProcess) -> tuple[str, Path]:
        """The mark of the front door that ran, and the checkout it ran from."""
        mark, path, *_rest = done.stdout.split()
        return mark, Path(path).parents[2]

    def test_a_checkout_runs_the_commit_it_pins_not_the_machine_s_checkout(self):
        mark, checkout = self.ran(self.run_stub("build", "//:x"))
        self.assertEqual((mark, checkout), ("A", self.cache / "devtools" / self.commits["A"]))
        self.assertIn(f"{self.workspace} build //:x", self.run_stub("build", "//:x").stdout)
        #: the pin moved: its own commit's checkout beside the first
        self.pin("B")
        self.assertEqual(self.ran(self.run_stub("version")), ("B", self.cache / "devtools" / self.commits["B"]))
        self.assertEqual(git(self.cache / "devtools" / self.commits["A"], "rev-parse", "HEAD"), self.commits["A"])

    def test_the_hooks_content_checks_run_from_the_same_checkout(self):
        self.assertEqual(self.run_stub("--tripwire", "--staged").stdout.split(), ["tripwire", "A", "--staged"])

    def test_the_dev_config_s_workspace_devtools_is_the_override_that_wins(self):
        front = self.machine / "fsla_devtools" / "graph" / "front_door.py"
        front.write_text(FRONT_DOOR.format(mark="EDITED"))
        (self.config / "workspace.json").write_text(json.dumps({"devtools": str(self.machine)}))
        self.assertEqual(self.ran(self.run_stub("build")), ("EDITED", self.machine))
        self.assertFalse((self.cache / "devtools").exists())

    def test_an_override_that_is_no_fsla_devtools_checkout_is_refused(self):
        (self.config / "workspace.json").write_text(json.dumps({"devtools": str(self.root / "nothing")}))
        with self.assertRaises(subprocess.CalledProcessError) as refused:
            self.run_stub("build")
        self.assertIn("no fsla-devtools checkout", refused.exception.stderr)

    def test_a_missing_commit_is_fetched_once_and_its_files_are_read_only(self):
        first = self.run_stub("build")
        self.assertIn("fetching fsla-devtools", first.stderr)
        checkout = self.cache / "devtools" / self.commits["A"]
        self.assertTrue((self.cache / "devtools" / f"{self.commits['A']}.complete").is_file())
        #: by its mode, never `os.access`: an executor's root may write any file
        self.assertEqual((checkout / "fsla_devtools" / "graph" / "front_door.py").stat().st_mode & 0o222, 0)
        #: the remote gone: the checkout is the cache's, never fetched again
        self.origin.rename(self.root / "origin-gone")
        second = self.run_stub("build")
        self.assertEqual(self.ran(second), ("A", checkout))
        self.assertNotIn("fetching", second.stderr)

    def test_a_fetch_that_died_is_made_again(self):
        partial = self.cache / "devtools" / self.commits["A"]
        partial.mkdir(parents=True)
        (partial / "half").write_text("a fetch that died before its mark\n")
        self.assertEqual(self.ran(self.run_stub("build")), ("A", partial))
        self.assertFalse((partial / "half").exists())

    def test_a_commit_hook_s_repository_variables_never_reach_the_fetch(self):
        hooked = self.root / "hooked"
        hooked.mkdir()
        git(hooked, "init", "-q")
        env = {"GIT_DIR": str(hooked / ".git"), "GIT_INDEX_FILE": str(hooked / ".git" / "index"),
               "GIT_WORK_TREE": str(hooked)}
        self.assertEqual(self.ran(self.run_stub("--commit-gate", env=env))[0], "A")
        self.assertEqual(subprocess.run(["git", "-C", str(hooked), "rev-parse", "-q", "--verify", "HEAD"],
                                        capture_output=True).returncode, 1)

    def test_fsla_devtools_runs_itself_whatever_the_override(self):
        own = self.root / "devtools-worktree"
        git(self.root, "clone", "-q", str(self.origin), str(own))
        (own / "bazel").mkdir()
        shutil.copy(STUB, own / "bazel" / "bazel")
        (self.config / "workspace.json").write_text(json.dumps({"devtools": str(self.machine)}))
        self.assertEqual(self.ran(self.run_stub("build", workspace=own)), ("B", own))

    def test_the_pin_is_the_module_s_git_override_and_a_module_with_none_is_refused(self):
        stub = load_stub()
        module = self.workspace / "MODULE.bazel"
        module.write_text('git_override(\n    module_name = "other",\n    commit = "' + "1" * 40 + '",\n    remote = "x",\n)\n'
                          + module.read_text())
        self.assertEqual(stub.pin(self.workspace), (self.commits["A"], str(self.origin)))
        self.assertFalse(stub.is_devtools(self.workspace))
        self.assertTrue(stub.is_devtools(self.machine))
        module.write_text('module(name = "repository")\nbazel_dep(name = "fsla_devtools", version = "0.1.0")\n')
        with self.assertRaises(SystemExit) as refused:
            stub.pin(self.workspace)
        self.assertIn(f"{module} pins no fsla-devtools commit", str(refused.exception))


if __name__ == "__main__":
    unittest.main()
