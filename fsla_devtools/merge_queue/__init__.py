"""THE MERGE QUEUE (Blake, 2026-11-30): every commit reaches a repository's default branch through one local queue, and
only the queue pushes there. An agent commits freely on its own worktree and submits its HEAD with a one-line summary
(`submit`). EVERY SUBMISSION IS A PULL REQUEST (Blake, 2026-11-30: "review is decoupled from the merge queue, through
real pull requests"): `submit` pushes the HEAD to the queue's branch of its task on the repository's GitHub remote
(`queue/<task>`, a plain push, never forced: a rebased HEAD takes a fresh branch, `queue/<task>-<n>`, and its PR
supersedes the old one) and opens its PR (the summary its title, the task in its body), or takes an open PR as it is
(`submit --pr N`, a contributor's). The queue lands only a PR GitHub's own verdict approves at the submitted commit
(`github.approval`: the PR's `reviewDecision` under the repository's ruleset -- the review workflow's approval as
github-actions[bot]; Blake, whose own identity every PR is, overrides its blocks and lands a PR that touches its
reviewer, `.github/` or the review's prompt, by his admin bypass); the review workflow's blocks (a comment review) or a
request for changes reject the submission with their text, and the verdict is read again right before the push
(`recheck`: a request for changes after the bot's approval stops the landing). Until a repository's review workflow is
live (its `repos.json` entry's `review` is `"queue"`, the default), a PR not yet approved takes the queue's own review
(2 below) in place of the approval. THE LANES (Blake, 2026-11-30): one serial lane a repository, the lanes
side by side -- a repository's approved submissions land one at a time, oldest first, while another repository's land
beside them (a repository whose gate reads another's queue worktree shares that one's lane: its `repos.json` entry's
`lane`). For each:

1. REBASES it onto the remote's current default branch in a worktree the queue owns (`Settings.worktree`, locked so no
   sweep takes it; never an agent's) -- a real conflict rejects it, naming the conflicted files;
2. REVIEWS the whole rebased range against that branch once, by the queue's own reviewer against the repository's
   own standards (`fsla_devtools.merge_queue.review`: one prompt, each repository's rules) -- a `block` finding
   rejects it with the findings;
3. GATES it (`GATE`: `bazel test //...` less every target that needs a device, in the queue's worktree, through the
   front door and so the router) -- a failure rejects it with the gate's log;
4. FAST-FORWARDS the remote's default branch to it (`git push <remote> HEAD:<default>` with `PUSH_ENV` set, the one
   push a repository's pre-push hook lets through to its default branch, by the queue's own deploy key where its
   `repos.json` entry names one); a remote that moved meanwhile takes it from 1.

RED CI ROUTED TO ITS TASK (Blake, 2026-11-30): each landing records its task and PR (number, author) with its range,
and the queue reads the CI runs on the landed head (`watch_ci`, every `CI_POLL_SECS` for `CI_SECS`); a red one is the
landing's `ci` (the failing jobs and steps, the failing tests its log names, the links), a line of `ci-red.jsonl` (the
coordinator's loop reads it, to make the fix a task) and of `status.json`'s `ci_red`, and a "[merge queue]" comment on
the PR.

Each verdict -- landed with its range, or rejected with its reasons and the log -- is a "[merge queue]" comment on its PR
(closed, and the queue's branch deleted, on landing; left open for the fix on a rejection), the submission's record in the
queue's directory (`state_dir`), one line of the queue's log (`log.jsonl`), and the queue's state as JSON
(`status.json`: the submission each lane is on, the waiting ones, the recent verdicts, the red CI), which the agent
reads (`status`, `reasons`, `submit --wait`) and a console reads.

The queue is a process started on demand (`serve`, by the first `submit` that finds none), one a machine (its
`daemon.lock`), that exits after `IDLE_SECS` with nothing waiting. It runs the machine's pinned fsla-devtools
(`fsla_devtools.services`: the machine config's one pin, a cached checkout, never a worktree): it starts from the pin's
checkout, and a queue running other code than the pin's restarts into it between landings (no lane busy, so never
mid-push). Standard library only.

    python3 -m fsla_devtools.merge_queue submit "the one-line summary" --task T173 [--wait]
    python3 -m fsla_devtools.merge_queue submit "the one-line summary" --pr 12 [--task T173] [--wait]
    python3 -m fsla_devtools.merge_queue status [ID] [--json]
    python3 -m fsla_devtools.merge_queue reasons ID
"""
from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

from fsla_devtools.merge_queue import github
from fsla_devtools.merge_queue import review as reviewer

#: the queue's directory: its submissions, its log, its state, its lock
STATE_ENV = "FSLA_MERGE_QUEUE_DIR"
DEFAULT_STATE = Path.home() / ".local" / "state" / "fsla-merge-queue"
#: set on the queue's own push: each repository's pre-push hook refuses a push to its default branch without it
PUSH_ENV = "FSLA_MERGE_QUEUE"
#: THE LANDING GATE (Blake, 2026-11-30): the whole graph less what needs a device -- every target of the repository
#: built and every test run (`//...`) where the CPU workers serve its needs, run in the queue's worktree through its
#: front door: no need set is served (`platforms:served` empty), so a target that declares a device need is
#: incompatible and skipped (it runs in a GPU session), and an unaffected target is a cache hit in the router's tiers
#: THE QUEUE'S BAZEL SERVERS KEEP LESS (Blake, 2026-11-30): a queue worktree's server exits after 5 idle minutes (an
#: agent's keeps the machine's `host.server_idle_secs`), every command the queue runs there naming it, so none restarts
#: the server for another startup option; and the gate keeps no analysis state after it (`--nokeep_state_after_build`:
#: a lane's next gate analyses again, its actions still cache hits)
STARTUP = ["--max_idle_secs=300"]
GATE = ["bazel", *STARTUP, "test", "--nokeep_state_after_build", "--noshow_progress", "--test_output=errors",
        "--lockfile_mode=error", "--keep_going", "--@fsla_devtools//platforms:served=", "--", "//..."]


