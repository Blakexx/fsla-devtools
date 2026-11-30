"""THE PINNED SIBLINGS: every fsla-org repository a MODULE.bazel pins, at exactly the pinned commit, read-only, in one
known directory (`<dir>/<repo>@<commit>`, and `<dir>/pins.json`, {repo: [commit, ...]}). The composite action
`.github/actions/pinned-siblings` runs this file by path on a fresh runner, so the CI gate builds from the pinned commits
and the automated review's Read/Grep/Glob reach the code a pull request depends on.

A pin is a `git_override` or `environment.bundle` that names a `remote` and a `commit`, or an archive URL of a
repository's commit (`.../archive/<commit>.tar.gz`). The owner is `fsla-org` or `Blakexx` (the pins' older spelling of
the same repositories, which GitHub redirects); the checkout is always from fsla-org. A repository's pins to its own
name (`--self`) are not checked out. Standard library only: it runs before any environment exists."""
from __future__ import annotations

import argparse
import json
import os
import re
import stat
import subprocess
import sys
from pathlib import Path

OWNERS = ("fsla-org", "Blakexx")
_REPO = r"github\.com[/:](?:%s)/([A-Za-z0-9_.-]+?)(?:\.git)?" % "|".join(OWNERS)
_REMOTE = re.compile(r'remote\s*=\s*"[^"]*' + _REPO + r'"')
_COMMIT = re.compile(r'commit\s*=\s*"([0-9a-f]{40})"')
_ARCHIVE = re.compile(r'"https://' + _REPO + r'/archive/([0-9a-f]{40})\.tar\.gz"')


def _calls(text: str):
    """The parenthesized call bodies of a Starlark text, outermost first, by paren depth (strings and comments skipped)."""
    stack, start, i, n = [], 0, 0, len(text)
    while i < n:
        c = text[i]
        if c == "#":
            i = text.find("\n", i) if text.find("\n", i) >= 0 else n
            continue
        if c in "\"'":
            end = i + 1
            while end < n and text[end] != c:
                end += 2 if text[end] == "\\" else 1
            i = end + 1
            continue
        if c == "(":
            stack.append(i)
        elif c == ")" and stack:
            begin = stack.pop()
            if not stack:
                yield text[begin + 1:i]
        i += 1


def pins(module: str) -> dict[str, list[str]]:
    """{repo: [commit, ...]} for every fsla-org repository the module text pins, in order of appearance."""
    found: dict[str, list[str]] = {}

    def add(repo: str, commit: str) -> None:
        if commit not in found.setdefault(repo, []):
            found[repo].append(commit)

    for body in _calls(module):
        flat = re.sub(r"#[^\n]*", "", body)
        remote, commit = _REMOTE.search(flat), _COMMIT.search(flat)
        if remote and commit:
            add(remote[1], commit[1])
        for archive in _ARCHIVE.finditer(flat):
            add(archive[1], archive[2])
    return found


def checkout(repo: str, commit: str, where: Path, readonly: bool) -> None:
    where.mkdir(parents=True, exist_ok=True)
    git = ["git", "-C", str(where)]
    subprocess.run([*git, "init", "-q"], check=True)
    url = f"https://github.com/fsla-org/{repo}.git"
    subprocess.run([*git, "fetch", "-q", "--depth", "1", url, commit], check=True)
    subprocess.run([*git, "-c", "advice.detachedHead=false", "checkout", "-q", "--detach", "FETCH_HEAD"], check=True)
    if readonly:
        for root, dirs, files in os.walk(where):
            for name in [*dirs, *files]:
                path = Path(root, name)
                if not path.is_symlink():
                    path.chmod(path.stat().st_mode & ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))
        where.chmod(where.stat().st_mode & ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--module", default="MODULE.bazel", help="the MODULE.bazel to read the pins of")
    parser.add_argument("--dir", default="pinned", help="where the checkouts go")
    parser.add_argument("--self", default="", help="this repository's own name: never checked out")
    parser.add_argument("--writable", action="store_true", help="leave the checkouts writable (a build runs in one)")
    args = parser.parse_args(argv)
    found = {r: c for r, c in pins(Path(args.module).read_text()).items() if r != args.self}
    out = Path(args.dir)
    out.mkdir(parents=True, exist_ok=True)
    for repo, commits in found.items():
        for commit in commits:
            where = out / f"{repo}@{commit}"
            if not where.exists():
                checkout(repo, commit, where, not args.writable)
            print(f"{repo} {commit} -> {where}")
    (out / "pins.json").write_text(json.dumps(found, indent=1) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
