"""THE RULES AND THE SPECIFICATIONS, every FSLA repository's: their file form, where they live and which apply to a path.

A repository's docs are three kinds. A GUIDE (`docs/guides/`) is a plain page: how to do a thing properly. A RULE
(`docs/rules/<area>/<name>.md`) states what every change in its paths must do; a SPECIFICATION (`docs/specs/<topic>/
<name>.md`) states what something is and why it is so. A rule or a spec is one file: a front matter, then its body.

    ---
    id: documentation/current-state
    rule: Docs state the repository's current state only.
    applies-to:
      - "**/*.md"
    enforced-by: review: whether a sentence narrates history is judgment
    guide: docs/guides/writing.md
    ---
    ## Good
    ...
    ## Bad
    ...

- `id`: lowercase words joined by `-` and `/`, unique among the repository's rules and specs and the shared rules.
- `rule:` or `spec:` (exactly one, which is the file's kind and must match its folder): the one-line statement.
- `applies-to`: the paths it governs, globs relative to the repository's root (`*` within a path segment, `**` across
  segments, `?` one character), as a list of `- glob` lines or one glob inline. A repository's own glob that matches
  no tracked file is a stale path, refused.
- `enforced-by` (a rule's, required): the gate, lint or hook target that enforces it, or `review: <why it cannot be
  mechanical>`.
- `guide` (optional): the guide that holds the how, a path in the repository (a shared rule's, in the shared folder).
- The body: a rule's holds a `## Good` and a `## Bad` example, a spec's a `## What` and a `## Why`.

THE SHARED RULES live once, in this package's `shared/` folder, and apply in every repository beside its own; a shared
glob that matches nothing in a repository does not apply there. The gate's check is `check.py`, the edit hook
`hook.py`, the command line `__main__.py`. Standard library only.
"""
from __future__ import annotations

import hashlib
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

#: the shared rules, every repository's
SHARED = Path(__file__).resolve().parent / "shared"
#: each kind's folder in a repository
FOLDERS = {"rule": "docs/rules", "spec": "docs/specs"}
#: the front matter's keys: every kind's, and each kind's own
KEYS = {"rule": ("id", "rule", "applies-to", "enforced-by", "guide"), "spec": ("id", "spec", "applies-to", "guide")}
REQUIRED = {"rule": ("id", "rule", "applies-to", "enforced-by"), "spec": ("id", "spec", "applies-to")}
#: the headings each kind's body holds
SECTIONS = {"rule": ("Good", "Bad"), "spec": ("What", "Why")}
FENCE = "---"
ID = re.compile(r"[a-z0-9]+(?:[-/][a-z0-9]+)*")
KEY = re.compile(r"([a-z][a-z-]*):(?:\s+(.*))?$")
ITEM = re.compile(r"\s*-\s+(.+)$")
REVIEW = "review:"


class FormError(ValueError):
    """A rule or spec file that does not have the form: the message names the file and its line."""


@dataclass(frozen=True)
class Doc:
    """One rule or spec: where it is (a repository path, or `shared/...` for a shared rule), its front matter, its body."""
    path: str
    kind: str
    id: str
    statement: str
    applies_to: tuple[str, ...]
    enforced_by: str
    guide: str
    body: str
    shared: bool

    @property
    def digest(self) -> str:
        """The content's short digest: a doc changed since it was shown is shown again."""
        text = "\n".join((self.kind, self.id, self.statement, self.enforced_by, self.guide, self.body))
        return hashlib.sha256(text.encode()).hexdigest()[:12]

    def applies(self, path: str) -> bool:
        return any(glob_match(glob, path) for glob in self.applies_to)


def _unquote(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1]
    return value


