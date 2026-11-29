"""THE HERMETIC CHECK, every FSLA repository's one lint of its graph (`bazel/defs.bzl`'s `hermetic_test`, in each
gate): every tool an action runs is pinned, and the machine gives only what the allowlists name, each entry with why.

    python -m fsla_devtools.hermetic --rows LIST --lock MODULE.bazel.lock --bazelrc .bazelrc --sources LIST
                                     --allowlist F [--allowlist F...] [--cc]

It reads, and refuses:
- THE ACTIONS under the gate's targets, as the aspect wrote them (each action's mnemonic, command line, environment, a
  written file's text and the repositories its inputs come from): a MACHINE PATH anywhere in them (a home directory, the
  store's venvs under it -- `fsla_devtools.results.store`'s pattern, the one the results store refuses in a record),
  which would key the action by the machine it was analysed on, unless a `machine` entry names it exactly (a path of
  an image the graph builds, never of this machine); a MACHINE TOOL, an absolute path under the machine's own
  directories (`/bin`, `/usr`, `/opt`, `/etc`, `/lib`, `/sbin`) no `machine` entry names (a path, or a directory ending
  `/`); and an input from a MACHINE REPOSITORY (`local_config_*`, what Bazel detects on the machine: its C++ toolchain
  above all) no `repositories` entry names.
- THE REPOSITORY RULES, through what Bazel records of them: every module extension's recorded inputs in
  `MODULE.bazel.lock` (`FILE:` and `ENV:` entries), each a file of a module or a variable an `environment` entry names;
  and, since the lockfile records no tool a repository rule runs, the Starlark sources for a `rctx.which("<tool>")` or
  `rctx.execute(["<tool>", ...])` naming a tool by its bare name, which a `tools` entry must name (a pinned tool is
  named by its path, `rctx.path(...)`, and never matches).
- with `--cc`, a `.bazelrc` that lets rules_cc detect the machine's compiler: it keeps
  `--repo_env=BAZEL_DO_NOT_DETECT_CPP_TOOLCHAIN=1`, so the one C++ toolchain is the pinned one.
- with `--sandbox`, a `.bazelrc` without THE HERMETIC SANDBOX (`SANDBOX_FLAGS`: only an action's declared inputs and
  the allowlist's `mounts` are visible to it, no network), or with a `--sandbox_add_mount_pair` no `mounts` entry names:
  every layer line mounts one of THE SHELL LAYER's directories (`fsla_devtools.shell_layer.DIRECTORIES`) at itself from
  the set the pin (`--shell-layer`) and the module's allowlist's program entries make (`shell_layer.key`: the set's
  path names it, so a line of another image or another program list is refused), and every other is a MACHINE path a
  `mounts` entry names `host:<path>` (`host:<source>:<target>` where they differ) -- a host input the sandbox reads,
  with why; a program entry (a path, or `dpkg:<package>`) belongs to the module's allowlist alone, the one set's;
  and AN OPT-OUT -- a target's `no-sandbox`, `local`, `requires-network`, `no-remote-exec` or `external` tag, as the
  aspect reads `ctx.rule.attr.tags` -- that no `opt_outs` entry names, by the target's label or its rule's kind
  (`kind:<rule>`); and AN OPT-OUT WRITTEN IN STARLARK -- an `execution_requirements` of an action (`ctx.actions.run`,
  `run_shell`), which the aspect cannot read (an action's `execution_info` is behind a legacy-API flag): the check reads
  the `.bzl` sources for it, refusing a literal dict that holds an opt-out key (`no-sandbox`, `no-remote-exec`, `local`,
  `no-cache`, ...) and a value it cannot read (a variable, a call), unless an `opt_outs` entry `file:<the file's path>`
  names that file with why -- a file of another repository by its own name, `file:@<repository>//<path>`, so the
  module's default allowlist names its own files the same in every workspace (`file:@fsla_devtools//...`, which in
  this module's own workspace is the main repository's file). The flags live in the workspace's own rc, never the front
  door's: a bundle builds an old commit by its own pins, whose undeclared inputs a hermetic sandbox would break.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

from . import shell_layer
from .results.store import machine_paths

#: an absolute path under the machine's own directories, as a word or inside one (`PATH=/bin:/usr/bin`, `#!/bin/bash`),
#: never a segment of a relative path (`external/gawk+/libawk.a`, `$(dirname X)/bin/python3`)
_MACHINE_TOOL = re.compile(r"(?<![\w.$})}~+/-])/(?:bin|sbin|usr|opt|etc|lib|lib64)(?![\w.+-])(?:/[\w.+-]+)*")
#: a repository Bazel makes by detecting the machine
_MACHINE_REPOSITORY = re.compile(r"^local_config_")
#: a repository rule's machine tool: `rctx.which("git")`, `rctx.execute(["sha256sum", ...])`
_WHICH = re.compile(r"\b(?:rctx|repository_ctx|mctx|module_ctx)\.which\(\s*\"([^\"]+)\"")
_EXECUTE = re.compile(r"\b(?:rctx|repository_ctx|mctx|module_ctx)\.execute\(\s*\[\s*\"([^\"]+)\"")
#: the setting that keeps rules_cc from detecting the machine's compiler
_NO_DETECT = re.compile(r"^\s*(?:common|build)\s+--repo_env=BAZEL_DO_NOT_DETECT_CPP_TOOLCHAIN=1\s*$", re.M)
#: an allowlist's sections, each `{entry: why}`
SECTIONS = ("machine", "repositories", "environment", "tools", "mounts", "opt_outs")
#: THE HERMETIC SANDBOX, every flag of it a workspace's `.bazelrc` holds (`--sandbox`)
SANDBOX_FLAGS = ("--experimental_use_hermetic_linux_sandbox",
                 "--sandbox_default_allow_network=false", "--spawn_strategy=linux-sandbox,local")
#: the tags that take a target out of the sandbox, the cache or the remote executor's reach
OPT_OUTS = ("no-sandbox", "local", "requires-network", "no-remote-exec", "external")
#: the keys of an action's `execution_requirements` that take it out of the sandbox, the cache or the remote executor
EXECUTION_OPT_OUTS = OPT_OUTS + ("no-cache", "no-remote", "no-remote-cache")
_EXECUTION = re.compile(r"\bexecution_requirements\b\s*=\s*")
#: an rc line's options, for any command
_RC_LINE = re.compile(r"^\s*(?:common|build|test|run)\s+(.*)$", re.M)


def _allowed(path: str, machine: dict[str, str]) -> bool:
    return path in machine or any(entry.endswith("/") and path.startswith(entry) for entry in machine)


def _repository(canonical: str) -> str:
    """A repository by its own name (`rules_cc++cc_configure_extension+local_config_cc` -> `local_config_cc`)."""
    return canonical.replace("~", "+").rstrip("+").split("+")[-1]


def actions(rows: list[dict], allow: dict) -> list[str]:
    """Every finding over the actions' rows: the mnemonic, the owner, what was found and where."""
    found = []
    for row in rows:
        where = f"{row['mnemonic']} of {row['owner']}"
        texts = [("the command line", " ".join(row.get("argv") or [])),
                 ("the environment", " ".join(f"{k}={v}" for k, v in sorted((row.get("env") or {}).items()))),
                 ("the written file", row.get("content") or "")]
        for part, text in texts:
            for path in machine_paths(text):
                if path not in allow["machine"]:
                    found.append(f"{where}: a machine path in {part}: {path}")
            for path in sorted(set(_MACHINE_TOOL.findall(text))):
                if not _allowed(path, allow["machine"]):
                    found.append(f"{where}: a machine tool in {part}, not in the allowlist: {path}")
        for repo in row.get("repositories") or []:
            name = _repository(repo)
            if _MACHINE_REPOSITORY.match(name) and name not in allow["repositories"]:
                found.append(f"{where}: an input from the machine's repository {name}, not in the allowlist")
    return sorted(set(found))


