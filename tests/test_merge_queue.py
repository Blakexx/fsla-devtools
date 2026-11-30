"""The merge queue (fsla_devtools.merge_queue), on throwaway repositories: a bare remote, its main checkout with a
standard (`CLAUDE.md`) and the pre-push guard every repository's hook carries, and agents' worktrees of it; the
reviewer is a stand-in `claude` (a block on a diff that adds BLOCKME), the gate a stand-in that fails a tree holding
FAILGATE. A clean submission lands rebased onto a moved default branch, reviewed against the repository's standard;
a conflict, a review block and a gate failure each reject with their reasons and leave the remote alone; two
submissions land in order, the second on the first; a waiting submission is superseded by its task's next; a push entry
is the queue's own remote; another repository's standards are read from its default branch; a direct push to the
default branch is refused, and the queue's own goes through. A repository on GitHub (a stand-in client) takes each
submission as a PR: opened on the task's queue branch, landed only once approved at the submitted commit (by the review
workflow's bot, or by Blake over the bot's request for changes), rejected by a request for changes, a rebased HEAD's
fresh branch superseding the old PR, a contributor's PR submitted as it is; until the review workflow is live, an
unapproved PR takes the queue's own review."""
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


class FakeHub:
    """GitHub's PRs of one repository, in memory, as `fsla_devtools.merge_queue.github.Client` reads and writes them,
    with the ruleset's verdict (`decision`): one approval of the head (a stale one, of another commit, counts for
    nothing), any reviewer's standing request for changes, and Blake's approval alone where the PR touches what he owns
    (`owned`: `.github/`)."""

    def __init__(self, repo: str, origin: Path):
        self.repo, self.origin, self.pulls, self.reviews_of, self.comments = repo, origin, {}, {}, {}
        #: the CI runs a commit has, each run's jobs and failed log
        self.runs_of, self.jobs_of, self.logs = {}, {}, {}

    def _open(self):
        return [p for p in self.pulls.values() if p["state"] == "open"]

    def pull(self, number):
        return self.pulls[number]

    def open_pull(self, branch):
        return next((p for p in self._open() if p["head"]["ref"] == branch), None)

    def open_pulls(self, prefix):
        return [p for p in self._open() if p["head"]["ref"].startswith(prefix)]

    def add(self, branch, base, title, body, author="fsla-agent[bot]", sha=None):
        number = len(self.pulls) + 1
        self.pulls[number] = {"number": number, "title": title, "body": body, "state": "open",
                              "html_url": f"https://github.com/{self.repo}/pull/{number}", "user": {"login": author},
                              "head": {"ref": branch, "sha": sha, "repo": {"full_name": self.repo}},
                              "base": {"ref": base}}
        self.reviews_of[number], self.comments[number] = [], []
        return self.pulls[number]

    def create(self, branch, base, title, body):
        return self.add(branch, base, title, body)

    def edit(self, number, **fields):
        self.pulls[number].update(fields)
        return self.pulls[number]

    def reviews(self, number):
        return self.reviews_of[number]

    def head(self, number):
        """The PR's head: its branch's commit on the remote (a queue branch), else the commit it was opened at."""
        pull = self.pulls[number]
        found = subprocess.run(["git", "-C", str(self.origin), "rev-parse", "--verify", "-q",
                                f"refs/heads/{pull['head']['ref']}"], capture_output=True, text=True).stdout.strip()
        return found or pull["head"]["sha"]

    def decision(self, number):
        head, latest = self.head(number), {}
        for review in self.reviews_of[number]:
            latest[review["user"]["login"]] = review
        if any(r["state"] == "CHANGES_REQUESTED" for r in latest.values()):
            return "CHANGES_REQUESTED", head
        base = git(self.origin, "merge-base", "master", head)
        owned = any(n.startswith(".github/") for n in git(self.origin, "diff", "--name-only", f"{base}..{head}").split())
        approvers = {login for login, r in latest.items() if r["state"] == "APPROVED" and r["commit_id"] == head}
        approved = "Blakexx" in approvers if owned else bool(approvers)
        return ("APPROVED" if approved else "REVIEW_REQUIRED"), head

    def review(self, number, login, state, commit, body=""):
        self.reviews_of[number].append({"user": {"login": login}, "state": state, "commit_id": commit, "body": body})

    def comment(self, number, text):
        self.comments[number].append(text if text.startswith(mq.github.MARK) else f"{mq.github.MARK} {text}")

    def close(self, number):
        self.pulls[number]["state"] = "closed"

    def runs(self, sha):
        return self.runs_of.get(sha, [])

    def jobs(self, run):
        return self.jobs_of.get(run, [])

    def failed_log(self, run):
        return self.logs.get(run, "")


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
        self.assertEqual(sorted(done["seconds"]), ["gate", "push", "rebase", "review"])
        self.assertIn("  seconds: rebase ", mq.render(done))
        self.assertEqual(mq.GATE[:4], ["bazel", "--max_idle_secs=300", "test", "--nokeep_state_after_build"])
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

    def on_github(self, review: str = "pr") -> FakeHub:
        hub = FakeHub("o/r", self.origin)
        patch = mock.patch.object(mq.github, "client", lambda repo, env=None: hub)
        patch.start()
        self.addCleanup(patch.stop)
        table = self.root / "state" / "repos.json"
        settings = json.loads(table.read_text())
        settings[str(self.repo)].update(github="o/r", review=review)
        table.write_text(json.dumps(settings))
        return hub

    def test_a_submission_is_a_pr_landed_once_the_bot_approves_it(self):
        hub = self.on_github()
        tree = self.agent("a")
        sha = self.commit(tree, "g.txt", "new\n", "add g")
        record = mq.submit(tree, "add g", "T1")
        pull = hub.pulls[record["pr"]["number"]]
        self.assertEqual((pull["title"], pull["head"]["ref"]), ("add g", "queue/T1"))
        self.assertIn("Task: T1", pull["body"])
        self.assertEqual(git(self.origin, "rev-parse", "queue/T1"), sha)
        before = self.remote_head()
        self.land_all()
        waiting = mq.read(record["id"])
        self.assertEqual((waiting["state"], waiting["stage"]), ("waiting", "approval"))
        self.assertEqual(self.remote_head(), before)
        hub.review(pull["number"], "github-actions[bot]", "APPROVED", "0" * 40)
        self.land_all()
        self.assertEqual(mq.read(record["id"])["state"], "waiting", "an approval of another commit is none")
        hub.review(pull["number"], "github-actions[bot]", "APPROVED", sha)
        self.land_all()
        done = mq.read(record["id"])
        self.assertEqual(done["state"], "landed", done["reasons"])
        self.assertEqual(done["approval"]["by"], "github-actions[bot]")
        self.assertEqual(self.remote_head(), done["landed"]["head"])
        self.assertTrue(hub.comments[pull["number"]][-1].startswith("[merge queue] landed "))
        self.assertEqual(pull["state"], "closed")
        self.assertNotIn("queue/T1", git(self.origin, "branch", "--list"), "the queue's branch is deleted")
        self.assertFalse(any("review:" in r for r in done["reasons"]), "an approved PR takes no queue review")

    def test_a_request_for_changes_rejects_and_blake_s_approval_overrides_it(self):
        hub = self.on_github()
        tree = self.agent("a")
        sha = self.commit(tree, "g.txt", "new\n", "add g")
        record = mq.submit(tree, "add g", "T1")
        number = record["pr"]["number"]
        hub.review(number, "github-actions[bot]", "COMMENTED", sha, "[automated review] 1 block(s): BLOCK R1 -- g.txt:1")
        self.land_all()
        done = mq.read(record["id"])
        self.assertEqual((done["state"], done["stage"]), ("rejected", "approval"))
        self.assertIn("[automated review] 1 block(s): BLOCK R1 -- g.txt:1", done["reasons"])
        self.assertTrue(hub.comments[number][-1].startswith("[merge queue] rejected at approval"))
        self.assertEqual(hub.pulls[number]["state"], "open")
        hub.review(number, "Blakexx", "APPROVED", sha)
        again = mq.submit(tree, "add g", "T1")
        self.assertEqual(again["pr"]["number"], number)
        self.land_all()
        done = mq.read(again["id"])
        self.assertEqual((done["state"], done["approval"]["by"]), ("landed", "Blakexx"))

    def test_a_rebased_head_takes_a_fresh_branch_and_supersedes_the_old_pr(self):
        hub = self.on_github()
        tree = self.agent("a")
        self.commit(tree, "g.txt", "one\n", "first")
        first = mq.submit(tree, "first", "T1")
        git(tree, "commit", "-q", "--amend", "-m", "first, reworded")
        second = mq.submit(tree, "first, reworded", "T1")
        self.assertEqual(second["pr"]["branch"], "queue/T1-2")
        self.assertNotEqual(second["pr"]["number"], first["pr"]["number"])
        self.assertEqual(hub.pulls[first["pr"]["number"]]["state"], "closed")
        self.assertIn(f"superseded by #{second['pr']['number']}", hub.comments[first["pr"]["number"]][-1])
        self.assertEqual(mq.read(first["id"])["state"], "superseded")

    def test_blake_s_request_for_changes_after_the_bot_s_approval_stops_the_push(self):
        hub = self.on_github()
        tree = self.agent("a")
        sha = self.commit(tree, "g.txt", "new\n", "add g")
        record = mq.submit(tree, "add g", "T1")
        number = record["pr"]["number"]
        hub.review(number, "github-actions[bot]", "APPROVED", sha)
        table = self.root / "state" / "repos.json"
        settings = json.loads(table.read_text())
        #: the gate is where Blake's review lands: it runs after the approval was read and before the push
        settings[str(self.repo)]["gate"] = ["sh", "-c", f"touch {self.root}/gated"]
        table.write_text(json.dumps(settings))
        before = self.remote_head()
        real = mq.gate

        def gate_then_blake(*args, **kwargs):
            real(*args, **kwargs)
            hub.review(number, "Blakexx", "CHANGES_REQUESTED", sha, "not this way")

        with mock.patch.object(mq, "gate", gate_then_blake):
            self.land_all()
        done = mq.read(record["id"])
        self.assertEqual((done["state"], done["stage"]), ("rejected", "approval"), done["reasons"])
        self.assertIn("Blakexx requested changes", done["reasons"][0])
        self.assertIn("not this way", done["reasons"])
        self.assertEqual(self.remote_head(), before)

    def test_a_pr_that_touches_what_blake_owns_waits_for_his_approval(self):
        hub = self.on_github()
        tree = self.agent("a")
        (tree / ".github").mkdir()
        sha = self.commit(tree, ".github/review.yml", "on: anything\n", "the reviewer rewritten")
        record = mq.submit(tree, "the reviewer rewritten", "T1")
        number = record["pr"]["number"]
        hub.review(number, "github-actions[bot]", "APPROVED", sha)
        self.land_all()
        self.assertEqual(mq.read(record["id"])["state"], "waiting", "GitHub asks the code owner's approval too")
        hub.review(number, "Blakexx", "APPROVED", sha)
        self.land_all()
        done = mq.read(record["id"])
        self.assertEqual((done["state"], done["approval"]["by"]), ("landed", "Blakexx, github-actions[bot]"),
                         done["reasons"])

    def test_the_verdict_s_scan_refuses_a_held_secret_or_a_token_s_shape(self):
        from fsla_devtools.merge_queue import review

        #: a fake token, made at run time so the tree never holds a token's shape
        fake = "-".join(["sk", "ant", "oat01", "Zq9" * 12])
        self.assertEqual(review.secret_hits("all clear", [fake]), [])
        self.assertIn("the value of held secret #1", review.secret_hits(f"leaked {fake} here", [fake]))
        self.assertEqual(review.secret_hits("_".join(["ghp", "a1" * 18]), []), ["a GitHub token"])
        planted = self.root / "comment.md"
        planted.write_text(f"[automated review] ... {fake}\n")
        clean = self.root / "review.md"
        clean.write_text("[automated review] 0 block(s)\n")
        with mock.patch.dict(os.environ, {"HELD": fake}):
            self.assertEqual(review.main(["scan", "--secret-env", "HELD", str(clean)]), 0)
            self.assertEqual(review.main(["scan", "--secret-env", "HELD", str(clean), str(planted)]), 1)

    def test_a_contributor_s_pr_is_submitted_as_it_is(self):
        hub = self.on_github()
        other = self.agent("b")
        sha = self.commit(other, "g.txt", "theirs\n", "a contribution")
        git(other, "push", "-q", "origin", "HEAD:refs/pull/1/head")
        number = hub.add("feature", "master", "a contribution", "", author="someone", sha=sha)["number"]
        record = mq.submit(self.repo, "a contribution", None, pr=number)
        self.assertEqual((record["task"], record["sha"], record["pr"]["author"]), ("pr-1", sha, "someone"))
        self.land_all()
        self.assertEqual(mq.read(record["id"])["stage"], "approval")
        hub.review(number, "Blakexx", "APPROVED", sha)
        self.land_all()
        done = mq.read(record["id"])
        self.assertEqual(done["state"], "landed", done["reasons"])
        self.assertEqual(git(self.origin, "rev-parse", "refs/pull/1/head"), sha, "a contributor's ref is theirs")

    def test_until_the_review_workflow_is_live_an_unapproved_pr_takes_the_queue_s_review(self):
        hub = self.on_github(review="queue")
        tree = self.agent("a")
        self.commit(tree, "g.txt", "new\n", "add g")
        record = mq.submit(tree, "add g", "T1")
        self.land_all()
        done = mq.read(record["id"])
        self.assertEqual(done["state"], "landed", done["reasons"])
        self.assertIn("review: reviewed with CLAUDE.md, THE CHANGE'S MESSAGES, THE DIFF", done["reasons"])
        self.assertEqual(hub.pulls[record["pr"]["number"]]["state"], "closed")

    def test_the_verdict_is_github_s_at_the_submitted_commit(self):
        bot, blake = "github-actions[bot]", "Blakexx"

        def r(login, state, commit, body=""):
            return {"user": {"login": login}, "state": state, "commit_id": commit, "body": body}

        approval = mq.github.approval
        self.assertEqual(approval("APPROVED", "a", "a", [r(bot, "APPROVED", "a")]).by, bot)
        self.assertEqual(approval("APPROVED", "b", "a", [r(bot, "APPROVED", "b")]).state, "moved")
        self.assertEqual(approval("REVIEW_REQUIRED", "a", "a", [r(bot, "APPROVED", "z")]).state, "pending")
        self.assertEqual(approval(None, "a", "a", []).state, "pending")
        asked = approval("CHANGES_REQUESTED", "a", "a", [r(bot, "APPROVED", "a"), r(blake, "CHANGES_REQUESTED", "a", "no")])
        self.assertEqual((asked.state, asked.by, asked.body), ("changes", blake, "no"))
        blocks = approval("REVIEW_REQUIRED", "a", "a", [r(bot, "COMMENTED", "a", "[automated review] 1 block(s)")])
        self.assertEqual((blocks.state, blocks.by), ("changes", bot))
        self.assertEqual(approval("REVIEW_REQUIRED", "a", "a", [r(bot, "COMMENTED", "a", "a note")]).state, "pending")
        self.assertEqual(mq.github.slug("git@github.com:Blakexx/fsla.git"), "Blakexx/fsla")
        self.assertEqual(mq.github.slug("https://github.com/Blakexx/fsla-bench"), "Blakexx/fsla-bench")
        self.assertIsNone(mq.github.slug("/tmp/origin.git"))

    def test_the_app_s_command_runs_each_pr_call_and_never_the_actions_reads(self):
        calls = []

        def run(argv, **kwargs):
            calls.append(argv)
            return subprocess.CompletedProcess(argv, 0, "{}", "")

        env = {mq.github.IDENTITY_ENV: "/x/app.sh gh {repo}"}
        with mock.patch.object(mq.github.subprocess, "run", run):
            hub = mq.github.Client("Blakexx/fsla-bench", env)
            hub.comment(3, "landed")
            hub.runs("abc")
        self.assertEqual(calls[0][:5], ["/x/app.sh", "gh", "fsla-bench", "api", "-X"])
        self.assertEqual(calls[1][:2], ["gh", "api"])

    def test_the_review_workflow_s_verdict_approves_unless_a_finding_blocks(self):
        from fsla_devtools.merge_queue import review

        warn = {"rule": "R2", "file": "a.py", "line": 3, "severity": "warn", "claim": "c", "evidence": "e"}
        decision, comment, body = review.verdict({"summary": "fine", "findings": [warn]}, "claude-opus-x", "ab" * 20)
        self.assertEqual((decision, body), ("approve", ""))
        self.assertTrue(comment.startswith("[automated review] by claude-opus-x"))
        self.assertIn("**WARN** R2", comment)
        block = dict(warn, severity="block", rule="R1")
        decision, comment, body = review.verdict({"summary": "no", "findings": [warn, block]}, "m", "ab" * 20)
        self.assertEqual(decision, "comment", "the bot never requests changes")
        self.assertIn("**BLOCK** R1", body)
        self.assertNotIn("R2", body)
        tree = self.agent("a")
        self.commit(tree, "g.txt", "new\n", "add g")
        out = self.root / "prompt.md"
        with mock.patch.object(review.Path, "cwd", lambda: tree):
            self.assertEqual(review.main(["prompt", "--name", "r", "--base", "origin/master", "--head", "HEAD",
                                          "--standard", "CLAUDE.md", "--out", str(out)]), 0)
        text = out.read_text()
        self.assertIn("===== CLAUDE.md =====\nR1: no BLOCKME", text)
        self.assertIn("+new", text)

    def second_repository(self, gate: list[str], lane: str | None = None) -> Path:
        origin = self.root / "other.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "master", str(origin)], check=True)
        repo = self.root / "other"
        subprocess.run(["git", "clone", "-q", str(origin), str(repo)], check=True, capture_output=True)
        (repo / "CLAUDE.md").write_text("R1: no BLOCKME\n")
        git(repo, "add", ".")
        git(repo, "commit", "-q", "-m", "init")
        git(repo, "push", "-q", "origin", "HEAD:master")
        git(repo, "remote", "set-head", "origin", "master")
        table = self.root / "state" / "repos.json"
        settings = json.loads(table.read_text())
        settings[str(repo)] = {"worktree": str(self.root / "other-queue-tree"), "gate": gate, "prepare": None,
                               **({"lane": lane} if lane else {})}
        table.write_text(json.dumps(settings))
        return repo

    def test_each_repository_s_lane_lands_beside_the_others(self):
        meet = str(self.root / "meet")

        #: each gate passes only once the other's has started: the two lands run side by side or neither lands
        def waits_for(mine, theirs):
            return ["sh", "-c", f"touch {meet}.{mine}; for i in $(seq 100); do [ -f {meet}.{theirs} ] && exit 0; "
                                "sleep 0.1; done; exit 1"]
        table = self.root / "state" / "repos.json"
        settings = json.loads(table.read_text())
        settings[str(self.repo)]["gate"] = waits_for("a", "b")
        table.write_text(json.dumps(settings))
        other = self.second_repository(waits_for("b", "a"))
        a = self.agent("a")
        self.commit(a, "g.txt", "a\n", "in the first")
        b = self.root / "b"
        git(other, "worktree", "add", "-q", "--detach", str(b), "origin/master")
        self.commit(b, "h.txt", "b\n", "in the second")
        first, second = mq.submit(a, "in the first", "T1"), mq.submit(b, "in the second", "T2")
        self.land_all()
        self.assertEqual([mq.read(first["id"])["state"], mq.read(second["id"])["state"]], ["landed", "landed"])

    def test_a_repository_that_shares_a_lane_waits_for_it(self):
        other = self.second_repository(["true"], lane=str(self.repo))
        self.assertEqual(mq.Settings.of(other).lane, str(self.repo))
        self.assertEqual(mq.Settings.of(self.repo).lane, str(self.repo))

    def test_a_red_ci_run_on_a_landing_is_routed_to_its_task(self):
        hub = self.on_github()
        tree = self.agent("a")
        sha = self.commit(tree, "g.txt", "new\n", "add g")
        record = mq.submit(tree, "add g", "T7")
        number = record["pr"]["number"]
        hub.review(number, "github-actions[bot]", "APPROVED", sha)
        self.land_all()
        done = mq.read(record["id"])
        self.assertEqual(done["ci"], {"state": "pending"})
        head = done["landed"]["head"]
        hub.runs_of[head] = [{"id": 9, "event": "push", "status": "in_progress", "name": "lint", "html_url": "u9"},
                             {"id": 8, "event": "pull_request", "status": "completed", "conclusion": "failure",
                              "name": "review", "html_url": "u8"}]
        self.land_all()
        self.assertEqual(mq.read(record["id"])["ci"]["state"], "pending", "a push run still runs")
        hub.runs_of[head][0].update(status="completed", conclusion="failure")
        hub.jobs_of[9] = [{"name": "cpu", "conclusion": "failure", "html_url": "j1",
                           "steps": [{"name": "setup", "conclusion": "success"}, {"name": "test", "conclusion": "failure"}]}]
        hub.logs[9] = "cpu\ttest\t//tests:cpu                FAILED in 3.0s\nFAIL: test_x (test_m.Case)\n"
        self.land_all()
        ci = mq.read(record["id"])["ci"]
        self.assertEqual((ci["state"], ci["tests"]), ("red", ["//tests:cpu", "test_x (test_m.Case)"]))
        self.assertEqual(ci["jobs"], [{"workflow": "lint", "job": "cpu", "url": "j1", "steps": ["test"]}])
        line = json.loads((self.root / "state" / mq.CI_RED).read_text())
        self.assertEqual((line["task"], line["pr"]["number"], line["landed"]["head"]), ("T7", number, head))
        self.assertIn("CI is red on the landed range", hub.comments[number][-1])
        state = json.loads((self.root / "state" / "status.json").read_text())
        self.assertEqual([r["id"] for r in state["ci_red"]], [record["id"]])

    def test_a_queue_on_other_code_than_the_pin_s_restarts_into_it_between_landings(self):
        from fsla_devtools import services

        with mock.patch.object(services, "pinned", lambda: "a" * 40), \
                mock.patch.object(services, "cached", lambda commit: services.ROOT):
            self.assertFalse(services.stale(), "the pin's own checkout is not stale")
            self.assertEqual(services.checkout(), services.ROOT)
        tree = self.agent("a")
        self.commit(tree, "g.txt", "a\n", "waits for the new queue")
        record = mq.submit(tree, "waits for the new queue", "T1")
        started = []
        with mock.patch.object(services, "pinned", lambda: "b" * 40), \
                mock.patch.object(mq, "ensure_serving", lambda: started.append(1)):
            self.assertEqual(mq.serve(poll=0.01, follow_pin=True), 0)
        self.assertEqual(started, [1], "it started the pin's queue as it left")
        self.assertEqual(mq.read(record["id"])["state"], "waiting", "nothing landed on the stale code")
        with mock.patch.object(services, "pinned", lambda: None):
            self.assertFalse(services.stale())

    def test_nothing_to_land_is_refused_at_submit(self):
        tree = self.agent("a")
        with self.assertRaises(SystemExit):
            mq.submit(tree, "nothing", "T1")


if __name__ == "__main__":
    unittest.main()