def gate_command(extra: list[str] = (), startup: list[str] = (), verb: str = "test") -> list[str]:
    """`GATE` with the bazel options `extra` before its `--` and the startup options `startup` first: the one entry of
    the landing gate, which the queue's repositories and each repository's CI (`.github/actions/gate`, `merge_queue
    gate`) run. `verb="build"` is the same target set built and not tested (the nightly reproducibility build)."""
    command = [*GATE[:-2], *extra, *GATE[-2:]]
    if verb == "build":
        command.remove("--test_output=errors")
    command[len(STARTUP) + 1:len(STARTUP) + 2] = [verb]
    command[1:1] = startup
    return command


#: the checkout's venv where the repository has one (fsla's): remade when the module's pins change
DEV_ENV = ["bazel", *STARTUP, "run", "--noshow_progress", "//:dev_env"]
#: how long the queue waits with nothing waiting before it exits, and how often it looks
IDLE_SECS = 1800
POLL_SECS = 3
#: a remote that moves between the rebase and the push takes the submission from the rebase again, this many times
ATTEMPTS = 3
#: the verdicts `status.json` carries
RECENT = 30
TERMINAL = ("landed", "rejected", "superseded")
#: the queue's branch of a task on the GitHub remote, and the most fresh branches a task's rebased HEADs take
BRANCH = "queue/{task}"
BRANCHES = 20
#: how often a waiting PR's reviews are read, and how long one waits for its approval before it is rejected
APPROVAL_POLL_SECS = 60
APPROVAL_SECS = 6 * 3600
#: how often a landing's CI runs are read, how long after its landing they are watched, and how long a landing with no
#: push run waits before it is taken to have no CI
CI_POLL_SECS = 300
CI_SECS = 4 * 3600
CI_NONE_SECS = 1800
#: the red CI lines the coordinator's loop reads, one a red landing
CI_RED = "ci-red.jsonl"
#: a failing test in a failed step's log: Bazel's summary line, or unittest's/pytest's
_FAILED_TEST = re.compile(r"(//[^\s]+)\s+(?:\(cached\) )?(?:FAILED|TIMEOUT)\b|^(?:FAIL|ERROR): (\S+ \(\S+\))|"
                          r"^FAILED (\S+::\S+)", re.M)
#: the gate log's lines a rejection quotes: everything but Bazel's progress chatter, its last lines
_CHATTER = re.compile(r"^(INFO: |DEBUG: |rules_python:|Loading|Analyzing|Target |  bazel-bin|Computing main repo mapping)")
QUOTED_LINES = 60


def state_dir() -> Path:
    path = Path(os.environ.get(STATE_ENV) or DEFAULT_STATE)
    (path / "submissions").mkdir(parents=True, exist_ok=True)
    (path / "logs").mkdir(exist_ok=True)
    return path


def _utc() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


#: what never reaches a command the queue runs in another checkout: git's own variables (a hook's GIT_INDEX_FILE,
#: GIT_DIR) and the queue's own Python path (its devtools checkout, which a checkout's venv step would take for the pin)
LOCAL = ("PYTHONPATH", "PYTHONHOME", PUSH_ENV)


def clean_env(**extra: str) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_") and k not in LOCAL}
    env.update(extra)
    return env


def git(cwd: Path, *args: str, check: bool = True, env: dict | None = None) -> subprocess.CompletedProcess:
    run = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, env=env or clean_env())
    if check and run.returncode:
        raise subprocess.CalledProcessError(run.returncode, run.args, run.stdout, run.stderr)
    return run


def out(cwd: Path, *args: str) -> str:
    return git(cwd, *args).stdout.strip()


def main_checkout(path: Path) -> Path:
    """The main checkout of the repository `path` is a checkout of (its common dir's parent)."""
    common = Path(out(path, "rev-parse", "--path-format=absolute", "--git-common-dir"))
    return common.parent if common.name == ".git" else common


def default_branch(repo: Path) -> str:
    """The remote's default branch (`origin/HEAD`), else master."""
    head = git(repo, "symbolic-ref", "--short", "refs/remotes/origin/HEAD", check=False).stdout.strip()
    return head.split("/", 1)[1] if head.startswith("origin/") else "master"