def lockfile(lock: dict, allow: dict) -> list[str]:
    """Every module extension's recorded `FILE:` and `ENV:` input: a module's file (`@@repo//path`), or a variable the
    allowlist names."""
    found = []
    for extension, platforms in sorted(lock.get("moduleExtensions", {}).items()):
        for entry in (e for p in platforms.values() for e in p.get("recordedInputs", [])):
            kind, _, what = entry.partition(":")
            name = what.split(" ", 1)[0]
            if kind == "FILE" and not name.startswith("@@"):
                found.append(f"{extension}: reads the machine's file {name} (MODULE.bazel.lock)")
            elif kind == "ENV" and name not in allow["environment"]:
                found.append(f"{extension}: reads the machine's variable {name}, not in the allowlist (MODULE.bazel.lock)")
    return found


def sources(files: list[Path], allow: dict) -> list[str]:
    found = []
    for f in files:
        text = f.read_text()
        for pattern in (_WHICH, _EXECUTE):
            for m in pattern.finditer(text):
                if m.group(1) not in allow["tools"]:
                    line = text.count("\n", 0, m.start()) + 1
                    found.append(f"{f}:{line}: a repository rule runs the machine's `{m.group(1)}`, not in the allowlist: "
                                 "fetch it by a pin, or name it there with why the machine gives it")
    return found


