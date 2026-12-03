---
id: results/store
spec: Every measuring tool stores what it measured through one library, one file a sample under its producing target's label, in the data repository.
applies-to:
  - "fsla_devtools/results/**"
  - "bazel/private/build/store.bzl"
  - "bazel/private/build/results.bzl"
---
## What

### The results store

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
(`results/<12 hex of the records path>/index.sqlite` under `machine.build_cache`), rebuilt incrementally; the data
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

## Why

No why is stated beyond the what.
