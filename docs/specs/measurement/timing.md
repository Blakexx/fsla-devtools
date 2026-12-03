---
id: measurement/timing
spec: A timing session interleaves the entries of one or several commits' bundles in one run, spreads each entry's calls over processes of its bundle and pools them, and runs at the card's own clocks.
applies-to:
  - "fsla_devtools/timing/**"
  - "bazel/private/build/timing.bzl"
  - "bazel/private/build/session.bzl"
---
## What

### <a id="timing"></a>The timing system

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
that proves a session's lock. A SESSION is always a [device action](../router/gpu-routing.md#device-actions) (Blake, 2026-11-29: no session runs
by hand): `device_session(name, entries, needs, venv)` names entries, a clock reader (`clock`), `rounds`, `reps`,
`warmup`, `processes_per_bundle` and a `claim`, its `needs` (the measurements' rule: a timing session and a memory pass
`[arch, "gpu_exclusive"]`, an ncu count `gpu_counters` beside them, a clock-locked session `gpu_clock_lock`, at the
card's default level or the one `clock_mhz` states), and is stored at its own label (`@<workspace>//<package>:<name>`)
by the [store step](instruments.md#the-store-step):

```bash
bazel build //measure:session_entmax    # measure on the platform the needs route it to (cached for its inputs), then
                                        # store its sample at @fsla//measure:session_entmax, once
```

Its action runs the SESSION PROGRAM (`python -m fsla_devtools.timing.session --action DIR`, on the environment,
`venv`) on its manifest. THE PROGRAM TAKES NO LOCK: its worker's entrypoint holds what the session's needs name for the
whole action ([the one worker](../router/worker.md#the-one-worker)) -- the card to itself under `gpu_exclusive`, the machine quiet under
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

EACH ROUND IS AN ACTION OF ITS OWN (Blake, 2026-12-02: a spot box lost under one long action loses all of it): a session
of `rounds` above one is `rounds` device actions, `<name>.round<i>`, each the session program on a manifest of one round
(`first_round` its index), cached on its own, so an unchanged round is never rerun for another's sake (a box lost restarts the session together, below); the session's target
assembles their sample directories (`fsla_devtools/timing/rounds.py`) and stores the result once. A round times every entry
once, interleaved in one set of processes on one box, so a round's ratio between two members is a same-box ratio. THE ROUNDS RUN ON ONE BOX (Blake, 2026-12-03: each round action declares the session's label as its
[affinity key](../router/router.md#affinity), so the router places them all on one box and, a box lost, restarts the session together on one new box): each round's record names its `box` (the machine's cards) and the assembly REFUSES rounds from more than one box, or a round that names none, naming each round's box -- nothing is stored, so the rounds a lost box finished can never be mixed with its replacement's. A refusal of mixed boxes names the session, and the front door runs the build again with the session's rounds keyed anew (an epoch in their action keys: [the rerun](../router/router.md#affinity)), so no hand rerun is needed. The assembled record keeps what the verdict reads (`rounds`, each sample's `round`,
each member's `pooled`) and says what changed: every sample's `round` is its round action's index; `per_round` names each
round's run, host, box, devices, seed, clock and split (the record has no one `seed`; its `clock` runs from the first
round's reading before to the last round's after); a member's `pooled` is over every round's calls and
serves the spread across processes, and the member's `by_round` holds each round's own pooled time; the sample's provenance names `box` (the one box) and `hosts`, each round's host. Rounds that disagree on what ran (the label, the
semantics, the checkouts, the members, the card's model, the box) are refused and nothing is stored. A memory pass is one action.

PROCESSES PER BUNDLE (Blake, 2026-11-30): a process of a bundle can run its entries slower or faster than another
process of the same bundle (where its allocations landed, its context's state), and a comparison of two bundles reads
that as a difference between their codes. `device_session(processes_per_bundle = N)`, default 1, spreads each entry's
calls over N processes of its bundle and pools them, so the record holds each member's pooled time and its spread across
the processes (`fsla_devtools.timing.session` states the form), and the verdict refuses a difference between two
bundles' members no larger than that spread ([the verdict](../results/store.md#the-results-store)). The spread is measured in the very
session it guards. The bench compares at 2 and more; a session whose rows are one bundle's (a lab experiment's) at the
default 1. The record also splits its own wall time (`split`: the workers' starts, the set-ups, the warm-up, the timed
calls, the resets), so a session's cost is read from the record, and a reset restores only what a call changed
(`fsla_devtools.timing.Timed`). THE MEMORY PASS is `device_session(memory = True, calls = N)`: each member alone, the
caching allocator's peak over its calls (each after the reset of the call before), what stayed allocated and what it
holds outside the allocator, stored at its own label.

<a id="device-sessions"></a>(The device session is the one form: the `bazel run` session forms are gone, and no
allowlist's `runs` names a session's program -- [bazel run](../graph/build-graph.md#bazel-run).)

## Why

Blake (2026-11-27): "Ok, we can retain clock locking for targeting isolation or stuff like that I guess? Not to make claims about real world performance".

Blake (2026-11-30): "so its not really a null gate, its a count of processes per bundle we distribute and average over. isnt that a better way? and you can just configure num_process 2,3, etc, default 1".