def parse(text: str, path: str, shared: bool = False) -> Doc:
    """A rule or spec file's text as a Doc, or FormError naming the first thing out of form."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != FENCE:
        raise FormError(f"{path}:1: no front matter (the file starts with a `{FENCE}` line)")
    try:
        end = next(i for i in range(1, len(lines)) if lines[i].strip() == FENCE)
    except StopIteration:
        raise FormError(f"{path}:1: the front matter is never closed (a second `{FENCE}` line)") from None
    fields: dict[str, str | list[str]] = {}
    current = None
    for n in range(1, end):
        line = lines[n]
        if not line.strip():
            continue
        item = ITEM.match(line)
        if item and isinstance(fields.get(current), list):
            fields[current].append(_unquote(item.group(1)))
            continue
        key = KEY.match(line)
        if not key:
            raise FormError(f"{path}:{n + 1}: not a `key: value` line or a `- item` of a list")
        name, value = key.group(1), (key.group(2) or "").strip()
        if name in fields:
            raise FormError(f"{path}:{n + 1}: `{name}` twice")
        current = name
        fields[name] = ([_unquote(value)] if value else []) if name == "applies-to" else value
    kinds = [k for k in KEYS if k in fields]
    if len(kinds) != 1:
        raise FormError(f"{path}:1: the front matter names exactly one of `rule:` and `spec:` (its one-line statement)")
    kind = kinds[0]
    for name in fields:
        if name not in KEYS[kind]:
            raise FormError(f"{path}:1: `{name}` is no key of a {kind} (its keys: {', '.join(KEYS[kind])})")
    for name in REQUIRED[kind]:
        if not fields.get(name):
            raise FormError(f"{path}:1: a {kind} names `{name}`")
    if not ID.fullmatch(fields["id"]):
        raise FormError(f"{path}:1: id `{fields['id']}` is not lowercase words joined by `-` and `/`")
    for glob in fields["applies-to"]:
        if glob.startswith("/") or ".." in glob.split("/") or not glob:
            raise FormError(f"{path}:1: applies-to `{glob}` is not a path relative to the repository's root")
    enforced = fields.get("enforced-by", "")
    if enforced.startswith(REVIEW) and not enforced[len(REVIEW):].strip():
        raise FormError(f"{path}:1: `enforced-by: {REVIEW}` states why the rule cannot be mechanical")
    body = "\n".join(lines[end + 1:]).strip()
    headings = set(re.findall(r"^##\s+(\w+)", body, re.M))
    missing = [s for s in SECTIONS[kind] if s not in headings]
    if missing:
        raise FormError(f"{path}: a {kind}'s body holds " + " and ".join(f"`## {s}`" for s in SECTIONS[kind])
                        + f" (missing {', '.join(missing)})")
    return Doc(path=path, kind=kind, id=fields["id"], statement=fields[kind], applies_to=tuple(fields["applies-to"]),
               enforced_by=enforced, guide=fields.get("guide", ""), body=body, shared=shared)


def _translate(glob: str) -> str:
    out, i = [], 0
    while i < len(glob):
        if glob.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif glob.startswith("**", i):
            out.append(".*")
            i += 2
        elif glob[i] == "*":
            out.append("[^/]*")
            i += 1
        elif glob[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(glob[i]))
            i += 1
    return "".join(out)


def glob_match(glob: str, path: str) -> bool:
    """Whether a repository path matches an `applies-to` glob: `*` within a segment, `**` across them, `?` one character."""
    return re.fullmatch(_translate(glob), path) is not None


def tracked(root: Path) -> list[str]:
    """The repository's tracked files, as paths from its root."""
    out = subprocess.run(["git", "-C", str(root), "ls-files", "-z"], capture_output=True, check=True).stdout
    return [p for p in out.decode().split("\0") if p]


def files(root: Path, paths: list[str] | None = None) -> list[tuple[str, Path, bool]]:
    """Every rule and spec file the repository at `root` sees, as (its path, the file, shared): the shared rules, then
    the repository's own (its tracked `.md` files under `docs/rules/` and `docs/specs/`, or every one on disk where
    `paths` is None)."""
    found = [(f"shared/{p.relative_to(SHARED).as_posix()}", p, True) for p in sorted(SHARED.rglob("*.md"))]
    for folder in FOLDERS.values():
        if paths is None:
            own = sorted(p.relative_to(root).as_posix() for p in (root / folder).rglob("*.md"))
        else:
            own = sorted(p for p in paths if p.startswith(folder + "/") and p.endswith(".md"))
        found += [(p, root / p, False) for p in own]
    return found


def load(root: Path, paths: list[str] | None = None) -> tuple[list[Doc], list[str]]:
    """The repository's rules and specs and the shared rules, and the refusals of the files out of form."""
    docs, refusals = [], []
    for path, file, shared in files(root, paths):
        try:
            docs.append(parse(file.read_text(), path, shared))
        except (FormError, OSError, UnicodeDecodeError) as ex:
            refusals.append(str(ex))
    return docs, refusals


def applying(docs: list[Doc], path: str) -> list[Doc]:
    """The docs whose `applies-to` matches a repository path: rules first, each kind by id."""
    return sorted((d for d in docs if d.applies(path)), key=lambda d: (d.kind != "rule", d.id))
