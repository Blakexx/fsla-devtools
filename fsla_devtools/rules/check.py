"""THE RULES' CHECK, run by each repository's gate (a `tree_test` of `python -m fsla_devtools.rules check`, in the
checkout): every rule and spec file -- the repository's own under `docs/rules/` and `docs/specs/`, and the shared rules --
has the form (`fsla_devtools.rules`), sits in its kind's folder, names a guide the tree holds, and carries an id no other
holds; and every glob of the repository's own `applies-to` matches at least one tracked file, so a rule or spec naming a
path that no longer exists is refused. Each refusal is a line `RULES REFUSED: path: what`.
"""
from __future__ import annotations

from collections import defaultdict
from pathlib import Path

from fsla_devtools.rules import FOLDERS, SHARED, Doc, glob_match, load, tracked


def check(root: Path) -> tuple[list[Doc], list[str]]:
    """The docs of the repository at `root` and the shared rules, and every refusal."""
    paths = tracked(root)
    docs, refusals = load(root, paths)
    holders = defaultdict(list)
    for doc in docs:
        holders[doc.id].append(doc.path)
        if not doc.shared and not doc.path.startswith(FOLDERS[doc.kind] + "/"):
            refusals.append(f"{doc.path}: a {doc.kind} sits under {FOLDERS[doc.kind]}/")
        if doc.guide and not ((SHARED / doc.guide).is_file() if doc.shared else doc.guide in paths):
            refusals.append(f"{doc.path}: guide `{doc.guide}` is no file of the "
                            + ("shared rules" if doc.shared else "repository"))
        if doc.shared:
            continue
        for glob in doc.applies_to:
            if not any(glob_match(glob, p) for p in paths):
                refusals.append(f"{doc.path}: applies-to `{glob}` matches no tracked file (a stale path)")
    for ident, where in sorted(holders.items()):
        if len(where) > 1:
            refusals.append(f"{where[1]}: id `{ident}` is also {where[0]}'s")
    return docs, refusals


def main(root: Path) -> int:
    docs, refusals = check(root)
    for refusal in refusals:
        print(f"RULES REFUSED: {refusal}")
    if not refusals:
        own = [d for d in docs if not d.shared]
        print(f"rules: {sum(d.kind == 'rule' for d in own)} rules and {sum(d.kind == 'spec' for d in own)} specs of "
              f"the repository and {len(docs) - len(own)} shared rules, in form")
    return 1 if refusals else 0