def mount(pair: str, allow: dict, set_key: str | None) -> str | None:
    """A `--sandbox_add_mount_pair` value's finding: one of the shell layer's directories, at itself, from the set of
    `set_key`; or a machine path a `mounts` entry names `host:<path>`; else what is wrong with it."""
    found, path, target = shell_layer.split(pair)
    lines = "`python3 -m fsla_devtools.shell_layer --lines`"
    if found is None:
        key = f"host:{path}" if path == target else f"host:{path}:{target}"
        if key in allow["mounts"]:
            return None
        layer = (f": the shell layer's is `--sandbox_add_mount_pair={shell_layer.ROOT}/{set_key}{target}:{target}`"
                 if set_key and target in shell_layer.DIRECTORIES else "")
        return (f".bazelrc: mounts the machine's {path} into every sandbox, which no `mounts` entry names "
                f"(`{key}`) with why{layer}")
    if found != set_key:
        return (f".bazelrc: mounts {target} from the shell layer's set {found[:12]}, not {(set_key or 'none')[:12]}, the "
                f"one the pin and the allowlist's programs make: its lines are {lines}'s")
    if path != target or target not in shell_layer.DIRECTORIES:
        return (f".bazelrc: mounts the set's {path} at {target}: a line mounts one of the set's directories "
                f"({', '.join(shell_layer.DIRECTORIES)}) at itself, {lines}")
    return None


def sandbox(bazelrc: str, rows: list[dict], allow: dict, set_key: str | None = None) -> list[str]:
    """The hermetic sandbox's findings: a flag the rc lacks, a mount that is neither of the shell layer's set `set_key`
    nor a named host input, an opt-out the allowlist does not name (by the target's label, or `kind:<its rule's
    kind>`)."""
    words = [w.strip("'\"") for m in _RC_LINE.finditer(bazelrc) for w in m.group(1).split()]
    found = [f".bazelrc: the hermetic sandbox is off: add `build {flag}` (an action sees only its inputs and the "
             "allowlist's mounts)" for flag in SANDBOX_FLAGS if flag not in words]
    pairs = [word.split("=", 1)[1] for word in words if word.startswith("--sandbox_add_mount_pair=")]
    found += [finding for pair in pairs if (finding := mount(pair, allow, set_key)) is not None]
    for row in rows:
        for tag in sorted(set(row.get("tags") or []) & set(OPT_OUTS)):
            if row["owner"] not in allow["opt_outs"] and f"kind:{row.get('kind')}" not in allow["opt_outs"]:
                owner, kind = row["owner"], f"kind:{row.get('kind')}"
                found.append(f"{owner} ({row.get('kind')}): `{tag}` takes it out of the hermetic sandbox; no `opt_outs` "
                             f"entry names it -- drop the tag, or name `{owner}` or `{kind}` there with why")
    return sorted(set(found))


def _literal(text: str, start: int) -> str | None:
    """The dict literal `{...}` that begins at `start` (balanced, strings skipped), or None where the text there is not one."""
    if text[start:start + 1] != "{":
        return None
    depth, i, quote = 0, start, ""
    while i < len(text):
        c = text[i]
        if quote:
            if c == "\\":
                i += 1
            elif c == quote:
                quote = ""
        elif c in "\"'":
            quote = c
        elif c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return text[start:i + 1]
        i += 1
    return None


#: THE MODULE'S OWN NAME, by which its default allowlist names its files in every workspace (`file:@fsla_devtools//...`)
MODULE = "fsla_devtools"


def file_names(f: Path, module_is_main: bool) -> set[str]:
    """The `opt_outs` entries that name the Starlark file `f` (a short path): `file:<path>` as it is listed, and, for a
    file of another repository (`../<canonical>/<path>`), `file:@<its own name>//<path>` -- or for the main repository's
    file where this module is the main repository (`module_is_main`), `file:@fsla_devtools//<path>`."""
    names = {f"file:{f}"}
    parts = f.parts
    if parts and parts[0] == "..":
        own = parts[1].replace("~", "+").rstrip("+").split("+")[-1]
        names.add(f"file:@{own}//{'/'.join(parts[2:])}")
    elif module_is_main:
        names.add(f"file:@{MODULE}//{f}")
    return names


