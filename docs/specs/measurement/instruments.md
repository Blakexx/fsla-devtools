---
id: measurement/instruments
spec: An instrument is a tool's JSON over the files it reads, and a build output's record is stored by the store step unless the store already holds it.
applies-to:
  - "fsla_devtools/instrument.py"
  - "fsla_devtools/record.py"
  - "bazel/private/build/instrument.bzl"
---
## What

### <a id="instruments"></a>The instruments and the records of build outputs

**AN INSTRUMENT** (`instrument`, `bazel/defs.bzl`) is a tool's JSON over the files it reads: `tool` (a `.py` run on
the environment's interpreter as `TOOL ARGS... --json OUT`), `arguments` (`$(rootpath ...)` expanded), `data`.
`fsla_devtools.instrument` copies every file to its path in a fresh tree, links followed, so a tool that resolves its
own path finds the tree and never the checkout the files link into, and runs the tool there with the tree as its import
path. A tool that cannot run on what it was handed writes `{"refused": WHY}` and exits 0: the refusal is its output and
stops nothing else. A tool that fails, or exits 0 without its JSON, fails. An instrument that KEEPS A DIRECTORY
(`keep_dir = True`) hands its tool `--dir DIR` before `--json OUT`, and `<name>.dir` is its second output; one on the device
that needs `gpu_clock_lock` states the level its worker locks (`clock_mhz`, as a device session's): what the tool
keeps beside its JSON (a session's runs and merged records); a tool that exits 0 without it fails. Without a device an instrument is an action
(the environment's launcher its tool), its JSON a build output; it sees no device
and no machine's home. ON THE DEVICE (`instrument(needs = [...], timeout_s = ...)`) it is a [device
action](../router/gpu-routing.md#device-actions), routed by its needs as a device test is, its JSON a build output keyed on the platform it ran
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

## Why

No why is stated beyond the what.
