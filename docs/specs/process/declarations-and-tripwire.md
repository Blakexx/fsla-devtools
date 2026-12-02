---
id: process/declarations-and-tripwire
spec: Every tracked path of a public repository is declared, and the tripwire refuses private-shaped content at each commit and push.
applies-to:
  - "fsla_devtools/mirror.py"
  - "fsla_devtools/tripwire.py"
  - ".githooks/**"
---
## What

### The declarations and the tripwire

Every FSLA repository is developed in public, with its whole history. `.github/declarations.json` in a repository
declares every tracked path (`ships` lists path prefixes; a path is declared when it is an entry or falls under one),
and `python -m fsla_devtools.mirror --check` refuses a tracked path under no entry, in the gate (`//:declarations`). Its other fields are
the tripwire's own: `allow` names shapes the repository's files may carry, each with its reason, `emails` the addresses
a file may carry (the author's), and `agent_files` whether `.claude/` and `CLAUDE.md` are refused at any depth (default
true; a code repository whose agent configuration is public declares `"agent_files": false`).

**The tripwire** refuses a private-shaped string: a home directory, the private scratch repository's name, an email
address other than the declared `emails` (`noreply` and `example` addresses never count), an IPv4 address (loopback and
the documentation ranges excepted, and a warpline loop's name, a quoted `loop ` and its dotted nesting path, which is no address), a cloud project or bucket identifier, a provider account or instance id, a ledger
event id, or a credential (GitHub, Hugging Face, Anthropic and AWS token shapes, a private key block); a credential can
never be allowed. Every pattern is spelled so that the tool's own text does not match it. `SCRATCHPAD.md` is always
refused. The checks run over the lines a change adds, so a violation is refused before it is history:
`python -m fsla_devtools.tripwire --staged` in the pre-commit hook, `--range A..B` (any `git log` revisions) in the
pre-push hook, over every commit patch by patch, so a secret added and removed inside the push still refuses it; `--tree`
reads HEAD whole. A refusal is a line `TRIPWIRE REFUSED: path:line: the check`.

```bash
python -m fsla_devtools.mirror --check       # every tracked path declared
```

A workspace gates it with a `declarations_test` (`bazel/defs.bzl`), which runs `fsla_devtools/mirror.py --check` (standard
library only) on the interpreter it names, in the checkout, outside the sandbox and never cached: `python` (an
environment's `:python`, or for a workspace with no environment of this module's rules_python's
`@rules_python//python/bin:python`), `tool` (the environment extension's `declarations` repository's `:mirror.py`) and
`anchor` (the workspace's `MODULE.bazel`).

## Why

Blake (2026-11-30): "the ledger stuff is not part of fsla, its our own internal process, so such rules shouldnt be checked into fsla source".
