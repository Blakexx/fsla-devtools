"""THE STARLARK LAYOUT LINT, every FSLA repository's (`bazel/private/build/layout.bzl`'s `starlark_layout_test`, in each
gate): the repository's `.bzl` files keep the standard layout, so an edit to a build rule never re-fetches a repository.
Bazel keys a fetched repository on the file that defines its rule and on everything that file loads.

    python -m fsla_devtools.starlark_layout --sources LIST --module NAME

Standard library only (it runs on a workspace's own interpreter too, from the environment extension's `hermetic`
repository). Each file is read with Python's `ast`, which parses Starlark's syntax. It refuses:
- a file that defines both build rules (`rule(`, `aspect(`) and repository rules (`repository_rule(`,
  `module_extension(`);
- a file defining a `repository_rule` that loads anything but fsla-devtools' `bazel/private/repo/common.bzl` and
  `@bazel_tools//tools/build_defs/repo:{http,utils}.bzl`;
- a public `defs.bzl` (one under no `private/` directory) that defines a rule rather than re-exporting it.

Every refusal names the file and the fix.
"""
from __future__ import annotations

import argparse
import ast
import sys
from pathlib import Path

#: what defines a build rule, and what defines a repository rule or the extension that makes repositories
BUILD = ("rule", "aspect")
REPOSITORY = ("repository_rule", "module_extension")
#: what a file defining a repository rule may load: the one shared helper and Bazel's own repository helpers
HELPER = "@fsla_devtools//bazel/private/repo:common.bzl"
ALLOWED = (HELPER, "@bazel_tools//tools/build_defs/repo:http.bzl", "@bazel_tools//tools/build_defs/repo:utils.bzl")


def own_path(listed: str) -> str:
    """A source's path in its repository: a runfiles path of another repository (`../<repo>/<path>`) loses its prefix."""
    if listed.startswith("../"):
        return listed[3:].partition("/")[2]
    return listed


def canonical(label: str, path: str, module: str) -> str:
    """A load's label in one spelling: a package-relative label (`:common.bzl`) by the file's directory, a label of the
    main repository (`//bazel/...`) by the module's name."""
    if label.startswith(":"):
        directory = path.rpartition("/")[0]
        label = f"//{directory}{label}"
    if label.startswith("//"):
        label = f"@{module}{label}"
    return label.replace("@@", "@")


def calls(tree: ast.AST) -> set[str]:
    """The names of the rule-defining builtins a file calls, anywhere in it."""
    return {node.func.id for node in ast.walk(tree)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in BUILD + REPOSITORY}


def loads(tree: ast.Module) -> list[str]:
    """The labels a file loads (its top-level `load(...)` statements)."""
    return [node.value.args[0].value for node in tree.body
            if isinstance(node, ast.Expr) and isinstance(node.value, ast.Call)
            and getattr(node.value.func, "id", None) == "load" and node.value.args
            and isinstance(node.value.args[0], ast.Constant)]


def check(path: str, text: str, module: str) -> list[str]:
    """One file's refusals, each naming the file and the fix."""
    try:
        tree = ast.parse(text, filename=path)
    except SyntaxError as e:
        return [f"{path}:{e.lineno}: not parseable as Starlark ({e.msg}): the lint reads every .bzl"]
    found = []
    called = calls(tree)
    build, repository = sorted(called & set(BUILD)), sorted(called & set(REPOSITORY))
    if build and repository:
        found.append(f"{path}: defines build rules ({', '.join(build)}) and repository rules ({', '.join(repository)}) in "
                     "one file, so a build rule's edit re-fetches every repository it makes: move the repository rules to "
                     "a file of their own under bazel/private/repo/ (one repository rule a file)")
    if "repository_rule" in called:
        for label in loads(tree):
            if canonical(label, path, module) not in ALLOWED:
                found.append(f"{path}: defines a repository rule and loads {label}, which keys its repositories on that "
                             f"file too: move what it needs into the rule's own file, or into {HELPER} -- a repository "
                             "rule's file loads only that helper and @bazel_tools' repo http.bzl and utils.bzl")
    parts = path.split("/")
    if parts[-1] == "defs.bzl" and "private" not in parts[:-1] and called:
        found.append(f"{path}: the public defs.bzl defines {', '.join(sorted(called))}: define it in a file under "
                     "bazel/private/ and re-export it here (`load(...)`, then `name = _name`)")
    return found


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--sources", type=Path, required=True, help="a file listing the Starlark sources, one a line")
    ap.add_argument("--module", required=True, help="the repository's module name (`native.module_name()`)")
    a = ap.parse_args(argv)
    listed = sorted({f for f in a.sources.read_text().split() if f.endswith(".bzl")})
    found = [line for f in listed for line in check(own_path(f), Path(f).read_text(), a.module)]
    for line in found:
        print(line)
    print(f"starlark_layout: {len(listed)} Starlark sources; {len(found)} finding(s)")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