@dataclass
class Settings:
    """How the queue lands one repository: its worktree, its gate, its venv step, its push. `repos.json` in the queue's
    directory names a repository's by its main checkout's path; a repository it does not name takes the defaults -- the
    worktree `<worktrees>/queue-<name>` beside the checkout, the gate `GATE`, the venv step where its root BUILD holds
    `dev_env`, the push to `origin`. A `push` entry (`{"url": ..., "key": ...}`) is the queue's own identity on the
    remote: the push goes to that URL over ssh with that key alone (a deploy key the branch's ruleset lets through),
    and no one but the queue reads the key."""

    worktree: Path
    gate: list[str] = field(default_factory=lambda: list(GATE))
    prepare: list[str] | None = None
    push_url: str | None = None
    push_key: str | None = None
    standards: list | None = None
    model: str = reviewer.MODEL
    #: the repository on GitHub (`owner/name`): its submissions are PRs there; None, a submission is its ref alone
    github: str | None = None
    #: the lane it lands in: its own (its main checkout's path) unless it names another repository's, whose queue
    #: worktree its gate reads
    lane: str | None = None
    #: who reviews a PR not yet approved: `"queue"`, the queue's own reviewer (until the repository's review workflow
    #: is live); `"pr"`, no one -- the queue waits for the approval
    review: str = "queue"

    @classmethod
    def of(cls, repo: Path) -> Settings:
        table = state_dir() / "repos.json"
        named = json.loads(table.read_text()).get(str(repo), {}) if table.is_file() else {}
        base = repo.parent / "worktrees" if (repo.parent / "worktrees").is_dir() else repo.parent
        worktree = Path(named.get("worktree") or base / f"queue-{repo.name}").expanduser()
        pushed = named.get("push") or {}
        hub = named["github"] if "github" in named else github.slug(
            git(repo, "remote", "get-url", "origin", check=False).stdout)
        if named.get("review", "queue") not in ("queue", "pr"):
            raise SystemExit(f"merge queue: {table}: {repo}'s review is \"queue\" or \"pr\", not {named['review']!r}")
        return cls(worktree=worktree, gate=named.get("gate", list(GATE)), prepare=named.get("prepare", "default"),
                   push_url=pushed.get("url"), push_key=pushed.get("key"), standards=named.get("standards"),
                   model=named.get("model", reviewer.MODEL), github=hub, review=named.get("review", "queue"),
                   lane=named.get("lane") or str(repo))


# -- the records ------------------------------------------------------------------------------------------------------


@contextlib.contextmanager
def _locked(name: str, *, block: bool = True) -> Iterator[bool]:
    with open(state_dir() / name, "a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | (0 if block else fcntl.LOCK_NB))
        except BlockingIOError:
            yield False
            return
        yield True


def _path(sid: str) -> Path:
    return state_dir() / "submissions" / f"{sid}.json"


def read(sid: str) -> dict:
    path = _path(sid)
    if not path.is_file():
        raise SystemExit(f"merge queue: no submission {sid}")
    return json.loads(path.read_text())


#: the lanes' threads write records, the state and the log under this one lock
_WRITING = threading.RLock()


def write(record: dict) -> None:
    with _WRITING:
        path = _path(record["id"])
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(record, indent=1))
        tmp.replace(path)
        publish()


def records() -> list[dict]:
    rows = []
    for path in (state_dir() / "submissions").glob("*.json"):
        with contextlib.suppress(OSError, ValueError):
            rows.append(json.loads(path.read_text()))
    return sorted(rows, key=lambda r: (r["submitted"], r.get("seq", 0), r["id"]))


def status() -> dict:
    """The queue's state: whether it runs, the submissions its lanes are on (each with its stage), the waiting ones in
    order, the recent verdicts newest first and the landings whose CI is red."""
    rows = records()
    done = sorted((r for r in rows if r["state"] in TERMINAL), key=lambda r: r.get("finished") or "", reverse=True)
    with _locked("daemon.lock", block=False) as free:
        running = not free
    current = [r for r in rows if r["state"] == "running"]
    red = [{"id": r["id"], "repo": r["repo"], "task": r["task"], "pr": r.get("pr"), "landed": r["landed"], **r["ci"]}
           for r in done if (r.get("ci") or {}).get("state") == "red"]
    return {"utc": _utc(), "serving": running, "running": current,
            "waiting": [r for r in rows if r["state"] == "waiting"], "recent": done[:RECENT], "ci_red": red[:RECENT]}


def publish() -> None:
    """`status.json`, the queue's state as the ledger console's queue tab reads it."""
    with _WRITING:
        path = state_dir() / "status.json"
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(status(), indent=1))
        tmp.replace(path)


def _log(record: dict) -> None:
    with _WRITING, open(state_dir() / "log.jsonl", "a") as log:
        log.write(json.dumps({k: record.get(k) for k in ("id", "finished", "state", "repo", "task", "pr", "summary",
                                                          "sha", "landed", "reasons")}) + "\n")


# -- submitting --------------------------------------------------------------------------------------------------------


def _branch_push(where: Path, sha: str, task: str) -> str:
    """`sha` pushed from the checkout at `where` to the queue's branch of `task` on origin -- a plain push, never forced:
    where the branch holds what `sha` does not (a rebased HEAD), the next fresh branch (`queue/<task>-<n>`) takes it --
    the branch returned."""
    for n in range(1, BRANCHES + 1):
        name = BRANCH.format(task=task) + (f"-{n}" if n > 1 else "")
        run = git(where, "push", "-q", "origin", f"{sha}:refs/heads/{name}", check=False)
        if run.returncode == 0:
            return name
        if not re.search(r"non-fast-forward|fetch first|\[rejected\]", run.stderr):
            raise SystemExit(f"merge queue: the push of {sha[:12]} to origin {name} failed:\n{run.stderr.strip()}")
    raise SystemExit(f"merge queue: every one of {task}'s {BRANCHES} queue branches holds another history")


def _task_branch(task: str, name: str) -> bool:
    return re.fullmatch(re.escape(BRANCH.format(task=task)) + r"(-[0-9]+)?", name) is not None


def _open_pr(where: Path, hub: github.Client, sha: str, task: str, summary: str, branch: str) -> dict:
    """The PR of `task`'s submission of `sha`: its HEAD pushed to the task's queue branch and that branch's open PR,
    opened where there is none (the summary its title, the task in its body) and retitled where there is; a task's
    other open PRs (an older branch's) closed as superseded by it."""
    name = _branch_push(where, sha, task)
    body = (f"Task: {task}\n\n{github.MARK} submitted by the merge queue's `submit` from the queue branch `{name}`; the merge "
            "queue lands it once GitHub approves it (the review workflow's approval), then closes it.")
    pull = hub.open_pull(name)
    if pull is None:
        pull = hub.create(name, branch, summary, body)
    elif pull["title"] != summary:
        pull = hub.edit(pull["number"], title=summary)
    for other in hub.open_pulls(BRANCH.format(task=task)):
        if other["number"] != pull["number"] and _task_branch(task, other["head"]["ref"]):
            hub.comment(other["number"], f"superseded by #{pull['number']} ({task}'s HEAD was rebased)")
            hub.close(other["number"])
    return pull


