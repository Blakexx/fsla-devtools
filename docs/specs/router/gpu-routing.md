---
id: router/gpu-routing
spec: GPU work is routed by Bazel execution platforms and constraints: a test declares what it needs, never where.
applies-to:
  - "platforms/**"
  - "bazel/private/build/gpu.bzl"
  - "bazel/private/build/tier.bzl"
  - "bazel/private/build/device.bzl"
  - "fsla_devtools/needs.py"
---
## What

### <a id="gpu-routing"></a>GPU routing: execution platforms

GPU work is routed by Bazel execution platforms and constraints (Blake, 2026-11-29). A device test declares what it
needs, never where: `pytest_tier(..., needs = ["sm_90a"])`, `device_lane(..., needs = ["sm_90a", "gpu_counters"])`.
A need is a constraint value of `//platforms` (`bazel/private/build/gpu.bzl`'s `NEEDS`): an architecture (`sm_86`,
`sm_90a`, `sm_100a`; one a target, so a tier wanted on two is two targets), a device of any architecture (`gpu_device`,
which every platform with an architecture has: this repository's `//:device_tests`, a check of a device's own tooling,
runs on whichever platform has one first) or a capability granted (`gpu_counters`,
the profiler reads the counters; `gpu_clock_lock`, a step there may lock the SM clock -- granted exactly when the
machine's host agent offers its clock lock ([the host agent](../machine/host-agent.md#the-host-agent)), never a clock held locked, since each
step that needs a fixed clock locks and unlocks it itself through the agent's counted lock (`fsla_devtools.locks.clock`:
the first holder locks, the last one out resets, a dead holder's clock is reset at once); `gpu_exclusive`, one action at a time on the
device). A need may need another (gpu.bzl's `REQUIRES`): `gpu_clock_lock` needs `gpu_exclusive`, since the clock a step
locks is every action's on its device, and a test declaring the lock without exclusivity is refused at its loading. The needs constrain the test's `test` exec group, which runs its test action (Bazel 9.3.1
runs a test's action on that group, never on the target's default one), and the backend toolchain resolved there gives
the action how it runs: a platform's `gpu_backend` is `local` (this machine's, written into `@host_platforms` with its
platform) or `executor` (`//platforms:executor`: the remote executor's action in its own isolation, the platform's
`exec_properties` its Command's platform), or -- on an analysis-only platform, which runs nothing -- `analysis`
(`//platforms:analysis`, [the hermetic check](../graph/build-graph.md#the-hermetic-check)). None gives a requirement, so no device test opts out of the sandbox or the
executor (the hermetic check's `opt_outs` names none: [the hermetic check](../graph/build-graph.md#the-hermetic-check)). A tier without needs is a CPU
tier, which sees no device. Every device test takes `resources:gpu:1`, which only this machine's scheduling reads; a
box's share of its GPU is its platform's exec property `gpu_slots=N`, never under Bazel's reserved `resources:` prefix:
Bazel reads a `resources:<name>` exec property as its own resource manager's request, also for a remote action, and
refuses one it tracks no resource for, so `platforms.invalid` refuses the prefix in `router.gpu_platforms`.

<a id="the-local-sandbox"></a>**This machine's own platform's actions run in Bazel's linux-sandbox here, which mounts
the host agent's directory and, for a device test, the device and nothing else of the host** -- under the router's
desk's worker (the default) the one such action is the results store's step, which writes this machine's store; a
device test there only where the desk runs no step (`fsla_devtools.graph.platforms.sandbox_lines`,
written into the workspace rc; the driver where `machine.devices` names a device). The mounts, each a `host:` entry of `bazel/hermetic.json`'s `mounts` with why (the
front door refuses one no entry names): the host agent's directory (`agent.agent_dir`, `/var/tmp/fsla-agent`) at itself
on every machine, whose socket is the sandbox's one lock input -- the one way a CPU tier's shard takes the quiet lock and
a device test the GPU lock and the clock lock, beside every other holder (a measurement holding one exclusively keeps it
waiting; no writable path is added for it: the agent's directory, root's under the sudoers rule, is not a test's to
write); under WSL (`front_door.wsl_lib`) the driver's libraries `/usr/lib/wsl/lib`, the
driver store beside them `/usr/lib/wsl/drivers` (WSL's libcuda opens the store's own: without it CUDA finds no driver)
and `/dev/dxg`; on Linux every `/dev/nvidia*` and the driver's user-space libraries -- the files of
`/usr/lib/x86_64-linux-gnu` named for the version `machine.devices` gives (`libcuda.so.<driver>`,
`libnvidia-<part>.so.<driver>`) and the links naming them -- each onto an empty placeholder of the same name the front
door makes in `/var/tmp/fsla-driver` (Bazel 9.3.1 mounts only onto a path the machine has, and a file mounted at its own
path in the loader's directory fails, "Invalid cross-device link"); and, where the dev config
names a store, its records at `/var/tmp/fsla-results/records`, writable, which the [store step](../measurement/instruments.md#the-store-step) alone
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
(`gpu_devices`: `machine.devices` as the config names them, each card's name, UUID, driver, compute capability and
memory), so a pass on the desk's card is keyed on that card and driver, and one on a pool on that pool. No device test
reads `@host_gpu`'s identity file. Bazel's host platform carries none of them, so no action without a GPU moves.

**A machine that serves no platform for a test skips it.** The front door sets `//platforms:served` to every need set
one of the registered GPU platforms satisfies (each non-empty subset of a platform's architecture and grants, named by
its needs in `NEEDS`' order joined by `+`: `sm_86+gpu_exclusive`), and every device test is `target_compatible_with`
its own: a suite (`//:lane`) or a pattern skips a test none serves (`SKIPPED`), and a run that names it is refused by
Bazel: `Target //tests:unit_cuda is incompatible ... didn't satisfy constraint @@fsla_devtools+//platforms:no_platform_serves_sm_90a`.
The front door adds to that refusal (it reads the build's stderr, passing it through) what to do: this machine's platforms, the
`router.gpu_platforms` and router executors keys that add one (`fsla_devtools.graph.platforms.unserved_hint`).
The table below says which key adds a platform; a provider's is registered whatever box is up, since the router places
each step and starts a box on demand ([placement](placement.md#placement)). Unset -- no front door, or a build by its own pins --
the machine serves none.

The machine declares its platforms, written by the front door from the dev config (`fsla_devtools.graph.platforms`):
the repository `@host_platforms` (`--inject_repository`, a directory under `machine.build_cache` named by its content)
and their order (`--extra_execution_platforms`), Bazel taking the first a test's needs allow (the hermetic check alone
appends the analysis-only `//platforms:analysis_<arch>` after them, for its reading: [the hermetic
check](../graph/build-graph.md#the-hermetic-check)):

| platform | from | what it is |
|---|---|---|
| Bazel's host platform | always first | every action that needs no GPU, as before: its execution configuration, its cache keys and the executor's default properties (`router.remote_exec_properties`) do not move |
| `local` | `machine.devices`, `machine.device_grants` | under a router whose desk runs steps, no device (each card is the router's: [the desk's cards](router.md#the-desk-s-cards)), so its cards may be of several architectures; else this machine's device: the architecture of its compute capability, the grants `machine.device_grants` declares (a list of the vocabulary above, trusted and never probed, as any provider's are: a wrong one fails where a test uses it; default `gpu_exclusive`, the GPU lock, with a device and none without; a list with no device is refused), backend `local`; its exec properties its architecture, grants and devices (`gpu_devices`), which key only the device tests that run on it |
| the need sets of the desk's cards no entry declares, then each entry of `router.gpu_platforms` | the dev config, registered while the router serves an executor (with none, Bazel would run the test on this machine's device): the cards' need sets first (`router.desk_platforms`), so a test whose needs a desk card serves (`gpu_device`) resolves onto the card at 0 and never onto a box Bazel would ask to be started, then the entries in the config's order | ONE PLATFORM PER NEED SET, never a provider's: `{"name", "arch", "backend": "executor", "grants", "exec_properties", "card"?}` -- its architecture, its result-changing grants, a card model where a measurement names one -- e.g. `{"gpu_slots": "1"}` for a providers' platform or `{"Pool": "h100", "use-self-hosted-executors": "true"}` for a BuildBuddy pool's, and the routing properties (`gpu_arch`, each grant, a providers' `gpu_image`, `gpu_card`: [the router](router.md#the-router)), which no entry names itself, nor `gpu_devices` |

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

## Why

No why is stated beyond the what.
