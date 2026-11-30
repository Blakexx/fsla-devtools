"""THE MERGE QUEUE'S REVIEW (Blake, 2026-11-30: the review agent reviews the whole range before it lands): one prompt
for every repository, reading that repository's own rules. Each submission's rebased range `BASE..HEAD` is reviewed
once by an LLM (`claude -p`, Opus by default, its tools read-only: Read, Grep, Glob, in the queue's worktree of the
repository) against the repository's standards (`standards`: the documents its `repos.json` entry names, else the
ones it holds of `DISCOVERED`) and the `review` rows of its rules table where it has one (`docs/rules.json`), every
finding citing the rule it breaks and the changed line it breaks it at. FINDINGS ARE FIXED ON THE SAME PR (Blake,
2026-11-30): any finding, a `block` or a `warn`, withholds the approval, so nothing lands with an open finding; each
is fixed, or answered in the range's messages, which the next review reads (this review reads no "[dispute]" reply:
the reusable review workflow, `.github/workflows/review.yml`, gives a PR's disputes to its reviewer). A report is kept
by everything it read (the prompt's version, the model, the prompt), so a resubmission whose range, messages and
standards are unchanged is not reviewed twice.
"""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import time
from pathlib import Path

#: every document a repository's standards may be: the ones it holds are read, in this order, where its entry names none
DISCOVERED = ("docs/CONSTITUTION.md", "docs/KERNEL_STANDARDS.md", "CLAUDE.md", "AGENTS.md", "docs/REVIEW_CHECKLIST.md",
              "README.md")
#: the rules table whose `review` rows are the rules only the review enforces
RULES = "docs/rules.json"
#: generated or recorded bytes a review reads nothing in: the resolved locks, which a rebase re-resolves
EXCLUDED = (":(exclude,glob)**/*.lock", ":(exclude,glob)**/*.lock.json", ":(exclude,glob)**/MODULE.bazel.lock")
#: the most diff a prompt carries inline; past it the reviewer reads the files the stat names
DIFF_LIMIT = 200_000
#: the most one standards document carries inline; past it the reviewer reads the rest from the file
STANDARD_LIMIT = 150_000
#: bump when the instructions change, so no kept report outlives them
PROMPT_VERSION = 2
MODEL = "opus"
TIMEOUT_SECS = 1800
SCHEMA = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "findings": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "rule": {"type": "string"},
                    "file": {"type": "string"},
                    "line": {"type": "integer"},
                    "severity": {"type": "string", "enum": ["block", "warn"]},
                    "claim": {"type": "string"},
                    "evidence": {"type": "string"},
                },
                "required": ["rule", "file", "line", "severity", "claim", "evidence"],
            },
        },
    },
    "required": ["summary", "findings"],
}
INSTRUCTIONS = """You review a change to the {name} repository before it lands on its default branch, against the
repository's standards: the documents given in full below (Blake's standing rulings and the repository's own rules),
then the change's messages and its diff -- the whole range being landed, rebased onto the default branch.

Report ONLY a violation of a specific rule you can cite (its document and section, e.g. "CONSTITUTION R10", "README
section X", "CLAUDE.md: <the rule>") at a specific changed line, with the evidence quoted from the diff or the file.
Read the touched files, their docs and anything else in the checkout you need (Read, Grep, Glob) before asserting; a
claim you did not check is not a finding. Severity "block": a clear violation of a rule as written. "warn": a likely
one, or a rule's letter met and its stated purpose missed. Every finding, a warn as much as a block, is fixed or disputed
on the same change before it lands: the change is approved only when you report no finding, so report a warn only where
you would have it fixed. No style preferences, no suggestions the standards do not
require, no restating what the change does. A change that breaks nothing returns an empty list. The summary is one or
two sentences: what was reviewed and the verdict.

WHAT THE CHANGE MAKES OBSOLETE (one form per mechanism): for each mechanism the change adds or replaces, search the
checkout for what else does that job or fed the old one, and report what it left behind -- a second path doing the new
mechanism's job; a field, flag, option or table whose consumers the change removed or replaced; a decision still
computed that nothing acts on; a guard or refusal made unreachable; docs, comments or tests still stating the replaced
form. Cite the rule and the changed line that obsoletes it.

THE DOCS' ALTITUDE: a doc passage the change adds or edits states why a piece exists and how it connects to the rest;
one that restates what the code does, step by step, belongs to the code and is a warn. A passage that points outside
the repo for a rule, a design or a fact (a log, a plan, a tracker) is a block; another project's design cited as the
reason ours differs is not.
"""