def submit(where: Path, summary: str, task: str | None, rev: str = "HEAD", pr: int | None = None) -> dict:
    """`rev` of the checkout at `where` submitted with its summary (or, `pr`, that open PR's head as it is): kept by
    `refs/dev/<task>` and, where the repository is on GitHub, its PR opened or found; waiting in order. An earlier
    waiting submission of the same task to the same repository is superseded by it."""
    task = task or (f"pr-{pr}" if pr is not None else None)
    if not task or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", task):
        raise SystemExit(f"merge queue: a task is a name ([A-Za-z0-9._-]), not {task!r}")
    summary = " ".join(summary.split())
    if not summary:
        raise SystemExit("merge queue: a submission carries a one-line summary")
    repo = main_checkout(where)
    branch = default_branch(repo)
    settings = Settings.of(repo)
    hub = github.client(settings.github, clean_env()) if settings.github else None
    if pr is not None and hub is None:
        raise SystemExit(f"merge queue: {repo} is on no GitHub remote: a PR cannot be submitted there")
    if pr is not None:
        pull = hub.pull(pr)
        if pull["state"] != "open" or pull["base"]["ref"] != branch:
            raise SystemExit(f"merge queue: PR #{pr} is {pull['state']} against {pull['base']['ref']}, not open "
                             f"against {branch}")
        sha = pull["head"]["sha"]
        git(repo, "fetch", "-q", "origin", f"refs/pull/{pr}/head")
    else:
        sha = out(where, "rev-parse", "--verify", f"{rev}^{{commit}}")
    git(repo, "fetch", "-q", "origin", branch)
    if git(repo, "merge-base", "--is-ancestor", sha, f"origin/{branch}", check=False).returncode == 0:
        raise SystemExit(f"merge queue: {sha[:12]} is already on origin/{branch}: nothing to land")
    git(repo, "update-ref", f"refs/dev/{task}", sha)
    if hub is not None and pr is None:
        pull = _open_pr(where, hub, sha, task, summary, branch)
    record = {"id": f"{time.strftime('%Y%m%d-%H%M%S', time.gmtime())}-{task}-{sha[:8]}", "repo": str(repo),
              "branch": branch, "task": task, "sha": sha, "summary": summary, "submitted": _utc(), "seq": time.time_ns(),
              "state": "waiting",
              "pr": None if hub is None else {"repo": settings.github, "number": pull["number"], "url": pull["html_url"],
                                              "author": pull["user"]["login"], "branch": pull["head"]["ref"],
                                              "queue_branch": pr is None},
              "approval": None,
              "stage": None, "finished": None, "landed": None, "reasons": [], "log": None}
    with _locked("state.lock"):
        for other in records():
            if other["state"] == "waiting" and other["repo"] == record["repo"] and other["task"] == task:
                other.update(state="superseded", finished=_utc(), reasons=[f"superseded by {record['id']}"])
                write(other)
                _log(other)
        write(record)
    return record


# -- landing -----------------------------------------------------------------------------------------------------------


class Rejected(Exception):
    def __init__(self, stage: str, *reasons: str):
        super().__init__(stage)
        self.stage, self.reasons = stage, list(reasons)


class Moved(Exception):
    """The remote's default branch moved between the rebase and the push."""


def _run(argv: list[str], cwd: Path, log: Path, env: dict | None = None) -> subprocess.CompletedProcess:
    with open(log, "a") as sink:
        sink.write(f"\n$ {' '.join(argv)}   (in {cwd}, {_utc()})\n")
        sink.flush()
        run = subprocess.run(argv, cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                             env=env or clean_env())
        sink.write(run.stdout + run.stderr)
    return run


def _quoted(text: str) -> str:
    lines = [line for line in text.splitlines() if line.strip() and not _CHATTER.match(line)]
    return "\n".join(lines[-QUOTED_LINES:])


def ensure_worktree(repo: Path, settings: Settings) -> Path:
    """The queue's worktree of `repo`, made (detached at the remote's default branch) and locked where it is missing."""
    tree = settings.worktree
    if not (tree / ".git").exists():
        branch = default_branch(repo)
        git(repo, "worktree", "add", "--detach", str(tree), f"origin/{branch}")
        git(repo, "worktree", "lock", "--reason", "the merge queue's own worktree", str(tree))
    return tree


def rebase(tree: Path, sha: str, base: str, log: Path) -> str:
    """`sha` rebased onto `base` in the queue's worktree, the new head returned; a conflict rejects, naming its files.
    No hook runs: the rebase's commits are the submitter's, gated after."""
    git(tree, "rebase", "--abort", check=False)
    git(tree, "reset", "-q", "--hard")
    git(tree, "clean", "-q", "-fd")
    git(tree, "checkout", "-q", "--detach", sha)
    run = _run(["git", "-c", "core.hooksPath=/dev/null", "rebase", "--no-autosquash", base], tree, log,
               clean_env(GIT_EDITOR="true"))
    if run.returncode:
        conflicted = git(tree, "diff", "--name-only", "--diff-filter=U", check=False).stdout.split()
        git(tree, "rebase", "--abort", check=False)
        raise Rejected("rebase", f"the rebase onto {base[:12]} conflicts in: {', '.join(conflicted) or '(see log)'}",
                       _quoted(run.stdout + run.stderr))
    return out(tree, "rev-parse", "HEAD")


