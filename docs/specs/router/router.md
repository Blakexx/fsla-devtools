---
id: router/router
spec: The router is NativeLink with a platform-routing scheduler: it places every step among the desk, its cards, BuildBuddy and the boxes, and keeps the box log.
applies-to:
  - "fsla_devtools/graph/router.py"
  - "fsla_devtools/graph/boxlog.py"
  - "fsla_devtools/graph/boxpoll.py"
  - "pins/**"
---
## What

### <a id="the-router"></a>The router

The router is NativeLink (`pins/nativelink_pin.json`: our fork's static Linux x86_64 release, `Blakexx/nativelink`
v1.9.0-fsla.7, upstream v1.9.0 plus the `platform_router` scheduler, its `child_timeout_s` (a child that does not
answer -- an unreachable BuildBuddy -- is skipped at start and refuses its actions UNAVAILABLE, so NativeLink still
listens and Bazel's fallback runs them here), its placed routes ([placement](placement.md#placement): each action's candidates'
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
| `desk` | `{"reads": [...], "writes": [...]}`: what Bazel on this machine reads, nearest first, and where its uploads land ([the reach table](#the-reach-table)); with `"platforms": ["host"]` (the default's) the desk runs steps on [its workers](#the-desk-executor) -- `slots` (the CPU worker's actions at once, by default half the cores), `work_gb` (each worker's own disk, 10), `sandbox` (the features every action of the desk's runs under, by default `["filesystem", "network"]`: [the one worker](worker.md#the-one-worker)), `cpus` and `memory_gb` (the CPU worker's container's limit: its slots, and its part of the machine's memory budget, by default a third of the budget), `gpu_cpus` and `gpu_memory_gb` (each card's: 4, and a quarter of the budget over the cards; [the build's limit](../../guides/build-limit.md#the-builds-limit): the workers' parts and the builds' sum under the machine's memory) -- and each card of `host.devices` is a provider of its own, [the desk's cards](#the-desk-s-cards) |
| `executors` | the upstreams the router routes actions to, each one kind with its settings and the execution platforms it serves (`"host"`, Bazel's own, or a `host.gpu_platforms` name): at most one `{"buildbuddy": {"key_file"}, "platforms": ["host", ...]}`, the default, whose platforms are its pools' alone, and one entry a provider kind, `{"modal": {"key_file", ...its settings}, "platforms": ["h100"]}` or `{"nebius": {...}, "platforms": ["host", "h100", "h100_clock"]}` -- each provider's settings may name its `sandbox` features (`router.PROVIDER_SANDBOX`: Nebius `["filesystem", "network"]`, Modal `[]`) -- which may serve the same need sets as another provider and Bazel's `"host"` platform (CPU work on a box already up, only where `host.remote_exec_properties`' `container-image` is the box image, so a CPU result is one wherever it ran: `router.host_image_refused`) -- the router places each step ([placement](placement.md#placement)). BuildBuddy's entry may name its plan's prices, `price_dph` (a running hour) and `transfer_usd_per_gb` (its cache's transfer: 0 under the plan's monthly cap, the Team plan's price past it), each 0 by default. Each entry declares the tiers it `reads` and `writes` ([the reach table](#the-reach-table)). With no BuildBuddy entry the router refuses an action no route takes, naming its properties. A BuildBuddy executor reads its inputs from BuildBuddy's CAS, so it needs the BuildBuddy tier. Empty: a cache-only router |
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

**A commit built by its own pins** (a [bundle](../measurement/bundles.md#bundles)'s reference, `FSLA_GRAPH_OWN_PINS`) reads this machine config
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
placer which takes it ([placement](placement.md#placement)); the fork places again an attempt that
ended without a result, at most twice, and a provider's scheduler retries as little as NativeLink lets it
(`router.PROVIDER_RETRIES`: once, since it reads 0 as its default; an action waits at most 30 minutes with no worker
connected, `NO_WORKER_SECS`, and the placer faults one whose box is gone within its check). Each provider entry gets a simple
scheduler whose workers are its boxes, and their server on `127.0.0.1:<port + 10 + i>` (`i` the entry's index among the providers),
which a box's worker dials through the tunnels its provider opens: the worker API, the tiers of this machine its entry
reads (`router.served_cas`, `CAS_<KIND>`) as the box's CAS and the AC's local tier (`LOCAL_AC`) as its AC. A box reads
the inputs Bazel uploaded from there and writes its outputs and results there -- never to BuildBuddy, which gets a
BuildBuddy action's own inputs on demand ([the presence rule](#the-presence-rule)); Bazel reads them from the CAS and
AC, whose tiers they are. Every GPU platform carries the routing properties beside its own exec properties
(`router.routing_properties`, written by `fsla_devtools.graph.platforms`, its pass's key: [GPU routing](gpu-routing.md#gpu-routing)):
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
executors are down is absent from placement ([placement](placement.md#placement): a fault leaves it unhealthy), and BuildBuddy's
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
a card ([below](#the-desk-s-cards)). Each is [the one worker](worker.md#the-one-worker): NativeLink's worker in a long-lived
container of the one image (`router.worker_spec`, `fsla-worker-<port>-<name>`), its own disk under
`router/desk/workers/<name>/state` (its CAS before the router's: `router.desk_worker_config`), its settings under
`etc/`, its own resource limit (`cpus`; `memory_gb`, its part of the machine's memory budget, against which each action
holds its memory need), the router reached through its relays alone (`host-relays.json`,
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
`local` then holds no device ([GPU routing](gpu-routing.md#gpu-routing)); a desk that runs no step keeps its device there. The GPU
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
of a Nebius box alone, for a shared and an exclusive H100 platform ([GPU boxes](gpu-boxes.md#gpu-boxes)).

## Why

No why is stated beyond the what.
