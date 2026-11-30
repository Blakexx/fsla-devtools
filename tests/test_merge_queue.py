"""The merge queue (fsla_devtools.merge_queue), on throwaway repositories: a bare remote, its main checkout with a
standard (`CLAUDE.md`) and the pre-push guard every repository's hook carries, and agents' worktrees of it; the
reviewer is a stand-in `claude` (a block on a diff that adds BLOCKME), the gate a stand-in that fails a tree holding
FAILGATE. A clean submission lands rebased onto a moved default branch, reviewed against the repository's standard;
a conflict, a review block and a gate failure each reject with their reasons and leave the remote alone; two
submissions land in order, the second on the first; a waiting submission is superseded by its task's next; a push entry
is the queue's own remote; another repository's standards are read from its default branch; a direct push to the
default branch is refused, and the queue's own goes through."""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fsla_devtools import merge_queue as mq

IDENTITY = ["-c", "user.name=t", "-c", "user.email=t@example.org"]

#: what a repository's pre-push hook holds: a push to the default branch passes only from the queue
GUARD = f"""#!/usr/bin/env bash
while read -r _ local_sha remote_ref _; do
  case "$remote_ref" in
    refs/heads/master|refs/heads/main)
      if [ "${{{mq.PUSH_ENV}:-}}" != 1 ]; then
        echo "pre-push: refusing a direct push to $remote_ref -- submit to the merge queue" >&2
        exit 1
      fi ;;
  esac
done
"""

#: the reviewer's stand-in, `claude` on the PATH: a block where the prompt's diff adds BLOCKME, the standards it was
#: given named in its summary
CLAUDE = """#!/usr/bin/env python3
import json, sys
text = sys.stdin.read()
findings = [{"rule": "R1", "file": "f.txt", "line": 1, "severity": "block", "claim": "it says BLOCKME",
             "evidence": "BLOCKME"}] if "+BLOCKME" in text else []
named = [line[6:-6] for line in text.splitlines() if line.startswith("===== ") and line.endswith(" =====")]
print(json.dumps({"is_error": False, "total_cost_usd": 0, "structured_output": {
    "summary": "reviewed with " + ", ".join(named), "findings": findings}}))
"""

GATE = ["sh", "-c", "! grep -rq FAILGATE --include=*.txt ."]


def git(cwd: Path, *args: str, env: dict | None = None) -> str:
    return subprocess.run(["git", "-C", str(cwd), *IDENTITY, *args], check=True, capture_output=True, text=True,
                          env=env).stdout.strip()