def prepare(tree: Path, settings: Settings, log: Path) -> None:
    """The worktree's venv remade where the repository has one and the module's pins changed since it was last made."""
    step = settings.prepare
    if step == "default":
        build = tree / "BUILD.bazel"
        step = DEV_ENV if build.is_file() and 'name = "dev_env"' in build.read_text() else None
    if not step:
        return
    pins = "".join((tree / name).read_text() for name in ("MODULE.bazel", "MODULE.bazel.lock") if (tree / name).is_file())
    stamp = Path(out(tree, "rev-parse", "--absolute-git-dir")) / "merge-queue-prepared"
    key = hashlib.sha256(pins.encode()).hexdigest()
    if stamp.is_file() and stamp.read_text() == key:
        return
    run = _run(step, tree, log)
    if run.returncode:
        raise Rejected("prepare", f"the worktree's venv step `{' '.join(step)}` failed", _quoted(run.stdout + run.stderr))
    stamp.write_text(key)


def review_range(tree: Path, repo: Path, base: str, head: str, log: Path, settings: Settings) -> list[str]:
    """The range `base..head` reviewed once by the queue's reviewer (`fsla_devtools.merge_queue.review`) against the
    repository's own standards; a block rejects with the findings, the summary and the warnings returned."""
    report = reviewer.review(tree, repo.name, base, head, state_dir() / "reviews", settings.standards,
                             settings.model, clean_env())
    if report is None:
        return ["not reviewed: the range's diff is empty"]
    with open(log, "a") as sink:
        sink.write(f"\n$ review {base[:12]}..{head[:12]} ({report['model']}, {report['seconds']} s, "
                   f"${report.get('cost_usd') or 0:.2f}, standards {report.get('standards')})\n"
                   f"{json.dumps(report, indent=1)}\n")
    if not report.get("ok"):
        raise Rejected("review", f"the review did not run: {report.get('error') or report.get('summary')}")
    findings = [f"{f['severity'].upper()} {f['rule']} -- {f['file']}:{f['line']}: {f['claim']}\n"
                f"    evidence: {f['evidence']}" for f in report.get("findings", [])]
    blocks = [line for line in findings if line.startswith("BLOCK")]
    if blocks:
        raise Rejected("review", f"the review blocks ({report.get('summary', '')})", *blocks)
    return [f"review: {report.get('summary', '')}", *findings]


def gate(tree: Path, settings: Settings, log: Path, task: str) -> None:
    run = _run(settings.gate, tree, log, clean_env(FSLA_TASK=task))
    if run.returncode:
        raise Rejected("gate", f"the gate failed (exit {run.returncode}): `{' '.join(settings.gate)}`",
                       _quoted(run.stdout + run.stderr))


def push(tree: Path, branch: str, head: str, log: Path, settings: Settings) -> None:
    """The remote's default branch fast-forwarded to `head` (never forced), by the queue's own key where it has one; a
    remote that moved is `Moved`."""
    env = clean_env(**{PUSH_ENV: "1"})
    if settings.push_key:
        env["GIT_SSH_COMMAND"] = (f"ssh -i {settings.push_key} -o IdentitiesOnly=yes -o IdentityAgent=none "
                                  "-o StrictHostKeyChecking=accept-new")
    run = _run(["git", "push", settings.push_url or "origin", f"{head}:refs/heads/{branch}"], tree, log, env)
    if run.returncode:
        git(tree, "fetch", "-q", "origin", branch, check=False)
        moved = git(tree, "merge-base", "--is-ancestor", f"origin/{branch}", head, check=False).returncode != 0
        if moved:
            raise Moved()
        raise Rejected("push", "the push was refused", _quoted(run.stdout + run.stderr))


def land(record: dict) -> dict:
    """One submission through the queue, its verdict recorded and returned."""
    repo, task = Path(record["repo"]), record["task"]
    log = state_dir() / "logs" / f"{record['id']}.log"
    record.update(state="running", log=str(log), started=_utc())
    write(record)

    timing, began = record.setdefault("seconds", {}), [time.time()]

    def stage(name: str | None) -> None:
        """The submission's stage, and the seconds each stage took (`seconds`: rebase, review, gate, push); None ends
        the last."""
        now = time.time()
        if record.get("stage"):
            timing[record["stage"]] = round(timing.get(record["stage"], 0) + now - began[0], 1)
        began[0] = now
        record["stage"] = name
        if name:
            write(record)

    try:
        settings = Settings.of(repo)
        tree = ensure_worktree(repo, settings)
        branch = record["branch"]
        for _ in range(ATTEMPTS):
            stage("rebase")
            git(tree, "fetch", "-q", "origin", branch)
            base = out(tree, "rev-parse", f"origin/{branch}")
            if git(tree, "merge-base", "--is-ancestor", record["sha"], base, check=False).returncode == 0:
                raise Rejected("rebase", f"{record['sha'][:12]} is already on origin/{branch}: nothing to land")
            head = rebase(tree, record["sha"], base, log)
            prepare(tree, settings, log)
            approved = record.get("approval")
            if approved:
                notes = [f"approved by {approved['by']} at {approved['commit'][:12]} (PR #{record['pr']['number']})"]
            else:
                stage("review")
                notes = review_range(tree, repo, base, head, log, settings)
            stage("gate")
            gate(tree, settings, log, task)
            recheck(record)
            stage("push")
            try:
                push(tree, branch, head, log, settings)
            except Moved:
                continue
            commits = out(tree, "rev-list", "--reverse", f"{base}..{head}").split()
            stage(None)
            record.update(state="landed", stage=None, landed={"base": base, "head": head, "commits": commits}, reasons=notes,
                          ci={"state": "pending"} if (record.get("pr") or {}).get("repo") or settings.github else None)
            break
        else:
            raise Rejected("push", f"origin/{branch} moved under each of {ATTEMPTS} attempts")
    except Rejected as rejection:
        stage(None)
        record.update(state="rejected", stage=rejection.stage, reasons=rejection.reasons)
    except Exception as error:  # noqa: BLE001 -- a fault of the queue's own rejects the one submission, named
        record.update(state="rejected", reasons=[f"the queue faulted: {type(error).__name__}: {error}",
                                                 _quoted(getattr(error, "stderr", "") or "")])
    record["finished"] = _utc()
    report(record)
    write(record)
    _log(record)
    return record


