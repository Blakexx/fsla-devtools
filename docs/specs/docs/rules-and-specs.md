---
id: docs/rules-and-specs
spec: A rule or a spec is one file with a front matter, the shared rules live once here, and the gate's check and the edit hook read the same files.
applies-to:
  - "fsla_devtools/rules/**"
  - "bazel/private/repo/rules_code.bzl"
---
## What

### The rules and specifications

A repository's docs are three kinds: guides (plain pages under docs/guides/: how to do a thing properly), rules (under
docs/rules/, by area: what every change in their paths must do) and specifications (under docs/specs/, by topic: what
something is and why it is so). `fsla_devtools.rules` holds the form of a rule and a spec, the rules every repository
shares, the check each gate runs, the edit hook and the one-liners for a brief. A rule or spec is one file, a front
matter and then its body:

```
---
id: kernels/uniform-switch
rule: Every CTA-uniform branch on structure is a uniform switch over a generated set.
applies-to:
  - "csrc/src/**"
enforced-by: //tools/lint:drift_guards
guide: docs/guides/switches.md
---
## Good
...
## Bad
...
```

`id` is lowercase words joined by `-` and `/`, unique among the repository's docs and the shared rules. `rule:` or
`spec:` (exactly one: the file's kind, whose folder it sits in) is the one-line statement, which a brief shows alone.
`applies-to` is the paths it governs, globs from the repository's root (`*` within a path segment, `**` across segments,
`?` one character), as a list or one glob inline. A rule's `enforced-by` names the gate, lint or hook target that
enforces it, or `review:` and why it cannot be mechanical. `guide` (optional) names the guide holding the how. A rule's
body holds a `## Good` and a `## Bad` example, a spec's a `## What` and a `## Why`; every why a spec states is its
owner's.

**The shared rules** live once, in `fsla_devtools/rules/shared/` (the documentation rules: a doc states the current
state only, a change keeps true the docs it touches, docs have the form above; the agent rules: answer before building, briefs, no polling waits, never
`--no-verify`, refuse and not choose; and that the process stays out of the repository), and apply in every repository beside its
own; a shared glob that matches nothing in a repository does not apply there.

**The check**, `python -m fsla_devtools.rules check` (this workspace's `rules` test, and every repository's: a
`tree_test` of the command over its tree, `git = True`, or, in a workspace with no environment of this module's, `rules_test`
over the `rules` tag's copy of the code, in the checkout), refuses a file out of form, a doc outside its kind's folder, a
guide the tree does not hold, an id two docs carry, and a glob of the repository's own docs that matches no tracked file
(a stale path). A refusal is a line `RULES REFUSED: path: what`.

**The edit hook**, `python -m fsla_devtools.rules hook` (the call on stdin): on an Edit, Write, MultiEdit or NotebookEdit
of a path of the repository, every rule and spec whose globs match it is put in the agent's context in full -- the
statement, the enforcement, the guide, the body -- once a session and agent. The shown set is one file per (session id,
agent id) under `$XDG_STATE_HOME/fsla-devtools/rules/` (`~/.local/state` without it; `FSLA_RULES_STATE` names another
folder): a subagent's call carries its parent's session id and its own `agent_id`, the main thread's none. A doc is
keyed by its id and its content's digest, so one edited since it was shown is shown again. On SessionStart with source
`compact` the hook clears the compacted agent's set, so its next in-scope edit shows the docs again. A repository wires
it through its hook dispatcher, for PreToolUse (Edit, Write, MultiEdit, NotebookEdit) and SessionStart, as a script of
its checkout that runs the hook from the fsla-devtools commit the checkout pins (the front door stub's `devtools`):

```python
#!/usr/bin/env python3
"""The rules and specs edit hook: fsla_devtools.rules' hook, from the fsla-devtools commit this checkout pins."""
import importlib.util
import sys
from importlib.machinery import SourceFileLoader
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
loader = SourceFileLoader("front_door_stub", str(ROOT / "bazel" / "bazel"))
stub = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(stub)
sys.path.insert(0, str(stub.devtools(ROOT)))
from fsla_devtools.rules import hook  # noqa: E402

sys.exit(hook.main(ROOT))
```

**The one-liners for a brief**: `python -m fsla_devtools.rules for PATH...` prints `<kind> <id>: <statement>` for every
rule and spec applying to the paths (a directory: to any tracked file under it); `--root` names the repository when the
command runs outside it.

## Why

Blake (2026-12-01): "i think we can fold explanations and specifications into one class of docs, just called specifications. and we say specifications must contain explanations of why they are the way they are, and the why must come from / be approved by me, not vibed by an agent".

Blake (2026-12-01): "ok then we dont need a parallel tree, we can just have like specs/kernels specs/interface etc".
