# fsla-devtools

The development tools every FSLA repository shares. Standard library only, so every venv, CI job and container can
carry it. It is a development dependency: nothing a user installs imports it.

| Module | What it is |
|---|---|
| `fsla_devtools.mirror` | the declarations (`.github/declarations.json`) and their check, run by each repository's gate (its `declarations` test), and the private-shaped content the tripwire refuses at each repository's commit and push hooks |
| `bazel/gate.bazelrc` | the gate config: `bazel test --config=gate //...` is every repository's gate: its CI gate and its nightly reproducibility build (`build`); the front door reads this file for every repository, and a repository's own needs are `build:gate` lines in its tracked `.bazelrc` |
| `.github/workflows/gate.yml` | the CI gate, one reusable workflow (`workflow_call`) every other repository calls from a short caller pinned to an exact commit of this repository, and this one calls through `./` (its own caller `ci-gate.yml`), on a push to the default branch; it runs the command above (input `fsla_candidate`: fsla at the pinned commit as the candidate, the bench's), and GitHub names its check `gate / gate` |
| `fsla_devtools.siblings` | the pinned siblings: every fsla-org repository a `MODULE.bazel` pins, checked out read-only at its pinned commit (the composite action `.github/actions/pinned-siblings` runs it, so the CI gate builds from them) |
| `fsla_devtools.tripwire` | the content checks over a staged diff or a pushed range, run by each repository's pre-commit and pre-push hooks |
| `fsla_devtools.docrefs` | the doc references: every citation a repository's docs make of its tree pinned to the content it was read against, run by each repository's `docrefs_test` |
| `fsla_devtools.rules` | the rules and specifications: their file form, the shared rules every repository inherits, the check each repository's gate runs, the edit hook that shows an agent the rules and specs of a path at its first edit there, and the one-liners for a brief, [below](#the-rules-and-specifications) |
| `fsla_devtools.cells` | the central cell registry: every input an FSLA measurement or test runs on (carry, layer, producer, QKV), its draw, its seed and the regime it proves, named once; bases and the cells derived from them; each cell's DESCRIPTION (its record and the digest of the code that draws it), a Bazel target (`@<cells>//:<cell>`), and its fields (`@<cells>//:cells.bzl`) |
| `fsla_devtools.timing` | the timing system: the session program a device action runs (`fsla_devtools.timing.session`: interleaved, its calls spread over the processes of each bundle and pooled, stored), over entries of one or several commits' bundles; the memory pass; the entry workers |
| `fsla_devtools.diff` | the diff: two sides over the same cells, each produced in its own bundle (`side`), compared under one rule (bit-identity, the per-slot clause rule, support equality) by a verdict (`verdict`), with a claim a gate can fail on -- a difference expected or refused |
| `fsla_devtools.results` | the results store's code: one file a sample under its producing target's label, every sample kept, in the data repository (fsla-results); its index and views, the verdict (whether a candidate's timing is a regression against a reference timed in the same sessions) and the dashboard |
| `fsla_devtools.instrument` | an instrument run: a tool over the files it reads, laid out as a tree of copies, its JSON (or its refusal) the output; what the `instrument` rule's action runs, and a store target's run for an instrument on the device |
| `fsla_devtools.record` | the record of a build output: the action of a `results_store` target that writes each output file as a sample directory, which its store step stores unless the store already holds it |
| `fsla_devtools.process` | `subprocess.run` for a command that starts processes of its own: a timeout or an interrupt stops the whole tree |
| `fsla_devtools.hermetic` | the hermetic check every workspace's gate runs (`hermetic_test`), [below](#the-hermetic-check) |
| `fsla_devtools.graph.worker` | THE ONE WORKER: the one image (the pinned action environment and a thin layer: NativeLink, Bazel's linux-sandbox, the host agent's file, every action's entrypoint) and one long-lived hardened container a worker -- the desk's CPU worker and each card's, a box's, Modal's sandbox -- each action holding the locks its declared needs name, under linux-sandbox with its provider's `sandbox` features, [below](#the-one-worker) |
| `fsla_devtools.graph.container` | the container-runtime interface (`host.container_runtime`): what starts a worker's container on the desk and on a box; Docker its one implementation, and nothing else names it |
| `fsla_devtools.config` | the dev config reader: one directory of JSON files a section, every key declared; the machine's `host`, `clock` and `store` sections every repository shares |
| `fsla_devtools.locks` | the machine's locks, each the host agent's: the GPU lock (one a card, exclusive or shared; a holder naming no card holds every card's), the quiet lock (builds shared, a measurement exclusive), the SM clock lock (a card's where nvidia-smi locks one card, else the machine's; counted by its holders) and the named file locks of the machine's own tools |
| `fsla_devtools.agent` | the host agent: one small process a machine (root on a desk through one sudoers rule, a system service on every box) offering a fixed list of operations over a unix socket -- every lock: the GPU lock, the quiet lock and the SM clock lock, which every action's worker takes as its action's needs name -- on every machine that builds (CI as its user); `bazel --agent`, [below](#the-host-agent) |
| `fsla_devtools.graph` | the build graph's shared machinery: the front door every repository's Bazel runs through and the router it starts (`router`: [the router](#the-router)), the reach table every store chain of the router and of a box is derived from (`cache_reach`: [the reach table](#the-reach-table)), the router's placer of every step, CPU and GPU, among the desk, its cards, BuildBuddy and the boxes (`placement`: [placement](#placement)), the GPU box behind a provider (`boxes`, `box_modal`, `box_nebius`, `box_sandbox`, `gpu`: [GPU boxes](#gpu-boxes)), the provider's warm-up of its own store from the workspaces' pinned archives (`warmup`, and `warm_store` run on the provider: [the warm-up](#the-warm-up)), the machine's devices from the dev config (`devices`: the `host_gpu` identity, the machine check's row), the bundles as their own cached builds (`bundle`: built by the front door, read by the `bundle` tag), the test tiers' sharding plugin, the unittest runner that fails a suite whose discovery found no test and runs one shard of it under Bazel's sharding (`suite`), the nightly reproducibility check (`repro`: two clean builds' executed outputs compared by path and digest) |
| `fsla_devtools.pinned` | the pinned releases a machine installs outside the graph (`host.tools_dir`, each by its pin's digest: the router's NativeLink among them), and the bootstrap: `python3 bazel/bazel --bootstrap`, the machine's one step before `bazel` exists, installs the pinned bazelisk and links `bazel` to it (`host.bazel`); a repository's own setup installs its developer tools through it ([below](#the-bootstrap)) |
| `fsla_devtools.disk` | the machine's disk, held by the front door: the cap on live worktrees and their removal with their output bases (`bazel --worktree`), the free-space floor under every build, the trim of the repository cache's unused downloads, the cap of its extracted repositories |
| `fsla_devtools.services` | the machine's services' one pin: the router and the host agent start from the machine config's pinned fsla-devtools commit (`host.router.devtools`), its checkout under the build cache, never a worktree; the router takes a moved pin at the next command's start check (the pin is part of its restart digest), the host agent at its next start |

The `fsla_devtools` Bazel module (`MODULE.bazel`, `bazel/`) is the rest of the build graph's machinery: its
environment extension, generic rules and measurement rules ([below](#the-starlark-layout)), in the standard layout.

## The declarations and the tripwire

Every FSLA repository is developed in public, with its whole history. `.github/declarations.json` in a repository
declares every tracked path (`ships` lists path prefixes; a path is declared when it is an entry or falls under one),
and `python -m fsla_devtools.mirror --check` refuses a tracked path under no entry, in the gate (`//:declarations`). Its other fields are
the tripwire's own: `allow` names shapes the repository's files may carry, each with its reason, `emails` the addresses
a file may carry (the author's), and `agent_files` whether `.claude/` and `CLAUDE.md` are refused at any depth (default
true; a code repository whose agent configuration is public declares `"agent_files": false`).

**The tripwire** refuses a private-shaped string: a home directory, the private scratch repository's name, an email
address other than the declared `emails` (`noreply` and `example` addresses never count), an IPv4 address (loopback and
the documentation ranges excepted), a cloud project or bucket identifier, a provider account or instance id, a ledger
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

## The doc references

A doc that cites the tree is a claim about it; `fsla_devtools.docrefs` pins each citation to the content it was last
read against, so a change to the cited code shows as the docs it makes stale. A REFERENCE is a citation in code font or
a link: `fsla_devtools/mirror.py`'s `scan`, a dotted name whose first component is one of the repository's package
roots (`fsla_devtools.docrefs.verdict`), a path (`fsla_devtools/tripwire.py`), a path into the pinned data (the path
prefixed "data:"), or a markdown link ([the gate](#tests-and-the-gate)); a fenced block cites nothing. Its TARGET
is a Python function, method, class or constant (read by `ast`, following re-exports), a C++/CUDA function or
`//: @ref NAME` ... `//: @end` region, a markdown section (its heading to the next at its level or above), or a whole
file or directory, checked only to exist. A target is hashed normalized -- Python through `ast.unparse` with its
docstrings dropped, the rest with comments dropped and whitespace collapsed -- so a reformat or a comment edit moves
no pin.

Each doc's lock is the file beside it, `<doc>.refs` (the doc's name and `.refs`): a header line naming the interpreter, then
one pin per line, sorted, one per (doc, target): the digest, the commit it was pinned at, and whether a docs pass has read
it. The digest is of the target found by its anchor (a name or a heading), never by line numbers. A lock per doc and a pin
per line mean two branches that accept different docs merge without a conflict (two that re-pin neighbouring references of
one doc can still conflict, resolved by taking the base lock and running `accept` again); a
changed target still fails until its doc is re-accepted.
The gate fails on any reference not clean: one the lock does not hold, one whose target changed or vanished (PENDING),
one never read, one that resolves to nothing, and a pin no doc makes any more. Each line names the citing doc:line and
the target, and the run ends with the one command that re-pins once the sentence has been read against the target. The
lock records the interpreter's version, since `ast.unparse` moves between versions; a run under another is refused.

**The mirror's shape** is checked beside the pins, under the `mirrors` rules named `complete`: every C++ source under a rule's sources has
its page (a `.cu` and its `.cuh` share one, the page at their stem), and a page names in code font only identifiers its
sources or the tree carry; a name the tree carries nowhere is a finding, and `<!-- ABSENT: name -->` declares a name that
is gone (and fails once the tree carries it again).

```bash
bazel test //:docrefs                        # the gate
bazel run //:docrefs -- pending              # each pending target, its citing docs, and its change since the pin
bazel run //:docrefs -- accept DOC...        # pin DOC's new and changed references, after reading them
bazel run //:docrefs -- accept --whole DOC   # every reference in DOC was read
bazel run //:docrefs -- prune                # drop the pins no doc makes
bazel run //:docrefs -- init                 # pin today's references, unread; refused when a lock exists
bazel run //:docrefs -- move OLD NEW         # a path moved: citations and pins follow, refused unless the content is the same
```

A repository turns it on with a `docrefs_test` (`bazel/defs.bzl`), whose attributes are its configuration:

| Attribute | What it is |
|---|---|
| `packages` | the package roots a dotted name resolves under, each to the directory it imports from (`""` for the root) |
| `mirrors` | MIRROR RULES, in order: a doc under the key's prefix describes the source at the value's prefix and the doc's stem (`docs/internals/` -> `csrc/src/`: `docs/internals/a/b.md` mirrors `csrc/src/a/b.cu`), and on it a bare name in code font cites that source's primitive |
| `complete` | the mirror rules (their doc prefixes) that are exhaustive: every C++ source under their sources has a page, and their pages name only identifiers the tree carries |
| `exclude` | docs never read: a ledger whose rows describe the tree at their commit |
| `data` | the pinned data's `:root` (the environment extension's `data` tag): a citation of the pinned data resolves in it |
| `python` | the interpreter: an environment's `:python`, or an executable that runs one |
| `tool` | the tool: the environment extension's `docrefs` repository's `:docrefs.py` |
| `anchor` | the workspace's `MODULE.bazel` |

The test runs in the checkout, outside the sandbox and never cached: its input is the tracked tree and its history.
This repository's own (`//:docrefs`, in the gate) pins this README's citations in `README.md.refs`.

## The rules and specifications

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

**The shared rules** live once, in `fsla_devtools/rules/shared/` (today the documentation rules: a doc states the current
state only, a change keeps true the docs it touches, docs have the form above), and apply in every repository beside its
own; a shared glob that matches nothing in a repository does not apply there.

**The check**, `python -m fsla_devtools.rules check` (this workspace's `rules` test, and every repository's: a
`tree_test` of the command over its tree, `git = True`), refuses a file out of form, a doc outside its kind's folder, a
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

## <a id="timing"></a>The timing system

**A SESSION IS A BAZEL RUN TARGET** (`bazel/defs.bzl`'s measurement rules). A `timing_bundle` is the code a tree's entries run in: its
runfiles (the code they import, what that code reads, files `layout` puts where the code reads them), the modules a
worker must load from inside it (`binds`), and `<name>.bundle.json`, digested once for every entry over it: the
workspace's stamp (the commit, branch, checkout name and uncommitted diff digest its `--workspace_status_command` writes
as `STABLE_GIT_COMMIT`, `STABLE_GIT_BRANCH`, `STABLE_GIT_DIFF_SHA256`, `STABLE_CHECKOUT`; a workspace that stamps none is
refused), the digest of every file the bundle holds, and its environment. A `timing_entry` is one executor
(`module:function`, called with a cell's data and the entry's `params`, returning a `fsla_devtools.timing.Timed`: set
up, call, reset, one stopwatch) in a bundle, on cells named as targets (`cell`, which the environment extension's
`cells` tag declares one of for every central cell: its description, never its tensors; the same tag writes
`cells.bzl`, every cell's fields, so a macro selects cells by their facts). `kind = "clock"` is the in-kernel clock read
that proves a session's lock. A SESSION is always a [device action](#device-actions) (Blake, 2026-11-29: no session runs
by hand): `device_session(name, entries, needs, venv)` names entries, a clock reader (`clock`), `rounds`, `reps`,
`warmup`, `processes_per_bundle` and a `claim`, its `needs` (the measurements' rule: a timing session and a memory pass
`[arch, "gpu_exclusive"]`, an ncu count `gpu_counters` beside them, a clock-locked session `gpu_clock_lock`, at the
card's default level or the one `clock_mhz` states), and is stored at its own label (`@<workspace>//<package>:<name>`)
by the [store step](#the-store-step):

```bash
bazel build //measure:session_entmax    # measure on the platform the needs route it to (cached for its inputs), then
                                        # store its sample at @fsla//measure:session_entmax, once
```

Its action runs the SESSION PROGRAM (`python -m fsla_devtools.timing.session --action DIR`, on the environment,
`venv`) on its manifest. THE PROGRAM TAKES NO LOCK: its worker's entrypoint holds what the session's needs name for the
whole action ([the one worker](#the-one-worker)) -- the card to itself under `gpu_exclusive`, the machine quiet under
`host_quiet`, the clock locked under `gpu_clock_lock` -- and the program RECORDS THE CLOCK IT RAN AT: the level its
worker locked (`fsla_devtools.locks.clock.locked`), or none, the card's own clocks (Blake, 2026-11-27: real-world
performance is measured at the card's own clocks, a locked clock kept for isolation work), with its clock reader's
readings before and after; a locked session names a clock reader, which proves the lock, and a session claiming
`locked` is refused where its worker locked none. It starts `processes_per_bundle` entry workers per bundle (below),
each a process on the bundle's interpreter with the bundle's runfiles as its whole import path; sets every entry up on
each of its cells in each of them behind a barrier, each worker reporting the digest of the code it draws cells with
and the file each module the entry `binds` was loaded from -- a foreign draw or a module loaded from outside the
bundle, in any of its processes, is that member's failure; refuses two stopwatches; proves the clock where it is
locked; warms each member in each process past `WARMUP_FLOOR` calls and times rounds x reps in a fresh order each rep,
seeded from the run's identity (the seed is stored); reads the clock again. A session in which no member set up
fails, naming the first refusal. It writes its output and its SAMPLE DIRECTORY's `sample.json` into DIR, the action's
output: the semantics are what ran (each entry's executor, parameters, cells, bundle digest and environment, the timing
parameters, the clock it ran at, the machine's devices), the provenance each bundle's stamp and the host it ran on; the
target's store step stores that sample, and a second build stores nothing (the store holds its run). The target is
`manual` and is compatible only where the machine serves its needs and mounts a store. A second form of an entry (one
call captured once and replayed) is another executor over the same bundle and cells, declared as its own target, so its
label is never its eager twin's.

PROCESSES PER BUNDLE (Blake, 2026-11-30): a process of a bundle can run its entries slower or faster than another
process of the same bundle (where its allocations landed, its context's state), and a comparison of two bundles reads
that as a difference between their codes. `device_session(processes_per_bundle = N)`, default 1, spreads each entry's
calls over N processes of its bundle and pools them, so the record holds each member's pooled time and its spread across
the processes (`fsla_devtools.timing.session` states the form), and the verdict refuses a difference between two
bundles' members no larger than that spread ([the verdict](#the-results-store)). The spread is measured in the very
session it guards. The bench compares at 2 and more; a session whose rows are one bundle's (a lab experiment's) at the
default 1. The record also splits its own wall time (`split`: the workers' starts, the set-ups, the warm-up, the timed
calls, the resets), so a session's cost is read from the record, and a reset restores only what a call changed
(`fsla_devtools.timing.Timed`). THE MEMORY PASS is `device_session(memory = True, calls = N)`: each member alone, the
caching allocator's peak over its calls (each after the reset of the call before), what stayed allocated and what it
holds outside the allocator, stored at its own label.

<a id="device-sessions"></a>(The device session is the one form: the `bazel run` session forms are gone, and no
allowlist's `runs` names a session's program -- [bazel run](#bazel-run).)

## <a id="bundles"></a>Bundles: another commit in the same session

A timing compares only inside the session that interleaved it, so two commits are entries of ONE run. Each commit is
built in ITS OWN workspace by its own pins, as an ordinary cached build there through that workspace's front door,
and kept by content in the machine's BUNDLE CACHE (`fsla_devtools.graph.bundle`); the environment extension's `bundle`
tag only reads it:

```python
environment.bundle(name = "reference", commit = SHA, remote = "https://github.com/Blakexx/fsla.git",
                   environment = "reference_env")
environment.bundle(name = "candidate", worktree_env = "FSLA_CANDIDATE", environment = "candidate_env")
```

```sh
bazel --bundle candidate PATH      # build the candidate's bundle from the checkout at PATH, and point this checkout at it
bazel --bundle reference           # build the reference commit's
bazel build //measure:session --repo_env=FSLA_CANDIDATE=PATH   # builds the candidate's bundle first, then measures
```

**The build** (the front door's `--bundle NAME [PATH]`). A commit is checked out once under the cache
(`<host.build_cache>/bundles/checkouts/<sha>`: a shallow fetch of the commit) and built through its own front door
WITHOUT the machine's fsla-devtools override (`FSLA_GRAPH_OWN_PINS`), so a commit never builds against today's rules,
its server shut down after; a local checkout is built in place with the override, incrementally. Either way `bazel
cquery` reads each `_timing_entry` target of `packages` (default `//measure:all`: entries, clock readers and diff
sides) and its runfiles (`bundle.cquery`), `bazel build` builds them -- under a remote, which builds without the bytes, with a `--remote_download_regex` of exactly the
outputs it then reads (every runfile, each description, the environment's lock and packages), the minimal download, which
the targets as top-level outputs would not be: their runfiles are not downloaded -- and the bundle is every runfile COPIED into
`tree/` -- a link into another output base dangles once that base is cleaned -- and its ENVIRONMENT by what composes
it, never by a path: the lock its `py_environment` reads (`requirements.lock`) and its source packages' files at their
import paths (`fsla_devtools/` at the commit's own pin), which `environment.cquery` finds from the root its
descriptions' mark names; then `exports.BUILD` (one `exported_entry` a target, by the target's own name), `exports.bzl`
(`ENTRIES`: each target's kind, executor, parameters and cells by name, for a workspace's macros) and `manifest.json`
(every file's sha256, the source's commit and its uncommitted diff's digest). The bundle's directory is
`<host.build_cache>/bundles/<sha256 of manifest.json>`, written whole through a rename, so one built twice is stored
once; the workspace's POINTER `.bazel/bundles/<name>.json` names its digest and its source (the commit, the diff's
digest, the checkout or the remote). The cache is bounded like the disk cache: each build sweeps the least recently
built or reused bundles past `host.bundles_max_gb` (30 GiB).

**The front door builds first.** Before any command that reads repositories, it builds the bundle of the checkout a
command names (`--repo_env=<worktree_env>=PATH`), and a commit's bundle the workspace has none of (no pointer, another
commit, or swept), so today's one-command run stays and a reference is built on its first miss.

**The read** (`bazel/private/repo/bundle.bzl`). The repository rule reads the pointer (watched), refuses -- naming
`bazel --bundle NAME [PATH]` -- when it is missing, when its source is not the tag's commit or not the checkout as it is
now (its HEAD and diff: a stale pointer is never silent), and when the cache lost the manifest it names or a file of it,
and copies the bundle in; for a checkout it watches the checkout's tracked files, index and HEAD, so an edit reads
again -- each listed by the read's git, run without the variables that name a repository (`git rev-parse
--local-env-vars`), so a build inside another repository's hook reads the checkout as itself. It starts no Bazel. The repository holds `:tree`, `:packages` and `requirements.lock`, and its exported entries
run on the environment the tag's `environment` names, composed in this workspace from the bundle's lock (a `pip.parse`
hub over `@<bundle>//:requirements.lock`, at the bundle's own torch index) and packages (`packages =
["@<bundle>//:packages"]`, `devtools = False`): the same wheels, stored once in the shared repository cache, with the
bundle's own fsla_devtools. The bundles' wheels are this workspace's pip facts, in its `MODULE.bazel.lock`: a bundle
whose lock moved is a lock update here (`bazel mod deps --lockfile_mode=update`). A record names the entry by the role
the workspace gives its repository (`@reference//:...`) and by its bundle's digest and stamp, so two runs of one
commit are samples of one record. A commit older than the environment composed in the graph cannot be a bundle. The
costs: a build is a whole Bazel build in the other workspace, and one library compile a commit a machine unless the
disk cache holds it.

## <a id="instruments"></a>The instruments and the records of build outputs

**AN INSTRUMENT** (`instrument`, `bazel/defs.bzl`) is a tool's JSON over the files it reads: `tool` (a `.py` run on
the environment's interpreter as `TOOL ARGS... --json OUT`), `arguments` (`$(rootpath ...)` expanded), `data`.
`fsla_devtools.instrument` copies every file to its path in a fresh tree, links followed, so a tool that resolves its
own path finds the tree and never the checkout the files link into, and runs the tool there with the tree as its import
path. A tool that cannot run on what it was handed writes `{"refused": WHY}` and exits 0: the refusal is its output and
stops nothing else. A tool that fails, or exits 0 without its JSON, fails. Without a device an instrument is an action
(the environment's launcher its tool), its JSON a build output; it sees no device
and no machine's home. ON THE DEVICE (`instrument(needs = [...], timeout_s = ...)`) it is a [device
action](#device-actions), routed by its needs as a device test is, its JSON a build output keyed on the platform it ran
on: the tool sees the device through its platform's backend (its environment and dev config), never through an identity
file of this machine's devices. A device tool whose JIT compiles C (Triton builds its driver when a kernel first runs)
names the interpreter's headers (`python_headers`) and is handed the graph's compiler (`CC`) and their directory
(`CPATH`) as a device test is (`device.bzl`'s `device_jit`, one body for both); every tool keeps its JIT cache in its own
scratch (`TRITON_CACHE_DIR`).

**A BUILD OUTPUT'S RECORD** (`results_store`): `src` (any target's files, or an instrument), its `workspace` (its samples
are stored at the store target's own label), and `inputs` (what the output depends on beyond an instrument's own). The build writes `<name>.record.json`: the source's
label, each output file, the CONTENT DIGEST of every input (each of its files by its path and its bytes' digest) and the
workspace's stamp, refusing a workspace that stamps no commit. `fsla_devtools.record` (an action) writes each file as a
sample directory -- its SEMANTICS the source, the file's name, the inputs' digests and an instrument's arguments; its
PROVENANCE the stamped commit -- and the target's [store step](#the-store-step) stores each at the store target's label,
ASKING THE STORE first (`Store.put(..., unless_stored=True)`): when a sample of that key already holds this outcome
nothing is stored, so a second build stores nothing into whichever store the machine mounts. An instrument's refusal is
a failed sample, `refused: WHY`. A record names another repository by its own name (`@warpline`), never the canonical
name Bazel derives, which moves with Bazel's release and the module graph.

```bash
bazel build //measure:store_static_manifest     # record each static manifest, or nothing where the store holds it
bazel build //measure:store_oracle_tier         # run the oracle tier on the platform its needs route it to, record it
bazel build //measure:oracle_tier               # the output alone, stored nowhere
```

<a id="the-store-step"></a>**THE STORE STEP** (`bazel/private/build/store.bzl`, `fsla_devtools/results/store_step.py`) is
the one action that writes into the store, and the machine's sandbox is all it runs in: every tool that stores -- a
build output's record, a device session, a lab's run -- MEASURES in an action of its own, which writes a SAMPLE
DIRECTORY as its output (`sample.json`: the label, semantics, provenance, run, the output's file or the error, its
parts, `timing`, `unless_stored`; `write_sample`), and the store step reads those directories and puts each
at its label in the store's records. Its only host input is THE RESULTS MOUNT: the records directory of the checkout the
dev config's `store.root` names, which this machine's sandbox mounts at the fixed path `/var/tmp/fsla-results/records`,
writable, where the dev config names a store (`fsla_devtools.graph.platforms.results_mount`; a `host:` entry of
`bazel/hermetic.json`'s `mounts` with why). It runs in the `store` exec group (`STORE_EXEC_GROUPS`), whose constraint
`//platforms:results_mounted` only this machine's own platform carries while the records are mounted, so it resolves
there and nowhere else -- never the remote executor, never outside the sandbox, that platform's strategies being
linux-sandbox's alone; the router's spawn strategies (`remote,local`) hold no sandbox, so the front door names the step's
own, `build --strategy=ResultsStore=linux-sandbox` (`fsla_devtools.graph.platforms`' `STORE_STRATEGY`). It is kept from the disk and remote caches (`no-cache`, an `opt_outs` entry of
`bazel/hermetic.json`) and keyed on THE STORE'S IDENTITY (`STORE_ATTRS`: `@host_platforms//:results/store.json`, the
records mounted and their checkout's HEAD, which the front door writes and hands every store step through the flag
`//platforms:results_store`), since `no-cache` does not reach Bazel's local action cache (2026-11-29: a second build of a
store target hit it): a machine pointed at another store, or a store whose checkout moved, runs its store steps again,
and the store says what it already holds (a sample's run, or with `unless_stored` its outcome). A store target (`results_store`, `device_session`, `store_samples` over any
targets' sample directories) is `manual` -- a pattern never writes into the store -- and compatible only while the
front door sets `//platforms:results_served` (it does with the mount); a machine with no store refuses one by
`//platforms:no_results_mount_here`. A rule of a workspace's own stores through `store_action(ctx, [sample_dirs])` in
a rule with `STORE_EXEC_GROUPS` and `STORE_ATTRS`, its macro passing `store_routing(kwargs)`. The mount is the Bazel server's, so every
sandboxed action of the machine sees the directory; the store step alone is routed to write it, and nothing reads it
as an input. Pointing a machine at another store (a scratch copy of fsla-results) is a dev config change, `store.root`.

## <a id="the-diff"></a>The diff

"The same function in two commits" and "the kernel against its fp64 reference" are the same question asked twice, so
`fsla_devtools.diff` asks it once. A `diff_side` (`bazel/defs.bzl`) is one side of a comparison: an executor
(`module:function`, given a cell's description, returning `{name: tensor}`) over cells in a bundle, `device` for one on
the device; another commit's side is an `exported_entry` of its bundle. `diff_verdict` takes two sides and one named
STRATEGY -- `bit-identical` (a change that claims to have moved no number), `per-slot` (the oracle's clause rule: a slot
of size `s` may be off by `max(r*s, a)` under each `(r, a)` clause of its output kind, and by `rtol * envelope` where
the output is multilinear, the smallest term binding), `support-equal` (which slots survive is the claim, then their
values) -- and states what it EXPECTS: `same` is a gate on an invariant, `different` is the non-vacuity half, where a
mutant that goes unseen is the failure. The verdict is an INSTRUMENT whose tool is `fsla_devtools.diff.verdict`: it
starts `fsla_devtools.diff.side` for each side on the side's bundle's interpreter, in the bundle, and compares what they
produced. Over host sides it is an action, cached on both bundles and the comparing environment, its sides at
`threads` torch threads; over a side on the device it is a DEVICE ACTION (`diff_verdict(needs = ["sm_90a"], timeout_s
= ...)`, [GPU routing](#gpu-routing)): routed by its needs to a platform that holds the device, its verdict a build
output keyed on that platform and recording the devices it ran on, its worker holding what its needs name, refused by
name where no platform serves its needs.
`diff_test` is its gate: a claim not held fails it, or, with
`on_difference = "record"`, is printed and passes; `results_store` records the verdict.

Two lessons from the tool this replaces are built in rather than left to arrangement. A side NAMES the library it is
supposed to be running (`binds`, the bundle's) and proves it: a side that imported its library from outside its bundle
would compare another tree, so the side fails; and two sides with one bundle and one executor compared one tree with
itself, which is refused. A verdict states the COUNT it needs (`minimum`): a comparison that compared less than it
declared does not hold its claim, because a gate that cannot run says so instead of reporting a verdict over whatever
survived. The raw never leaves the run: each side's tensors go to the verdict's scratch, and what it outputs is the
DIFF -- per cell and quantity the worst slot, where it is, what bound it, and how many slots were compared. A cell
either side could not produce is not a comparison that passed: it is counted as unusable and the claim does not hold;
a cell both sides refused is listed, not counted.

```python
diff_verdict(name = "diff_oracle", left = "@candidate//:side_oracle", right = "@reference//:side_oracle",
             strategy = "bit-identical", minimum = N, venv = VENV)
diff_test(name = "diff_oracle_test", verdict = ":diff_oracle", venv = VENV)
```

## The results store

Every measuring tool stores what it measured through one library, `fsla_devtools.results`; the records themselves are
the data repository's (fsla-results, a repository of data and no code), at the checkout the dev config's `store.root`
names. The store is a durable index of what Bazel's targets produced (Blake, 2026-11-27: "whatever the thing you ran to
get that output is the key itself"): a sample is filed under the LABEL of the target that produced it.

```python
from fsla_devtools.results import Store, checkout, key, run_id

store = Store("@fsla//measure:store_oracle_tier")  # the producing target's label, under store.root's records/
store.put(semantics, output=rows, wall_s=12.3, provenance=checkout(worktree), run=run_id())
store.put(semantics, error="RuntimeError: ...")    # a failure is a sample too
store.put(semantics, output_file=path, unless_stored=True)   # None, storing nothing, when a sample of the key holds it
store.put(semantics, output_file=result, parts={"trace/row0.json": row})   # the files the same run wrote beside it
store.put(semantics, output_file=session, provenance=provenance, timing=True)  # a timing: refused without its commits
store.samples(key(semantics))                       # newest first; store.output(sample), store.parts(sample)
Store(label, root, scratch=True)                    # a run not recorded (--no-store): takes an uncommitted tree
```

- **A stored number names a commit** (Blake, 2026-11-27): a sample whose provenance names a checkout with uncommitted
  changes (a `diff_sha256`) is refused, a timing or not; a measured variant is a commit. Only a `scratch` store, the one
  a tool keeps for a run it does not record, takes one.

- **A label** names who produced it: `@<workspace>//<package>:<target>`, the workspace the repository's module name
  (`@fsla//measure:session_entmax`, `@fsla//measure/lab:add_rate.run`, `@fsla//measure:store_static_manifest`). Every store rule
  passes its own (`workspace = native.module_name()`); a program that stores names the target it is run by.
- **A sample** is one execution, one file named by its RUN (`run_id()`: `<YYYYMMDDTHHMMSSZ>-<8 hex>`, so a folder sorts
  oldest first): its SEMANTICS (what it is a measurement of) and their digest, the KEY; its output (JSON, or a file moved
  in) or its error; when, how long; its provenance (the checkouts and commits the tool names; the host); and its PARTS
  -- the files the same execution wrote beside its output (a traced row, a profiler's dump), each moved in under its
  name (a relative path of plain names) and listed in the sample's `parts`.
- **The key** is sha256 over the semantics: a reader that compares groups a label's samples by it, and a changed input
  is another key.
- **A sample is written once**: its folder and then its file are created exclusively, so no lock is taken, no file is
  rewritten and no lock file is ever in the tree; a run that exists is refused.

    records/<workspace>/<package>/<target>/<run>.json            a sample (format 2: format, label, key, semantics, run,
                                                                 utc, ok, wall_s, provenance, output or error, parts)
    records/<workspace>/<package>/<target>/<run>/output.<ext>    its output
    records/<workspace>/<package>/<target>/<run>/<name>          its parts

Nothing derived from two samples (a ratio, a baseline) is stored: that is the reader's. **A record carries no machine
path**: a path inside a home directory in anything stored is refused at `put` -- a person's, a container's or a rented
box's alike -- since a record is read on other machines and published; a file is named by its path inside its checkout
(`portable(text, *checkouts)` rewrites a message) and a checkout by `checkout()`, its directory's name, branch, HEAD and
the digest of its uncommitted diff. A git call that fails is a failure, never "clean, no commit". **A timing names its
commits**: a sample stored with `timing=True` whose provenance's `checkouts` does not give every checkout's `git_sha` is
refused. A MACHINE PATH is a path inside someone's home directory (`/home/<user>`, `/Users/<user>`, `/root`, a Windows user
folder); a system path (`/opt/venv/bin/python`) is a fact of the environment and is kept. The rule is the writer's, refused
where a sample is written: `check(root)` holds every file to a sample under its label's folder or in a sample's folder,
every sample to its label, its run, its format and a key that recomputes, every success to its output and its parts and
every failure to its error, refuses a lock or a write in progress and a target's folder under another's, and reads no
sample's output, since a stored sample is never rewritten.

A sample carrying a `backfilled` or `migrated` mark was filed from bytes kept before the store held them (a file a data
repository kept as written, or a sample of the store's earlier layout): its bytes are its output unchanged, its `utc` the
date they state, its provenance what they state (no host), and the mark says where they were kept.

**The index** (`fsla_devtools.results.index`) is the samples as one SQLite database, derived: `samples(label, run, key,
ok, utc, wall_s, semantics, provenance, error, output_path, output, extra)`, a row a sample, the JSON fields read with SQLite's JSON functions, and a tool's shape a view in `fsla_devtools/results/views/`, created after
every index (a view that left the package leaves the database). A query's database is a cache of the machine
(`results/<12 hex of the records path>/index.sqlite` under `host.build_cache`), rebuilt incrementally; the data
repository's own index is a build output (`results_index`, `bazel/defs.bzl`), never a file beside the records.

| view | from | one row per |
|---|---|---|
| `timing_members` | every session's samples (an output with `members` and `samples`, at its session's label) | member of a stored session: the run, the session, its entry (`owner`, a label; a registration in an older sample), the label and arm read from it, the cell, the LEVEL it prices (`kernel`, `op`, `layer`), whether it ran and why not, device, torch, the owner's commit and diff, the session's rounds, reps, processes per bundle, time split and clock reads, the member's pooled time and its spread across processes |
| `timing_samples` | `timing_members` | timed call, in the order taken: its member's label, arm and cell, its round, rep and position in the rep's random order, the process that ran it, and its milliseconds |
| `memory_rows` | every memory pass (`device_session(memory = True)`, at its label) | timing entry alone on a central cell: peak allocated and reserved bytes, what was allocated before the build and after the calls, bytes held outside the caching allocator and the totals with them, label, arm, commit |
| `diff_cells` | every diff's samples (an output with `cells`, at its target's label) | cell and quantity of a stored diff: the claim and whether it `held`, the cell's status (`ok`, `unusable`, `refused`) and why, and the quantity's verdict with why it differs and its worst slot |
| `cells` | rented-box and local grids | stored grid cell: bench, config, cell, image or local checkouts, row |

```bash
python -m fsla_devtools.results [--root RECORDS] check   # the default root: store.root's records/
python -m fsla_devtools.results show [LABEL]
python -m fsla_devtools.results index [--db FILE]
python -m fsla_devtools.results sql "SELECT ..."
python -m fsla_devtools.results history|latest LABEL [--where PATH=VALUE]
python -m fsla_devtools.results verdict --reference LABEL [--candidate LABEL] [--cell C] [--arm A]
python -m fsla_devtools.results dashboard --out suite.html [--reference LABEL] [--run RUN]
```

**The verdict** (`fsla_devtools.results.verdict`) is a query, never a stored row. Timing is comparable only within the
session that interleaved it, so it reads within-session quantities: `session(candidate, reference)` takes one session's
two arms, each its samples by round, and gives per round each arm's median, their ratio and their difference.
`classify(sessions)` calls the last of a candidate's sessions against one reference a regression only when three gates
fire: the session's median ratio is above one plus three sigmas of its per-round ratios' own spread (sigma from the
interquartile range, never below what the stopwatch resolves, never a flat percentage); an exact Wilcoxon signed-rank
test over its per-round differences (alpha 0.01, at least 8 non-zero differences, the floor the alpha itself sets: a tied
round is dropped, so fewer is `insufficient_data`, never `same`) says the candidate is slower; and the violation
persists, a trailing run of at least two sessions over their own limits. Where neither arm shows the stopwatch's
resolution (each arm's calls on one value), the gap between the arms is the only floor and the pair is `cannot_resolve`.
A pair whose medians differ by no more than the larger of its two members' spreads across the processes of their bundles
(the record's `spread_ms`, a session at two processes a bundle or more) is `within_spread` and never judged -- that
difference is one a bundle's own processes show -- and a session within its spread is no violation in the persistence
rule. Anything less is reported as what it is: `flagged_not_confirmed`, `suspicious`, `insufficient_data`,
`cannot_resolve`, `within_spread` or `no_regression`. `verdicts(root, reference=LABEL)` pairs, in every stored session, each other label's member with the
reference label's member of the same arm on the same cell; a unit is the arm, the cell, the two labels, the device and
the code each ran (commit and diff). A member that names no commit is not read; a pair whose members price different
LEVELS is refused, alone, as a row of its own, and the rest are judged.

A member the dashboard shows that failed shows its failure, never a median of the samples it kept.

## The central cell registry

A cell is an input, named once for every package, in ONE FORM for every kind (`fsla_devtools.cells.form.Cell`):
`fsla_devtools/cells/carry.json` (a sparse recurrence's routing amplitudes, gain, values and the state it enters with,
including the state's backing), `layer.json` (a layer's hidden states and values, and the routing and logit gain its
producer is built with), `producer.json` (one routing level's logits at a logit gain) and `qkv.json` (attention's
queries, keys and values). A cell's routing is stated in FSLA's own terms -- the topology, what the write side does on
each level, what each read head of a group does -- so a layer and a carry cell state it the same way. A cell's NAME is
computed from its fields by one function (`form.name`: `carry-alt-k4-256x256-T1024`, `layer-dense-softmax-64x64-T512`,
`qkv-L1024-dv64`) and never written by hand. A record holds the input and never how a package runs it -- a kernel's
launch shape, an attention backend, a call count are an arm's -- so two arms on one cell read the same tensors, and when
the registry changes, a package that no longer fits it is what changes.

```python
from fsla_devtools.cells import cell, carry

drawn = carry.realize(cell("carry-alt-k4-256x256-T1024"))   # bf16 read/write levels, gain, v; a carried cell's entry
```

Every carry cell but the two degenerate ones declares where in the routing distribution it sits on six axes (density,
coherence, read/write correlation, mass, tail, support; `fsla_devtools.cells.regimes`), and `realize` proves the draw is
there before returning it. Every cell states the seed its data is drawn from, so a failure reproduces from the record.
A base (`bases.json`) is a fragment, never a cell; a derived cell merges the bases its `from` lists in order, and `vary`
makes one cell per value, each named by its fields. Loading, naming and checking the registry needs only the standard
library; realizing a cell needs torch.

## The dev config and the machine's locks

Every value that depends on the machine lives in one directory of JSON files, one a section: `~/.config/fsla/`, or the
directory `FSLA_DEV_CONFIG` names (a container, a test). A check of the commit, which runs on this machine alone, reads
the directory the front door ran with through the checkout's `.bazel/dev-config`, the front door's link
(`front_door.DEV_CONFIG_LINK`), never a path in the test's environment, which would key every test by the machine. A
test tier reads no path of the checkout: a CPU tier's dev config is the flag `//platforms:dev_config`'s, which the front
door sets to the locks' keys of this machine's config (`@host_platforms//:local_config/host.json`), an input; a device
test's is its platform's backend's -- the same file on this machine, on an executor's platform none, the defaults
([GPU routing](#gpu-routing)). A schema declares each section's keys with a kind, a default and
a meaning; a key a file holds that its section does not declare is refused, so a typo fails instead of silently taking
a default. `fsla_devtools.config.MACHINE` declares the sections every repository shares -- `host` (lock paths, the
machine's devices (`devices`, the `host_gpu` identity's one input and `local`'s `gpu_devices`) and the grants its own platform offers (`device_grants`: [GPU routing](#gpu-routing)), the build's limit ([below](#the-builds-limit)), niceness, the caches and the disk's bounds: [the machine's disk](#the-machines-disk), the remote executor: [remote execution](#remote), the build path and the router (`remote`, `router`, `buildbuddy_key_file`): [the router](#the-router), the remote GPU platforms (`gpu_platforms`): [GPU routing](#gpu-routing), the time value of a GPU step's wait (`gpu_time_value_dph`): [placement](#placement), the pinned tools' folder and `bazel`'s link: [the bootstrap](#the-bootstrap), the host agent's directory and idle bound:
[the host agent](#the-host-agent)), `clock` (`levels`: each card model's default SM clock lock; `ghz`, `lock` and
`unlock` are an older fsla-devtools' keys, read by none here, kept so one dev config serves a checkout pinned before the
host agent) and `store` (`root`, the data repository's checkout the results store writes) -- and
`machine("host.agent_dir")` reads one value.
A repository with sections of its own (fsla's toolchain and workspace) reads its whole schema with
`read(schema, owns_directory=True)`, which also refuses a file no section declares.

THE WORKER ENFORCES EACH ACTION'S DECLARED NEEDS, IN ONE PLACE (Blake, 2026-11-29): the GPU, quiet and clock locks
are the host agent's, one of each a machine, and NO ACTION TAKES ONE -- not a timing session, a lab row, the sanitizer
or a test tier. Before an action runs, its worker's entrypoint reads the needs in the action's own exec properties
and takes exactly those locks of its own machine's agent for the whole action ([the one worker](#the-one-worker)):

| need (exec property) | the lock the worker takes |
|---|---|
| every action | the quiet lock, shared |
| `host_quiet` | the quiet lock, exclusive: no other action of ours beside it on its machine |
| a GPU platform's step (`gpu_arch`) | its card's GPU lock, shared by up to `host.gpu_shared_slots` |
| `gpu_exclusive` (or every slot) | its card's GPU lock, exclusive |
| `gpu_clock_lock` [, `gpu_clock_mhz`] | the card's SM clock, at its default level (`clock.levels`) or the stated one |

LOCKS ARE PER MACHINE, OFFERED PER PROVIDER (Blake, 2026-11-29): each provider's platforms grant only the locks its
machines offer -- the desk's cards and a Nebius box the GPU lock, the quiet lock and the clock lock where their agent
can lock the clock; a Modal sandbox the GPU and quiet locks, no clock; BuildBuddy none -- and the router places a step
only where its needs are offered ([placement](#placement): the one capability match, `fsla_devtools.needs.unmet`). So
nothing locks a machine an action does not run on: the front door takes no lock of its own for a build. A lock another
holds WAITS, the wait naming its holder (the worker and the action, as `hold --holder` names them); a need the worker's
machine can never grant (a GPU on a CPU worker, a clock lock its agent does not offer, a card it does not have) is
REFUSED at once with its reason (exit `fsla_devtools.agent.server.REFUSED`), and the router's placer logs it as a
ROUTING BUG (the action, the executor, the need it lacks) -- the router the first layer, the worker the second, so a
routing mistake is a refused action, never a quietly wrong result. The clock it ran at is what an action records
(`FSLA_GPU_CLOCK_MHZ`, `fsla_devtools.locks.clock.locked`; none, the card's own clocks), proved by its own reading
(`within`). No GPU program runs by hand: what computes a result is an action ([bazel run](#bazel-run)).

Every lock is a request to the host agent ([below](#the-host-agent)), held by the holder's own connection, so a holder
that dies releases it with its connection. The GPU lock is ONE A CARD, keyed by the card's uuid (nvidia-smi's `GPU-...`;
T138, the agent's protocol 2): exclusive for a measurement, shared by correctness runs on the card, a pending exclusive
request holding back new shared ones on its card alone, so a step on one card of a desk waits on no other card's. A
desk card's worker names its card; a box's names the machine's one card as its agent knows it (`hold --card machine`:
a Modal sandbox's, a one-card box's), every card where it has several. A holder naming no card -- an older client --
holds every card's lock at once, the whole machine's. The quiet lock counts nothing: shared by every action, any number
at once, exclusive by a quiet host's, an exclusive request holding back new shared holders while it waits. The order is
the GPU, the quiet lock, then the clock, for every holder. The clock lock is counted by its holders: the first locks, a
second at the same level joins, one at another level waits for them, and the last one out resets it (`-rgc`) -- also
when the last holder's connection closes holding it, so no step runs on a clock a dead one left locked; no host keeps
its clock locked between actions. How much CPU and memory the builds take is the build's limit
([below](#the-builds-limit)). The named file locks are the agent's too: one exclusive holder of a name at a time, the
machine's own tools' mutual exclusion over one shared file each (`fsla_devtools.locks.host.file_lock(name)`: the
router's and a box's state, the worktree census, a Bazel server's start), which starts the agent where none answers.
`python -m fsla_devtools.locks.host [--exclusive] -- <command...>` (the front door's form: `bazel --heavy [-C DIR] --
<command...>`, the one runner) runs a CPU-heavy command that is not a Bazel action
(a census compile, a clang-tidy translation unit) as an action runs: the quiet lock shared, niced, inside the slice
under "machine".

## <a id="the-host-agent"></a>The host agent

One host agent a machine, serving every lock (Blake, 2026-11-29), owned here (`fsla_devtools.agent`; the process is
`fsla_devtools/agent/server.py`, started on demand from the machine's pinned fsla-devtools -- `fsla_devtools.services`:
the one pin, `host.router.devtools`'s checkout under the build cache, for the router and the host agent
alike -- and its root-owned copy installed from that checkout): a small process offering a fixed list of operations over a unix socket in
`host.agent_dir` (`/var/tmp/fsla-agent/agent.sock`), one JSON object a line each way -- `hello {protocol}` (the
protocol the connection speaks, the protocols the agent speaks, root or not, the machine's cards by uuid and model, its
offers), `gpu_lock {mode, card}` / `gpu_unlock {card}`, `quiet_lock {mode}` / `quiet_unlock`, `file_lock {name}` /
`file_unlock {name}`, `lock_clock {mhz, card}` / `unlock_clock`, `status` (the GPU lock summed as one lock, as before,
and each card's under `cards`), `retire`. **The protocol is versioned**: the agent speaks 1 and 2 (`server.PROTOCOLS`)
and answers each hello in the client's own -- 1 to a client that names none, an older client, which refuses any other
and whose every GPU request is the whole machine's -- so an older client still works; this checkout's client names 2,
and an agent of protocol 1 is replaced like one lacking a lock (`agent.lacking`). The agent learns the machine's cards at
its start from nvidia-smi (`--query-gpu=uuid,name`; a test's `--uuid`, never under sudo); one that knows none (no
driver: CI) has the machine's one GPU lock, and a request naming a card is refused there. A new privileged operation is a new listed function, never a general shell, and
nothing a config names is run. Its file is also EVERY ACTION'S CLIENT, `fsla-host-agent hold [--gpu MODE [--card
UUID|machine]] --quiet shared|exclusive [--clock default|MHZ] [--holder NAME] -- COMMAND` (never under sudo: it runs a
command), the worker layer's `bin/fsla-host-agent`, by which every action's entrypoint, where no fsla_devtools is
installed, holds the locks its action's needs name ([the machine's locks](#the-dev-config-and-the-machines-locks)): a
lock another holds waits, the agent telling the waiter what it waits for and who holds it (a request's `holder`, its
`report_wait`; a clock request's `wait`, where an older client's is refused); a need the agent can never grant is
refused at once, exit `server.REFUSED`, a routing bug; the command sees the clock's level (`FSLA_GPU_CLOCK_MHZ`). That
socket is an action's one lock input: the worker's container mounts the agent's directory, and its sandbox reaches it
through the worker's door ([the one worker](#the-one-worker)); `status` names each lock's holders.

**Every hold is a connection's.** A holder that dies closes its connection, which releases its GPU, quiet and file locks and
drops its clock hold; the last clock holder's end resets the clock at once. An agent that dies holding the clock leaves its mark
(`clock.locked` in its directory), and the next agent resets the clock before it serves.

**The clock backends**, a fixed list the agent picks at its start: `nvidia-smi` (Linux, as root: `nvidia-smi -lgc M,M`,
`nvidia-smi -rgc`, ONE A CARD: each card's SM clock is its own, `-i <uuid>` locking or resetting that card alone and
no `-i` every card, so a holder naming a card counts on that card's clock and one naming none on every card's);
`windows-task` (THE MACHINE'S ONE CLOCK: its tasks run `nvidia-smi -lgc M,M` / `-rgc` with no `-i`, every card of the
Windows host at once, so a card named is the machine's clock; WSL, whose driver refuses a lock from Linux: the elevated scheduled tasks
`gpu-lock`/`gpu-unlock` fsla's `bazel run //:clock -- --mhz N` registers, which lock at the one level the task's launcher
names, so a step asking another is refused naming the re-registration); none (the agent then offers no `lock_clock`).
The level a step asks none for is its card's default, `clock.levels` by the model nvidia-smi names (handed to the agent
as `--level`: the RTX 3080 Ti at 1665 MHz, the H100 SXM at 1980 MHz). **A platform grants `gpu_clock_lock` exactly when
its machine's agent offers `lock_clock`**: this machine's own (`local`) from the running agent's offer (never
`host.device_grants`, which refuses it); a providers' platform keeps the grant its need set declares, and the router
places a step that locks the clock only on a box whose agent offered `lock_clock` when its start read it (`bazel --gpu
start`, its state's `agent`, [placement](#placement)); a Modal sandbox's agent has no clock backend, and Modal withholds
it.

**On a box** the agent is a system service (a Modal sandbox's setup starts it), its quiet lock held by every action.
**On every machine that builds** -- a desk, CI -- the front door starts the agent on demand before every command and
holds a connection to it for the command's whole run -- the Bazel it execs inherits the descriptor -- so the agent
idles out only between commands (`host.agent_idle_secs` with no connection). It starts as root through one sudoers rule
naming only its installed copy, `/usr/local/sbin/fsla-host-agent` (a root-owned copy of `server.py`, so no file the user
can write runs as root; under sudo it serves `/var/tmp/fsla-agent` alone, a directory root makes and refuses where another user
made it, its socket the sudo user's with mode 0600, a peer of another user refused); without the rule (CI, where no
privileged operation is offered) it runs as the user from the machine's pinned fsla-devtools (this checkout where none
is pinned), offering the GPU and quiet locks, and the clock lock where its backend needs no root (WSL's tasks). An agent an older checkout started that offers fewer locks than
this one takes (`agent.NEEDED`) or speaks an older protocol (`server.PROTOCOL`) is retired and replaced at the next command's start once nothing is held of it (the
front door says it waits while something is).

```sh
bazel --agent status   # the running agent: root or not, its offers, its holds
bazel --agent start    # start it where none answers (any bazel command does)
bazel --agent stop     # retire it, where nothing is held
bazel --agent rule     # the sudoers rule and the install, which the machine's owner runs once as root
```

The machine check's row is `fsla_devtools.agent.checks()` (a repository's `bazel run //:check`), on every machine: the
agent answers (started where none does), what it offers, whether its installed root copy is the machine's pinned agent, and
a card the agent offers the clock lock for with no default level.

**On a box** it is a system service of the prepared image (`fsla-host-agent.service`, root, never idling out:
[GPU boxes](#gpu-boxes)), where a box's platforms grant the clock lock. Its `fsla-host-agent offers` prints the running
agent's hello.

## The build graph

Every FSLA repository builds and checks itself with Bazel, through the same machinery: this repository's Bazel module.
A repository depends on it at a public commit (`bazel_dep` plus a `git_override` in its `MODULE.bazel`, the one pin of
fsla-devtools it has).

**The front door.** bazelisk runs a repository's `bazel/bazel` (the wrapper its `.bazeliskrc` names) in place of the
Bazel it downloaded; that stub runs `fsla_devtools.graph.front_door` FROM THE COMMIT THE REPOSITORY PINS
([the stub](#the-stub)), so every Bazel command in a checkout goes through one implementation, the one its lock was
written against. It hands Bazel the machine's settings from the
dev config (the shared caches and the bundle cache, build without the bytes and the remote executor,
[below](#remote)), stamps the build with this checkout's `bazel/status.sh` (the one stamp script of every repository, `--workspace_status_command`) and overrides the repository's pin of this module with the
checkout it runs from (an rc file of the workspace's own) -- the pinned commit's, or the dev config's
`workspace.devtools`, so a change made there is the one the graph runs -- takes no lock of the machine's for a command
(every action's worker takes its own: [the machine's locks](#the-dev-config-and-the-machines-locks)) and holds the
build's limit ([below](#the-builds-limit)). Every action runs on the router's workers
([the one worker](#the-one-worker)); there is no plain local sandbox and no shell layer.

<a id="bazel-run"></a>**`bazel run` gets the opt-outs' treatment** (Blake, 2026-11-29): a program it starts escapes the
worker, the sandbox and the router, so everything that computes a result is an action instead. An allowlist's `runs`
names each target `bazel run` may start, by its label or its rule's kind, with why -- the module's default
(`bazel/hermetic.json`: the doc references' commands) and the workspace's own (`//:dev_env` writes the checkout's venv
and git config, a formatter edits the source tree, a page reads stored records) -- and the gate's hermetic check holds
the list (`fsla_devtools.hermetic.runs`): an entry with no why, one naming no target (a run target is one of the check's
`targets`, so its needs are read), and one whose target declares a need the terminal does not meet (its constraints of
`@fsla_devtools//platforms` matched against the terminal's capabilities, none: `fsla_devtools.needs.unmet`, the
router's own capability match) are refused. Refusing a run at the command is the machine scheduler's (T168).

<a id="the-stub"></a>**The stub.** Every repository's `bazel/bazel` is a copy of this repository's (`bazel/bazel`,
standard library only, since it runs before any environment exists). It reads the checkout's pin -- its `MODULE.bazel`'s
`git_override` of `fsla_devtools`, the commit in full and its remote -- and runs the front door from that commit's
checkout under the machine's build cache (`host.build_cache`'s `devtools/<commit>`): a shallow fetch of the pin's
remote, made once under a lock beside it, its files read-only, and marked complete only when whole, so a fetch that died
is made again. A move of this repository's master changes no other repository's graph: a repository runs a new commit
when its pin moves. THE OVERRIDE is the dev config's `workspace.devtools`, for developing fsla-devtools itself: the
checkout it names (a worktree of this repository) runs instead, and the front door hands it to the graph as the module.
In this repository the checkout runs its own front door, whatever the override. A repository's copy is this file byte for
byte, and `stub_test(name, stub = "bazel/bazel")` in its gate fails a copy that differs from the pinned commit's
(`@fsla_devtools//bazel:bazel`); a stub change is made here, then each repository takes it with its pin.
`bazel/bazel --tripwire ARGS` is a mode of the front door the stub runs, not of the stub: it runs the hooks' content checks
(`fsla_devtools.tripwire`) from the pinned commit, in the repository the command is run in.
It holds the machine's disk ([below](#the-machines-disk)): a
build, test or run is refused under the free-space floor, `bazel --worktree ...` is the worktree tool, and every command
first trims the repository cache's unused downloads when a trim is due. `bazel --bundle NAME [PATH]` builds a bundle,
and every command that reads repositories builds the bundles it needs first ([above](#bundles)). On a machine with a
device it starts the host agent where none answers and holds a connection to it for the command
([the host agent](#the-host-agent)); `bazel --agent status|start|stop|rule` is the agent's tool. `python3 bazel/bazel
--bootstrap` is the bootstrap ([below](#the-bootstrap)).

**The environment extension** (`bazel/extensions.bzl`). Its tags make the repositories a graph runs on:

| Tag | Repository |
|---|---|
| `python` | a Python environment by label, built in the graph: `:venv` is `py_environment` (`bazel/private/python/environment.bzl`), the interpreter's binary and standard library, every wheel of the lock (`requirements`: the workspace's `pip.parse` hub's `requirements.bzl`, rules_python's wheel repositories, one a wheel, fetched by Bazel's downloader against the lock's hashes and held once in the shared repository cache; omitted for a lock that holds no package, an environment of the standard library and `fsla_devtools` alone), the source packages pinned by commit (`packages`: an `http_archive`'s filegroup) and this module's `fsla_devtools` (`devtools`, linked file by file into the environment's repository), composed as RUNFILES: one link a file in a tree of real directories (`<name>.venv/`: `bin/python3`, `pyvenv.cfg`, `lib/python3.X/site-packages/`, the wheels' scripts in `bin/`), so a wheel's `$ORIGIN/../../nvidia/...` resolves inside the tree as in one installed site-packages (a tree of directory links would climb out of it, item 3's probe) and nothing is copied or lives outside Bazel. A test or a run takes the environment's runfiles; an action runs its launcher (the target's executable, `$0.runfiles/<root>/bin/python3`) as a tool, whose runfiles Bazel stages beside it in a sandbox and on an executor; its key (`<name>.key`: the lock's digest, the wheel repositories by name, the packages' files' digests) is an input of every record made on it. THE SHARED HUB: a workspace's own lock's hub is named `fsla_pypi` (`pip.parse(hub_name = "fsla_pypi")`; `python_env.bzl`'s `SHARED_HUB`, the tag refuses another name): rules_python keys a wheel's repository on a definition that names its hub and otherwise only the wheel, so a wheel that fsla's, fsla-devtools' and the bench's locks each hold is one extracted repository in the machine's repo contents cache; a hub of another lock (a bundle's, another stack's) is `own_hub = True`, its wheels extracted under its own name. uv compiles the lock (`lock_update`) and builds nothing. THE GRAPH'S ACTIONS' INTERPRETER is the repository's `:python`, rules_python's hermetic CPython at the environment's version (`interpreter`: its runtime repository, `@python_3_11_x86_64-unknown-linux-gnu//:python`, a download by digest): an `interpreter` (`bazel/private/python/interpreter.bzl`) whose one file is the binary a rule runs and whose every other file -- the standard library it reads at its start -- an action declares through `python_inputs`, a genrule through `:python_stdlib` in its tools. Every rule that runs on an environment takes it as `venv` (`bazel/defs.bzl`'s `VENV_ATTR`, `PyEnvironmentInfo`): a script finds it beside its runfiles' workspace directory (`venv_line`), an action runs its launcher, a description carries its mark's runfiles path (`<root>/pyvenv.cfg`, `fsla_devtools.timing.interpreter`) -- so no command, script or output names a machine path |
| `pinned` | a release pinned by URL and digest (uv, mold, clang-tidy, Nsight Compute, Nsight Systems), an archive a .tar.gz or a .tar.xz |
| `cuda_toolkit` | a CUDA toolkit from NVIDIA's redistributables, pinned by their manifest's digest (which carries each component's) |
| `host_gpu` | the machine's devices' identity (a device test, a device session, a device instrument and a device diff are keyed on their platform instead: [GPU routing](#gpu-routing)), written from the dev config's `host.devices` (`fsla_devtools.graph.devices`; the front door's `--repo_env=FSLA_HOST_DEVICES`), never detected -- the machine check holds the config to what nvidia-smi names |
| `tree` | the checkout's tracked files (`git ls-files`; the commit's index under a commit hook) |
| `data` | the data repository at one commit (`remote`, `commit`, the `sha256` of the commit's archive): its `records/`, as `:records`, each file by its path, and `:root` (its BUILD file, which names the root) (`bazel/data.BUILD`), nothing of its own graph -- what a workspace's citations and readers take, fixed content at the pin |
| `cells` | every central cell's description as a target (`@<name>//:<cell>`, a `cell`) and every cell's fields (`@<name>//:cells.bzl`'s `CELLS`), generated from this module's registry on `python`, a standard-library interpreter (rules_python's `@python_3_14_host//:python`) |
| `bundle` | another workspace's timing entries, clock readers and diff sides, built there by its own pins through the front door (`bazel --bundle`) and read from the bundle cache by the workspace's pointer (`@<name>//:<target>`, `exported_entry`; `@<name>//:exports.bzl`'s `ENTRIES`; `:packages` and `requirements.lock`, which `environment` composes): a commit (`commit`, `remote`) or a local checkout (`worktree_env`), read on `python`, a standard-library interpreter (rules_python's `@python_3_14_host//:python`), [above](#bundles) |
| `docrefs` | the doc references' tool as `@<name>//:docrefs.py`, a copy of `fsla_devtools/docrefs.py` a workspace's `docrefs_test` runs ([below](#the-doc-references)) |
| `declarations` | the declarations check as `@<name>//:mirror.py`, a copy of `fsla_devtools/mirror.py` (standard library only) a workspace's `declarations_test` runs on its own interpreter ([above](#the-declarations-and-the-tripwire)) |
| `hermetic` | the hermetic check's and the layout lint's code as `@<name>//:check`, a copy of `fsla_devtools.hermetic` and `fsla_devtools.starlark_layout` (standard library only) a workspace with no environment of this module's runs its `hermetic_test` and `starlark_layout_test` with ([below](#the-hermetic-check)) |
| `host_toolchain` | the host C++ toolchain a workspace that compiles C++ registers (`register_toolchains("@<name>//:toolchain")`, and nvcc's `-ccbin`): PyTorch's own -- its manylinux_2_28 builder's gcc-toolset (GCC 13) on that builder's AlmaLinux 8 sysroot (glibc 2.28) -- from `pin`'s RPMs by digest, unpacked (`fsla_devtools/graph/rpm_root.py`) on `python`, a standard-library interpreter (rules_python's `@python_<version>_host//:python`); every library the toolset's programs load is the root's, linked into its `libs/` (`fsla_devtools/graph/elf_needs.py`), the C library alone the machine's, and a library the root lacks fails the fetch |

`python`, `pinned`, `cuda_toolkit` and `data` are REPRODUCIBLE repositories (`repo_metadata(reproducible = True)`: their result
is fixed by their pins and the files they read), so Bazel unpacks each once into the repo contents cache
(`host.build_cache`'s `repository/contents`) and every checkout's output base links it; `host_gpu` reads the dev config's
`host.devices` and `tree` the workspace, `cells`, `docrefs` and `declarations` are made from this module's source, `bundle` is another
workspace's build read from the bundle cache, and each is made per checkout.

<a id="the-hermetic-check"></a>**The hermetic check** (`hermetic_test`, `fsla_devtools.hermetic`):
every tool an action runs is pinned, and the machine gives only what an allowlist names with its reason. A workspace's
gate holds one over its gate's targets, `hermetic_test(name = "hermetic", targets = [...], venv = VENV)` (`allowlist`, a
file of its own that extends this module's default, `bazel/hermetic.json`; `cc = True` for a workspace that compiles C++). A workspace with no environment of this module's -- a public module
that takes this one only as a dev dependency -- runs it on its own standard-library interpreter instead, `python =
"@rules_python//python/bin:python", check = "@<hermetic>//:check"` (the `hermetic` tag's repository).
THE CHECK NEVER INHERITS ITS TARGETS' DEVICE NEEDS (Blake, 2026-11-30): it only reads their definitions, so its
`targets` edge serves every need set for analysis (a transition: `platforms:served` every set, and the analysis-only
platforms `//platforms:analysis_<arch>` -- each architecture with every grant, a backend that runs nothing -- appended
after the machine's), so a device target among them is compatible and read on a CPU worker too; without it Bazel would
make the check incompatible with that target wherever no device is served (every run of the gate) and skip it.
An aspect reads every action under the targets -- its command line, environment, a written file's text and the
repositories its inputs come from -- and the test refuses a machine path in any of them (`fsla_devtools.results.store`'s
pattern), a machine tool (an absolute path under `/bin`, `/usr`, `/opt`, `/etc`, `/lib`) the allowlist's `machine`
section does not name, and an input from a repository Bazel detected on the machine (`local_config_*`) its
`repositories` section does not; an action whose command line Starlark does not expose and that is not one of the
symlink and manifest actions is a finding of its own. It reads the repository rules through what Bazel records of them,
`MODULE.bazel.lock`'s `FILE:` and `ENV:` inputs of every module extension (a module's file, or a variable `environment`
names); the lockfile records no tool a repository rule runs, so it also reads the Starlark of the workspace's tree and of
this module for `rctx.which("<tool>")` and `rctx.execute(["<tool>", ...])`, each tool one `tools` names. With `cc`, the
`.bazelrc` keeps rules_cc from detecting the machine's compiler (`BAZEL_DO_NOT_DETECT_CPP_TOOLCHAIN=1`). With `sandbox = True`
the workspace's actions all run ON THE ROUTER'S WORKERS (Blake, 2026-11-29: one development path): its own
`.bazelrc` holds `fsla_devtools.hermetic.SANDBOX_FLAGS` -- `--spawn_strategy=remote,local`, every action on a worker and
here only an opt-out -- and none of the plain local sandbox's flags (`PLAIN_FLAGS`: the hermetic linux-sandbox and its
mount pairs, gone with the shell layer: what an action sees is its worker's image, [the one worker](#the-one-worker));
every opt-out tag (`no-sandbox`, `local`, `requires-network`, `no-remote-exec`, `external`, read from each target's
`tags` by the aspect) is an `opt_outs` entry, by label or by `kind:<rule>`; an action's own `execution_requirements`
opt-out (`no-sandbox`, `no-remote-exec`, `no-cache`, ...), which the aspect cannot read, is read from the `.bzl` sources
and is an `opt_outs` entry `file:<the file's path>` (another repository's file by its own name,
`file:@<repository>//<path>`, so this module's allowlist names its own files alike in every workspace: the store step's
`no-cache`, `file:@fsla_devtools//bazel/private/build/store.bzl`). An allowlist's `mounts` names a HOST INPUT of this
machine's own platform's sandbox (`host:<source>[:<target>]`, a target ending `/` a directory of names: [the local
sandbox](#the-local-sandbox), the results store's step's) with why; a program entry, the shell layer's, is refused. A
target tagged out of the router (an `opt_outs` entry) and a `bazel run` run on the machine's own `/bin` and `/usr`, their
one host dependency.

<a id="the-starlark-layout"></a>**The Starlark layout** (`starlark_layout_test`, `fsla_devtools.starlark_layout`). Bazel keys a fetched
repository on the file that defines its rule and on everything that file loads, so a repository rule shares its file
with nothing else: an edit to a build rule, or to another repository rule, never re-fetches it (the CUDA toolkit, the
host toolchain's RPMs, every environment). This module's Starlark is laid out so:

| File | Holds |
|---|---|
| `bazel/defs.bzl` | every build rule, macro and provider, re-exported: the one file a workspace loads them from; it defines nothing |
| `bazel/extensions.bzl` | the environment extension and its tags, loading each tag's repository rule |
| `bazel/private/repo/<rule>.bzl` | one repository rule a file (`python_env`, `pinned`, `host_gpu`, `cuda_toolkit`, `tree`, `data`, `cells`, `docrefs`, `hermetic_code`, `host_toolchain`, `bundle`), each loading only `common.bzl` beside it (a BUILD file's text, a tag's name, the interpreter attribute) |
| `bazel/private/build/<family>.bzl` | one build-rule family a file: `common.bzl` (the environment by label, the store's naming), `tree`, `checkout`, `tool`, `tier`, `bazel_version`, `hermetic`, `layout`, `cell`, `timing`, `session`, `instrument`, `diff`, `results`, `store` (the store step), `device` (a device action), `gpu` (the routing vocabulary), `stub` |
| `bazel/private/python/interpreter.bzl` | the interpreter an action runs and `python_inputs` |

Every workspace's gate holds the layout lint over its tree, `starlark_layout_test(name = "starlark_layout", venv = VENV)`
(or `python` and `check`, as the hermetic check takes them). It reads each `.bzl` with Python's `ast` and refuses a file
that defines both build rules (`rule`, `aspect`) and repository rules (`repository_rule`, `module_extension`), a file
defining a repository rule that loads anything but `@fsla_devtools//bazel/private/repo:common.bzl` and
`@bazel_tools//tools/build_defs/repo:{http,utils}.bzl`, and a public `defs.bzl` that defines a rule rather than
re-exporting it; each refusal names the file and the fix.

**The shared pins** (`pins/`, each a workspace's `@fsla_devtools//pins:<name>_pin.json`): one pin for each tool every FSLA workspace shares.

| Pin | Names |
|---|---|
| `uv_pin.json` | the uv every workspace's environment is built by, and the Python it installs |
| `cuda_toolkit_pin.json` | the CUDA toolkit (CUDA 13.5): NVIDIA's redistributable components at the release manifest's digest, what a workspace's `cuda_toolkit` tag unpacks; its CUDA major and the torch index that serves torch's wheels for it (`cuda_major`, `torch_index`), and the whole `--version` text of ptxas, cuobjdump, nvdisasm and compute-sanitizer (`version_texts`), which a workspace's build gate holds the unpacked tools to byte for byte (fsla's closed-world rule 1) |
| `nsight_compute_pin.json` | Nsight Compute, the profiler (`ncu`): the toolkit's manifest release of the component, by its archive's digest, what a workspace's `pinned` tag fetches and a developer's box installs |
| `nsight_systems_pin.json` | Nsight Systems, the timeline profiler (`nsys`): the toolkit's manifest release of the component, by its archive's digest, what a developer's box installs |
| `bazelisk_pin.json` | Bazel's launcher, the one tool a workspace bootstraps outside its graph ([the bootstrap](#the-bootstrap)) |
| `mold_pin.json` | the linker a workspace's graph links with (`@mold`, a `pinned` tag) |
| `host_toolchain_pin.json` | the host C++ toolchain (`host_toolchain`): the AlmaLinux 8.10 RPMs of the gcc-toolset PyTorch's CUDA 13 manylinux_2_28 builder carries and of its glibc 2.28 sysroot, each by its repository's digest |
| `clang_tidy_pin.json` | the analyzer of a workspace's unit lints (`@clang_tidy`, a `pinned` tag): LLVM's clang-tidy as a wheel, by the wheel's digest |
| `bazel_version` | the Bazel release the pins are tested with |

Each workspace keeps its own `.bazelversion`; `bazel_version_test(name, version = ".bazelversion")` fails
a workspace whose file differs from `pins/bazel_version`, the Bazel release the pins are tested with (this repository's own `.bazelversion` is held to it by the same test). A workspace puts it
in its gate. A `pinned` tag fetches a `.tar.gz`, a `.tar.xz`, a wheel or a bare binary by its pin.

**The generic rules** (`bazel/defs.bzl`): a check over the tracked tree (`tree_test`), a check of the commit
(`checkout_test`), the doc references ([`docrefs_test`](#the-doc-references)), a tree tool as a test (`tool_test`) or a
run target (`tool_run`), a package's part of the tree (`tree_part`), the pytest tiers (`pytest_tier`, `device_lane`),
the Bazel release check (`bazel_version_test`) and the front door stub check (`stub_test`). Each takes the workspace's environment as an
argument; a workspace wraps them once with its own. A check over the tree or a tier that reads another repository's
files names it in `repos` (a label of it -> a variable): its files join the runfiles and its root is exported as that
variable (`{"@fsla_data//:records": "FSLA_DATA"}`, the pinned data). **The results store's rules**: the records'
index as a build output (`results_index`), a data repository's.

**The measurement rules** (`bazel/defs.bzl`): a cell's description (`cell`), a bundle (`timing_bundle`), a timing
entry in it (`timing_entry`), an interleaved session over entries (its calls spread over the processes of each
bundle) or a memory pass, a device action
stored by its store step (`device_session`), [above](#timing); another workspace's entry
(`exported_entry`, the `bundle` tag's), [above](#bundles); a diff side, verdict and gate (`diff_side`, `diff_verdict`,
`diff_test`), [above](#the-diff); an instrument (`instrument`) and a build output's record that `bazel build` stores
(`results_store`), [above](#instruments); the store step over any targets' sample directories (`store_samples`, and
`store_action` for a rule of a workspace's own), [above](#the-store-step); and the workspace's stamp alone (`workspace_stamp`, `<name>.stamp.json`,
refusing a workspace that stamps no commit), the provenance of what a program run by `bazel run` measures and stores
itself (fsla's lab).

## <a id="the-builds-limit"></a>The build's limit

`host.build_limit` chooses how the machine's Bazel servers are held (`fsla_devtools.graph.build_limit`); it is set, never
detected. The budget is sized from the machine: its CPUs less two, MemoryHigh at its memory less THE RESERVE
(`host.build_reserve_gb`: what runs beside the builds -- the router, the host agent, the desk workers and the actions
they run, the shells and agents driving the builds; null a quarter of the memory) and MemoryMax a GiB above it, the
backstop (on 2026-11-30 a cargo build of the NativeLink fork beside a dozen Bazel servers filled the desk's memory
and swap, the router's start hung in its stores' metadata scan and every build failed for ~5 minutes). Their swap is capped too
(`host.build_swap_gb`, MemorySwapMax; null a third of the machine's swap), so the builds never fill it: past
MemoryHigh they are throttled, and only a build is killed, past MemoryMax with its swap full -- never the router.

- **"server"** (the default: a rented box, CI, a container -- one server building at a time). Each command's server is
  told the budget (`--local_resources` cpu, memory, and `gpu` = `host.gpu_shared_slots`), and nothing is set up. A
  command is refused while another server on the machine is busy with one (its output base's lock held), naming
  "machine"; the override says why, `BUILD_LIMIT_OVERRIDE="<why>"`. An idle server is never a refusal (a bundle
  is built by the front door before its workspace's server starts, never from inside a build).
- **"machine"** (a desk, where several checkouts build at once). Every server runs inside one systemd user slice,
  `fsla-build.slice`, whose `MemoryHigh=`, `MemoryMax=` and `CPUQuota=` are the budget, so the sum over every server is
  the kernel's to hold: memory past MemoryHigh is throttled and reclaimed, a process is killed only past MemoryMax. Each
  server is still told the whole budget, so a lone build is the fastest one and several at once share the slice. The
  front door starts a workspace's server through `systemd-run --user --scope` in a scope of the slice of its own
  (`fsla-bazel-<key>.scope`: a shell's process cannot move itself into the user manager's tree), the server carrying
  `--experimental_cgroup_parent` naming that scope; a server it finds running elsewhere -- started before the slice, or
  by a command whose startup options differ -- it shuts down and starts again there, and says so.

  **Heavy work that is no Bazel action** runs in the slice too: `bazel --heavy [-C DIR] -- <command...>`, from any
  FSLA checkout, runs the command in `DIR` as an action runs -- the quiet lock shared, niced, in a scope of the slice
  -- so its memory is the builds' budget's. It is the route for a cargo build of the NativeLink fork, which builds outside
  Bazel: fsla's action hook (`graph_only`) names it when it refuses a bare `cargo build` or `cargo test`.

  **The router is protected**: its supervisor -- NativeLink, the placer and the desk workers' relays with it -- starts
  in a scope of `fsla-router.slice`, which with its scope and `fsla.slice` above holds the router's MemoryLow
  (`ROUTER_LOW_MB`, 1 GiB: NativeLink's resident set and its scan's dentries and inodes, measured), so a reclaim takes
  the builds' memory first and a start (after a moved pin or a crash) reads its files' metadata from memory. Measured on a spare
  port (`python3 -m fsla_devtools.graph.limit_trial start`): under a load that filled a 2.5 GB parent standing for the
  machine, the router's scan metadata (175 MB at 128,000 files) went to 7-43 MB unprotected; with MemoryLow alone it
  stayed while the load could swap and went once the swap was full (the start 17.3 s against 1.6 s warm: the kernel
  breaks a MemoryLow rather than kill); with the builds held below the reserve it stayed in both (the start 1.65-1.9
  s). The cap is the protection, MemoryLow the second line, and the builds' swap cap keeps the swap MemoryLow
  needs.

Every compile declares what it takes (a repository's `resource_set`), and a device test takes the server's `gpu`
resource (`resources:gpu:1`, `pytest_tier` and `device_lane`); the GPU lock holds the machine's device.

**Setting "machine" up.** Once, as root (the owner's step; both are read at WSL's next start, `wsl.exe --shutdown`):

```ini
# /etc/wsl.conf
[boot]
systemd=true
```

```ini
# /etc/systemd/system/user@.service.d/delegate.conf -- systemd 249 delegates only pids and memory to a user's manager
[Service]
Delegate=cpu cpuset io memory pids
```

The router's MemoryLow holds against a reclaim across the whole machine only where the system's levels above the user
manager hold it too (this kernel protects no level whose ancestors do not), once, as root, in force at once:

```bash
sudo systemctl set-property user.slice MemoryLow=1024M
sudo systemctl set-property user-$(id -u).slice MemoryLow=1024M
sudo systemctl set-property user@$(id -u).service MemoryLow=1024M
```

Then `"build_limit": "machine"` in the dev config's `host.json` and `bazel run //:dev_slice` in any repository: it writes
`~/.config/systemd/user/fsla-build.slice` sized from the machine, and `fsla.slice` and `fsla-router.slice` holding the
router's MemoryLow, reloads the user's manager and starts the slices (rewritten when the machine changes). The machine
check (fsla's `bazel run //:check`) holds it: systemd running, the user manager answering, the cpu and memory
controllers delegated, the slice installed and its limits in force, every live server inside its scope, the reserve
covering the router's MemoryLow, the router's slices and the system's levels holding it, and the running router inside
its slice, each failure with its fix.

## <a id="the-bootstrap"></a>The bootstrap

A machine runs one step outside the graph, since nothing can run through `bazel` before `bazel` exists: by the
machine's own `python3`, in any FSLA checkout,

```bash
python3 bazel/bazel --bootstrap             # the pinned bazelisk under host.tools_dir; `bazel` (host.bazel) linked to it
python3 bazel/bazel --bootstrap --bin-dir   # the directory `bazel`'s link is in, for a PATH that lacks it
```

A repository's `bazel/bazel` is [the stub](#the-stub): it runs the front door of the commit the repository pins
(fetched once under the build cache, so a fresh machine needs only git and the checkout), whose `--bootstrap` is
`fsla_devtools.pinned`'s.
The bazelisk is `pins/bazelisk_pin.json`'s release, downloaded from its URL or a mirror (asked again after a server
error or a dropped connection), verified against the pin's digest and installed in its pin's folder under
`host.tools_dir`; `host.bazel` (`~/.local/bin/bazel`) is linked to it. A link to another pinned release is replaced,
and anything else at that path is refused, never overwritten. A repository's own setup installs its developer tools the
same way (`fsla_devtools.pinned.ensure`: fsla's `bazel run //:init`, its Nsight releases), and its machine check reads
a release's version through `pinned.version` -- bazelisk's by its digest, since it prints none without downloading a
Bazel.

## <a id="the-machines-disk"></a>The machine's disk

A development machine fills its disk with what the checkouts leave behind: worktrees, each with a Bazel output base
(2-4 GB in fsla) that Bazel keeps after the checkout is gone, and downloads nothing deletes. Under WSL a peak is
permanent until it is undone by hand: WSL's virtual disk only grows, so its Windows drive keeps the space until the disk
is compacted. The front door holds three things against it, each read from the dev config's `host` section, none
starting a Bazel build (`fsla_devtools.disk`).

**The worktree cap.** The machine holds at most `host.worktree_cap` (16) live linked worktrees across its FSLA
repositories together: `host.repositories`, or by default every git checkout beside the main checkout of the workspace the
front door runs for (never beside the fsla-devtools it runs, a pinned commit's checkout under the build cache) whose
`origin` is one of fsla, fsla-devtools, warpline, fsla-results, fsla-bench and fsla_paper (a checkout's folder may have any name).

```bash
bazel --worktree list                          # every live linked worktree, oldest first: clean or dirty, merged or not
bazel --worktree add <path> <commit> [-b BR]   # a worktree of this checkout's repository, refused past the cap
bazel --worktree remove                        # THIS worktree, the checkout the command runs in
bazel --worktree remove <path> [--force]       # another one, by its path
```

An add wires the new worktree's hooks as its repository's main checkout has them: `core.hooksPath` set for the worktree
alone (`git config --worktree`) where the worktree does not already read it, as fsla-bench's and fsla's are set per
worktree (a repository that sets it in its shared config needs nothing).

An add past the cap is refused, and the refusal lists the worktrees that can go -- clean (no tracked change, no
untracked file), merged into their repository's default branch (`origin/HEAD`'s, else `main` or `master`) and not
locked, oldest first by when git last wrote their index -- with the command that removes one. A removal expunges the
worktree's Bazel output base first (`bazel clean --expunge` in it, which stops its server; the base is found in the
output user roots, `host.bazel_output_roots` or Bazel's default, by its `DO_NOT_BUILD_HERE`), then removes the checkout
(`git worktree remove`); a base the expunge leaves keeps the worktree. It refuses a dirty or unmerged worktree unless
named by its path with `--force`, a locked one, and a main checkout always. A repository's own worktree command creates
through `add` and keeps its own set-up steps after (fsla's `bazel run //:worktree`). The census reads git without
writing an index (`--no-optional-locks`), and an add holds the machine's `worktrees` file lock, so two adds never both
pass the cap.

**Landed worktrees go by themselves.** Before a build, test or run the front door sweeps: a worktree `add` made, with at
least one commit of its own (past the base `add` recorded in its git directory), all of whose commits are in
`origin`'s default branch (fetched, at most once in five minutes), a clean tree and no process working inside it, is
removed through the same path with its output base, and each removal is printed. A fresh worktree with no commit of its
own is never removed, nor one with unpushed commits, changes, or no recorded base (made by `git worktree add`).

**The free-space floor.** A `build`, `test` or `run` is refused before Bazel starts while a watched filesystem has less
free than `host.free_floor_gb` (30 GiB): `host.watched_filesystems`, or by default the root and, under WSL, the Windows
drive WSL's virtual disk lives on -- the mount that holds `host.windows_system32`. The refusal names each filesystem, its
free space and the floor, and what the worktree tool would free (the clean, merged worktrees and their output bases,
measured by `du`), and says when space freed inside WSL returns to the Windows drive only after a compaction. The one
override is an environment variable that says why: `DISK_FLOOR_OVERRIDE="<why>" bazel build ...` (the name the
machine's memory guard reads for its own floor). Every other command -- `clean`, `shutdown`, `query`, the worktree
tool -- runs under the floor, so a full disk can still be freed.

**The download trim.** Bazel's repository cache (`host.repository_cache`, by default `host.build_cache`'s
`bazel/repository`: the machine's one `--repository_cache`, the archives cold and fit for a slower disk; the extracted
`contents/` stay in `host.build_cache`'s `bazel/repository/contents`, passed as `--repo_contents_cache` when the key is set) keeps every archive a repository rule downloads, by the sha256 the rule pins it to, and deletes
none. Every Bazel command through the front door deletes the downloads (`content_addressable/`) unused for
`host.downloads_max_age_days` (30), at most once a day (a stamp's time is all it reads when none is due), under a lock
a second trimmer does not wait for, and prints one line of what it deleted. A download is safe to delete: the next
fetch that needs it downloads it again and checks it against the same pinned digest, so a deletion costs a download,
never a different result. "Unused" is the entry's `file`'s modification time, which Bazel 9.3 updates on every cache
hit. The repo contents cache beside it (`contents/`) is Bazel's own to collect, and nothing else of a cache is deleted.
Null `host.downloads_max_age_days` trims nothing.

**Bazel's caches are bounded** (the machine's rc file, from the dev config): the shared disk cache at
`host.disk_cache_max_gb` (15 GiB, `--experimental_disk_cache_gc_max_size`), which Bazel collects once a server has
idled, and the extracted repositories in `contents/` at `host.repo_contents_max_age_days` (3 days unused,
`--repo_contents_cache_gc_max_age`), since each move of a module's pin extracts its toolkits again (the cache reached
28 GB without it). Null leaves either unbounded. An idle Bazel server exits after `host.server_idle_secs` (600, `startup --max_idle_secs`; null leaves Bazel's three hours).

**The contents cap.** Beside the age bound, a build, test or run through the front door trims the repo contents cache
(`contents/`) least recently used first to under `host.repo_contents_max_gb` (20 GiB), at most once an hour (a stamp's
time is all it reads when none is due), under a lock a second trimmer does not wait for, and prints one line of what it
deleted. An entry is `contents/<hash>/<uuid>` with its `<uuid>.recorded_inputs`, whose modification time (Bazel touches
it on each use) is its last use. An entry a live server's output base links to is never deleted: the trim reads each
output base's `external/` symlinks (under `host.bazel_output_roots`) for each whose `server/server.pid.txt` names a
running process. A deleted entry is extracted again when a fetch needs it. Null `host.repo_contents_max_gb` trims
nothing.

## <a id="remote"></a>Remote execution and build without the bytes

A worktree's output base holds what the checkout runs, not the graph's intermediates: the front door's machine rc
(`front_door.remote`) builds without the bytes on every command -- `--remote_download_outputs=toplevel` (a build
downloads the outputs of the targets it was asked for and what a local action or test reads; every other output stays
in the cache) and `--experimental_remote_cache_eviction_retries=5` (an output the cache evicted mid-build is rebuilt and
the build retried). Both are Bazel 9's defaults, written so a user rc read before the machine's cannot widen them; with
no remote cache they change nothing. The rc also writes `build --nobuild_runfile_links`: `bazel build` writes each
target's runfiles manifest and no tree of links; `bazel run` and `bazel test` create the tree for what they run. Never run
a built program by its `bazel-bin` path (its runfiles tree is not there). `host.remote_upload` (bool, default true): false writes `build --noremote_upload_local_results`, so a local build reads the
remote cache and does not upload its results (remote execution is unaffected), for a cache whose monthly transfer is
bounded. No key reaches Bazel: the router holds every key a remote takes ([the router](#the-router)), so no
repository, rc, command line or Bazel process holds one.

The machine has ONE build path (Blake, 2026-11-29: one development path, the router every developer runs), `host.remote`
`"router"`: every command through NativeLink on this machine ([below](#the-router)), every action on its workers. The
default machine config is LOCAL-ONLY, no account: one cache tier under `~/.cache/fsla/nativelink` and the desk's own
workers (`config.ROUTER_DEFAULT`, the sample `samples/dev-config/local/host.json`). The plain local path -- local Bazel
in the hermetic sandbox and its shell layer -- and the direct executor (`host.remote_executor`, `host.buildbuddy_key_file`)
are gone; a config naming them is refused.

| `host` key | default | the machine rc writes |
|---|---|---|
| `remote_jobs` | 80 | `--jobs`: the actions in flight, the router's workers' cores; this machine's own actions stay within the build's limit (`--local_resources`) |
| `remote_exec_properties` | the action environment's image alone, `{"container-image": "docker://<devbox_base>@sha256:<digest>"}` | `--remote_default_exec_properties=<key>=<value>`, one a property: Bazel's host platform as every executor sees it -- its image the pinned devbox_base (glibc 2.35, above the pinned host toolchain's 2.28 floor), the image every worker runs an action in and BuildBuddy runs a CPU action in, so a result is one wherever it ran |
| `container_runtime` | `"docker"` | nothing: the runtime the desk's workers' containers run under ([the one worker](#the-one-worker)) |

What runs here: an action tagged `local`, `no-remote` or `no-remote-exec` (Bazel keeps it off the router; `no-sandbox`
alone does not), each an `opt_outs` entry with why, and the results store's step ([the local sandbox](#the-local-sandbox)).
Every other action -- a CPU tier (`pytest_tier`, its dev config an input), a compile, a device tier or lane on its
platform ([GPU routing](#gpu-routing)) -- runs on a worker, on its declared inputs alone: the interpreter's standard
library through `python_inputs`, a compile's `PWD` the fixed `/proc/self/cwd` (fsla's `cuda_unit`), so an object is the
same bytes on every worker. A check of the commit and the doc references are `local`. Their passes are still cached.

## <a id="the-router"></a>The router

The router is NativeLink (`pins/nativelink_pin.json`: our fork's static Linux x86_64 release, `Blakexx/nativelink`
v1.9.0-fsla.7, upstream v1.9.0 plus the `platform_router` scheduler, its `child_timeout_s` (a child that does not
answer -- an unreachable BuildBuddy -- is skipped at start and refuses its actions UNAVAILABLE, so NativeLink still
listens and Bazel's fallback runs them here), its placed routes ([placement](#placement): each action's candidates'
reach surveyed for the placer; a step Bazel cancels told to the placer as ended, `cancelled`, so its reservation goes),
the grpc scheduler's own `header_files` (BuildBuddy's key, read by NativeLink; a client's never forwarded), the
worker's keepalive naming the steps still fetching their inputs (a step's `Action.timeout` counts from its command's
start, so a cold box's fetch is no timeout) and its `reach` ([the presence rule](#the-presence-rule)), and the `health` (a tier may
`start_down`) and `fast_slow_union` stores ([the reach table](#the-reach-table)), by its
digest, installed
under `host.tools_dir` by
`fsla_devtools.pinned`), the one endpoint every Bazel command of the machine speaks to
(`fsla_devtools.graph.router`). The front door, before any command that may reach a remote (all but `query`, `shutdown`, `clean`, `version`, `help`, `license`):

- **starts it** where it is not running: the pinned release installed if missing, NativeLink's config generated from
  `host.router` (`router.nativelink_config`), one supervisor a machine (the router's file lock; its state under
  `host.build_cache`'s `router/`), the start waiting for NativeLink's health (`GET /status`) answered by the NativeLink
  it started -- the process listening on its port (`router.listener`, by its socket's inode), never another router
  that holds the port, which fails the start naming its holder; a config that changed, or a moved owner pin (the code it runs: `host.router.devtools`'s commit, the checkout's HEAD commit,
  never its uncommitted edits, where none is named), restarts it, and a start is
  refused, before anything runs, while a tier's directory or a key file is missing;
- **points Bazel at it** (the machine rc): `--remote_cache=grpc://localhost:<port>`, and where it serves an executor
  (its desk's workers or an executor entry: `router.executor`) `--remote_executor` at the same endpoint with
  `host.remote_jobs`, the remote strategies and the host platform's exec properties; `--noremote_upload_local_results` whatever
  `host.remote_upload` says only where the desk writes BuildBuddy's cache ([the reach table](#the-reach-table)): a
  local result otherwise lands on this machine's tiers alone; the GPU platforms (`host.gpu_platforms`) are registered
  under its executor;
- **keeps it up** (Blake, 2026-11-30: the router stays up): no idle stop -- a command's first need starts it, a config
  that changed or a moved owner pin (`host.router.devtools`: the supervisor runs the new commit) restarts it at the
  next command, and otherwise it runs until `bazel --router stop` or NativeLink's own exit,
  so no build waits on a start's metadata scan but the first. `bazel --router status|start|stop` reads (the machine
  check's rows), starts or stops it by hand.

`host.router` is `{"cache": [...], "desk": {...}, "executors": [...], "port": 50051, "copy_mb_s": {...}}`
(`router.invalid` refuses any other shape):

| key | what it is |
|---|---|
| `cache` | the tiers, fastest first, each `name`d: `{"name", "path", "size_gb"}` a directory on this machine (an SSD, then the big disk), never made by the router, so a tier on an unmounted disk is refused rather than filling the root; `{"name", "buildbuddy": {"key_file", "providers_key_file"?}}` last, BuildBuddy's cache, and the read-only key a provider whose entry reads it reads BuildBuddy with (required there). The slowest local tier also holds the AC's 1 GiB |
| `desk` | `{"reads": [...], "writes": [...]}`: what Bazel on this machine reads, nearest first, and where its uploads land ([the reach table](#the-reach-table)); with `"platforms": ["host"]` (the default's) the desk runs steps on [its workers](#the-desk-executor) -- `slots` (the CPU worker's actions at once, by default half the cores), `work_gb` (each worker's own disk, 10), `sandbox` (the features every action of the desk's runs under, by default `["filesystem", "network"]`: [the one worker](#the-one-worker)), `cpus` and `memory_gb` (the CPU worker's container's limit: its slots and half the memory by default), `gpu_cpus` and `gpu_memory_gb` (each card's: 4 and 16) -- and each card of `host.devices` is a provider of its own, [the desk's cards](#the-desk-s-cards) |
| `executors` | the upstreams the router routes actions to, each one kind with its settings and the execution platforms it serves (`"host"`, Bazel's own, or a `host.gpu_platforms` name): at most one `{"buildbuddy": {"key_file"}, "platforms": ["host", ...]}`, the default, whose platforms are its pools' alone, and one entry a provider kind, `{"modal": {"key_file", ...its settings}, "platforms": ["h100"]}` or `{"nebius": {...}, "platforms": ["host", "h100", "h100_clock"]}` -- each provider's settings may name its `sandbox` features (`router.PROVIDER_SANDBOX`: Nebius `["filesystem", "network"]`, Modal `[]`) -- which may serve the same need sets as another provider and Bazel's `"host"` platform (CPU work on a box already up, only where `host.remote_exec_properties`' `container-image` is the box image, so a CPU result is one wherever it ran: `router.host_image_refused`) -- the router places each step ([placement](#placement)). BuildBuddy's entry may name its plan's prices, `price_dph` (a running hour) and `transfer_usd_per_gb` (its cache's transfer: 0 under the plan's monthly cap, the Team plan's price past it), each 0 by default. Each entry declares the tiers it `reads` and `writes` ([the reach table](#the-reach-table)). With no BuildBuddy entry the router refuses an action no route takes, naming its properties. A BuildBuddy executor reads its inputs from BuildBuddy's CAS, so it needs the BuildBuddy tier. Empty: a cache-only router |
| `port` | the router's port on 127.0.0.1 (default 50051) |
| `copy_mb_s` | a tier's name to the megabytes a second a copy into or out of it moves, placement's data-movement rate (`cache_reach.copy_rate`; by default a local disk 500, BuildBuddy 10, a placeholder for the home link: set the machine's) |
| `devtools` | the fsla-devtools commit (40 hex digits) whose code runs the router: [the router's owner](#the-routers-owner) |

**<a id="the-routers-owner"></a>The router's owner** (T52, 2026-11-29: one router config for every repository). The
router is one process a machine, shared by every workspace's front door, and its config, supervisor, placer and desk
scripts are fsla-devtools code; each workspace's front door runs the commit that workspace pins, so two front doors of
different pins would generate two configs and restart the router under each other's builds. Where `host.router.devtools`
names a commit, every front door -- whatever its workspace pins, a devtools worktree's own included -- starts the router
from that commit's checkout under the build cache (`router.owner_checkout`: the stub's `checkout`, fetched once from
`router.REMOTE`, read-only) by `bazel --router start` there, and the in-process start runs only where its own code is the
owner's: NativeLink's config is the machine config's alone. Moving the router to newer code is a machine config edit
(an owner that predates the key refuses the config). Each front door still writes its own rc (the endpoint, the uploads,
the fallback), from the same machine config. Unset, each front door runs its own (a test's or a scratch dev config).

**A commit built by its own pins** (a [bundle](#bundles)'s reference, `FSLA_GRAPH_OWN_PINS`) reads this machine config
as it is (amendment 5: no view of it for an old pin), so a reference is a commit whose own pinned fsla-devtools reads
the router's config (fsla-devtools at the one-worker commit or later); one whose pin refuses a key fails its build
naming the key. An older commit builds by hand through its own front door, checked out, with a dev config of its own
era (`FSLA_DEV_CONFIG` naming a folder its devtools reads, e.g. `"remote": "local"`), never through a bundle.

**The stores** are derived from [the reach table](#the-reach-table) (`fsla_devtools.graph.cache_reach`): Bazel's CAS is
the desk's tiers nearest first, a union, a read filling this machine's tiers; its AC the local AC tier over
BuildBuddy's behind a completeness check (a bare grpc AC store answers no size, so it fills no faster tier); every
tier behind its health state; the BuildBuddy scheduler forwards with the key header of Bazel's own request.

**The routes** (Blake, 2026-11-29: a platform-routing scheduler in our own NativeLink fork): the instance's scheduler is
the fork's `platform_router`, which sends each action by its platform properties to a named child scheduler
(`router.routes`). BuildBuddy's grpc scheduler is the default: every action no route takes -- a GPU platform the
BuildBuddy entry serves as a pool, and the host platform's (the CPU work) where BuildBuddy alone runs it. THE CPU ROUTE,
where more than one executor runs Bazel's host platform (`router.placed`: the desk's CPU worker, BuildBuddy, each provider
naming `"host"`), matches `host.remote_exec_properties` and is placed among them. A need set the providers or the desk's
cards serve is a placed route (`place`: every desk card first, [the desk's cards](#the-desk-s-cards), then the schedulers
of every entry serving it, in the config's order, then the desk's CPU worker, a candidate for CPU work alone: a test's XML
spawn), most specific first, and for each of its actions the fork asks the
placer which takes it ([placement](#placement)); the fork places again an attempt that
ended without a result, at most twice, and a provider's scheduler retries as little as NativeLink lets it
(`router.PROVIDER_RETRIES`: once, since it reads 0 as its default; an action waits at most 30 minutes with no worker
connected, `NO_WORKER_SECS`, and the placer faults one whose box is gone within its check). Each provider entry gets a simple
scheduler whose workers are its boxes, and their server on `127.0.0.1:<port + 10 + i>` (`i` the entry's index among the providers),
which a box's worker dials through the tunnels its provider opens: the worker API, the tiers of this machine its entry
reads (`router.served_cas`, `CAS_<KIND>`) as the box's CAS and the AC's local tier (`LOCAL_AC`) as its AC. A box reads
the inputs Bazel uploaded from there and writes its outputs and results there -- never to BuildBuddy, which gets a
BuildBuddy action's own inputs on demand ([the presence rule](#the-presence-rule)); Bazel reads them from the CAS and
AC, whose tiers they are. Every GPU platform carries the routing properties beside its own exec properties
(`router.routing_properties`, written by `fsla_devtools.graph.platforms`, its pass's key: [GPU routing](#gpu-routing)):
`gpu_arch` = its architecture and each grant it declares `= granted`, and a providers' platform also the image its
actions run in (`gpu_image`, the pinned devbox_base every box runs them in) and its `card` where it names one
(`gpu_card`: served only by an entry whose `card` is the same). A placed route matches all of them but the GPU-sharing
one (`gpu_slots`, `router.SLOTS`: the simple scheduler's minimum property, against the box's capacity); a box's worker
declares the same (`router.worker_properties`). A route that would take actions of a platform other schedulers serve
(the same match) is refused; a platform's route never takes a pool's (a pool carries no `gpu_image`), and two
platforms of the same schedulers may differ by their `gpu_slots` alone (a shared and an exclusive one).

<a id="the-reach-table"></a>**The reach table** (Blake, 2026-11-29: each provider entry declares the cache tiers it
reads, nearest first, and writes; the router derives every store chain from them; `fsla_devtools.graph.cache_reach`,
whose docstring holds its shape for every reader, placement's data-movement term among them). A tier is a shared one,
the router's -- a `cache` tier by its `name` -- or an entry's own, which only it reaches: the desk's `disk` (Bazel's
disk cache, Bazel's own), a Nebius box's `disk` (its worker's CAS, kept across a stop), a Modal sandbox's `volume`. The
entries: `desk` (Bazel here), the BuildBuddy executor's and each provider's. The samples' table:

| entry | `reads` (nearest first) | `writes` |
|---|---|---|
| BuildBuddy | `buildbuddy` | `buildbuddy` |
| the desk (`desk`) | `disk`, `ssd`, `e`, `buildbuddy` | `ssd`, `e` |
| a Nebius box | `disk`, the desk's tiers, `buildbuddy` | `disk`, the desk's tiers |
| a Modal sandbox | `volume`, the desk's tiers, `buildbuddy` | `volume`, the desk's tiers |

An entry reads its own tiers first and writes only tiers it reads; a provider writes a tier of this machine the desk
reads (Bazel reads its outputs there) and never BuildBuddy's (its BuildBuddy key is read-only); the BuildBuddy executor
reaches BuildBuddy's cache alone. **A box's own disk is a live copy** (T114's open finding, ruled by the presence rule):
its worker's NativeLink serves its working store read-only on the box (`gpu.BOX_OWN`), its first tunnel brings it to
`127.0.0.1:<port + 30 + i>` (`router.own_store`, `OWN_<KIND>`, behind its health state and down from the start,
`start_down`, so no caller waits on a box that is not up), and it is the last, read-only tier of Bazel's CAS and of the
presence rule's source, after the desk's workers' own disks (each served by its worker through its relay, the source's
alone: never what Bazel is told is present, since a blob a worker's disk alone holds is one Bazel uploads again or the
router copies from that disk): an output whose every tier of this machine was down
when its box wrote it is served to Bazel by copying it from the box, never "Missing digest" while a live copy exists. From it: Bazel's CAS (the desk's chain), each provider's boxes' server (the tiers of this
machine it reads), each box's worker (`gpu.worker_config`: its working disk first, its own tiers, the router's server
for this machine's tiers -- written, never filled, so a read of BuildBuddy stays off the home link -- and BuildBuddy
directly where it reads it). Every chain is a union (the fork's `fast_slow_union`): a blob any live tier holds is
present.

**Health** (Blake, 2026-11-29: best-effort is just health, for every tier and provider): every shared tier sits behind
its health state (the fork's `health` store, `cache_reach.HEALTH`): a call it fails, or one that moves nothing for 10 s,
takes it down, and while down it is absent to every call at once -- nothing present in it, a read NotFound, a write
drained and skipped, never replayed -- while a probe in the background asks it every 30 s; when it answers it rejoins
as it is, with no resync (content addressing: it can only lack blobs). So FindMissingBlobs, GetActionResult, an upload
and a box's read never fail, and wait at most 10 s once, because BuildBuddy, or any one tier, is unreachable; the router's log says when a tier goes down (`health: the tier is down`) and comes back. A provider whose
executors are down is absent from placement ([placement](#placement): a fault leaves it unhealthy), and BuildBuddy's
executor down refuses its actions UNAVAILABLE within `child_timeout_s`.

<a id="the-presence-rule"></a>**The presence rule** (Blake, 2026-11-29; 2026-11-29-p93-provider-outputs-reach-buildbuddy-only-on-demand):
before the platform router hands a step to an entry's scheduler, every input of it -- its Action, its Command, every
blob of its input tree -- sits in a live tier that entry reads, else the router copies it from any live copy into the
nearest live tier the entry reads, and logs the blobs and bytes it copied; an input in no live tier refuses the step
(`cache_reach.presence`, the fork's `platform_router` `reach`, 1.9.0-fsla.5; a directory found whole in an entry's reach
is not checked again for 5 minutes). So a box's output, on this machine's tiers alone, reaches BuildBuddy only when a
BuildBuddy action reads it, and only that action's inputs go (T101's write-through of every box output, and the
rewind without end it fixed -- 197 runs of the producer -- are both gone); a box that reads BuildBuddy reads what only
BuildBuddy holds itself, read-only, on the tier's `providers_key_file` (`router.direct`), never through the router.

<a id="the-desk-executor"></a>**The desk's workers** (Blake, 2026-11-29: every executor is a provider; the desk's workers out
of the router's process): where `host.router.desk` names `"platforms": ["host"]` (the default), the desk runs steps on
WORKERS OF ITS OWN (`router.desk_workers`): the CPU worker (the `DESK` scheduler, every property ignored -- the placer
sends it CPU work alone -- its server on `127.0.0.1:<port + 9>`: the worker API, the desk's CAS, the router's AC) and one
a card ([below](#the-desk-s-cards)). Each is [the one worker](#the-one-worker): NativeLink's worker in a long-lived
container of the one image (`router.worker_spec`, `fsla-worker-<port>-<name>`), its own disk under
`router/desk/workers/<name>/state` (its CAS before the router's: `router.desk_worker_config`), its settings under
`etc/`, its own resource limit (`cpus`, `memory_gb`), the router reached through its relays alone (`host-relays.json`,
`fsla-worker host`), at most `slots` actions at once, each action through the one entrypoint with the desk's `sandbox`
features. THE SUPERVISOR (`router.DeskWorkers`) starts each worker's relays and container once NativeLink is healthy,
looks at each every 3 s and starts again the one that ended -- that worker alone, its last log lines in
`router/supervisor.log` -- holds a connection to the host agent (the actions' locks) and stops them with the router. AN
EXECUTOR NEVER OVERRIDES THE IMAGE'S USER: a worker and its actions run as the user the image names (the pinned
devbox_base names none: root), part of an action's environment and in its key through the image's digest; nothing hands
an action's files back, since the worker that wrote them removes them. Every action holds this machine's quiet lock
shared, so a measurement here (the lock exclusive) has the desk to itself.

<a id="the-desk-s-cards"></a>**The desk's cards** (Blake, 2026-11-29: under the router the desk is one more provider -- a
local worker per listed GPU, pinned by CUDA_VISIBLE_DEVICES, offering that card's architecture and capabilities, placed
by cost like any provider; a machine may list GPUs of different kinds): where the desk runs steps, each card of
`host.devices` is a worker of its own (`router.desk_gpus`, `router.desk_workers`): the `DESK_GPU_<i>` scheduler (every
property ignored: the placer sends it the steps its card serves), its server on `127.0.0.1:<port + 40 + i>`, its
container holding that card alone (the runtime's GPU by its uuid, and `CUDA_VISIBLE_DEVICES=<uuid>`, so no step lands on
another card; `gpu_cpus`, `gpu_memory_gb`), at most the GPU lock's shared holders (`host.gpu_shared_slots`) at once --
the scheduler's accounting; THE AGENT'S LOCK IS THE GUARANTEE (amendment 6): every action takes the host agent's GPU
lock of its card itself in the one entrypoint, exclusive where its platform grants `gpu_exclusive` or asks every slot,
shared else, and the quiet lock shared after it, the locks' wait outside the step's timeout. It offers its card's
architecture (of its compute capability), its model (`router.card_name`: `rtx_3080_ti`, a platform's `card`) and the
grants `host.device_grants` declares (default `gpu_exclusive`) and `gpu_clock_lock` exactly where the host agent offers
its clock lock -- never `host_quiet`. Every GPU route lists every card, and the placer refuses one whose card lacks a need, naming why
(`router.card_serves`: "its card (NVIDIA GeForce RTX 3080 Ti) is sm_86, the step needs sm_90a"); a declared need set no
provider serves and no BuildBuddy pool names is the cards' route where one serves it, and each card kind's need sets
that no `host.gpu_platforms` entry declares are platforms of their own (`router.desk_platforms`: the shared one, its
architecture and its grants but `gpu_exclusive` and what needs it, `sm_86`; and the exclusive one, every grant,
`sm_86_gpu_clock_lock_gpu_exclusive`), so a machine whose cards are the router's keeps a platform for every device test.
`local` then holds no device ([GPU routing](#gpu-routing)); a desk that runs no step keeps its device there. The GPU
lock is one a card (T138), so on a machine of several cards an exclusive step on one card holds back no other card's
steps; a holder naming no card (an older client) waits for every card's.

The providers' key reaches a box in memory alone: a Nebius box's filled worker config goes over ssh into its tmpfs
(`gpu.BOX_MEMORY_CONFIG`; the disk's config path a link to it), and Modal's sandbox holds it as Modal's secret (made
from the key file by Modal's client), filled into a copy of the config in `/dev/shm`; its outbound network then lets
BuildBuddy's addresses out beside the loopback. What a box read from BuildBuddy is counted (`gpu.buildbuddy_egress`:
the blobs its CAS took since its worker started that neither the router's copy nor its Volume held) at `bazel --gpu
status`, `stop` and `destroy`, appended to `gpu/<kind>-buildbuddy.log` and booked with the session.

**No local fallback** (Blake, 2026-11-29: under the router the desk is one more provider, so a BuildBuddy outage needs no
Bazel fallback): under a router that serves an executor (its desk's workers, the default's, or an entry) the machine rc writes
`--noremote_local_fallback` after the user rc (a
BuildBuddy rc sets the fallback): a step the router refuses fails naming why, never runs here outside placement --
Bazel 9.3.1 runs a fallen-back action here whatever its platform (an H100 test on this machine's card, its result under
the H100's key) -- and BuildBuddy down, its CPU work goes to the desk's CPU worker by the CPU route's health.

**Credentials are key files**, mode 0600, named by path, never a value of the config. NativeLink's store headers are
filled by its supervisor, which reads the key files at start and hands NativeLink its config through a pipe
(`nativelink /dev/fd/N`): no key is in a file, a command line, NativeLink's environment or the process list, and
NativeLink's output is scrubbed of every key and header value before `router/nativelink.log` holds it. The BuildBuddy
executor's key is its grpc scheduler's own (the fork's `header_files`, v1.9.0-fsla.7): the scheduler reads the entry's
`key_file` itself and sets the header on every Execute, WaitExecution and GetCapabilities it sends, a client's header of
that name never forwarded -- so Bazel holds no key, and the machine rc names no credential helper.
The machine check (fsla's `bazel run //:check`,
`router.checks`) names what is missing: an unmounted or absent tier, a key file absent or readable by others -- by its
existence and mode, never its bytes (a provider's too, which no start needs) -- a route refused, a platform this
machine does not declare, the release.

**The samples** (`samples/dev-config/`): `local/host.json` is the default, the local-only router spelled out: one tier
and the desk's workers, no account. `router/host.json` is the router: an SSD tier (`ssd`, 20 GiB) and the big disk's (`e`, 100 GiB) before
BuildBuddy's (`buildbuddy`); the BuildBuddy executor for Bazel's host platform; a Nebius entry for an `h100` platform
(`host.gpu_platforms`), its key file the provider's own config's, its `h100` routed to the Nebius boxes' scheduler; the
desk an executor of 8 slots and the Nebius box running Bazel's host platform too (the CPU route placed among the desk,
BuildBuddy and a box already up); the desk, BuildBuddy and the box declaring the reach table's reads and writes. `modal/host.json` is a router of Modal and
Nebius beside BuildBuddy's cache (Modal reading its `volume`, then `ssd`, then `buildbuddy`). `box/host.json` is a router
of a Nebius box alone, for a shared and an exclusive H100 platform ([GPU boxes](#gpu-boxes)).

## <a id="the-one-worker"></a>The one worker

ONE SHAPE ON EVERY PROVIDER (Blake, 2026-11-29; `fsla_devtools.graph.worker`): ONE IMAGE -- the pinned action
environment (`pins/devbox_base_pin.json`, by its digest) and a thin layer in its own folder, `/opt/fsla-worker`: the
pinned NativeLink, the pinned Bazel's linux-sandbox (`pins/linux_sandbox_pin.json`, the release binary's own member by
its digest), the host agent's file, the worker's launcher (`fsla-worker`, `fsla_devtools.graph.worker_program`) and
every action's entrypoint (`fsla-action`, with `fsla-group` and `fsla-deadline`) -- and ONE LONG-LIVED CONTAINER A
WORKER: the desk's CPU worker and one a card ([the desk's workers](#the-desk-executor)), a box's
([GPU boxes](#gpu-boxes): a systemd unit runs its container), Modal's sandbox (the sandbox is the container; the layer
written in at setup, its releases in the sandbox's image). An action's key names the action environment's digest alone
(its `container-image` property): the layer is the worker's, never the action's. The image is built where it is not
(`worker.ensure_image`, `fsla-worker:<the layer's digest>`, the digest the base's, the releases' pins' and the files'),
through THE CONTAINER RUNTIME (`fsla_devtools.graph.container`; `host.container_runtime`, `"docker"`, its one
implementation; nothing else names a runtime's commands).

THE CONTAINER IS ALWAYS HARDENED (amendment 2): its root filesystem read-only (a tmpfs at `/tmp` and `/run`), no
network but its loopback -- the router is its only way out, through RELAYS: a folder of unix sockets mounted from the
machine, one a port it dials (the router's worker API and CAS, a box's tunnels) or serves (its own disk, its health),
carried by `fsla-worker run` in the container and `fsla-worker host` beside it -- its own resource limit, the seccomp
profile that lets linux-sandbox make its namespaces (`fsla_devtools.graph.box_sandbox`, no capability added), and the
image's own user. EVERY ACTION (`worker.ACTION`) gets a fresh HOME and TMPDIR inside its own directory, runs in a process
group of its own, killed whole at its end, under its step's timeout and a box's end, holding EVERY LOCK ITS DECLARED
NEEDS NAME ([the machine's locks](#the-dev-config-and-the-machines-locks): the quiet lock, shared or under `host_quiet`
exclusive; on a GPU worker its card's GPU lock; the clock lock under `gpu_clock_lock`; a need it can never grant refused
at once, a routing bug) -- on the desk, a box and Modal alike, the agent's directory mounted at its own path -- inside
linux-sandbox with EXACTLY THE
FEATURES ITS PROVIDER'S ENTRY NAMES (amendment 6, `sandbox`): `filesystem`, linux-sandbox's mount namespace (the
action's directory, which holds its declared inputs, the image's `/bin`, `/usr`, `/lib`, `/lib64` and user database,
the agent's directory, a GPU worker's device nodes; nothing else of the container), and `network`, its own network
namespace; `[]`, the hardened container alone. The desk and a box run both; Modal `[]` -- under its gVisor runtime
neither holds (T166's live proof, 2026-11-29: an action wrote `/usr`, linux-sandbox's read-only binds not holding and the
sandbox's root not read-only; T52's check: its own network namespace mounts a sysfs gVisor refuses), so its actions run
in the hardened sandbox alone, its firewall holding it to the router and BuildBuddy. A provider's entry names only the
features its actions hold (`sandbox_holds`; an entry naming another is refused): a declared feature is a guarantee. Measured on the desk (2026-11-29, WSL, Docker Desktop): an action
under linux-sandbox in a warm worker container starts in 9-19 ms, against 0.45-0.7 s for a container an action.

## <a id="gpu-routing"></a>GPU routing: execution platforms

GPU work is routed by Bazel execution platforms and constraints (Blake, 2026-11-29). A device test declares what it
needs, never where: `pytest_tier(..., needs = ["sm_90a"])`, `device_lane(..., needs = ["sm_90a", "gpu_counters"])`.
A need is a constraint value of `//platforms` (`bazel/private/build/gpu.bzl`'s `NEEDS`): an architecture (`sm_86`,
`sm_90a`, `sm_100a`; one a target, so a tier wanted on two is two targets), a device of any architecture (`gpu_device`,
which every platform with an architecture has: this repository's `//:device_tests`, a check of a device's own tooling,
runs on whichever platform has one first) or a capability granted (`gpu_counters`,
the profiler reads the counters; `gpu_clock_lock`, a step there may lock the SM clock -- granted exactly when the
machine's host agent offers its clock lock ([the host agent](#the-host-agent)), never a clock held locked, since each
step that needs a fixed clock locks and unlocks it itself through the agent's counted lock (`fsla_devtools.locks.clock`:
the first holder locks, the last one out resets, a dead holder's clock is reset at once); `gpu_exclusive`, one action at a time on the
device). A need may need another (gpu.bzl's `REQUIRES`): `gpu_clock_lock` needs `gpu_exclusive`, since the clock a step
locks is every action's on its device, and a test declaring the lock without exclusivity is refused at its loading. The needs constrain the test's `test` exec group, which runs its test action (Bazel 9.3.1
runs a test's action on that group, never on the target's default one), and the backend toolchain resolved there gives
the action how it runs: a platform's `gpu_backend` is `local` (this machine's, written into `@host_platforms` with its
platform) or `executor` (`//platforms:executor`: the remote executor's action in its own isolation, the platform's
`exec_properties` its Command's platform), or -- on an analysis-only platform, which runs nothing -- `analysis`
(`//platforms:analysis`, [the hermetic check](#the-hermetic-check)). None gives a requirement, so no device test opts out of the sandbox or the
executor (the hermetic check's `opt_outs` names none: [the hermetic check](#the-hermetic-check)). A tier without needs is a CPU
tier, which sees no device. Every device test takes `resources:gpu:1`, which only this machine's scheduling reads; a
box's share of its GPU is its platform's exec property `gpu_slots=N`, never under Bazel's reserved `resources:` prefix:
Bazel reads a `resources:<name>` exec property as its own resource manager's request, also for a remote action, and
refuses one it tracks no resource for, so `platforms.invalid` refuses the prefix in `host.gpu_platforms`.

<a id="the-local-sandbox"></a>**This machine's own platform's actions run in Bazel's linux-sandbox here, which mounts
the host agent's directory and, for a device test, the device and nothing else of the host** -- under the router's
desk workers (the default) the one such action is the results store's step, which writes this machine's store; a
device test there only where the desk runs no step (`fsla_devtools.graph.platforms.sandbox_lines`,
written into the workspace rc; the driver where `host.devices` names a device). The mounts, each a `host:` entry of `bazel/hermetic.json`'s `mounts` with why (the
front door refuses one no entry names): the host agent's directory (`host.agent_dir`, `/var/tmp/fsla-agent`) at itself
on every machine, whose socket is the sandbox's one lock input -- the one way a CPU tier's shard takes the quiet lock and
a device test the GPU lock and the clock lock, beside every other holder (a measurement holding one exclusively keeps it
waiting; no writable path is added for it: the agent's directory, root's under the sudoers rule, is not a test's to
write); under WSL (`host.wsl_lib`) the driver's libraries `/usr/lib/wsl/lib`, the
driver store beside them `/usr/lib/wsl/drivers` (WSL's libcuda opens the store's own: without it CUDA finds no driver)
and `/dev/dxg`; on Linux every `/dev/nvidia*` and the driver's user-space libraries -- the files of
`/usr/lib/x86_64-linux-gnu` named for the version `host.devices` gives (`libcuda.so.<driver>`,
`libnvidia-<part>.so.<driver>`) and the links naming them -- each onto an empty placeholder of the same name the front
door makes in `/var/tmp/fsla-driver` (Bazel 9.3.1 mounts only onto a path the machine has, and a file mounted at its own
path in the loader's directory fails, "Invalid cross-device link"); and, where the dev config
names a store, its records at `/var/tmp/fsla-results/records`, writable, which the [store step](#the-store-step) alone
is routed to write (measured 2026-11-29, a genrule routed there: its sandbox held the execroot, the
lock directory, the WSL driver and the records, written to; `/home` did not exist). No lock directory is mounted.
Bazel's mounts are a server's, never an action's, so every sandboxed action sees them; only a test opens them. This machine's backend gives the test its
`LD_LIBRARY_PATH` (the driver's library directory in the sandbox) and its dev config (the locks' keys of this machine's
config, `LOCK_KEYS`, an input: a changed lock setting reruns its tests). The mounts are no part of any action's key
: a device test here is keyed on its platform's
`gpu_devices` (each card's driver), and an action that opens no device does not move with the driver. The platform's
actions run in the sandbox alone and never on the executor: its strategies are `linux-sandbox`
(`--allowed_strategies_by_exec_platform=@@+local_repository+host_platforms//:local=linux-sandbox`; Bazel 9.3.1 takes the
injected repository's canonical name only, and ignores `@host_platforms//:local` silently), so a sandbox Bazel cannot
make fails the action loudly instead of falling back to `local`. The spawn strategies (`remote,local`) hold no sandbox,
so an action routed here names linux-sandbox by its mnemonic, as the store step does (`STORE_STRATEGY`). On an
executor's platform the test is a worker's action, its worker holding what its needs name, and reads the dev config's
defaults.

**A device test's JIT compiles with the graph's tools.** Triton compiles its driver's C when a kernel first runs, with the
compiler it finds, against the interpreter's `Python.h` and the driver's libcuda; the sandbox has none of the three where
Triton looks (no compiler on `PATH`, the environment's venv holds no headers, no `/sbin/ldconfig`). So a device test
that names `python_headers` (a tier that JITs; one that names none sees no compiler, its workspace registers no C
toolchain) takes them as inputs and environment: `CC`, the graph's C toolchain's compiler (`@rules_cc//cc:current_cc_toolchain`,
its files the test's runfiles), `CPATH`, the headers of the target the tier names as `python_headers` (a `cc_library`
of the pinned interpreter's), `TRITON_CACHE_DIR` under the test's temporary directory, and `TRITON_LIBCUDA_PATH`, its
backend's: this machine's driver directory (the one `LD_LIBRARY_PATH` names), an executor's `/usr/lib/x86_64-linux-gnu`.
No compiler, header or library of the machine is read, and a changed toolchain or interpreter reruns the tests.

**A pass is keyed on the platform it ran on.** A device test's Command carries its platform's exec properties, and the
action's digest (and this machine's action cache) holds them, so a pass is the platform's and never replayed for
another: every GPU platform carries its architecture and grants (the routing properties, `gpu_arch` and each grant
`= granted`) beside its own (a pool's `Pool`, its image, its resources), and `local` also this machine's devices
(`gpu_devices`: `host.devices` as the config names them, each card's name, UUID, driver, compute capability and
memory), so a pass on the desk's card is keyed on that card and driver, and one on a pool on that pool. No device test
reads `@host_gpu`'s identity file. Bazel's host platform carries none of them, so no action without a GPU moves.

**A machine that serves no platform for a test skips it.** The front door sets `//platforms:served` to every need set
one of the registered GPU platforms satisfies (each non-empty subset of a platform's architecture and grants, named by
its needs in `NEEDS`' order joined by `+`: `sm_86+gpu_exclusive`), and every device test is `target_compatible_with`
its own: a suite (`//:lane`) or a pattern skips a test none serves (`SKIPPED`), and a run that names it is refused by
Bazel: `Target //tests:unit_cuda is incompatible ... didn't satisfy constraint @@fsla_devtools+//platforms:no_platform_serves_sm_90a`.
The front door adds to that refusal (it reads the build's stderr, passing it through) what to do: this machine's platforms, the
`host.gpu_platforms` and router executors keys that add one (`fsla_devtools.graph.platforms.unserved_hint`).
The table below says which key adds a platform; a provider's is registered whatever box is up, since the router places
each step and starts a box on demand ([placement](#placement)). Unset -- no front door, or a build by its own pins --
the machine serves none.

The machine declares its platforms, written by the front door from the dev config (`fsla_devtools.graph.platforms`):
the repository `@host_platforms` (`--inject_repository`, a directory under `host.build_cache` named by its content)
and their order (`--extra_execution_platforms`), Bazel taking the first a test's needs allow (the hermetic check alone
appends the analysis-only `//platforms:analysis_<arch>` after them, for its reading: [the hermetic
check](#the-hermetic-check)):

| platform | from | what it is |
|---|---|---|
| Bazel's host platform | always first | every action that needs no GPU, as before: its execution configuration, its cache keys and the executor's default properties (`host.remote_exec_properties`) do not move |
| `local` | `host.devices`, `host.device_grants` | under a router whose desk runs steps, no device (each card is the router's: [the desk's cards](#the-desk-s-cards)), so its cards may be of several architectures; else this machine's device: the architecture of its compute capability, the grants `host.device_grants` declares (a list of the vocabulary above, trusted and never probed, as any provider's are: a wrong one fails where a test uses it; default `gpu_exclusive`, the GPU lock, with a device and none without; a list with no device is refused), backend `local`; its exec properties its architecture, grants and devices (`gpu_devices`), which key only the device tests that run on it |
| the need sets of the desk's cards no entry declares, then each entry of `host.gpu_platforms` | the dev config, registered while the router serves an executor (with none, Bazel would run the test on this machine's device): the cards' need sets first (`router.desk_platforms`), so a test whose needs a desk card serves (`gpu_device`) resolves onto the card at 0 and never onto a box Bazel would ask to be started, then the entries in the config's order | ONE PLATFORM PER NEED SET, never a provider's: `{"name", "arch", "backend": "executor", "grants", "exec_properties", "card"?}` -- its architecture, its result-changing grants, a card model where a measurement names one -- e.g. `{"gpu_slots": "1"}` for a providers' platform or `{"Pool": "h100", "use-self-hosted-executors": "true"}` for a BuildBuddy pool's, and the routing properties (`gpu_arch`, each grant, a providers' `gpu_image`, `gpu_card`: [the router](#the-router)), which no entry names itself, nor `gpu_devices` |

No repository names a GPU provider; switching one is a dev config change. A build by a commit's own pins (`OWN_PINS`)
registers none: an older pin has no `//platforms`.

<a id="device-actions"></a>**A device action is a build action routed the same way** (`bazel/private/build/device.bzl`,
exported by `bazel/defs.bzl`): a rule that runs work on a GPU -- a measurement whose output is stored, a chunk of a
training run whose output the next one reads -- declares the `device` exec group (`DEVICE_EXEC_GROUPS`) and runs that
work there (`ctx.actions.run(..., exec_group = DEVICE)`) with its platform's backend's environment and dev config
(`device_backend(ctx)`: `env`, `inputs`, and `held`, whether the platform holds the device; a backend gives no execution
requirement, and one that did would be refused);
the macro declaring the target passes `device_routing(name, needs, timeout_s)`, its group's constraints, the target's
compatibility and its stated timeout -- the `device` group's exec property `action_timeout_s`, which its Command
carries to the router (placement is the router's, by the needs and the expected length, so a long action states its real
one; Bazel 9.3.1 drops a build action's `timeout` execution requirement and sets REAPI's `Action.timeout` for tests
alone) -- so it resolves, is keyed and is refused by name exactly as a device test is. Its output is an ordinary
output: cached for its inputs and its platform, written back by the executor before its result counts, read by the next
action on the box that holds it, downloaded here only when a top-level target asks for it.

## <a id="placement"></a>Placement: which executor runs a step

Placement lives in the router, not Bazel (Blake, 2026-11-29), and every executor is a provider offering the platforms
it runs (Blake, 2026-11-29: "why are providers only a gpu thing"): Bazel sees one execution platform per need set and
never a provider ([GPU routing](#gpu-routing)), so a result is one cache entry whichever executor ran it, and the router
places each step, CPU and GPU, at dispatch by lowest expected cost (`fsla_devtools.graph.placement`, the placer the
router's supervisor serves on a Unix socket, `router/placer.sock`, which our NativeLink fork's placed routes ask: [the
router](#the-router)). The executors (`router.placed`): **the desk** where it runs steps (CPU at 0: [the desk
executor](#the-desk-executor)), **BuildBuddy** (CPU at its plan's price, 0 by default), **each provider's box** (its GPU
platforms, and CPU work where its entry serves `"host"`, only on a box already up). For each step the fork first
**surveys** every candidate's reach (one walk of the step's inputs, each store asked once, nearest first: per
candidate the blobs and bytes its reads lack, `absent` in the place request, and the program the step runs), then:

1. **the filter**: the executors that run its kind of work (CPU work: Bazel's host platform's actions and a test's XML
   spawn; a GPU step its needs: every entry listing its platform) and its needs (a quiet host, `host_quiet`, only a
   box's); a box **fits its expected run** (below) -- the step, after its start and its queue, ends 90 s
   (`boxes.END_MARGIN_SECS`) before the box's end: a warm box's absolute end (its start plus its `minutes`, the
   watchdog's cap; the idle hold is the lease, the cap the absolute maximum), a fresh one's `minutes`; a warm box ending
   too soon is replaced by a fresh one while no step is placed on it (destroyed first: a stopped box resumes with its
   own creation and `minutes`, the same end). **Its timeout is the kill bound**, not what it
   reserves: a step whose timeout runs past the box's end is placed there all the same, and killed at that end like any
   step past its deadline -- the box's entrypoint runs every step under the sooner of its own timeout and the box's end
   less the margin (`boxes.DEADLINE`, counted once its locks are held; the end each start writes on the box,
   `boxes.END_FILE`), so it ends as a timeout, its result, never a lost worker placed again, and says so on its stderr
   -- and the placer records that it was (`cut_at_box_end` in `router/placements.jsonl`; its run kept in the step's
   history as a bound, never a sample: its expected run at least twice that run, at most its timeout). The box **has
   budget** (the step's worst case, its timeout at the booked price plus a start where none is warm, with every step
   already placed there, within the book's ceiling, the month's cap and a start's own cap) and every executor is
   **healthy** (the key file present, no failed start in the last 10 minutes unless its box is warm since -- a start
   that stopped at an unprepared image, then `bazel --gpu prepare` and a start by hand -- a tier it reads up);
2. **the cost** of each (Blake: "we are always billing for my time rate, and then sometimes billing the providers rate,
   and just pick the smallest"): the time value (`host.gpu_time_value_dph`, dollars an hour of waiting, default 30 --
   a placeholder: set what your time is worth) times the expected time to the result -- the queue's wait on that
   executor (until the slots the step asks free, its GPU slots or a CPU slot, by the expected ends of the steps placed
   there; 0 where they are free; a step placed and not ended past its expected end still holds its slots, queued again
   for its run behind the others -- T258: the desk's 150 queued steps read as an idle desk), the start's wait (0 on a warm worker, else the median of its cold starts' waits),
   **the data movement** (the bytes its reads lack, which the presence rule copies first, at `cache_reach.copy_rate`)
   and the expected run (the step's recorded durations' median, by its command's digest, else for CPU work the recent
   CPU steps' median of its program on that executor (a test's `test-setup.sh`, `python3`, `gcc`: T258, the desk's
   tests ran 72 s, staging a 6 GB environment, where its CPU steps' median was 1.7 s), else of every program there --
   the desk's docker start is not BuildBuddy's -- else its own runs on any executor, else every executor's recent CPU
   steps; for GPU work the
   recent GPU steps' median, never past the step's timeout, so a warm box's queue is what its steps take; else its
   timeout, the default only with no run recorded) -- plus **the money, marginal**: the desk 0; BuildBuddy its plan's price of
   the run and of the copy's transfer; a desk card 0; a box already up only the time the step extends its life -- its
   idle end after the step (the step's expected end plus its idle hold) less its idle end before it (its steps' expected
   ends, else its last step's end, plus its idle hold, never before now), each within its cap: a step inside the idle
   window still moves the end, since the minder restarts the hold after it -- at its price; a cold
   one its start's billed part (the median from billing's start to the first step) and the run, at its price
   (`price()`, 0 while Modal's monthly credits cover the step's worst case, the list price after); the smallest wins,
   ties to the routes' order (the desk, BuildBuddy, then the machine config's). A provider that must start is started
   on demand for a GPU step (`bazel --gpu --provider KIND start --for-secs <timeout>`, detached; its log
   `router/start-<kind>.log`), never for CPU work;
3. **nothing left**: the router refuses the step at dispatch, naming each executor's reason, and Bazel reports it.

**A quiet host** (Blake, 2026-11-29: a declared need, result-changing, in the cache key): `host_quiet` is a need and a
platform's grant ([GPU routing](#gpu-routing): its exec property `host_quiet=granted`, so its pass's key), granted by
the platforms of every machine whose host agent offers its quiet lock -- a rented box's, the desk's cards' -- and never
BuildBuddy's. The router models it: a quiet step asks every slot of its executor -- on a desk card, the whole desk's
(its CPU worker's and every card's steps) -- so its wait is the machine's drain, and while it runs the executor counts
as full and other steps go elsewhere; the host agent's quiet lock is the machine's own guarantee: each action's
entrypoint holds the quiet lock (`fsla-host-agent hold`, `boxes.QUIET_HOLD`), exclusive for a step that needs
`host_quiet` (`FSLA_HOST_QUIET`, the worker's environment from the property) and shared for every other.

**The settings follow the machine config**: the placer looks at `host.json` at most every half second and, where it
changed, reads it again (`Placer.reload`: whole first, a config it refuses leaving the one in use) -- a provider's
prices, caps and book, BuildBuddy's plan, the desk's slots, the time value -- with no restart of the router; an
executor added or dropped is NativeLink's config, which restarts the router.

**A test's XML spawn** (Bazel's `generate-xml.sh`, run on the test's own platform with no timeout: T108's finding) is CPU
work: its program, which the fork names in the place request, places it on the desk's CPU worker (every GPU route's
candidate for CPU work alone), else on a box already up, never starting one; an executor's entrypoint runs it under
`boxes.XML_SECS` (300 s) where it has no timeout of its own, so it never holds a box without one.

**Fast enough for every action** (the budget, before the code: the placer's answer at most 2 ms at the median and 10 ms
at the 99th percentile, the survey beyond today's presence check at most 5 ms and 50 ms): the placer reads no file on
the dispatch path that did not change (the books and boxes' states by their mtimes, a key file's row every 10 s), keeps
the steps' durations in memory (`router/steps.json` written at most every 5 s) and an idle hold a minute; the fork
logs each placement's `survey_us` and `placer_us`.

One command's time value is the front door's `--gpu_urgency=batch` (0: the cheapest money alone) or
`--gpu_urgency=<dollars an hour>`, carried as a request header (`--remote_exec_header=x-fsla-time-value=...`), never an
action's key nor a target's tag. A step's timeout is REAPI's Action timeout for a test, else its `action_timeout_s`
exec property (a device action's: Bazel 9.3.1 drops a build action's timeout requirement), else an hour; the worker
enforces the same (a device action's by its entrypoint, its end past it the worker's timeout, never a fault), within
the box's lifetime and, on a box, never past the box's end (above).

**Prices are the providers' own** (`price()`, cached a day in `router/prices.json`; the entry's `price_dph` replaces
it): Modal's from its rates (`Workspace.billing.rates()`: a sandbox's GPU-hour `gpu_hour_cost_<gpu>`, core-hour
`cpu_hour_cost_sandbox` and GiB-hour `mem_gib_hour_cost_sandbox`, the keys its live replies carry; a key absent the
settings' rate), a
Nebius box's from its spot price (`billing v1alpha1 spot-price list`) under its policy's cap, plus the disk; else each
provider's estimate, its settings' rates. Every session is still booked at the settings' cap prices.

**The runaway guards** (Blake asked how spend is bounded): the budget filter above; at most two retries of one step
across providers (`placement.MAX_RETRIES`), only for an attempt that ended without a result -- a lost worker, no
worker for 30 minutes, a store fault, a box whose start failed while the step waited -- each booked in its provider's
book (`retries`); a non-zero exit is a result and a command's timeout is the step's own, never retried; every start's
own guards ([GPU boxes](#gpu-boxes): the book's refusal, the watchdog, the box's own idle guard and its `shutdown -h`
at its cap); and each provider's book **reconciled daily** against its billed total where its API gives one
(`placement.reconcile`, `bazel --gpu reconcile`): Modal's hourly cost report of its app (`billing.report`), a Nebius
contract's FOCUS export (`billing v1alpha1 one-time-export`, where its entry names `billing_contract`); the book's
`billed` holds the total as of its date, what was booked to then, and each session's billed part beside its booking
(so a start whose billing begins before its provider declares shows as a session billed above its booking).

## <a id="gpu-boxes"></a>GPU boxes

A rented GPU box is reached through one interface (`fsla_devtools.graph.boxes`, Blake, 2026-11-29): `start(image,
minutes)`, `status` (verified when the box's record by id and a successful listing agree), `stop` and `resume` (a
stopped box keeps its disk, where the provider bills it for its disk alone), `destroy` (gone by the same two reads, the
delete repeated until then), `save_image` and `cost` against the provider's spend book, whose ceiling refuses a start
before anything is rented. Every implementation logs each call to its provider, arms a watchdog on this machine that
ends the box at its cap and is never disarmed, and reads no credential: the provider's own program does, from its own
config. Two implementations: Modal (`fsla_devtools.graph.box_modal`, below: a sandbox holding one GPU, billed by the
second) and Nebius (`fsla_devtools.graph.box_nebius`, from the rented-box sessions' tool: a preemptible H100 at the spot
price under a pricing policy's cap, stopped when preempted and never restarted after a guest power-off). A provider is
a router executor entry ([the router](#the-router)), none ranked over another: which runs a step is the router's at
dispatch ([placement](#placement)), from each provider's `price()` and `billed()` (its source of truth where it has one)
and its book. A need set Modal cannot serve is the box's alone (`gpu_clock_lock`: Modal's GPUs lock no clock, and its
VM runtime takes no GPU). Every provider's entry may also name `price_dph` (its price in place of its own) and `card`
(the card model its boxes hold). A Nebius entry's settings,
which the router holds to the provider's schema (`box_nebius.SETTINGS`; `samples/dev-config/box/host.json`):

| setting | what it is |
|---|---|
| `key_file`, `profile` | the CLI profile's credentials file (checked by existence and mode, never read) and the profile the calls act as |
| `image`, `policy`, `project`, `subnet` | the image family the box boots from (the project's own: the prepared image), the spot pricing policy, where the box lives |
| `book`, `ceiling`, `log` | the spend book (`{"ceiling", "billed"?, "sessions"}`, every session at the cap prices; by default `books/nebius.json` in the dev config's directory, made with `ceiling`: the spend book, below) and the API log |
| `idle_secs`, `idle_max_secs` | every provider's: the idle hold in place of its cold starts' median, and its most (600 s): the idle hold, below |
| `ssh_key` | the key root on the box takes (its `.pub` goes into cloud-init) |
| `platform`, `preset`, `disk_gib`, `max_dph`, `disk_dph`, `minutes`, `cli` | the box's shape (`gpu-h100-sxm`, `1gpu-16vcpu-200gb`, 100 GiB), its booked prices ($2.50 a GPU-hour, $0.02 the disk), a start's cap, its absolute end (720 min, 12 hours: both idle guards proven on a real box, 2026-11-29 -- the minder stopping the idle box at its hold, and, the desk gone mid-session, the box powering itself off at its own; a start by hand books its whole cap as its worst case, so a book under $30 of headroom names a shorter `minutes`), the CLI |
| `billing_contract` | the billing contract whose FOCUS export reconciles the book ([placement](#placement)); none: the book is not reconciled |

**The box's worker** is [the one worker](#the-one-worker) (`gpu.worker_spec`: the container `fsla-worker` of the one
image, every GPU through CDI (`container.Spec.cdi`; A2, found on a box: a proc mount in a user namespace -- every
linux-sandbox's -- is refused while any mount covers part of the container's proc, and the toolkit's own spec, in
/var/run/cdi, carries the `disable-device-node-modification` hook, which bind-mounts a params file over
/proc/driver/nvidia/params: the spec is written there without that hook before each start of the worker; and the box's
AppArmor profile denies every write under /proc/sys but the one linux-sandbox's `-N` makes in its own network namespace,
`net/ipv4/ping_group_range` -- docker's own template rule, whose negated classes match "/", had denied it too; the
prepare runs linux-sandbox in the worker's own container shape, `gpu.SANDBOX_CHECK`, failing with the proc mounts on
stderr where it cannot), the box's root, marks and settings mounted, the box's security options; its relays to the tunnels,
`fsla-box-relay.service`, and the tunnels' ports on the box's loopback its only way out -- and, where its entry reads
BuildBuddy directly (the presence rule's last tier), its `remote` relay to `remote.buildbuddy.io:443` alone, the
container's own name for that host its loopback (`gpu.BUILDBUDDY_HOSTS`), TLS end to end; a Modal sandbox names
BuildBuddy at its addresses in its own hosts file, no resolver asked; its entrypoint's settings,
`gpu.worker_files`, written at each start: its provider's `sandbox`, every GPU, its slots). Its NativeLink config
(`gpu.worker_config`) is written from the router's contract (`router.providers`,
`router.worker_properties`: each platform's properties with the routing ones, a resource's capacity the most any of its
platforms asks, so a shared platform's `gpu_slots=1` runs four correctness actions at once and an exclusive one's
`=4` runs alone). It dials its provider's server on the router (`worker_port`) through the tunnels the front door
opens (`gpu.tunnel_argv`: ssh `-R <port>:127.0.0.1:<worker_port>`, so the box needs no port but ssh) for the worker API
and the tiers of this machine its entry reads as its CAS, the router's AC as its AC. The tunnels are `gpu.TUNNELS` ssh connections, each one TCP flow (one sshd drops at once, as its MaxStartups drops
connections that arrive together, is opened again, `gpu.TUNNEL_TRIES` times in all), the
worker's stores dialing all of them (`gpu.tunnel_ports`): one flow carried ~10 MB/s at Modal's 77 ms whatever the
cipher, sixteen ~18 MB/s, and the line ~50 MB/s to a near edge (2026-11-29). The CAS it executes from lives on the box -- a filesystem store over the tiers its entry
reads ([the reach table](#the-reach-table)), seeded by the prepared image -- so a blob it already holds never crosses the
home link; what it lacks it reads from the tiers it reads, nearest first, and its outputs it writes to the tiers it
writes, its action results to the router. A step's longest run there is the box's lifetime (the
worker's `max_action_timeout_s`, its start's `minutes`), each step's own timeout enforced within it: a test's by the
worker, a device action's `action_timeout_s` by the entrypoint (`boxes.STEP_TIMEOUT`: the worker hands it the property
and its side channel, so a step past it ends as the worker's timeout), and every step's run ends before the box's end
(`boxes.DEADLINE`: the step's timeout or the box's end less 90 s, whichever comes first; [placement](#placement)). A box up (`gpu.up`: started by this machine and
its tunnel open) is a warm worker to the router's placement. Under a router of boxes alone (no BuildBuddy entry, so no default route) the workspace rc
keeps every action of Bazel's host platform here (`platforms.HOST_RESOLVED`'s
`--allowed_strategies_by_exec_platform=@@platforms//host:host=linux-sandbox,local`; Bazel's alias of the host platform
names no resolved platform, and Bazel 9.3.1 names the module's repository `platforms` in every workspace). This
machine's own platform's line is the local sandbox's (`linux-sandbox`, [above](#the-local-sandbox)), by the injected
repository's canonical name, and it binds only the tests routed to `local`: Bazel 9.3.1 filters a test's spawn by its
`test` exec group's platform -- a line for the host platform moved a local test's build actions and not its test, and one
for `local` left a test routed to a pool's platform where it was (2026-11-29). A line naming `@host_platforms//:local`,
an apparent name, matches no platform (Modal's trial of 2026-11-29 ran its remote tiers here beside one, for a cause
not yet placed).

**The prepared image** (`gpu.prepare_script`, `bazel --gpu prepare` on a running box, saved by `bazel --gpu image
FAMILY`): the provider's GPU image (its driver), the container runtime and its GPU support
(`container.Docker.install_shell`), the pinned devbox_base, THE WORKER IMAGE (the base and the worker layer, written
under `/var/lib/fsla-box-layer` -- its releases fetched on the box by their pins -- and built there, its tag in
`/etc/fsla-box/worker-image`: [the one worker](#the-one-worker)), the pinned NativeLink (installed by its release archive's digest,
`gpu.NATIVELINK_MARK`: every fork release prints the same `--version`), the worker's and its relays' units, the box's own idle guard
(`fsla-box-idle.service`, below), and what its platforms
grant: the driver's counters open to every user at boot (`gpu_counters`, `NVreg_RestrictProfilingToAdminUsers=0`) and
the clock lock (`gpu_clock_lock`) of the host agent, which runs on every box as a system service
(`/usr/local/sbin/fsla-host-agent`, `fsla-host-agent.service`, root: the quiet lock every action holds, and the clock lock
at the card's default level where its platforms grant `gpu_clock_lock`, its clock backend none else; [the host
agent](#the-host-agent); a Modal sandbox runs the agent's file from its setup, its clock backend none), whose offer the
box's start reads and records, so the router places a step that locks the clock there exactly when it offers it. Nothing locks the clock at
boot: a box an earlier recipe prepared has its boot guard (`fsla-box-clock.service`) and its sudoers rule for the clock
(`/etc/sudoers.d/fsla-box-clock`) removed and its clock reset. No action gets another
privilege: the worker's container holds no capability, and Bazel's linux-sandbox in it gets its user namespaces from two
profiles (`fsla_devtools.graph.box_sandbox`), never `seccomp=` or `apparmor=unconfined`: a seccomp
profile (`/etc/fsla-box/seccomp.json`: docker's default, moby/profiles `box_seccomp_default.json`, with exactly `clone`,
`mount`, `pivot_root`, `sethostname`, `setdomainname` and `umount2` allowed, each one linux-sandbox fails without) and, on a host with AppArmor, a profile `fsla-box-action` (docker's own with `userns,` and the mounts allowed)
that lifts `kernel.apparmor_restrict_unprivileged_userns` for that container alone, the host's sysctl left at 1. The
sandbox also mounts a fresh proc, which the kernel allows in a user namespace only while the container's proc is fully
visible, so docker's masks over /proc and /sys move into that profile: `systempaths=unconfined` drops the masking mounts
and `fsla-box-action` denies every masked path and every write under a read-only one (docker's own lists), in the
container and in each sandbox in it. The recipe writes the host's options (`/etc/fsla-box/security-opts`; a host
without AppArmor keeps docker's masks) and the worker container's run reads them.
`python -m fsla_devtools.graph.box_sandbox prove BAZEL` is the desk's proof under docker (needs no AppArmor, which
WSL lacks). A box holds the digest of the recipe that prepared it (`/etc/fsla-box/recipe`). THE BOX IMAGE IS A CACHED BUILD
OUTPUT (amendment 8): a start whose box booted from an image of another recipe prepares it itself (`gpu.refreshed`: the
recipe over ssh), saves its disk as the family's newest image, named by the recipe's digest
(`box_nebius.IMAGE_LABEL`), deletes the family's images but its last two (`box_nebius.prune_images`, `KEEP_IMAGES`) and
resumes the box from its own disk, prepared -- so the next start boots prepared; where the recipe fails there the start
stops before its worker, naming `bazel --gpu prepare`. An image saved after warm runs holds the box's CAS, so a box booted from it reads its environment from its
own disk.

<a id="the-warm-up"></a>**The warm-up** (`fsla_devtools.graph.warmup`, Blake, 2026-11-29: a provider warms its own cache at start). The
extracted packages a step reads -- the lock's wheels, the CUDA toolkit, the host toolchain -- are gigabytes the
provider can fetch from their origins itself, so they never cross the home link. The front door records each workspace's pinned archives (`warmup.record`, in `host.build_cache`'s `warm/`, rewritten when
its locks change): the lock's wheels (each `pip.parse`'s requirements lock, its digests matched to URLs by the pip
facts in MODULE.bazel.lock, the most specific wheel for CPython at the parse's `python_version` on linux x86_64, as
rules_python selects it) and the archives of the fsla-devtools pins the MODULE.bazel names (the CUDA toolkit's
components by its redistributable manifest, the host toolchain's RPMs, a pinned release). A cold start (the provider
makes or resumes the box) warms the archives of every workspace recorded within `warmup.WARM_DAYS` before the worker
starts (`gpu.warm`; a start that stopped at an image this recipe has not prepared owes it to the start after
`bazel --gpu prepare`): `warm_store.py` (standard library only, `rpm_root.py` beside it) runs on the provider, fetches each
archive by its URLs, checks its digest, unpacks it and stores every file as a blob of the provider's own store that
outlives a box, at NativeLink's layout (`d2/<sha256>-<size>-0`, which the store loads at its start) -- a box's worker
CAS on its disk; Modal's Volume, from a sandbox of cores alone with its network open (the GPU sandbox's is cut) before
the GPU sandbox mounts it, none made when the Volume's markers name every archive. It is idempotent (an archive whose
marker is there and whose blobs the store holds is not fetched; a held blob is never written again), bounded (no
archive is fetched once the store holds its bound: the box's `gpu.BOX_CAS_GB`, the Volume's `cache_max_gb`, whose sweep
drops the marker of an archive it evicted a blob of) and never fails a start (a failed archive comes over the link as
before). Its window is the start's `warm` (`began`, `ended`, what it fetched and stored), taken out of the cold start's
wait and billed start (`gpu.cold_start`'s `warm_secs`), so the idle hold never learns it; Modal's warm-up sandbox is
booked as its own session. What no lock names crosses the link as before: the workspace's own files and what it
builds, and rules_python's interpreter (its URL is in rules_python's source). Measured on the desk with a stand-in
box's worker (fsla-scratch `workflows/c7074ef4/provider-warmup-progress.md`, 2026-11-29): a cold start of fsla's
sm_90a tiers read 6,563 MB from the router with an empty store and 115 MB after the warm-up (111 archives, 3,391 MB
from their origins, 6,685 MB stored): the interpreter ~83 MB, fsla's own files ~28 MB.

**Modal** (`fsla_devtools.graph.box_modal`; `samples/dev-config/modal/host.json`; measured 2026-11-29 in
fsla-scratch `workflows/c7074ef4/modal-provider-progress.md`). Its calls go through Modal's own client, run by that
client's interpreter (`box_modal_sdk`), which reads its token from its own config. A box is a Modal Sandbox:
- **the thin image**: the pinned devbox_base by its digest, openssh-server added without upgrading any of its
  packages, the pinned NativeLink; it changes only with those pins. The action's entrypoint, the worker's launcher,
  the idle watcher and the session's end go in over ssh at start (`box_modal.setup_script`), never as an image layer.
  An action runs in the sandbox itself (the pinned devbox_base with the GPU), its outbound network cut but for the
  loopback, as on a box; the worker reaches the router through the same tunnel, sshd on Modal's TCP tunnel;
- **the CAS the worker executes from**, its entry's reach: the sandbox's disk, its own tier `volume` (a filesystem
  store on a Modal Volume, v2: it outlives every sandbox, so a blob crosses the home link once), then the tiers of this
  machine and BuildBuddy it reads. Outputs go to the tiers it writes, results to the router. Two sandboxes may share the Volume: its names are digests, so its last-write-wins is
  harmless, and a sandbox sees only its mount's snapshot;
- **the Volume's bound** (`cache_max_gb`, 200; Modal bills a Volume above 1 TiB): at each session's end the sandbox
  stops its worker, records the last use of every Volume blob its disk holds (its mtime), evicts the least recently
  used until the Volume's CAS is under the cap, and syncs. No in-flight read loses a blob: the worker is stopped
  first, and another sandbox sees no delete until a reload, which Modal refuses while a file is open;
- **its end**: Modal ends it at the start's cap (`minutes`); it ends itself after the idle hold with no action
  (the idle hold, below: its cold starts' median, 175 s until it has one); it is never stopped (`bazel --gpu destroy` ends it); `gpu` `"none"` makes a sandbox of cores alone, which fills the Volume
  at a GPU's fraction of the price;
- **the money**: every running minute at the settings' rates (`gpu_dph`, `cpu_dph` a core, `mem_dph` a GiB: Modal's
  sandbox rates), refused past the book's ceiling, a start's `run_usd` or the calendar month's `month_usd`.

| setting | what it is |
|---|---|
| `key_file` | Modal's token file (its client's config; checked by existence and mode, never read) |
| `book` or `ceiling`, `log`, `ssh_key` | the spend book (its path, or the ceiling of the default one), the call log, the key root in the sandbox takes |
| `idle_secs`, `idle_max_secs` | the idle hold in place of its cold starts' median, its most (600 s) |
| `app`, `volume`, `cache_max_gb` | the Modal app the sandboxes belong to (`fsla-box`), the Volume (`fsla-box-cas`), its bound |
| `gpu`, `cpu`, `memory_gib` | the sandbox's shape (`H100!`, 4, 32) |
| `gpu_dph`, `cpu_dph`, `mem_dph` | the booked rates ($3.95, $0.1419, $0.024 an hour) |
| `minutes`, `run_usd`, `month_usd` | a start's cap (15, the trial cap; Modal's sandbox maximum is 24 hours, `box_modal.MAX_MINUTES`, a longer cap refused), its own dollar cap ($2), the month's ($30) |
| `credits_usd` | the plan's monthly credits ($30): a step is priced at 0 while what is left of them this month covers its worst case, at the list price after ([placement](#placement)) |
| `python` | the interpreter of Modal's own client |

**The spend book** (`boxes.Book`, `boxes.book`): each provider entry's `book` path (an explicit one, such as a book in
a scratch checkout, keeps working), or by default `books/<kind>.json` in the dev config's directory, made on first use
with the entry's `ceiling` -- a start with no book and no ceiling is refused. Every read-modify-write holds the book's own
file lock (`.<book>.lock`), so two worktrees booking at once lose no session, and its new text is synced, renamed over
it and its directory synced. When `bazel --gpu destroy` books a session, the book is committed in the git checkout that
holds it (that file alone) and pushed where that commit is the branch's only one ahead of its upstream; a book in no
checkout is left as it is (`Book.publish`). Shown both ways in `samples/dev-config/modal/host.json` (Modal by its
ceiling, the box by its path).

**The idle hold** (Blake, 2026-11-29: a box holds idle about its measured cold start, and as that start comes down the
hold comes down too). A start is COLD exactly when the provider's `start` or `resume` runs (a live worker reused, a
tunnel reopened, records nothing), and its cold start is the time from the start's request to its first action
beginning its command: its boot, its worker registered, then the time that action's inputs took to stage (the age of
its directory when the action's entrypoint began, marked on the box under `/run/fsla-box`) -- never the action's own
run, nor the wait for work after a start by hand. Each is labelled by its kind, which the provider's `start` and
`resume` return (`Box.start_kind`, `boxes.START_KINDS`: a Nebius box `from_image`, `fresh` where this recipe had not
prepared its image, `resume_stopped`; a Modal `sandbox`, with whether its Volume held the cache, `volume_warm`), and by
the digest of the locks of the workspace it ran in (`gpu.environment_digest`): one whose digest differs from its
provider's previous one is `new_environment` and never counted. Each sample holds four times -- `asked` (the start's
request), `billing_begins` (when its provider began billing it, as the provider declares: a Nebius VM's RUNNING, a
Modal sandbox created), `worker_ready` (its worker registered) and `first_step` -- its wait (`secs`, asked to first
step: the time value's, [placement](#placement)) and its billed start (`billed_secs`, billing's start to first step:
the money's); a sample from before the split is its wait. The minder (`gpu.mind`, armed by every start, logged
beside the box's state) records it in the box's state, and its session's record in the book carries it
(`cold_starts`), with the time the box was held idle (`idle_minutes`, booked as running time). The hold is the median
of the last five cold starts of the kind it avoids (the provider's `avoids`: a Nebius box's is a resume, since an idle
one is stopped; Modal's a sandbox on the warm Volume), its provider's declared cold start until three exist
(`cold_start_secs`: Modal 175 s, about 23 s to its worker registered and 150 s of staging from the Volume; a Nebius box
320 s, a resume's 75 s and a first run's 245 s over a warm one), clamped to [30 s, `idle_max_secs`, 600 by default];
the entry's `idle_secs` replaces it; and no hold passes what is left of the box's lifetime (its start's `minutes`) or
of the money (the book's ceiling and a start's own cap, less the session so far, at the provider's price of a running
second: `gpu.hold_bound`). The minder stops a box that does not end itself -- its disk kept -- once no action is in
flight and none began for the hold; a Modal sandbox is given its hold at its start and ends itself at it.

**The box's own idle guard** (`boxes.IDLE_GUARD`, `fsla-box-idle`: a unit of the prepared image from every boot, and
the sandbox's watcher): the minder and the watchdog run on this machine, and a desk asleep, rebooted or shut down runs
neither, so the box ends itself once no action is in flight and none began for its idle hold plus two minutes
(`boxes.IDLE_MARGIN_SECS`) -- a box powers itself off (stopped, its disk kept; the next start resumes it), a sandbox
ends its session and stops -- the hold written to the box at its start and at each change (`/etc/fsla-box/idle-hold`);
a hold absent or not a number ends nothing, and the box's own `shutdown -h` at its start's cap is its absolute end.
Proven on real boxes (2026-11-29, fsla-scratch `workflows/c7074ef4/gpu-night-progress.md`): a Nebius H100 cut off from
the desk mid-session (its minder and tunnels killed) powered itself off at its hold of 320 s and the margin after its
last action, the guest's own power-off and the provider's STOPPING then 4 minutes more; a Modal sandbox ended itself
at its hold of 175 s and the margin. `bazel --gpu prepare` starts the guard on the box it prepares, not only from its
next boot. Modal offers
no `gpu_clock_lock` (`withholds`): a Modal entry serving a platform that grants it is refused.

**The lifetime** (`fsla_devtools.graph.gpu`, one box a provider entry, the router's first unless `--provider KIND`
names one; the router's placement starts a box on demand, `start --for-secs`):

```bash
bazel --gpu [--provider KIND] start [--command ID] [--pid N] [--idle-hold S] [--minutes N] [--for-secs S]   # rent (or resume) the box, reach it, open the tunnel, start its worker
bazel --gpu boxes [--json]        # the boxes the router's log says are up, their state and idle time
bazel --gpu status                # the box by its provider's two reads, the tunnel, the worker, the book
bazel --gpu prepare               # run the prepared image's recipe on the running box
bazel --gpu image FAMILY          # stop the box and save its disk as an image of FAMILY
bazel --gpu stop                  # close the tunnel, stop the box (its disk kept); `start` resumes it
bazel --gpu destroy               # end its session, close the tunnel, destroy the box and its disk, book it
bazel --gpu ssh COMMAND           # a command on the box as root
bazel --gpu mind                  # (armed by start) record the cold start, stop the box after its idle hold
bazel --gpu price                 # the provider's price: its source of truth's, else its estimate
bazel --gpu reconcile             # the book against the provider's billed total, where its API gives one
```

A start is refused when the book plus its worst case passes the ceiling, or a provider's own caps (`limits`): a start
by hand's is the cap's minutes at the cap price; a start on demand's (`--for-secs`, one step's timeout) its cold start,
the step and the idle hold after it (`gpu.worst_minutes`), never past the cap. NO TASK OR AGENT OWNS A BOX (Blake,
2026-12-01: the router knows Bazel, not our tasks; boxes are the router's resource, shared as it decides): a box is named
for its provider, its start time and the id of the command that started it (`fsla-box-<provider>-<time>-<command>`;
`hand` for a start by hand, `--command ID --pid N` as the placer passes them; `router` where the step carried no
command id), and the router's log is its record. The
front door sends each build, test and run command's id and process to the router (`x-fsla-command`, `x-fsla-pid`
headers); it prints on the command's own output each box started on demand for its steps (provider, the step, what sent
it there: `gpu_counters`, `gpu_clock_lock`, ... else a GPU, and the box's name), reading the placer's `start` records by
the command's id. THE BOX LOG is `placements.jsonl` in the router's state directory (graph/boxlog.py), the
placer's own log extended rather than a SQLite beside it: each process that rents a box (the start, its minder, a stop)
appends one whole line with one `O_APPEND` write, which needs no lock, and the front door already tails it. It holds each
action placed (`place`: step digest, `program` its mnemonic, `needs`, the `box` provider and `chosen` executor, the
`command` and `pid` that asked, the time, the idle hold it asked; `done` ends it) and each box's lifecycle (`box` lines:
`start`, `ready`, `idle` since and its hold, `busy`, `hold`, `stop`, `end` with the session's minutes and dollars).
`bazel --gpu boxes [--json]` prints the boxes the log says are up now, each with its state (`starting`, `busy`, `idle`,
`stopped`) and idle time, and flags one idle past its hold (its minder gone: its hold, the guard's 120 s margin, the guard's
30 s poll and the minder's 15 s, `boxlog.SLACK_SECS`); the machine's box watch reads it.
THE ROUTER POLLS ITS PROVIDERS (Blake, 2026-12-01; `graph/boxpoll.py`): its supervisor reads each provider's listing every
60 s (one API call, no money; the minute a box can run unlogged is under the 195 s at which a box is called abandoned) and
reconciles the log with it: a box the log has up that the listing lacks and the provider's own status read confirms gone
is recorded `end` (`by` `poll`; where this machine's state names it, `gpu.settle_gone` books its session, else its dollars
are the provider's rate over its minutes, `estimated`: the providers bill by the hour for the whole app or project, never
by the box); a box the provider lists that the log never knew, seen in two polls running and named by no state of this
machine, is recorded as a `start` with `found` and flagged by `bazel --gpu boxes`. A listing that did not answer is skipped,
never read as empty.
A COMMAND'S OWN IDLE HOLD: `--gpu_idle_hold=<minutes>` on a build or test command (0: none) is how long a box its steps ran
on stays after its last step, carried as the `x-fsla-idle-hold` header (no part of any action's key) and logged on the
`place` line. The box keeps the longest hold any command asked within the last hour (the log's `HoldWatch`), else the default
hold, never past the box's lifetime or the money left; a hold of 0 is 30 s (`ZERO_HOLD_SECS`: the settle between
a command's steps) and waits for an action that began after the ask. The minder (and a Modal sandbox, given its hold at
its start by `--idle-hold`) ends the box itself, so no recipe starts or destroys one by hand.
The provider's watchdog deletes the box
at the cap, and the box holds its own `shutdown -h` at the same cap. The state (`gpu/<kind>.json` in the router's state
directory, `gpu.state_path`) names each provider's box, so
a second start takes the same box, never a second one; a box its own guard stopped is resumed. A BOX IS ITS ROUTER'S
(T52): the router's state directory is what makes a router one (its lock, its state, its placer, its desk), so a session's
private router (a dev config and build cache of its own) and the machine's never see each other's boxes, and neither
refuses the other's starts; a box recorded where an older devtools kept the state (`host.build_cache`'s `gpu/`,
`gpu.legacy_path`) refuses a start of its kind until that box is ended and its file removed.

## Tests and the gate

```bash
bazel test //:gate
```

The gate is ruff, its blank-line family, the tests, the declaration check, the Bazel release check, the doc
references and the rules' check, on the graph's own environment. `bazel test //...` also builds the measurement rules' own targets
(`tests/rules/`: a bundle of the stub sides and entries, two diff sides, a session, one at two processes a bundle and
a memory pass) and
runs the verdict between the sides and its gate (`//tests/rules:planted_test`), which must see the planted difference.
The whole graph is the gate, run by CI on each push to master -- `bazel test --config=gate //...` (the config is
`bazel/gate.bazelrc`, which the front door reads for every repository: the whole graph less every target that needs a
device, keeping no analysis state after it; CI's gate and nightly build run the same config); the commit hook (`.githooks/pre-commit`) runs only the content tripwire over the staged diff.

## Publishing

This repository is developed in public, with its whole history.

## License

Apache-2.0.
