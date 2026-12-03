---
id: machine/config-and-locks
spec: Every value that depends on the machine lives in one directory of JSON files a section, and the machine's locks are the host agent's.
applies-to:
  - "fsla_devtools/config.py"
  - "fsla_devtools/locks/**"
---
## What

### The dev config and the machine's locks

Every value that depends on the machine lives in one directory of JSON files, one a section (and the machine's own, ONE A READER, in its `readers/`: [the configuration](../router/router.md#configuration)): `~/.config/fsla/`, or the
directory `FSLA_DEV_CONFIG` names (a container, a test). A check of the commit, which runs on this machine alone, reads
the directory the front door ran with through the checkout's `.bazel/dev-config`, the front door's link
(`front_door.DEV_CONFIG_LINK`), never a path in the test's environment, which would key every test by the machine. A
test tier reads no path of the checkout: a CPU tier's dev config is the flag `//platforms:dev_config`'s, which the front
door sets to the locks' keys of this machine's config (`@host_platforms//:local_config/readers/agent.json`), an input; a device
test's is its platform's backend's -- the same file on this machine, on an executor's platform none, the defaults
([GPU routing](../router/gpu-routing.md#gpu-routing)). A schema declares each section's keys with a kind, a default and
a meaning; a key a file holds that its section does not declare is refused, so a typo fails instead of silently taking
a default. <a id="unknown-keys-refuse"></a>AN OLDER DEVTOOLS REFUSES THE MACHINE-CONFIG KEYS IT DOES NOT KNOW (Blake, 2026-12-02): an old devtools must not run, so every repository is forced onto the latest devtools, and a config change is followed by every repository's pin bump. SINCE T406 THE REFUSAL IS PER FILE (Blake, 2026-12-03): each program refuses the unknown keys of its own file alone, and a key one program reads goes in that program's file only, so a router-only key never reaches a front door or a minder at an older pin; only a key of `machine.json` or `agent.json`, which several programs read, is still followed by every repository's pin bump ([the configuration](../router/router.md#configuration)). `fsla_devtools.config.MACHINE` declares the sections every repository shares -- `machine`, `agent`, `front_door` and `router` (the former `host`, split by who reads each key, [the configuration](../router/router.md#configuration); lock paths, the
machine's devices (`devices`, the `host_gpu` identity's one input and `local`'s `gpu_devices`) and the grants its own platform offers (`device_grants`: [GPU routing](../router/gpu-routing.md#gpu-routing)), the build's limit ([below](../../guides/build-limit.md#the-builds-limit)), niceness, the caches (each cache's location and bound, generic and never coupled to a machine: [where the caches live](disk.md#the-cache-tiers)) and the disk's bounds: [the machine's disk](disk.md#the-machines-disk), the remote executor: [remote execution](../graph/remote.md#remote), the build path and the router (`remote`, `router`, `buildbuddy_key_file`): [the router](../router/router.md#the-router), the remote GPU platforms (`gpu_platforms`): [GPU routing](../router/gpu-routing.md#gpu-routing), the time value of a GPU step's wait (`gpu_time_value_dph`): [placement](../router/placement.md#placement), the pinned tools' folder and `bazel`'s link: [the bootstrap](../../guides/bootstrap.md#the-bootstrap), the host agent's directory and idle bound:
[the host agent](host-agent.md#the-host-agent)), `clock` (`levels`: each card model's default SM clock lock; `ghz`, `lock` and
`unlock` are an older fsla-devtools' keys, read by none here, kept so one dev config serves a checkout pinned before the
host agent) and `store` (`root`, the data repository's checkout the results store writes) -- and
`machine("agent.agent_dir")` reads one value.
A repository with sections of its own (fsla's toolchain and workspace) reads its whole schema with
`read(schema, owns_directory=True)`, which also refuses a file no section declares.

THE WORKER ENFORCES EACH ACTION'S DECLARED NEEDS, IN ONE PLACE (Blake, 2026-11-29): the GPU, quiet and clock locks
are the host agent's, one of each a machine, and NO ACTION TAKES ONE -- not a timing session, a lab row, the sanitizer
or a test tier. Before an action runs, its worker's entrypoint reads the needs in the action's own exec properties
and takes exactly those locks of its own machine's agent for the whole action ([the one worker](../router/worker.md#the-one-worker)):

| need (exec property) | the lock the worker takes |
|---|---|
| every action | the quiet lock, shared |
| `host_quiet` | the quiet lock, exclusive: no other action of ours beside it on its machine |
| a GPU platform's step (`gpu_arch`) | its card's GPU lock, shared by up to `agent.gpu_shared_slots` |
| `gpu_exclusive` (or every slot) | its card's GPU lock, exclusive |
| `gpu_clock_lock` [, `gpu_clock_mhz`] | the card's SM clock, at its default level (`clock.levels`) or the stated one |
| every action on the desk's worker [, `EstimatedMemory`] | first, its memory need (else its slot's share) of the worker's one part of the machine's memory budget ([the build's limit](../../guides/build-limit.md#the-builds-limit)): waits while it does not fit beside the others, refused past the whole part |

LOCKS ARE PER MACHINE, OFFERED PER PROVIDER (Blake, 2026-11-29): each provider's platforms grant only the locks its
machines offer -- the desk's cards and a Nebius box the GPU lock, the quiet lock and the clock lock where their agent
can lock the clock; a Modal sandbox the GPU and quiet locks, no clock; BuildBuddy none -- and the router places a step
only where its needs are offered ([placement](../router/placement.md#placement): the one capability match, `fsla_devtools.needs.unmet`). So
nothing locks a machine an action does not run on: the front door takes no lock of its own for a build. A lock another
holds WAITS, the wait naming its holder (the worker and the action, as `hold --holder` names them); a need the worker's
machine can never grant (a GPU on a worker of none, an architecture or card no card of its worker is, a clock lock its
agent does not offer, a card it does not have, more memory than the worker's whole part) is
REFUSED at once with its reason (exit `fsla_devtools.agent.server.REFUSED`), and the router's placer logs it as a
ROUTING BUG (the action, the executor, the need it lacks) -- the router the first layer, the worker the second, so a
routing mistake is a refused action, never a quietly wrong result. The clock it ran at is what an action records
(`FSLA_GPU_CLOCK_MHZ`, `fsla_devtools.locks.clock.locked`; none, the card's own clocks), proved by its own reading
(`within`). No GPU program runs by hand: what computes a result is an action ([bazel run](../graph/build-graph.md#bazel-run)).

Every lock is a request to the host agent ([below](host-agent.md#the-host-agent)), held by the holder's own connection, so a holder
that dies releases it with its connection. The GPU lock is ONE A CARD, keyed by the card's uuid (nvidia-smi's `GPU-...`;
T138, the agent's protocol 2): exclusive for a measurement, shared by correctness runs on the card, a pending exclusive
request holding back new shared ones on its card alone, so a step on one card of a desk waits on no other card's. The
desk's one worker names the cards that serve a GPU step, of which the agent grants the first free (Blake, 2026-12-02:
GPU actions serialize per card by the GPU lock), the step then pinned to it; a box's names the machine's one card as its agent knows it (`hold --card machine`:
a Modal sandbox's, a one-card box's), every card where it has several. A holder naming no card -- an older client --
holds every card's lock at once, the whole machine's. The quiet lock counts nothing: shared by every action, any number
at once, exclusive by a quiet host's, an exclusive request holding back new shared holders while it waits. The order is
the GPU, the quiet lock, then the clock, for every holder. The clock lock is counted by its holders: the first locks, a
second at the same level joins, one at another level waits for them, and the last one out resets it (`-rgc`) -- also
when the last holder's connection closes holding it, so no step runs on a clock a dead one left locked; no host keeps
its clock locked between actions. How much CPU and memory the builds take is the build's limit
([below](../../guides/build-limit.md#the-builds-limit)). The named file locks are the agent's too: one exclusive holder of a name at a time, the
machine's own tools' mutual exclusion over one shared file each (`fsla_devtools.locks.host.file_lock(name)`: the
router's and a box's state, the worktree census, a Bazel server's start), which starts the agent where none answers.
`python -m fsla_devtools.locks.host [--exclusive] -- <command...>` (the front door's form: `bazel --heavy [-C DIR] --
<command...>`, the one runner) runs a CPU-heavy command that is not a Bazel action
(a census compile, a clang-tidy translation unit) as an action runs: the quiet lock shared, niced, inside the slice
under "machine".

## Why

No why is stated beyond the what.
