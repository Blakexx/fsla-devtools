"""THE MERGE QUEUE'S GITHUB (Blake, 2026-11-30: "review is decoupled from the merge queue, through real pull requests"):
every submission is a pull request, and the queue lands only an approved one. The queue reads and writes PRs through
`gh api` AS THE AGENTS' GITHUB APP (Blake, 2026-11-30: fsla-agent, so a PR is the App's and Blake can approve it):
`IDENTITY_ENV` names the command that runs one `gh` as the App on a repository (it mints a short-lived token for that
command alone; the queue never reads a key or a token), and where it is unset `gh` runs as the machine's own login. It
opens a submission's PR or finds the open one, reads its reviews for the verdict at the commit submitted (`approval`),
and comments on it -- every comment opening "[merge queue]", never worded as Blake's -- and closes it on landing. The
workflow runs a red CI report reads (`runs`, `jobs`, `failed_log`) are read as the machine's login (the App reads no
Actions).

THE APPROVAL (`approval`) is GitHub's own verdict, the PR's `reviewDecision` at the submitted commit: the repository's
ruleset asks one approval -- github-actions[bot]'s (the review workflow, `.github/workflows/review.yml`) or Blake's --
dismisses a stale one on push, and asks the code owners' (Blake's) review of a PR that touches `.github/` or the
review's prompt (CODEOWNERS), so a PR never approves a rewrite of its own reviewer. Blake's approval overrides the bot's
blocks; it overrides the review only (the gate still runs).
"""
from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
from dataclasses import dataclass

from fsla_devtools.merge_queue.review import COMMENT_MARK

#: the command prefix that runs one `gh` as the agents' App on a repository, `{repo}` its name (`fsla-bench`):
#: `<app.sh> gh {repo}`; unset, the machine's own `gh` login
IDENTITY_ENV = "FSLA_MERGE_QUEUE_GH"

#: the automated reviewer's login: the review workflow's `gh pr review` under the workflow's token
BOT = "github-actions[bot]"
#: what opens every comment the queue posts; the review workflow's review that carries its blocks opens with review.py's
#: own mark, the one its verdict writes
MARK = "[merge queue]"
REVIEW_MARK = COMMENT_MARK
#: the most of a comment's body GitHub takes (65536), less room for the mark
COMMENT_LIMIT = 60_000
_SLUG = re.compile(r"github\.com[:/]+([^/]+/[^/]+?)(?:\.git)?/?$")


def slug(url: str) -> str | None:
    """`owner/name` of a GitHub remote URL (https or ssh), else None."""
    found = _SLUG.search(url.strip())
    return found.group(1) if found else None


class GitHubError(RuntimeError):
    pass


def gh(*args: str, env: dict | None = None, data: dict | None = None, repo: str | None = None) -> object:
    """`gh api` with `args`, its JSON returned (None for an empty body); `data` is the request's JSON body. With `repo`
    (`owner/name`) and `IDENTITY_ENV` set, it runs as the App on that repository."""
    prefix = (env if env is not None else os.environ).get(IDENTITY_ENV)
    argv = [*(shlex.split(prefix.format(repo=repo.split("/")[-1])) if prefix and repo else ["gh"]), "api", *args]
    if data is not None:
        argv += ["--input", "-"]
    run = subprocess.run(argv, input=json.dumps(data) if data is not None else None, capture_output=True, text=True,
                         env=env)
    if run.returncode:
        raise GitHubError(f"gh api {' '.join(args)}: {(run.stderr or run.stdout).strip()[-1000:]}")
    return json.loads(run.stdout) if run.stdout.strip() else None


@dataclass
class Approval:
    """A PR's verdict at one commit: `approved` (by `by`), `changes` (by `by`: the bot's blocks, or a reviewer's request
    for changes, its text in `body`), `moved` (the head is another commit) or `pending`."""

    state: str
    by: str | None = None
    body: str = ""


