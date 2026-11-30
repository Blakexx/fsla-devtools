"""THE MERGE QUEUE'S GITHUB (Blake, 2026-11-30: "review is decoupled from the merge queue, through real pull requests"):
every submission is a pull request, and the queue lands only an approved one. The queue reads and writes PRs through
`gh api` AS THE AGENTS' GITHUB APP (Blake, 2026-11-30: fsla-agent, so a PR is the App's and Blake can approve it):
`IDENTITY_ENV` names the command that runs one `gh` as the App on a repository (it mints a short-lived token for that
command alone; the queue never reads a key or a token), and where it is unset `gh` runs as the machine's own login. It
opens a submission's PR or finds the open one, reads its reviews for the verdict at the commit submitted (`approval`),
and comments on it -- every comment opening "[merge queue]", never worded as Blake's -- and closes it on landing. The
workflow runs a red CI report reads (`runs`, `jobs`, `failed_log`) are read as the machine's login (the App reads no
Actions).

THE APPROVAL (`approval`): a PR is approved at a commit by github-actions[bot]'s review (the repository's review
workflow, `.github/workflows/review.yml`) or by Blake's (`APPROVERS`), each holding for the head commit it approved
only. Blake's approval overrides the bot's verdict, passed or not; it overrides the review only (the gate still runs).
"""
from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
from dataclasses import dataclass

#: the command prefix that runs one `gh` as the agents' App on a repository, `{repo}` its name (`fsla-bench`):
#: `<app.sh> gh {repo}`; unset, the machine's own `gh` login
IDENTITY_ENV = "FSLA_MERGE_QUEUE_GH"

#: the automated reviewer's login: the review workflow's `gh pr review` under the workflow's token
BOT = "github-actions[bot]"
#: whose approval overrides the bot's verdict
APPROVERS = ("Blakexx",)
#: what opens every comment the queue posts
MARK = "[merge queue]"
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
    """A PR's verdict at one commit: `approved` (by `by`), `changes` (the bot's blocks in `body`) or `pending`."""

    state: str
    by: str | None = None
    body: str = ""


def approval(reviews: list[dict], head: str, approvers: tuple = APPROVERS, bot: str = BOT) -> Approval:
    """The verdict at `head` from a PR's reviews (oldest first, as GitHub lists them): each reviewer's latest review
    that decides (approve or request changes; a dismissal clears it), counted only where it reviewed `head`. Blake's
    approval at `head` is the verdict whatever the bot said; else his request for changes there; else the bot's."""
    latest: dict[str, dict] = {}
    for review in reviews:
        login, state = (review.get("user") or {}).get("login"), review.get("state")
        if state in ("APPROVED", "CHANGES_REQUESTED"):
            latest[login] = review
        elif state == "DISMISSED":
            latest.pop(login, None)
    at = {login: r for login, r in latest.items() if r.get("commit_id") == head}
    for login in approvers:
        if login in at and at[login]["state"] == "APPROVED":
            return Approval("approved", login)
    for login in approvers:
        if login in at:
            return Approval("changes", login, at[login].get("body") or "")
    if bot in at:
        review = at[bot]
        return Approval("approved", bot) if review["state"] == "APPROVED" else \
            Approval("changes", bot, review.get("body") or "")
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