def report(record: dict) -> None:
    """The verdict on the submission's PR: a "[merge queue]" comment naming the landed range (the PR then closed and the
    queue's branch deleted) or the rejection's reasons (the PR left open for the fix). GitHub's refusal of any of it
    is a note in the record, never another verdict."""
    pr = record.get("pr")
    if not pr:
        return
    hub = github.client(pr["repo"], clean_env())
    try:
        if record["state"] == "landed":
            landed = record["landed"]
            hub.comment(pr["number"], f"landed {landed['base'][:12]}..{landed['head'][:12]} on {record['branch']} "
                                      f"({record['id']}):\n\n" + "\n".join(f"- {c}" for c in landed["commits"]))
            hub.close(pr["number"])
            if pr.get("queue_branch"):
                git(Path(record["repo"]), "push", "-q", "origin", f":refs/heads/{pr['branch']}", check=False)
        else:
            reasons = "\n".join(record.get("reasons") or [])
            hub.comment(pr["number"], f"rejected at {record.get('stage') or 'the queue'} ({record['id']}): "
                                      f"\n\n```\n{reasons}\n```")
    except github.GitHubError as error:
        record.setdefault("notes", []).append(f"the PR was not told: {error}")


def watch_ci(record: dict) -> None:
    """The CI runs GitHub holds for the landed head's push, read once: `ci` stays pending while one runs; green where
    none failed; `none` where no push run came within `CI_NONE_SECS`; `unconfirmed` past `CI_SECS`; and RED where one
    failed -- its failing jobs (name, link, failed steps) and the tests its failed log names, recorded, written to
    `CI_RED` and commented on the PR. GitHub not answering leaves it pending."""
    slug = (record.get("pr") or {}).get("repo") or Settings.of(Path(record["repo"])).github
    head, age = record["landed"]["head"], time.time() - _epoch(record["finished"])
    hub = github.client(slug, clean_env())
    try:
        runs = [r for r in hub.runs(head) if r.get("event") == "push"]
        if any(r.get("status") != "completed" for r in runs) or (not runs and age < CI_NONE_SECS):
            if age > CI_SECS:
                record["ci"] = {"state": "unconfirmed", "checked": _utc(), "runs": [r["html_url"] for r in runs]}
                write(record)
            return
        failed = [r for r in runs if r.get("conclusion") in ("failure", "timed_out", "startup_failure")]
        if not failed:
            record["ci"] = {"state": "green" if runs else "none", "checked": _utc(),
                            "runs": [r["html_url"] for r in runs]}
            write(record)
            return
        jobs, tests = [], []
        for run in failed:
            for job in hub.jobs(run["id"]):
                if job.get("conclusion") in ("failure", "timed_out"):
                    jobs.append({"workflow": run.get("name"), "job": job.get("name"), "url": job.get("html_url"),
                                 "steps": [s["name"] for s in job.get("steps") or [] if s.get("conclusion") == "failure"]})
            for found in _FAILED_TEST.finditer(hub.failed_log(run["id"])):
                name = next(g for g in found.groups() if g)
                if name not in tests:
                    tests.append(name)
    except github.GitHubError as error:
        print(f"merge queue: {record['id']}: its CI was not read: {error}", file=sys.stderr, flush=True)
        return
    record["ci"] = {"state": "red", "checked": _utc(), "runs": [r["html_url"] for r in failed], "jobs": jobs,
                    "tests": tests[:30]}
    write(record)
    line = {"utc": _utc(), "id": record["id"], "repo": record["repo"], "task": record["task"], "pr": record.get("pr"),
            "landed": record["landed"], **record["ci"]}
    with _WRITING, open(state_dir() / CI_RED, "a") as sink:
        sink.write(json.dumps(line) + "\n")
    pr = record.get("pr")
    if pr:
        failing = "\n".join(f"- {j['workflow']} / {j['job']} ({', '.join(j['steps']) or 'no step named'}): {j['url']}"
                            for j in jobs) or "\n".join(f"- {u}" for u in record["ci"]["runs"])
        named = ("\n\nfailing tests:\n" + "\n".join(f"- `{name}`" for name in tests[:30])) if tests else ""
        try:
            hub.comment(pr["number"], f"CI is red on the landed range {record['landed']['base'][:12]}.."
                                      f"{head[:12]} ({record['id']}, {record['task']}):\n\n{failing}{named}")
        except github.GitHubError as error:
            record.setdefault("notes", []).append(f"the PR was not told of the red CI: {error}")
            write(record)


def _verdict(record: dict) -> github.Approval:
    """GitHub's verdict on the PR at the submitted commit (`github.approval`: its `reviewDecision`)."""
    pr = record["pr"]
    hub = github.client(pr["repo"], clean_env())
    decision, head_now = hub.decision(pr["number"])
    return github.approval(decision, head_now, record["sha"], hub.reviews(pr["number"]))


