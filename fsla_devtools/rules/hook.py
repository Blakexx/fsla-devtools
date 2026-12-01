"""THE EDIT HOOK, a Claude Code hook every repository wires through its own hook dispatcher: on an Edit or Write of a
path, the full text of every rule and spec whose `applies-to` matches it is put in the agent's context, once a session
and agent; on a compaction (SessionStart, source `compact`) that agent's shown set is cleared, so the next in-scope edit
shows them again.

The hook reads the call from stdin. Its STATE is one file per (session id, agent id) under `STATE` (`FSLA_RULES_STATE`
overrides it): a subagent's calls carry its parent's session id and its own `agent_id`, the main thread's none (`main`
here), so each agent sees each doc once in its own context. A doc is keyed by its id and its content's digest: a doc
edited since it was shown is shown again. A call with no session id is shown everything and records nothing. The hook
never blocks a call: on any failure it says nothing.
"""
from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
import sys
import time
from pathlib import Path

from fsla_devtools.rules import Doc, applying, load

#: the tools that edit a file, and where each names it
EDITS = ("Edit", "Write", "MultiEdit", "NotebookEdit")
#: the shown sets, one file per (session, agent); one older than KEEP_DAYS is removed by the next write
STATE = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state") / "fsla-devtools" / "rules"
KEEP_DAYS = 7


def state_dir() -> Path:
    return Path(os.environ["FSLA_RULES_STATE"]) if os.environ.get("FSLA_RULES_STATE") else STATE


def state_file(call: dict) -> Path | None:
    """The shown set's file of the call's (session, agent), or None for a call that names no session."""
    session = re.sub(r"[^A-Za-z0-9_-]", "", str(call.get("session_id") or ""))
    if not session:
        return None
    agent = re.sub(r"[^A-Za-z0-9_-]", "", str(call.get("agent_id") or "")) or "main"
    return state_dir() / f"{session}--{agent}.json"


def render(path: str, docs: list[Doc]) -> str:
    """The context for an edit of `path`: each doc's statement, its enforcement and guide, and its body."""
    out = [f"RULES AND SPECS FOR {path} (each shown once this session; the change keeps every one):"]
    for doc in docs:
        out.append(f"\n== {doc.kind} {doc.id}: {doc.statement}")
        about = [f"enforced by {doc.enforced_by}"] if doc.enforced_by else []
        about += [f"guide {doc.guide}"] if doc.guide else []
        if about:
            out.append("(" + "; ".join(about) + ")")
        out.append(doc.body)
    return "\n".join(out)


def _prune(folder: Path) -> None:
    cutoff = time.time() - KEEP_DAYS * 86400
    for old in [*folder.glob("*.json"), *folder.glob("*.lock")]:
        with contextlib.suppress(OSError):
            if old.stat().st_mtime < cutoff:
                old.unlink()


def edit(call: dict, root: Path) -> str | None:
    """The context an edit call gets: the docs applying to its path not yet shown to its (session, agent), or None."""
    args = call.get("tool_input") or {}
    target = args.get("file_path") or args.get("notebook_path")
    if call.get("tool_name") not in EDITS or not target:
        return None
    place = Path(target) if Path(target).is_absolute() else Path(call.get("cwd") or os.getcwd()) / target
    try:
        path = place.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return None
    docs, _ = load(root)
    found = applying(docs, path)
    if not found:
        return None
    store = state_file(call)
    if store is None:
        return render(path, found)
    store.parent.mkdir(parents=True, exist_ok=True)
    with open(store.with_suffix(".lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            shown = set(json.loads(store.read_text()))
        except (OSError, ValueError):
            shown = set()
        new = [d for d in found if f"{d.id}@{d.digest}" not in shown]
        if not new:
            return None
        store.write_text(json.dumps(sorted(shown | {f"{d.id}@{d.digest}" for d in new})))
    _prune(store.parent)
    return render(path, new)


def reset(call: dict) -> None:
    """A compaction: the (session, agent)'s shown set goes, so its next in-scope edit shows each doc again."""
    store = state_file(call)
    if store is not None:
        store.unlink(missing_ok=True)


def main(root: Path, stdin=None) -> int:
    try:
        call = json.loads((stdin or sys.stdin).read())
        event = call.get("hook_event_name") or "PreToolUse"
        if event == "SessionStart":
            if call.get("source") == "compact":
                reset(call)
            return 0
        context = edit(call, root)
        if context:
            print(json.dumps({"hookSpecificOutput": {"hookEventName": event, "additionalContext": context}}))
    except Exception:  # a hook never blocks a call
        return 0
    return 0
