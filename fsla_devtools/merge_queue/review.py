"""THE MERGE QUEUE'S REVIEW (Blake, 2026-11-30: the review agent reviews the whole range before it lands): one prompt
for every repository, reading that repository's own rules. Each submission's rebased range `BASE..HEAD` is reviewed
once by an LLM (`claude -p`, Opus by default, its tools read-only: Read, Grep, Glob, in the queue's worktree of the
repository) against the repository's standards (`standards`: the documents its `repos.json` entry names, else the
ones it holds of `DISCOVERED`) and the `review` rows of its rules table where it has one (`docs/rules.json`), every
finding citing the rule it breaks and the changed line it breaks it at. A `block` finding rejects the submission; a
`warn` rides in the landing's verdict. The prompt is fsla's review gate's (tools/review_gate.py), the repository's
name and standards in place of fsla's. A report is kept by everything it read (the prompt's version, the model, the
prompt), so a resubmission whose range, messages and standards are unchanged is not reviewed twice.
"""
from __future__ import annotations

import hashlib
import json
import subprocess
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
PROMPT_VERSION = 1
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
one, or a rule's letter met and its stated purpose missed. No style preferences, no suggestions the standards do not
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
    """The repository's standards as (name, text): each entry its `repos.json` names -- a path in the reviewed tree, or
    `{"from": <checkout>, "path": ...}`, read from that checkout's fetched default branch (another repository's
    standing rulings) -- else each of `DISCOVERED` the tree holds."""
    out = []
    for entry in named if named is not None else [p for p in DISCOVERED if (tree / p).is_file()]:
        if isinstance(entry, dict):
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


def review(tree: Path, name: str, base: str, head: str, store: Path, named: list | None = None,
           model: str = MODEL, env: dict | None = None) -> dict | None:
    """The range's report (`ok`, `summary`, `findings`, its cost), kept under `store` by its prompt; None where the
    range's diff is empty."""
    diff = _git(tree, "diff", "--find-renames", base, head, "--", ".", *EXCLUDED, env=env)
    if not diff.strip():
        return None
    messages = _git(tree, "log", "--format=%h %s%n%n%b", f"{base}..{head}", env=env)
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