def _why(verdict: github.Approval) -> str:
    """What stops a PR, in words: the review workflow's blocks, a reviewer's request for changes, or a moved head."""
    if verdict.state == "moved":
        return "its head moved"
    return "the automated review blocks it" if verdict.by == github.BOT else f"{verdict.by} requested changes"


def recheck(record: dict) -> None:
    """GitHub's verdict read again at the submitted commit, the last step before the push: a request for changes posted
    while the submission waited or gated (Blake's after the bot's approval, say) rejects it, and so does an approval the
    queue landed on that is gone (dismissed) or a head that moved; a verdict that cannot be read rejects it too, since a
    landing never goes past a review it did not read."""
    pr = record.get("pr")
    if not pr:
        return
    try:
        verdict = _verdict(record)
    except github.GitHubError as error:
        raise Rejected("approval", f"PR #{pr['number']}'s reviews could not be read before the push: {error}") from None
    if verdict.state in ("changes", "moved"):
        raise Rejected("approval", f"PR #{pr['number']}: {_why(verdict)} at {record['sha'][:12]} before the push",
                       verdict.body.strip())
    if record.get("approval") and verdict.state != "approved":
        raise Rejected("approval", f"PR #{pr['number']}: the approval by {record['approval']['by']} at "
                                   f"{record['sha'][:12]} is gone (dismissed) before the push")


def ready(record: dict, settings: Settings) -> bool:
    """Whether a waiting submission may land now: one with no PR, or a PR approved at the submitted commit (recorded in
    `approval`), or -- its repository's review still the queue's -- not yet approved (the queue's review takes it).
    The review workflow's blocks or a request for changes at the commit, or a head that moved past it, reject it with
    their text, and a PR of a repository whose review is the PR's own that waits past `APPROVAL_SECS` is rejected;
    GitHub not answering leaves it waiting."""
    pr = record.get("pr")
    if not pr or record.get("approval"):
        return True
    try:
        verdict = _verdict(record)
    except github.GitHubError as error:
        print(f"merge queue: {record['id']}: the PR's reviews were not read: {error}", file=sys.stderr, flush=True)
        return False
    if verdict.state == "approved":
        record.update(approval={"by": verdict.by, "commit": record["sha"], "utc": _utc()})
        write(record)
        return True
    reasons = None
    if verdict.state == "changes":
        reasons = [f"PR #{pr['number']}: {_why(verdict)} at {record['sha'][:12]}", verdict.body.strip()]
    elif verdict.state == "moved":
        reasons = [f"PR #{pr['number']}: {verdict.body}: submit again at the new head"]
    elif settings.review == "queue":
        return True
    elif time.time() - _epoch(record["submitted"]) > APPROVAL_SECS:
        reasons = [f"PR #{pr['number']} was not approved at {record['sha'][:12]} within {APPROVAL_SECS // 3600} h"]
    if reasons:
        record.update(state="rejected", stage="approval", reasons=reasons, finished=_utc())
        report(record)
        write(record)
        _log(record)
        return False
    if record.get("stage") != "approval":
        record["stage"] = "approval"
        write(record)
    return False


def _epoch(utc: str) -> float:
    import calendar

    return calendar.timegm(time.strptime(utc, "%Y-%m-%dT%H:%M:%SZ"))


def serve(idle: float = IDLE_SECS, poll: float = POLL_SECS, once: bool = False, follow_pin: bool = False) -> int:
    """The queue: one a machine (`daemon.lock`), its lanes side by side -- each lane (`Settings.lane`) a thread landing
    its waiting submissions oldest first, one at a time, each once it is `ready` (a PR's reviews read every
    `APPROVAL_POLL_SECS`). A submission a dead queue left running is taken again from its start. It exits after `idle`
    seconds with none waiting and no lane busy (or, `once`, when no lane is busy and none is ready); `follow_pin`, it
    exits once no lane is busy while its code is not the machine's pinned commit's, and starts the pin's queue."""
    from fsla_devtools import services

    with _locked("daemon.lock", block=False) as mine:
        if not mine:
            return 0
        restart = False
        for record in records():
            if record["state"] == "running":
                record.update(state="waiting", stage=None)
                write(record)
        publish()
        last, checked, lanes, ci_read = time.time(), {}, {}, 0.0
        while True:
            now = time.time()
            watching = [r for r in records() if r["state"] == "landed" and (r.get("ci") or {}).get("state") == "pending"]
            if watching and (once or now - ci_read >= CI_POLL_SECS):
                ci_read = now
                for record in watching:
                    watch_ci(record)
            busy = {lane for lane, thread in lanes.items() if thread.is_alive()}
            if follow_pin and not busy and services.stale():
                print(f"merge queue: the machine's pinned fsla-devtools is {services.pinned()}, this queue's code is "
                      f"{services.ROOT}: restarting from the pin", file=sys.stderr, flush=True)
                restart = True
                break
            waiting = [r for r in records() if r["state"] == "waiting"]
            started = False
            for record in waiting:
                settings = Settings.of(Path(record["repo"]))
                if settings.lane in busy:
                    continue
                if not (once or record.get("approval") or not record.get("pr")
                        or now - checked.get(record["id"], 0) >= APPROVAL_POLL_SECS):
                    continue
                checked[record["id"]] = now
                if ready(record, settings):
                    lanes[settings.lane] = threading.Thread(target=land, args=(record,), daemon=True,
                                                            name=f"lane {settings.lane}")
                    lanes[settings.lane].start()
                    busy.add(settings.lane)
                    started = True
            if busy or waiting or watching:
                last = time.time()
            if once and not busy and not started:
                publish()
                return 0
            if not once and time.time() - last > idle:
                publish()
                return 0
            time.sleep(poll if not once else 0.05)
        publish()
    if restart:
        ensure_serving()
    return 0