def _git(tree: Path, *args: str, env: dict | None = None) -> str:
    return subprocess.run(["git", "-C", str(tree), *args], capture_output=True, text=True, check=True, env=env).stdout


def standards(tree: Path, named: list | None, env: dict | None = None) -> list[tuple[str, str]]:
    """The repository's standards as (name, text): each entry its `repos.json` (or the review workflow's `--standard`)
    names -- a path in the reviewed tree; `{"from": <checkout>, "path": ...}`, read from that checkout's fetched default
    branch; or `NAME=https://...`, fetched (the last two another repository's standing rulings) -- else each of
    `DISCOVERED` the tree holds. A named path the tree does not hold is skipped."""
    out = []
    for entry in named if named is not None else [p for p in DISCOVERED if (tree / p).is_file()]:
        name, sep, url = entry.partition("=") if isinstance(entry, str) else ("", "", "")
        if sep and url.startswith("https://"):
            import urllib.request

            with urllib.request.urlopen(url, timeout=60) as response:  # noqa: S310 -- an https URL the workflow names
                out.append((name, response.read().decode()))
        elif isinstance(entry, dict):
            source = Path(entry["from"])
            head = subprocess.run(["git", "-C", str(source), "symbolic-ref", "--short", "refs/remotes/origin/HEAD"],
                                  capture_output=True, text=True, env=env).stdout.strip() or "origin/master"
            out.append((f"{source.name}:{entry['path']}", _git(source, "show", f"{head}:{entry['path']}", env=env)))
        elif (tree / entry).is_file():
            out.append((entry, (tree / entry).read_text()))
    return out


def review_rules(tree: Path) -> str:
    """The `review` rows of the repository's rules table, one line each, where it has one."""
    table = tree / RULES
    if not table.is_file():
        return ""
    rows = json.loads(table.read_text()).get("rules", [])
    return "\n".join(f"- {row['id']}: {row['statement']}" for row in rows if row.get("mechanism") == "review")


def prompt(name: str, docs: list[tuple[str, str]], rules: str, messages: str, diff: str) -> str:
    parts = [INSTRUCTIONS.format(name=name)]
    for doc, text in docs:
        if len(text) > STANDARD_LIMIT:
            text = text[:STANDARD_LIMIT] + f"\n[... the rest of {doc}: read it from the file]"
        parts.append(f"===== {doc} =====\n{text}")
    if rules:
        parts.append(f"===== THE RULES ONLY THIS REVIEW ENFORCES ({RULES}, mechanism `review`: no gate, tool or hook "
                     f"checks them) =====\n{rules}")
    parts.append(f"===== THE CHANGE'S MESSAGES =====\n{messages}")
    if len(diff) > DIFF_LIMIT:
        parts.append(f"===== THE DIFF, its first {DIFF_LIMIT} of {len(diff)} bytes (read the rest from the files) =====\n"
                     + diff[:DIFF_LIMIT])
    else:
        parts.append(f"===== THE DIFF =====\n{diff}")
    return "\n\n".join(parts)


def change(tree: Path, base: str, head: str, env: dict | None = None) -> tuple[str, str]:
    """The range's (diff, messages) as a review reads them: the diff without `EXCLUDED`, each commit's message."""
    diff = _git(tree, "diff", "--find-renames", base, head, "--", ".", *EXCLUDED, env=env)
    return diff, _git(tree, "log", "--format=%h %s%n%n%b", f"{base}..{head}", env=env)