def approval(decision: str | None, head_now: str, head: str, reviews: list[dict], bot: str = BOT) -> Approval:
    """THE VERDICT IS GITHUB'S (Blake, 2026-11-30: "approval is GitHub's"): the PR's `reviewDecision` under the
    repository's ruleset (one approval, a stale one dismissed on push, the code owners' review where it touches what
    they own) at the head GitHub reports (`head_now`), which must be the submitted commit `head` (GitHub dismisses
    asynchronously, so the commit is compared too). APPROVED there is `approved` (`by`: who approved that commit,
    from `reviews`); CHANGES_REQUESTED is `changes` (the request's author and text); a head that moved past the
    submission is `moved`. Else, the bot's latest review of `head` a "[automated review]" comment carrying blocks (it
    never requests changes) is `changes` with those blocks; else `pending`."""
    if head_now != head:
        return Approval("moved", body=f"the PR's head is {head_now[:12]}, not the submitted {head[:12]}")
    latest: dict[str, dict] = {}
    for review in reviews:
        if review.get("state") in ("APPROVED", "CHANGES_REQUESTED", "COMMENTED", "DISMISSED"):
            latest[(review.get("user") or {}).get("login")] = review
    if decision == "APPROVED":
        by = [login for login, r in latest.items() if r["state"] == "APPROVED" and r.get("commit_id") == head]
        return Approval("approved", ", ".join(sorted(by)) or "GitHub")
    if decision == "CHANGES_REQUESTED":
        asked = [(login, r) for login, r in latest.items() if r["state"] == "CHANGES_REQUESTED"]
        login, review = asked[-1] if asked else ("a reviewer", {})
        return Approval("changes", login, review.get("body") or "")
    own = latest.get(bot)
    if own and own["state"] == "COMMENTED" and own.get("commit_id") == head and \
            (own.get("body") or "").startswith(REVIEW_MARK):
        return Approval("changes", bot, own["body"])
    return Approval("pending")


class Client:
    """One repository's PRs, through `gh api`."""

    def __init__(self, repo: str, env: dict | None = None):
        self.repo, self.env = repo, env

    def _api(self, *args: str, data: dict | None = None) -> object:
        """As the App (`IDENTITY_ENV`)."""
        return gh(*args, env=self.env, data=data, repo=self.repo)

    def pull(self, number: int) -> dict:
        return self._api(f"repos/{self.repo}/pulls/{number}")

    def open_pull(self, branch: str) -> dict | None:
        """The open PR whose head is this repository's `branch`, else None."""
        owner = self.repo.split("/")[0]
        found = self._api(f"repos/{self.repo}/pulls?state=open&head={owner}:{branch}")
        return found[0] if found else None

    def open_pulls(self, prefix: str) -> list[dict]:
        """The open PRs whose head is a branch of this repository starting with `prefix`."""
        rows = self._api("--paginate", f"repos/{self.repo}/pulls?state=open&per_page=100")
        return [p for p in rows or [] if p["head"]["ref"].startswith(prefix)
                and (p["head"].get("repo") or {}).get("full_name") == self.repo]

    def create(self, branch: str, base: str, title: str, body: str) -> dict:
        return self._api("-X", "POST", f"repos/{self.repo}/pulls",
                         data={"head": branch, "base": base, "title": title, "body": body})

    def edit(self, number: int, **fields: str) -> dict:
        return self._api("-X", "PATCH", f"repos/{self.repo}/pulls/{number}", data=fields)

    def reviews(self, number: int) -> list[dict]:
        return self._api("--paginate", f"repos/{self.repo}/pulls/{number}/reviews?per_page=100") or []

    def decision(self, number: int) -> tuple[str | None, str]:
        """GitHub's `reviewDecision` of the PR and the head commit it reports (GraphQL)."""
        owner, name = self.repo.split("/")
        found = self._api("graphql", "-f", "query=query($o: String!, $n: String!, $p: Int!) { repository(owner: $o, "
                          "name: $n) { pullRequest(number: $p) { reviewDecision headRefOid } } }",
                          "-F", f"o={owner}", "-F", f"n={name}", "-F", f"p={number}")
        pull = found["data"]["repository"]["pullRequest"]
        return pull["reviewDecision"], pull["headRefOid"]

    def comment(self, number: int, text: str) -> None:
        body = text if text.startswith(MARK) else f"{MARK} {text}"
        if len(body) > COMMENT_LIMIT:
            body = body[:COMMENT_LIMIT] + "\n\n[... cut: the rest is in the queue's record]"
        self._api("-X", "POST", f"repos/{self.repo}/issues/{number}/comments", data={"body": body})

    def close(self, number: int) -> None:
        self.edit(number, state="closed")

    def runs(self, sha: str) -> list[dict]:
        """The workflow runs on commit `sha` (as the machine's login)."""
        found = gh(f"repos/{self.repo}/actions/runs?head_sha={sha}&per_page=50", env=self.env) or {}
        return found.get("workflow_runs", [])

    def jobs(self, run: int) -> list[dict]:
        return (gh(f"repos/{self.repo}/actions/runs/{run}/jobs?per_page=100", env=self.env) or {}).get("jobs", [])

    def failed_log(self, run: int) -> str:
        """The failed steps' log of run `run` (`gh run view --log-failed`), or empty where it cannot be read."""
        env = {k: v for k, v in (self.env if self.env is not None else os.environ).items() if k != IDENTITY_ENV}
        done = subprocess.run(["gh", "run", "view", str(run), "-R", self.repo, "--log-failed"], capture_output=True,
                              text=True, env=env)
        return done.stdout if done.returncode == 0 else ""


def client(repo: str, env: dict | None = None) -> Client:
    """The client the queue uses for `repo` (a test replaces it)."""
    return Client(repo, env)
