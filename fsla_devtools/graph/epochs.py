"""A SESSION'S EPOCH (T394; Blake, 2026-12-03: strict box affinity -- a box lost restarts the whole group together on one new
box, and the rounds the lost box finished are discarded). The assembly of a session's rounds refuses rounds from more than
one box (`fsla_devtools.timing.rounds`), but the lost box's finished rounds stay in Bazel's action caches, where a rerun of
the same build finds them again. So the build is re-run with the session's rounds keyed anew:

- the assembly's refusal names the session by one marker line (`MARKER`, its affinity key: the session's label);
- the front door (`fsla_devtools.graph.front_door`) reads it from the build's stderr, bumps THE EPOCH of that key in the
  workspace's epoch file (`bump`) and runs the build again, at most `RESTARTS` times; every later build of the workspace
  carries the epochs (`ENV`, as `--action_env`, which only a rule that reads `ctx.configuration.default_shell_env` sees);
- a session's round actions (bazel/private/build/session.bzl) read their own key's epoch, from epoch 1 on, into their
  environment (`ROUND_ENV`), so exactly that session's rounds -- all of them, together -- get a new action key (no cache,
  local or remote, serves the old box's results) and their fresh results are cached under it. An epoch 0 key adds nothing,
  so a session never refused is keyed as it always was.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import tempfile
from pathlib import Path

#: the build's `--action_env` variable: the epochs as JSON, `{key: n}`; set only where a workspace has one
ENV = "FSLA_ROUND_EPOCHS"
#: the round action's environment variable naming its session's epoch (from 1)
ROUND_ENV = "FSLA_ROUND_EPOCH"
#: the line the assembly's refusal of rounds from more than one box prints, then the session's affinity key
MARKER = "fsla-affinity-stale"
#: how many times one command re-runs its build after such a refusal
RESTARTS = 2

_LINE = re.compile(rf"^{MARKER} (\S+)\s*$", re.MULTILINE)


def stale_keys(text: str) -> list[str]:
    """The affinity keys the marker lines of Bazel's output name, in order, once each."""
    return list(dict.fromkeys(_LINE.findall(text.replace("\r", ""))))


def read(path: Path) -> dict[str, int]:
    """The epochs `path` holds (none where it is absent or unreadable)."""
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return {k: v for k, v in data.items() if isinstance(k, str) and isinstance(v, int) and v > 0} \
        if isinstance(data, dict) else {}


def bump(path: Path, keys: list[str]) -> dict[str, int]:
    """Each of `keys` one epoch on in the file `path` (written through a rename); the epochs."""
    epochs = read(path)
    for key in keys:
        epochs[key] = epochs.get(key, 0) + 1
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    with os.fdopen(fd, "w") as out:
        out.write(json.dumps(epochs, sort_keys=True))
    os.replace(tmp, path)
    return epochs


def rc_line(epochs: dict[str, int]) -> str:
    """The rc line that gives a build its epochs ("" where there are none)."""
    flag = f"--action_env={ENV}={json.dumps(epochs, sort_keys=True, separators=(',', ':'))}"
    return f"build {shlex.quote(flag)}\n" if epochs else ""
