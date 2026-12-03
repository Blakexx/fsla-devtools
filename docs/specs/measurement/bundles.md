---
id: measurement/bundles
spec: Each commit is built in its own workspace by its own pins and kept by content in the machine's bundle cache, so two commits are entries of one session.
applies-to:
  - "fsla_devtools/graph/bundle.py"
  - "bazel/private/repo/bundle.bzl"
---
## What

### <a id="bundles"></a>Bundles: another commit in the same session

A timing compares only inside the session that interleaved it, so two commits are entries of ONE run. Each commit is
built in ITS OWN workspace by its own pins, as an ordinary cached build there through that workspace's front door,
and kept by content in the machine's BUNDLE CACHE (`fsla_devtools.graph.bundle`); the environment extension's `bundle`
tag only reads it:

```python
environment.bundle(name = "reference", commit = SHA, remote = "https://github.com/fsla-org/fsla.git",
                   environment = "reference_env")
environment.bundle(name = "candidate", worktree_env = "FSLA_CANDIDATE", environment = "candidate_env")
environment.bundle(name = "baseline", worktree_env = "FSLA_BASELINE", remote = "https://github.com/fsla-org/fsla.git",
                   ref = "master", environment = "baseline_env")
```

A tag with a `commit` is a pinned commit; a tag with a `worktree_env` is named by each run: a checkout (`PATH`), and,
with a `remote`, a BASELINE -- the variable a full commit sha of `remote` (a checkout's path as well), and, the run
naming none, the head of the remote's `ref` as it is when the command runs (`git ls-remote`, resolved by the front door,
which writes the pointer; the repository rule reads that pointer). A baseline is never pinned in a module, so no pin
is moved to release.

```sh
bazel --bundle candidate PATH      # build the candidate's bundle from the checkout at PATH, and point this checkout at it
bazel --bundle reference           # build the pinned commit's
bazel --bundle baseline [PATH|SHA] # a baseline's: a checkout's, a commit's, or the remote ref's head
bazel build //measure:session --repo_env=FSLA_CANDIDATE=PATH   # builds the candidate's bundle first, then measures
bazel build //measure:session --repo_env=FSLA_CANDIDATE=PATH --repo_env=FSLA_BASELINE=SHA_OR_PATH
```

**The build** (the front door's `--bundle NAME [PATH]`). A commit is checked out once under the cache
(`<machine.build_cache>/bundles/checkouts/<sha>`: a shallow fetch of the commit) and built through its own front door
WITHOUT the machine's fsla-devtools override (`FSLA_GRAPH_OWN_PINS`), so a commit never builds against the machine's own rules,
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
`<machine.build_cache>/bundles/<sha256 of manifest.json>`, written whole through a rename, so one built twice is stored
once; the workspace's POINTER `.bazel/bundles/<name>.json` names its digest and its source (the commit, the diff's
digest, the checkout or the remote). The cache is bounded like the disk cache: each build sweeps the least recently
built or reused bundles past `front_door.bundles_max_gb` (30 GiB).

**The front door builds first.** Before any command that reads repositories, it builds the bundle of the checkout a
command names (`--repo_env=<worktree_env>=PATH`), and a commit's bundle the workspace has none of (no pointer, another
commit, or swept), so a reference is built on its first miss.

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

## Why

No why is stated beyond the what.