class Queue(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name).resolve()
        env = mock.patch.dict(os.environ, {mq.STATE_ENV: str(self.root / "state")})
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(self._tmp.cleanup)
        self.origin = self.root / "origin.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "master", str(self.origin)], check=True)
        self.repo = self.root / "repo"
        subprocess.run(["git", "clone", "-q", str(self.origin), str(self.repo)], check=True, capture_output=True)
        git(self.repo, "config", "user.name", "t")
        git(self.repo, "config", "user.email", "t@example.org")
        hooks = self.root / "hooks"
        hooks.mkdir()
        (hooks / "pre-push").write_text(GUARD)
        (hooks / "pre-push").chmod(0o755)
        git(self.repo, "config", "core.hooksPath", str(hooks))
        (self.repo / "CLAUDE.md").write_text("R1: no BLOCKME\n")
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        (bin_dir / "claude").write_text(CLAUDE)
        (bin_dir / "claude").chmod(0o755)
        path = mock.patch.dict(os.environ, {"PATH": f"{bin_dir}:{os.environ['PATH']}"})
        path.start()
        self.addCleanup(path.stop)
        (self.repo / "f.txt").write_text("one\ntwo\nthree\n")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-q", "-m", "init")
        git(self.repo, "push", "-q", "origin", "HEAD:master", env={**os.environ, mq.PUSH_ENV: "1"})
        git(self.repo, "remote", "set-head", "origin", "master")
        (self.root / "state").mkdir()
        (self.root / "state" / "repos.json").write_text(json.dumps(
            {str(self.repo): {"worktree": str(self.root / "queue-tree"), "gate": GATE, "prepare": None}}))

    def agent(self, name: str) -> Path:
        tree = self.root / name
        git(self.repo, "worktree", "add", "-q", "--detach", str(tree), "origin/master")
        return tree

    def commit(self, tree: Path, path: str, text: str, message: str) -> str:
        (tree / path).write_text(text)
        git(tree, "add", path)
        git(tree, "commit", "-q", "-m", message)
        return git(tree, "rev-parse", "HEAD")

    def remote_head(self) -> str:
        return git(self.origin, "rev-parse", "master")

    def land_all(self) -> None:
        self.assertEqual(mq.serve(once=True), 0)

    def test_clean_landing_rebased_onto_a_moved_branch(self):
        tree = self.agent("a")
        self.commit(tree, "g.txt", "new\n", "add g")
        record = mq.submit(tree, "add g", "T1")
        moved = self.agent("b")
        self.commit(moved, "h.txt", "other\n", "add h")
        git(moved, "push", "-q", "origin", "HEAD:master", env={**os.environ, mq.PUSH_ENV: "1"})
        self.land_all()
        done = mq.read(record["id"])
        self.assertEqual(done["state"], "landed", done["reasons"])
        self.assertEqual(self.remote_head(), done["landed"]["head"])
        self.assertEqual(git(self.origin, "log", "--format=%s", "-3", "master").splitlines(), ["add g", "add h", "init"])
        self.assertEqual(git(self.repo, "rev-parse", "refs/dev/T1"), record["sha"])
        self.assertIn("review: reviewed with CLAUDE.md, THE CHANGE'S MESSAGES, THE DIFF", done["reasons"])
        state = json.loads((self.root / "state" / "status.json").read_text())
        self.assertEqual([r["id"] for r in state["recent"]], [record["id"]])
        self.assertEqual(state["waiting"], [])

    def test_conflict_rejects_naming_the_file(self):
        tree = self.agent("a")
        self.commit(tree, "f.txt", "one\nmine\nthree\n", "mine")
        record = mq.submit(tree, "mine", "T1")
        other = self.agent("b")
        self.commit(other, "f.txt", "one\ntheirs\nthree\n", "theirs")
        git(other, "push", "-q", "origin", "HEAD:master", env={**os.environ, mq.PUSH_ENV: "1"})
        before = self.remote_head()
        self.land_all()
        done = mq.read(record["id"])
        self.assertEqual((done["state"], done["stage"]), ("rejected", "rebase"))
        self.assertIn("conflicts in: f.txt", done["reasons"][0])
        self.assertEqual(self.remote_head(), before)

    def test_review_block_rejects_with_the_findings(self):
        tree = self.agent("a")
        self.commit(tree, "g.txt", "BLOCKME\n", "blocked")
        record = mq.submit(tree, "blocked", "T1")
        before = self.remote_head()
        self.land_all()
        done = mq.read(record["id"])
        self.assertEqual((done["state"], done["stage"]), ("rejected", "review"))
        self.assertTrue(any(r.startswith("BLOCK R1 -- f.txt:1: it says BLOCKME") for r in done["reasons"]))
        self.assertEqual(self.remote_head(), before)

    def test_gate_failure_rejects_with_its_log(self):
        tree = self.agent("a")
        self.commit(tree, "g.txt", "FAILGATE\n", "fails")
        record = mq.submit(tree, "fails", "T1")
        before = self.remote_head()
        self.land_all()
        done = mq.read(record["id"])
        self.assertEqual((done["state"], done["stage"]), ("rejected", "gate"))
        self.assertIn("the gate failed (exit 1)", done["reasons"][0])
        self.assertTrue(Path(done["log"]).is_file())
        self.assertEqual(self.remote_head(), before)

    def test_two_submissions_land_in_order(self):
        a, b = self.agent("a"), self.agent("b")
        self.commit(a, "g.txt", "a\n", "first")
        self.commit(b, "h.txt", "b\n", "second")
        first, second = mq.submit(a, "first", "T1"), mq.submit(b, "second", "T2")
        self.land_all()
        one, two = mq.read(first["id"]), mq.read(second["id"])
        self.assertEqual((one["state"], two["state"]), ("landed", "landed"))
        self.assertEqual(git(self.origin, "log", "--format=%s", "-3", "master").splitlines(), ["second", "first", "init"])
        self.assertEqual(two["landed"]["base"], one["landed"]["head"])
        lines = [json.loads(line) for line in (self.root / "state" / "log.jsonl").read_text().splitlines()]
        self.assertEqual([line["id"] for line in lines], [first["id"], second["id"]])

    def test_a_task_s_next_submission_supersedes_its_waiting_one(self):
        tree = self.agent("a")
        self.commit(tree, "g.txt", "a\n", "first try")
        old = mq.submit(tree, "first try", "T1")
        self.commit(tree, "g.txt", "b\n", "second try")
        new = mq.submit(tree, "second try", "T1")
        self.assertEqual(mq.read(old["id"])["state"], "superseded")
        self.land_all()
        self.assertEqual(mq.read(new["id"])["state"], "landed")
        self.assertEqual(git(self.origin, "log", "--format=%s", "-1", "master"), "second try")

    def test_a_direct_push_to_the_default_branch_is_refused(self):
        tree = self.agent("a")
        self.commit(tree, "g.txt", "a\n", "direct")
        env = {k: v for k, v in os.environ.items() if k != mq.PUSH_ENV}
        push = subprocess.run(["git", "-C", str(tree), "push", "origin", "HEAD:master"], capture_output=True, text=True,
                              env=env)
        self.assertNotEqual(push.returncode, 0)
        self.assertIn("submit to the merge queue", push.stderr)
        side = subprocess.run(["git", "-C", str(tree), "push", "-q", "origin", "HEAD:refs/heads/side"], env=env)
        self.assertEqual(side.returncode, 0)

    def test_a_push_entry_is_the_queue_s_own_remote(self):
        own = self.root / "own.git"
        subprocess.run(["git", "clone", "-q", "--bare", str(self.origin), str(own)], check=True, capture_output=True)
        table = self.root / "state" / "repos.json"
        settings = json.loads(table.read_text())
        settings[str(self.repo)]["push"] = {"url": str(own)}
        table.write_text(json.dumps(settings))
        tree = self.agent("a")
        self.commit(tree, "g.txt", "a\n", "by the queue's remote")
        record = mq.submit(tree, "by the queue's remote", "T1")
        before = self.remote_head()
        self.land_all()
        done = mq.read(record["id"])
        self.assertEqual(done["state"], "landed", done["reasons"])
        self.assertEqual(git(own, "rev-parse", "master"), done["landed"]["head"])
        self.assertEqual(self.remote_head(), before)

    def test_standards_come_from_the_tree_or_another_repository_s_default_branch(self):
        from fsla_devtools.merge_queue import review

        tree = self.agent("a")
        self.assertEqual([name for name, _ in review.standards(tree, None)], ["CLAUDE.md"])
        named = review.standards(tree, ["CLAUDE.md", {"from": str(self.repo), "path": "f.txt"}])
        self.assertEqual(named, [("CLAUDE.md", "R1: no BLOCKME\n"), ("repo:f.txt", "one\ntwo\nthree\n")])

    def test_the_queue_s_own_python_path_never_reaches_a_command(self):
        with mock.patch.dict(os.environ, {"PYTHONPATH": "/queue/code", "GIT_INDEX_FILE": "x"}):
            env = mq.clean_env(FSLA_TASK="T1")
        self.assertNotIn("PYTHONPATH", env)
        self.assertNotIn("GIT_INDEX_FILE", env)
        self.assertEqual(env["FSLA_TASK"], "T1")

    def test_nothing_to_land_is_refused_at_submit(self):
        tree = self.agent("a")
        with self.assertRaises(SystemExit):
            mq.submit(tree, "nothing", "T1")


if __name__ == "__main__":
    unittest.main()
