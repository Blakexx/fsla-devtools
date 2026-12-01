"""THE RULES' COMMAND LINE, run from inside a repository (or naming it with `--root`):

    python -m fsla_devtools.rules check            the gate's check (check.py): exit 1 naming each refusal
    python -m fsla_devtools.rules for PATH...      the one-line statement of every rule and spec applying to the paths
                                                   (a directory: any tracked file under it), for a brief
    python -m fsla_devtools.rules hook             the edit hook (hook.py): the call on stdin
"""
from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

from fsla_devtools.rules import check, hook, load, tracked


def top(start: Path) -> Path:
    """The repository holding `start`: its git top level, or `start` itself outside one."""
    done = subprocess.run(["git", "-C", str(start), "rev-parse", "--show-toplevel"], capture_output=True, text=True)
    return Path(done.stdout.strip()) if done.returncode == 0 else start


def statements(root: Path, named: list[str]) -> list[str]:
    """`<kind> <id>: <statement>` of every doc applying to a named path or to a tracked file under a named directory."""
    docs, _ = load(root)
    files = tracked(root)
    found = {}
    for name in named:
        place = Path(name) if Path(name).is_absolute() else Path.cwd() / name
        try:
            path = place.resolve().relative_to(root.resolve()).as_posix()
        except ValueError:
            path = name
        under = [f for f in files if f.startswith(path.rstrip("/") + "/")] if path != "." else files
        for doc in docs:
            if any(doc.applies(p) for p in [path, *under]):
                found[(doc.kind != "rule", doc.id)] = f"{doc.kind} {doc.id}: {doc.statement}"
    return [found[k] for k in sorted(found)]


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="python -m fsla_devtools.rules", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", type=Path, help="the repository (default: the one holding the working directory)")
    parser.add_argument("command", choices=("check", "for", "hook"))
    parser.add_argument("paths", nargs="*")
    args = parser.parse_args(argv)
    root = (args.root or top(Path.cwd())).resolve()
    if args.command == "check":
        return check.main(root)
    if args.command == "hook":
        return hook.main(root)
    if not args.paths:
        parser.error("`for` names at least one path")
    for line in statements(root, args.paths):
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