def review(tree: Path, name: str, base: str, head: str, store: Path, named: list | None = None,
           model: str = MODEL, env: dict | None = None) -> dict | None:
    """The range's report (`ok`, `summary`, `findings`, its cost), kept under `store` by its prompt; None where the
    range's diff is empty."""
    diff, messages = change(tree, base, head, env)
    if not diff.strip():
        return None
    text = prompt(name, standards(tree, named, env), review_rules(tree), messages, diff)
    key = hashlib.sha256(f"{PROMPT_VERSION}\n{model}\n{text}".encode()).hexdigest()[:20]
    kept = store / f"{key}.json"
    if kept.is_file():
        return json.loads(kept.read_text())
    t0 = time.time()
    try:
        proc = subprocess.run(
            ["claude", "-p", "--model", model, "--output-format", "json", "--json-schema", json.dumps(SCHEMA),
             "--tools", "Read", "Grep", "Glob", "--allowedTools", "Read", "Grep", "Glob", "--disable-slash-commands",
             "--no-session-persistence", "--strict-mcp-config",
             "Review the change given on standard input, following the instructions at its top."],
            cwd=tree, input=text, capture_output=True, text=True, timeout=TIMEOUT_SECS, env=env)
        stdout, stderr, code = proc.stdout, proc.stderr, proc.returncode
    except (OSError, subprocess.TimeoutExpired) as error:
        stdout, stderr, code = "", f"{type(error).__name__}: {error}", 1
    out = json.loads(stdout) if stdout.strip().startswith("{") else {}
    report = {"range": f"{base}..{head}", "model": model, "utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
              "seconds": round(time.time() - t0, 1), "cost_usd": out.get("total_cost_usd"),
              "standards": [doc for doc, _ in standards(tree, named, env)],
              "ok": code == 0 and not out.get("is_error", True) and out.get("structured_output") is not None,
              "error": None if code == 0 else (stderr or stdout)[-2000:],
              **(out.get("structured_output") or {"summary": "", "findings": []})}
    if report["ok"]:
        store.mkdir(parents=True, exist_ok=True)
        kept.write_text(json.dumps(report, indent=1))
    return report


# -- the review workflow's steps ---------------------------------------------------------------------------------------
#
# THE AUTOMATED REVIEW OF A PR (Blake, 2026-11-30: "review is decoupled from the merge queue, through real pull
# requests"): fsla-devtools' reusable review workflow (`.github/workflows/review.yml`, which each repository's caller
# pins by commit) fetches this file by its pinned git blob and runs it on the standard library alone -- `prompt` writes the
# review's prompt for the PR's range (these instructions, the repository's standards, its rules table's review rows, the
# messages and the diff), the reviewer (claude-code-action, its tools read-only) answers in `SCHEMA` (`schema` prints
# it), and `verdict` turns the answer into the one "[automated review]" comment and the review's decision: approve only
# with no finding, else a comment review carrying every finding, warns as much as blocks (never a request for changes)
# -- the approval GitHub's verdict counts, which the merge queue lands on (fsla_devtools.merge_queue.github.approval).

#: what opens the review's comment on a PR: it is the workflow's bot's, never worded as Blake's own
COMMENT_MARK = "[automated review]"


def ran_model(execution: str | None) -> str | None:
    """The model the reviewer ran, from claude-code-action's execution file (its init message), where it names one."""
    if not execution or not Path(execution).is_file():
        return None
    try:
        rows = json.loads(Path(execution).read_text())
    except ValueError:
        return None
    for row in rows if isinstance(rows, list) else []:
        if isinstance(row, dict) and row.get("type") == "system" and row.get("model"):
            return row["model"]
    return None


def verdict(answer: dict, model: str, head: str) -> tuple[str, str, str]:
    """The reviewer's answer as (decision, comment, review body): `approve` with no finding, else `comment` -- a review
    that carries every finding, warns as much as blocks (Blake, 2026-11-30: findings are fixed on the same PR), and never
    requests changes (the bot never requests changes; Blake's approval overrides it); the comment opens with
    `COMMENT_MARK` and names the model and the commit reviewed."""
    findings = answer.get("findings") or []
    lines = [f"- **{f['severity'].upper()}** {f['rule']} -- `{f['file']}:{f['line']}`: {f['claim']}\n"
             f"  evidence: {f['evidence']}" for f in findings]
    decision = "comment" if lines else "approve"
    comment = (f"{COMMENT_MARK} by {model} (fsla-devtools `merge_queue/review.py`, prompt v{PROMPT_VERSION}) at "
               f"{head[:12]}: {f'{len(lines)} finding(s) to fix or dispute' if lines else 'approved'}\n\n"
               f"{answer.get('summary', '').strip()}" + ("\n\n" + "\n".join(lines) if lines else "\n\nNo findings."))
    body = (f"{COMMENT_MARK} {len(lines)} finding(s) at {head[:12]}, each fixed or disputed on this PR:\n\n"
            + "\n".join(lines)) if lines else ""
    return decision, comment, body