def ensure_serving() -> None:
    """The queue started, detached, where none runs: from the machine's pinned fsla-devtools checkout
    (`fsla_devtools.services.checkout`), else -- no pin -- from this code."""
    from fsla_devtools import services

    with _locked("daemon.lock", block=False) as free:
        if not free:
            return
    root = str(services.checkout() or Path(__file__).resolve().parents[2])
    env = clean_env(PYTHONPATH=root, **{STATE_ENV: str(state_dir())})
    with open(state_dir() / "daemon.log", "a") as sink:
        subprocess.Popen([sys.executable, "-m", "fsla_devtools.merge_queue", "serve", "--follow-pin"], cwd=root, env=env,
                         stdin=subprocess.DEVNULL, stdout=sink, stderr=sink, start_new_session=True)


# -- reading -----------------------------------------------------------------------------------------------------------


def render(record: dict) -> str:
    head = f"{record['id']}  {record['state']}" + (f" ({record['stage']})" if record.get("stage") else "")
    lines = [head, f"  {Path(record['repo']).name} {record['branch']}  {record['task']}: {record['summary']}"]
    if record.get("pr"):
        pr, approved = record["pr"], record.get("approval")
        lines.append(f"  PR #{pr['number']} by {pr['author']} ({pr['url']})"
                     + (f", approved by {approved['by']}" if approved else ""))
    if record.get("landed"):
        landed = record["landed"]
        lines.append(f"  landed {landed['base'][:12]}..{landed['head'][:12]} ({len(landed['commits'])} commit(s))")
    if record.get("seconds") and record["state"] in TERMINAL:
        lines.append("  seconds: " + ", ".join(f"{name} {secs:g}" for name, secs in record["seconds"].items()))
    lines += [f"  {line}" for reason in record.get("reasons") or [] for line in reason.splitlines()]
    if record.get("log") and record["state"] == "rejected":
        lines.append(f"  log: {record['log']}")
    return "\n".join(lines)


def wait(sid: str, poll: float = 10) -> dict:
    while (record := read(sid))["state"] not in TERMINAL:
        time.sleep(poll)
    return record


def main(argv: list[str] | None = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(prog="merge_queue", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="verb", required=True)
    s = sub.add_parser("submit", help="submit this checkout's HEAD with a one-line summary")
    s.add_argument("summary")
    s.add_argument("--task", default=os.environ.get("FSLA_TASK"), help="the task (default: FSLA_TASK)")
    s.add_argument("--rev", default="HEAD")
    s.add_argument("--pr", type=int, help="submit this open PR's head as it is (a contributor's), not the checkout's")
    s.add_argument("--wait", action="store_true", help="wait for the verdict; exit 0 landed, 1 rejected")
    st = sub.add_parser("status", help="the queue, or one submission")
    st.add_argument("id", nargs="?")
    st.add_argument("--json", action="store_true")
    r = sub.add_parser("reasons", help="a submission's verdict and reasons")
    r.add_argument("id")
    w = sub.add_parser("wait", help="wait for a submission's verdict")
    w.add_argument("id")
    sv = sub.add_parser("serve", help="the queue itself (started on demand by submit)")
    sv.add_argument("--idle", type=float, default=IDLE_SECS)
    sv.add_argument("--once", action="store_true")
    sv.add_argument("--follow-pin", action="store_true",
                    help="restart from the machine's pinned fsla-devtools between landings where this code is other")
    sub.add_parser("start", help="start the queue where none runs")
    g = sub.add_parser("gate", help="run the landing gate here, as the queue runs it (CI's entry)")
    g.add_argument("--bazel-arg", action="append", default=[], help="a bazel option added before the target patterns")
    g.add_argument("--startup-arg", action="append", default=[], help="a bazel startup option")
    g.add_argument("--verb", choices=("test", "build"), default="test", help="build: the same targets built, not tested")
    args = ap.parse_args(argv)

    if args.verb == "serve":
        return serve(idle=args.idle, once=args.once, follow_pin=args.follow_pin)
    if args.verb == "start":
        ensure_serving()
        return 0
    if args.verb == "gate":
        return subprocess.run(gate_command(args.bazel_arg, args.startup_arg, args.verb), check=False).returncode
    if args.verb == "submit":
        if not args.task and args.pr is None:
            raise SystemExit("merge queue: name the task (--task, or FSLA_TASK)")
        record = submit(Path.cwd(), args.summary, args.task, args.rev, args.pr)
        ensure_serving()
        ahead = len(status()["waiting"]) - 1
        pr = f", PR #{record['pr']['number']} {record['pr']['url']}" if record.get("pr") else ""
        print(f"submitted {record['id']} ({record['sha'][:12]} to {Path(record['repo']).name} {record['branch']}{pr}; "
              f"{ahead} ahead)")
        if not args.wait:
            return 0
        record = wait(record["id"])
        print(render(record))
        return 0 if record["state"] == "landed" else 1
    if args.verb in ("reasons", "wait"):
        record = wait(args.id) if args.verb == "wait" else read(args.id)
        print(render(record))
        return 0 if record["state"] in ("landed", "waiting", "running") else 1
    if args.id:
        record = read(args.id)
        print(json.dumps(record, indent=1) if args.json else render(record))
        return 0
    state = status()
    if args.json:
        print(json.dumps(state, indent=1))
        return 0
    print(f"merge queue: {'serving' if state['serving'] else 'not running'}, {len(state['waiting'])} waiting")
    for record in [*state["running"], *state["waiting"], *state["recent"][:10]]:
        print(render(record))
    return 0
