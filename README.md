# fsla-devtools

The development tools every FSLA repository shares. Standard library only, so every venv, CI job and container can
carry it. It is a development dependency: nothing a user installs imports it.

The documents are in [docs/](docs/README.md): guides (how to do a thing), specs (what something is, and why) and rules (what every
change must do).

| Module | What it is |
|---|---|
| `fsla_devtools.mirror` | the declarations (`.github/declarations.json`) and their check, run by each repository's gate (its `declarations` test), and the private-shaped content the tripwire refuses at each repository's commit and push hooks |
| `bazel/gate.bazelrc` | the gate config: `bazel test --config=gate //...` is every repository's gate: its CI gate and its nightly reproducibility build (`build`); the front door reads this file for every repository, and a repository's own needs are `build:gate` lines in its tracked `.bazelrc` |
| `.github/workflows/gate.yml` | the CI gate, one reusable workflow (`workflow_call`) every other repository calls from a short caller pinned to an exact commit of this repository, and this one calls through `./` (its own caller `ci-gate.yml`), on a push to the default branch; it runs the command above (input `fsla_candidate`: fsla at the pinned commit as the candidate, the bench's), and GitHub names its check `gate / gate` |
| `fsla_devtools.siblings` | the pinned siblings: every fsla-org repository a `MODULE.bazel` pins, checked out read-only at its pinned commit (the composite action `.github/actions/pinned-siblings` runs it, so the CI gate builds from them) |
| `fsla_devtools.tripwire` | the content checks over a staged diff or a pushed range, run by each repository's pre-commit and pre-push hooks |
| `fsla_devtools.docrefs` | the doc references: every citation a repository's docs make of its tree pinned to the content it was read against, run by each repository's `docrefs_test` |
| `fsla_devtools.rules` | the rules and specifications: their file form, the shared rules every repository inherits, the check each repository's gate runs, the edit hook that shows an agent the rules and specs of a path at its first edit there, and the one-liners for a brief, [its page](docs/specs/docs/rules-and-specs.md#the-rules-and-specifications) |
| `fsla_devtools.cells` | the central cell registry: every input an FSLA measurement or test runs on (carry, layer, producer, QKV), its draw, its seed and the regime it proves, named once; bases and the cells derived from them; each cell's DESCRIPTION (its record and the digest of the code that draws it), a Bazel target (`@<cells>//:<cell>`), and its fields (`@<cells>//:cells.bzl`) |
| `fsla_devtools.timing` | the timing system: the session program a device action runs (`fsla_devtools.timing.session`: interleaved, its calls spread over the processes of each bundle and pooled, stored), over entries of one or several commits' bundles; the memory pass; the entry workers |
| `fsla_devtools.diff` | the diff: two sides over the same cells, each produced in its own bundle (`side`), compared under one rule (bit-identity, the per-slot clause rule, support equality) by a verdict (`verdict`), with a claim a gate can fail on -- a difference expected or refused |
| `fsla_devtools.results` | the results store's code: one file a sample under its producing target's label, every sample kept, in the data repository (fsla-results); its index and views, the verdict (whether a candidate's timing is a regression against a reference timed in the same sessions) and the dashboard |
| `fsla_devtools.instrument` | an instrument run: a tool over the files it reads, laid out as a tree of copies, its JSON (or its refusal) the output; what the `instrument` rule's action runs, and a store target's run for an instrument on the device |
| `fsla_devtools.record` | the record of a build output: the action of a `results_store` target that writes each output file as a sample directory, which its store step stores unless the store already holds it |
| `fsla_devtools.process` | `subprocess.run` for a command that starts processes of its own: a timeout or an interrupt stops the whole tree |
| `fsla_devtools.hermetic` | the hermetic check every workspace's gate runs (`hermetic_test`), [its page](docs/specs/graph/build-graph.md#the-hermetic-check) |
| `fsla_devtools.graph.worker` | THE ONE WORKER: the one image (the pinned action environment and a thin layer: NativeLink, Bazel's linux-sandbox, the host agent's file, every action's entrypoint) and one long-lived hardened container a worker -- the desk's one worker (all its cores, one memory part, every card), a box's, Modal's sandbox -- each action holding the locks its declared needs name, under linux-sandbox with its provider's `sandbox` features, [its page](docs/specs/router/worker.md#the-one-worker) |
| `fsla_devtools.graph.container` | the container-runtime interface (`host.container_runtime`): what starts a worker's container on the desk and on a box; Docker its one implementation, and nothing else names it |
| `fsla_devtools.config` | the dev config reader: one directory of JSON files a section, every key declared; the machine's `host`, `clock` and `store` sections every repository shares |
| `fsla_devtools.locks` | the machine's locks, each the host agent's: the GPU lock (one a card, exclusive or shared; a holder naming no card holds every card's), the quiet lock (builds shared, a measurement exclusive), the SM clock lock (a card's where nvidia-smi locks one card, else the machine's; counted by its holders) and the named file locks of the machine's own tools |
| `fsla_devtools.agent` | the host agent: one small process a machine (root on a desk through one sudoers rule, a system service on every box) offering a fixed list of operations over a unix socket -- every lock: the GPU lock, the quiet lock, the SM clock lock and a desk worker's memory, which every action's worker takes as its action's needs name -- on every machine that builds (CI as its user); `bazel --agent`, [its page](docs/specs/machine/host-agent.md#the-host-agent) |
| `fsla_devtools.graph` | the build graph's shared machinery: the front door every repository's Bazel runs through and the router it starts (`router`: [the router](docs/specs/router/router.md#the-router)), the reach table every store chain of the router and of a box is derived from (`cache_reach`: [the reach table](docs/specs/router/router.md#the-reach-table)), the router's placer of every step, CPU and GPU, among the desk, its cards, BuildBuddy and the boxes (`placement`: [placement](docs/specs/router/placement.md#placement)), the GPU box behind a provider (`boxes`, `box_modal`, `box_nebius`, `box_sandbox`, `gpu`: [GPU boxes](docs/specs/router/gpu-boxes.md#gpu-boxes)), the provider's warm-up of its own store from the workspaces' pinned archives (`warmup`, and `warm_store` run on the provider: [the warm-up](docs/specs/router/gpu-boxes.md#the-warm-up)), the machine's devices from the dev config (`devices`: the `host_gpu` identity, the machine check's row), the bundles as their own cached builds (`bundle`: built by the front door, read by the `bundle` tag), the test tiers' sharding plugin, the unittest runner that fails a suite whose discovery found no test and runs one shard of it under Bazel's sharding (`suite`), the nightly reproducibility check (`repro`: two clean builds' executed outputs compared by path and digest) |
| `fsla_devtools.pinned` | the pinned releases a machine installs outside the graph (`host.tools_dir`, each by its pin's digest: the router's NativeLink among them), and the bootstrap: `python3 bazel/bazel --bootstrap`, the machine's one step before `bazel` exists, installs the pinned bazelisk and links `bazel` to it (`host.bazel`); a repository's own setup installs its developer tools through it ([its page](docs/guides/bootstrap.md#the-bootstrap)) |
| `fsla_devtools.disk` | the machine's disk, held by the front door: the cap on live worktrees and their removal with their output bases (`bazel --worktree`), the free-space floor under every build, the trim of the repository cache's unused downloads, the cap of its extracted repositories |
| `fsla_devtools.services` | the machine's services' one pin: the router and the host agent start from the machine config's pinned fsla-devtools commit (`host.router.devtools`), its checkout under the build cache, never a worktree; the router takes a moved pin at the next command's start check (the pin is part of its restart digest), the host agent at its next start |

The `fsla_devtools` Bazel module (`MODULE.bazel`, `bazel/`) is the rest of the build graph's machinery: its
environment extension, generic rules and measurement rules ([its page](docs/specs/graph/build-graph.md#the-starlark-layout)), in the standard layout.

## Publishing

This repository is developed in public, with its whole history.

## License

Apache-2.0.