#: THE REVIEW'S TEXT NEVER CARRIES A SECRET (Blake, 2026-11-30): before anything is posted, a workflow step (not the
#: reviewer) reads the verdict's files for the values of the secrets the job holds and for these token shapes; a hit
#: posts nothing and fails the job, naming the file and the shape, never the value
TOKEN_SHAPES = {
    "an Anthropic key or OAuth token": r"sk-ant-[A-Za-z0-9_-]{16,}",
    "a GitHub token": r"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,})",
    "an AWS access key": r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b",
    "a Slack token": r"\bxox[abposr]-[A-Za-z0-9-]{10,}",
    "a private key": r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
    "a bearer credential": r"(?i)\bauthorization:\s*(?:bearer|token)\s+[A-Za-z0-9._~+/=-]{20,}",
}


def secret_hits(text: str, secrets: list[str]) -> list[str]:
    """What in `text` looks like a secret: a held secret's value (`secrets`, each of 8 characters or more), or a shape
    of `TOKEN_SHAPES` -- named, never quoted."""
    import re

    hits = [f"the value of held secret #{i + 1}" for i, s in enumerate(secrets) if len(s) >= 8 and s in text]
    return hits + [name for name, shape in TOKEN_SHAPES.items() if re.search(shape, text)]


def main(argv: list[str] | None = None) -> int:
    import argparse
    import os

    ap = argparse.ArgumentParser(prog="review.py", description="the review workflow's steps (the module's end)")
    sub = ap.add_subparsers(dest="verb", required=True)
    p = sub.add_parser("prompt", help="write the review's prompt for the range BASE..HEAD of the checkout here")
    p.add_argument("--name", required=True, help="the repository's name")
    p.add_argument("--base", required=True, help="the PR's base (its merge base with HEAD is the range's start)")
    p.add_argument("--head", required=True)
    p.add_argument("--standard", action="append", default=None,
                   help="a standards document: a path in the checkout, or NAME=https://... (default: DISCOVERED)")
    p.add_argument("--out", required=True)
    sub.add_parser("schema", help="print the answer's JSON schema")
    sc = sub.add_parser("scan", help="refuse files that carry a held secret's value or a token's shape (exit 1)")
    sc.add_argument("--secret-env", action="append", default=[], help="an environment variable holding a secret")
    sc.add_argument("files", nargs="+")
    v = sub.add_parser("verdict", help="write the answer's comment.md and review.md; print the decision")
    v.add_argument("--answer", required=True, help="the reviewer's structured output (JSON)")
    v.add_argument("--head", required=True)
    v.add_argument("--execution", help="claude-code-action's execution file (the model's name)")
    v.add_argument("--dir", required=True)
    args = ap.parse_args(argv)

    if args.verb == "schema":
        print(json.dumps(SCHEMA, separators=(",", ":")))
        return 0
    if args.verb == "scan":
        secrets = [os.environ.get(name, "") for name in args.secret_env]
        found = [(f, hit) for f in args.files for hit in secret_hits(Path(f).read_text(errors="replace"), secrets)]
        for f, hit in found:
            print(f"review.py: REFUSED -- {f} carries {hit}; nothing is posted", file=sys.stderr)
        return 1 if found else 0
    if args.verb == "prompt":
        tree = Path.cwd()
        base = _git(tree, "merge-base", args.base, args.head).strip()
        diff, messages = change(tree, base, args.head)
        docs = standards(tree, args.standard)
        Path(args.out).write_text(prompt(args.name, docs, review_rules(tree), messages, diff or "(no diff)"))
        print(f"review.py: the prompt for {base[:12]}..{args.head[:12]}: {len(diff)} bytes of diff, standards "
              f"{[d for d, _ in docs]}")
        return 0
    answer = json.loads(args.answer) if args.answer.strip() else None
    if not isinstance(answer, dict) or not isinstance(answer.get("findings"), list):
        raise SystemExit(f"review.py: the reviewer gave no answer in the schema: {args.answer[:500]!r}")
    decision, comment, body = verdict(answer, ran_model(args.execution) or os.environ.get("REVIEW_MODEL", MODEL),
                                      args.head)
    (Path(args.dir) / "comment.md").write_text(comment)
    (Path(args.dir) / "review.md").write_text(body)
    print(decision)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