def execution(files: list[Path], allow: dict, module_is_main: bool = False) -> list[str]:
    """The opt-outs the Starlark sources write as an action's `execution_requirements`: a literal dict with an opt-out
    key, or a value that is no literal (so unreadable), in a file no `opt_outs` entry names (`file_names`)."""
    found = []
    for f in files:
        if file_names(f, module_is_main) & set(allow["opt_outs"]):
            continue
        text = f.read_text()
        for m in _EXECUTION.finditer(text):
            if "#" in text[text.rfind("\n", 0, m.start()) + 1:m.start()]:
                continue  # a comment's mention
            at = text.count("\n", 0, m.start()) + 1
            literal = _literal(text, m.end())
            if literal is None:
                found.append(f"{f}:{at}: an action's `execution_requirements` is no dict literal, so its opt-outs cannot "
                             f"be read: write it as a literal, or name `file:{f}` in `opt_outs` with why")
                continue
            keys = sorted(set(re.findall(r"[\"']([\w-]+)[\"']\s*:", literal)) & set(EXECUTION_OPT_OUTS))
            if keys:
                found.append(f"{f}:{at}: an action's `execution_requirements` opts out of the hermetic sandbox "
                             f"({', '.join(keys)}); no `opt_outs` entry names `file:{f}` -- drop it, or name the file "
                             "there with why")
    return found


def merged(paths: list[Path]) -> dict:
    """The allowlists, the module's default first and then the repository's own, each entry with its reason."""
    allow = {section: {} for section in SECTIONS}
    for path in paths:
        for section, entries in json.loads(path.read_text()).items():
            if section not in allow:
                raise SystemExit(f"{path}: `{section}` is no allowlist section ({', '.join(SECTIONS)})")
            for entry, why in entries.items():
                if not isinstance(why, str) or not why.strip():
                    raise SystemExit(f"{path}: `{section}`'s {entry} states no reason")
                allow[section][entry] = why
    return allow


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--rows", type=Path, required=True, help="a file listing the aspect's row files, one a line")
    ap.add_argument("--lock", type=Path, required=True, help="the workspace's MODULE.bazel.lock")
    ap.add_argument("--bazelrc", type=Path, required=True, help="the workspace's .bazelrc")
    ap.add_argument("--sources", type=Path, required=True, help="a file listing the Starlark sources, one a line")
    ap.add_argument("--allowlist", type=Path, action="append", default=[], help="an allowlist, in order")
    ap.add_argument("--cc", action="store_true", help="the workspace compiles C++: its one toolchain is the pinned one")
    ap.add_argument("--sandbox", action="store_true", help="the workspace builds in the hermetic sandbox: its rc, mounts "
                    "and opt-outs are checked")
    ap.add_argument("--shell-layer", type=Path, help="the shell layer's pin (pins/devbox_base_pin.json): with the "
                    "first allowlist's programs, the set the rc's mounts name")
    a = ap.parse_args(argv)
    allow = merged(a.allowlist)
    rows = [row for listed in a.rows.read_text().split() for row in json.loads(Path(listed).read_text())]
    starlark = [Path(f) for f in a.sources.read_text().split()]
    found = actions(rows, allow) + lockfile(json.loads(a.lock.read_text()), allow) + sources(starlark, allow)
    if a.cc and not _NO_DETECT.search(a.bazelrc.read_text()):
        found.append(".bazelrc: the machine's C++ toolchain is detectable: keep "
                     "`common --repo_env=BAZEL_DO_NOT_DETECT_CPP_TOOLCHAIN=1`, the one C++ toolchain is the pinned one")
    if a.sandbox:
        own = [json.loads(path.read_text()).get("mounts", {}) for path in a.allowlist]
        set_key = (shell_layer.key(json.loads(a.shell_layer.read_text()), shell_layer.programs(own[0]))
                   if a.shell_layer and own else None)
        found += [f"{path}: `mounts` names the shell layer's program {entry}, which only fsla-devtools' allowlist (the "
                  "one set's) names: declare the input, or add it there"
                  for path, mounts in zip(a.allowlist[1:], own[1:], strict=True) for entry in shell_layer.programs(mounts)]
        #: the module's default allowlist comes first: listed from the main repository, this module is the workspace
        module_is_main = bool(a.allowlist) and a.allowlist[0].parts[:1] != ("..",)
        found += sandbox(a.bazelrc.read_text(), rows, allow, set_key) + execution(starlark, allow, module_is_main)
    for line in found:
        print(line)
    print(f"hermetic: {len(rows)} actions, {len(starlark)} Starlark sources, the lockfile's extensions; "
          f"{len(found)} finding(s)")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
