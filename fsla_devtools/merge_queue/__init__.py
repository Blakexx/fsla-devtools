"""THE MERGE QUEUE (Blake, 2026-11-30): every commit reaches a repository's default branch through one local queue, and
only the queue pushes there. An agent commits freely on its own worktree and submits its HEAD with a one-line summary
(`submit`); the queue takes the machine's submissions one at a time, across repositories and agents, and for each:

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

Each verdict -- landed with its range, or rejected with its reasons and the log -- is the submission's record in the
queue's directory (`state_dir`), one line of the queue's log (`log.jsonl`), and the queue's state as JSON
(`status.json`: the current submission, the waiting ones, the recent verdicts), which the agent reads (`status`,
`reasons`, `submit --wait`) and a console reads.

The queue is a process started on demand (`serve`, by the first `submit` that finds none), one a machine (its
`daemon.lock`), that exits after `IDLE_SECS` with nothing waiting. Standard library only.

    python3 -m fsla_devtools.merge_queue submit "the one-line summary" --task T173 [--wait]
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
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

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
GATE = ["bazel", "test", "--noshow_progress", "--test_output=errors", "--lockfile_mode=error", "--keep_going",
        "--@fsla_devtools//platforms:served=", "--", "//..."]
#: the checkout's venv where the repository has one (fsla's): remade when the module's pins change
DEV_ENV = ["bazel", "run", "--noshow_progress", "//:dev_env"]
#: how long the queue waits with nothing waiting before it exits, and how often it looks
IDLE_SECS = 1800
POLL_SECS = 3
#: a remote that moves between the rebase and the push takes the submission from the rebase again, this many times
ATTEMPTS = 3
#: the verdicts `status.json` carries
RECENT = 30
TERMINAL = ("landed", "rejected", "superseded")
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

    @classmethod
    def of(cls, repo: Path) -> Settings:
        table = state_dir() / "repos.json"
        named = json.loads(table.read_text()).get(str(repo), {}) if table.is_file() else {}
        base = repo.parent / "worktrees" if (repo.parent / "worktrees").is_dir() else repo.parent
        worktree = Path(named.get("worktree") or base / f"queue-{repo.name}").expanduser()
        pushed = named.get("push") or {}
        return cls(worktree=worktree, gate=named.get("gate", list(GATE)), prepare=named.get("prepare", "default"),
                   push_url=pushed.get("url"), push_key=pushed.get("key"), standards=named.get("standards"),
                   model=named.get("model", reviewer.MODEL))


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


def write(record: dict) -> None:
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
    """The queue's state: whether it runs, the submission it is on (with its stage), the waiting ones in order, the
    recent verdicts newest first."""
    rows = records()
    done = sorted((r for r in rows if r["state"] in TERMINAL), key=lambda r: r.get("finished") or "", reverse=True)
    with _locked("daemon.lock", block=False) as free:
        running = not free
    return {"utc": _utc(), "serving": running, "current": next((r for r in rows if r["state"] == "running"), None),
            "waiting": [r for r in rows if r["state"] == "waiting"], "recent": done[:RECENT]}


def publish() -> None:
    """`status.json`, the queue's state as the ledger console's queue tab reads it."""
    path = state_dir() / "status.json"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(status(), indent=1))
    tmp.replace(path)


def _log(record: dict) -> None:
    with open(state_dir() / "log.jsonl", "a") as log:
        log.write(json.dumps({k: record.get(k) for k in ("id", "finished", "state", "repo", "task", "summary", "sha",
                                                          "landed", "reasons")}) + "\n")


# -- submitting --------------------------------------------------------------------------------------------------------


def submit(where: Path, summary: str, task: str, rev: str = "HEAD") -> dict:
    """`rev` of the checkout at `where` submitted with its summary: kept by `refs/dev/<task>`, waiting in order; an
    earlier waiting submission of the same task to the same repository is superseded by it."""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", task):
        raise SystemExit(f"merge queue: a task is a name ([A-Za-z0-9._-]), not {task!r}")
    summary = " ".join(summary.split())
    if not summary:
        raise SystemExit("merge queue: a submission carries a one-line summary")
    repo = main_checkout(where)
    sha = out(where, "rev-parse", "--verify", f"{rev}^{{commit}}")
    branch = default_branch(repo)
    git(repo, "fetch", "-q", "origin", branch)
    if git(repo, "merge-base", "--is-ancestor", sha, f"origin/{branch}", check=False).returncode == 0:
        raise SystemExit(f"merge queue: {sha[:12]} is already on origin/{branch}: nothing to land")
    git(repo, "update-ref", f"refs/dev/{task}", sha)
    record = {"id": f"{time.strftime('%Y%m%d-%H%M%S', time.gmtime())}-{task}-{sha[:8]}", "repo": str(repo),
              "branch": branch, "task": task, "sha": sha, "summary": summary, "submitted": _utc(), "seq": time.time_ns(),
              "state": "waiting",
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

    def stage(name: str) -> None:
        record["stage"] = name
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
            stage("review")
            notes = review_range(tree, repo, base, head, log, settings)
            stage("gate")
            gate(tree, settings, log, task)
            stage("push")
            try:
                push(tree, branch, head, log, settings)
            except Moved:
                continue
            commits = out(tree, "rev-list", "--reverse", f"{base}..{head}").split()
            record.update(state="landed", stage=None, landed={"base": base, "head": head, "commits": commits}, reasons=notes)
            break
        else:
            raise Rejected("push", f"origin/{branch} moved under each of {ATTEMPTS} attempts")
    except Rejected as rejection:
        record.update(state="rejected", stage=rejection.stage, reasons=rejection.reasons)
    except Exception as error:  # noqa: BLE001 -- a fault of the queue's own rejects the one submission, named
        record.update(state="rejected", reasons=[f"the queue faulted: {type(error).__name__}: {error}",
                                                 _quoted(getattr(error, "stderr", "") or "")])
    record["finished"] = _utc()
    write(record)
    _log(record)
    return record


def serve(idle: float = IDLE_SECS, poll: float = POLL_SECS, once: bool = False) -> int:
    """The queue: one a machine (`daemon.lock`), the waiting submissions landed oldest first, one at a time; a
    submission a dead queue left running is taken again from its start; it exits after `idle` seconds with none
    waiting (or, `once`, when none is)."""
    with _locked("daemon.lock", block=False) as mine:
        if not mine:
            return 0
        for record in records():
            if record["state"] == "running":
                record.update(state="waiting", stage=None)
                write(record)
        publish()
        last = time.time()
        while True:
            waiting = [r for r in records() if r["state"] == "waiting"]
            if waiting:
                land(waiting[0])
                last = time.time()
                continue
            if once or time.time() - last > idle:
                publish()
                return 0
            time.sleep(poll)


def ensure_serving() -> None:
    """The queue started, detached, where none runs."""
    with _locked("daemon.lock", block=False) as free:
        if not free:
            return
    root = str(Path(__file__).resolve().parents[2])
    env = clean_env(PYTHONPATH=root, **{STATE_ENV: str(state_dir())})
    with open(state_dir() / "daemon.log", "a") as sink:
        subprocess.Popen([sys.executable, "-m", "fsla_devtools.merge_queue", "serve"], cwd=root, env=env,
                         stdin=subprocess.DEVNULL, stdout=sink, stderr=sink, start_new_session=True)


# -- reading -----------------------------------------------------------------------------------------------------------


def render(record: dict) -> str:
    head = f"{record['id']}  {record['state']}" + (f" ({record['stage']})" if record.get("stage") else "")
    lines = [head, f"  {Path(record['repo']).name} {record['branch']}  {record['task']}: {record['summary']}"]
    if record.get("landed"):
        landed = record["landed"]
        lines.append(f"  landed {landed['base'][:12]}..{landed['head'][:12]} ({len(landed['commits'])} commit(s))")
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
    sub.add_parser("start", help="start the queue where none runs")
    args = ap.parse_args(argv)

    if args.verb == "serve":
        return serve(idle=args.idle, once=args.once)
    if args.verb == "start":
        ensure_serving()
        return 0
    if args.verb == "submit":
        if not args.task:
            raise SystemExit("merge queue: name the task (--task, or FSLA_TASK)")
        record = submit(Path.cwd(), args.summary, args.task, args.rev)
        ensure_serving()
        ahead = len(status()["waiting"]) - 1
        print(f"submitted {record['id']} ({record['sha'][:12]} to {Path(record['repo']).name} {record['branch']}; "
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
    for record in [*([state["current"]] if state["current"] else []), *state["waiting"], *state["recent"][:10]]:
        print(render(record))
    return 0
