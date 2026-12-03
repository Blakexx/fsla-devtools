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

The router is NativeLink (`pins/nativelink_pin.json`: our fork's static Linux x86_64 release, `fsla-org/nativelink`
v1.9.0-fsla.10, upstream v1.9.0 plus the `platform_router` scheduler, its `child_timeout_s` (a child that does not
answer -- an unreachable BuildBuddy -- is skipped at start and refuses its actions UNAVAILABLE, so NativeLink still
listens and Bazel's fallback runs them here), its placed routes ([placement](placement.md#placement): each action's candidates'
reach surveyed for the placer; a step Bazel cancels told to the placer as ended, `cancelled`, so its reservation goes; a done or cancelled report the placer refuses to hear is retried in the background, 100 ms doubling to 2 s for 30 s, so a full placer backlog no longer loses it; a worker whose output upload (a file, stdout/stderr, the action result) fails transiently retries just the upload from its own disk -- 5 tries, waits of 8, 16, 32 and 64 s between them -- before the action fails, so an action that ran to its end is never re-placed and rerun for a failed upload, Blake, 2026-12-03),
the grpc scheduler's own `header_files` (BuildBuddy's key, read by NativeLink; a client's never forwarded), the
worker's keepalive naming the steps still fetching their inputs (a step's `Action.timeout` counts from its command's
start, so a cold box's fetch is no timeout) and its `reach` ([the presence rule](#the-presence-rule)), and the `health` (a tier may
`start_down`) and `fast_slow_union` stores ([the reach table](#the-reach-table)), by its
digest, installed
under `machine.tools_dir` by
`fsla_devtools.pinned`), the one endpoint every Bazel command of the machine speaks to
(`fsla_devtools.graph.router`). The front door, before any command that may reach a remote (all but `query`, `shutdown`, `clean`, `version`, `help`, `license`):

- **starts it** where it is not running: the pinned release installed if missing, NativeLink's config generated from
  `router.router` (`router.nativelink_config`), one supervisor a machine (the router's file lock; its state under
  `machine.build_cache`'s `router/`), the start waiting for NativeLink's health (`GET /status`) answered by the NativeLink
  it started -- the process listening on its port (`router.listener`, by its socket's inode), never another router
  that holds the port, which fails the start naming its holder; a config that changed, or a change of the code it runs ([the restart](#the-restart): the router's own files, never a whole devtools commit), restarts it -- drained first -- and a start is
  refused, before anything runs, while a tier's directory or a key file is missing;
- **points Bazel at it** (the machine rc): `--remote_cache=grpc://localhost:<port>`, and where it serves an executor
  (its desk's worker or an executor entry: `router.executor`) `--remote_executor` at the same endpoint with
  `router.remote_jobs`, the remote strategies and the host platform's exec properties; `--noremote_upload_local_results` whatever
  `router.remote_upload` says only where the desk writes BuildBuddy's cache ([the reach table](#the-reach-table)): a
  local result otherwise lands on this machine's tiers alone; the GPU platforms (`router.gpu_platforms`) are registered
  under its executor;
- **keeps it up** (Blake, 2026-11-30: the router stays up): no idle stop -- a command's first need starts it, a config
  that changed or router code that changed (a moved owner pin whose commit differs in a router file) restarts it,
  drained, at the next command, and otherwise it runs until `bazel --router stop` or NativeLink's own exit,
  so no build waits on a start's metadata scan but the first. `bazel --router status|start|stop` reads (the machine
  check's rows), starts or stops it by hand.

`router.router` is `{"cache": [...], "desk": {...}, "executors": [...], "port": 50051, "copy_mb_s": {...}}`
(`router.invalid` refuses any other shape):

| key | what it is |
|---|---|
| `cache` | the tiers, fastest first, each `name`d: `{"name", "path", "size_gb"}` a directory on this machine (an SSD, then the big disk), never made by the router (a tier whose directory is missing or unwritable is refused); `{"name", "buildbuddy": {"key_file", "providers_key_file"?}}` last, BuildBuddy's cache, and the read-only key a provider whose entry reads it reads BuildBuddy with (required there). The slowest local tier also holds the AC's 1 GiB |
| `desk` | `{"reads": [...], "writes": [...]}`: what Bazel on this machine reads, nearest first, and where its uploads land ([the reach table](#the-reach-table)); with `"platforms": ["host"]` (the default's) the desk runs steps on [its one worker](#the-desk-worker) -- `slots` (its CPU actions at once, by default half the cores), `work_gb` (its own disk, 10), `sandbox` (the features every action of the desk's runs under, by default `["filesystem", "network"]`: [the one worker](worker.md#the-one-worker)), `cpus` and `memory_gb` (its container's limit: by default every core, and its one part of the machine's memory budget, by default a third of the budget; [the build's limit](../../guides/build-limit.md#the-builds-limit): the desk's part and the builds' sum under the machine's memory), `gpu_cpus` and `gpu_memory_gb` (an older pin's, never read) -- and every card of `machine.devices` is the worker's, [the desk's cards](#the-desk-s-cards) |
| `executors` | the upstreams the router routes actions to, each one kind with its settings and the execution platforms it serves (`"host"`, Bazel's own, or a `router.gpu_platforms` name): at most one `{"buildbuddy": {"key_file"}, "platforms": ["host", ...]}`, the default, whose platforms are its pools' alone, and one entry a provider kind, `{"modal": {"key_file", ...its settings}, "platforms": ["h100"]}` or `{"nebius": {...}, "platforms": ["host", "h100", "h100_clock"]}` -- each provider's settings may name its `sandbox` features (`router.PROVIDER_SANDBOX`: Nebius `["filesystem", "network"]`, Modal `[]`) -- which may serve the same need sets as another provider and Bazel's `"host"` platform (CPU work on a box already up, only where `router.remote_exec_properties`' `container-image` is the box image, so a CPU result is one wherever it ran: `router.host_image_refused`) -- the router places each step ([placement](placement.md#placement)). BuildBuddy's entry may name its plan's prices, `price_dph` (a running hour) and `transfer_usd_per_gb` (its cache's transfer: 0 under the plan's monthly cap, the Team plan's price past it), each 0 by default. Each entry declares the tiers it `reads` and `writes` ([the reach table](#the-reach-table)). With no BuildBuddy entry the router refuses an action no route takes, naming its properties. A BuildBuddy executor reads its inputs from BuildBuddy's CAS, so it needs the BuildBuddy tier. Empty: a cache-only router |
| `port` | the router's port on 127.0.0.1 (default 50051) |
| `copy_mb_s` | a tier's name to the megabytes a second a copy into or out of it moves, placement's data-movement rate (`cache_reach.copy_rate`; by default a local disk 500, BuildBuddy 10, a placeholder for the home link: set the machine's) |
| (`devtools`) | the router's owner, the fsla-devtools commit whose code runs the router, is no key of this value since T406: it is the `devtools` key of the machine file, [the router's owner](#the-routers-owner) |

**<a id="the-routers-owner"></a>The router's owner** (T52, 2026-11-29: one router config for every repository; T337, Blake,
2026-12-02: "THEY SHOULD BE COMPLETELY INDEPENDENT" -- the router and the repositories' devtools). The router is one
process a machine, shared by every workspace's front door, and its config, supervisor, placer, box starts, minder and
desk scripts are fsla-devtools code. Where `machine.devtools` names a commit, THE ROUTER RUNS ITS OWNER'S CODE
ALONE, and a front door at any commit -- whatever its workspace pins, older or newer than the owner, a devtools
worktree's own included -- does two things and no more:

- **it makes sure a router is running, by the owner's code**: `router.ensure` hands the start to the owner's checkout
  under the build cache (`router.owner_checkout`: the stub's `checkout`, fetched once from `router.REMOTE`, read-only),
  `bazel --router start` there, and never starts, stops or restarts the router by its own; `bazel --router
  status|start|stop` and `bazel --gpu ...` by hand run the owner's code too (`router.as_owner`: the owner's module in its
  checkout, in the caller's directory), and a box's start by hand first makes sure the router runs;
- **it talks to the router through its API**: the endpoint at `router.router.port`, the headers its command's flags send,
  the placer's socket and log, and the router's state, which carries THE PROTOCOL (`router.PROTOCOL`, in `state.json`;
  a router that predates it speaks 1). A front door refuses only a router whose protocol it does not speak
  (`router.PROTOCOLS`), by name; no check anywhere compares a repository's devtools to the router's.

The router alone starts, stops and minds the boxes and their providers: the placer starts a box inside the router (its
child, the router's code: `placement.Placer._spawn`), and a box's start never starts the router (it ran the front
door's hand-off inside the router, and once restarted the router from inside itself). The hand-off's mark
(`router.OWNER_RUN`: the owner it handed to) is its one child's: that child's `ensure` takes it out of its environment
as it reads it and every process the router starts gets `router.service_env`, so nothing the router starts inherits it
(nebius-session-7, 2026-12-02: the supervisor inherited the mark, the owner pin moved, and every box the placer started
refused, "the machine config's owner changed during the command"). A start handed to an owner the config has since
moved off hands it on to the new one; only a hand-off to the owner the config still names whose checkout is not that
code refuses (it would loop). Moving the router to newer code is a machine config edit. Each front door still writes
its own rc (the endpoint, the uploads, the fallback), from the same machine config. Unset, each front door runs its own
(a test's or a scratch dev config).

**<a id="the-restart"></a>The restart** (T315, 2026-12-02: ~12 restarts in a day, each landing of fsla-devtools moving the owner pin, failed the
in-flight remote calls of every workspace -- T313's finding). The router restarts only where `ensure`'s digest changed, and the
digest is the NativeLink release, the generated config, the desk worker's image and settings, and THE ROUTER'S OWN CODE
(`router.running_code`: `router.code_digest` of `router.ROUTER_CODE` in the checkout the router runs from -- the router,
worker, placer, platform and box-provider modules and what they import, and the pins they read, by content). A pin move
whose commit changes none of those files -- a docs, test, rules, kernel or front-door-only landing -- leaves the running
router alone; one that changes a router file restarts it. (An owner's checkout is a copy of the commit's files, so the
digest is of their bytes, never the commit's name.)

A needed restart is **drained** (`router.drain`, `placement.Placer.drain`): before the supervisor is stopped the router
stops admitting new steps -- the placer holds each new step's `place` (its Execute stream stays open: a slow start to
Bazel, no failure; a later attempt of a step in flight is never held) -- and waits until the steps it placed and not
ended have ended, at most `placement.DRAIN_SECS` (10 minutes: past it the restart goes ahead, a cap and never a hold, and
a placer left draining admits again by itself after the bound and a minute), logging each stage on stderr and
in `drain.log` in the router's state directory (the count in flight, every 30 s, then `drained after N s` or `bound reached
... with N still in flight`). The desk worker's restart is this one: its container and relays stop with the supervisor
(`DeskWorkers.stop`), so a change of its image or settings is a router restart and is drained; a worker that crashed
alone is started again by the supervisor's watch with no drain (nothing it ran survives). The front door that restarts
holds the router's lock while it waits, so another front door's `ensure` waits behind it. Steps no placer places (BuildBuddy's
default route, a cache-only router's) are not counted, and a router that predates the drain answers it as no op: the
restart goes ahead at once and says so. `bazel --router stop` is by hand and drains nothing. Bazel's retries
(`front_door.REMOTE_RETRIES`) still ride out the restart itself.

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
where more than one executor runs Bazel's host platform (`router.placed`: the desk's worker, BuildBuddy, each provider
naming `"host"`), matches `router.remote_exec_properties` and is placed among them. A need set the providers or the desk's
cards serve is a placed route (`place`: the desk's worker first -- [the desk's cards](#the-desk-s-cards), and CPU work
alone where no card serves it: a test's XML spawn -- then the schedulers of every entry serving it, in the config's
order), most specific first, and for each of its actions the fork asks the
placer which takes it ([placement](placement.md#placement)); the fork places again an attempt that
ended without a result, at most twice, and a provider's scheduler retries as little as NativeLink lets it
(`router.PROVIDER_RETRIES`: once, since it reads 0 as its default; an action waits at most 30 minutes with no worker
connected, `NO_WORKER_SECS`, and the placer faults one whose box is gone within its check). A cancel reaches the box: a
provider's and the desk's scheduler retire a queued action, and kill a running one, once no client has refreshed it for
`CLIENT_GONE_SECS` (20 s; NativeLink's default, 60 s, let a box start an action after its Bazel was killed). Each provider entry gets a simple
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
presence rule's source, after the desk's worker's own disk (served by its worker through its relay, the source's
alone: never what Bazel is told is present, since a blob the worker's disk alone holds is one Bazel uploads again or the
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
**A refusal is the client's to answer** (T380: fsla's CI failed three ways on one commit, one of them 12 to 2,582 inputs in
"no store that is up" while a tier blinked): the refusal is `FAILED_PRECONDITION` carrying one `MISSING` violation for each
input (subject `blobs/[<digest function>/]<hash>/<size>`, the form Bazel's remote client uploads from; the fork's
`ErrorContext::MissingDigests`; the fork's branch `t380-missing-inputs`, in the pinned release from the release after 1.9.0-fsla.8), so Bazel uploads the blobs the client still holds and retries the step, and a
build fails only where the client holds none. A copy the presence rule makes that ends short or on a failure that may pass
(`DATA_LOSS` "Slow store ended before the cache fill was complete", `UNAVAILABLE`, a deadline) is made again from its start,
three attempts in all with 200 ms doubling between. On a failed CI run the transfer action prints the router's `health:`
lines (each tier down, why, and when it answered again), the refusals, the failed copies and fills, the ends of
`supervisor.log` and `drain.log`, and the size of the runner's ssd tier.

<a id="the-desk-worker"></a>**The desk's worker** (Blake, 2026-12-02: the desk runs ONE worker -- all its cores, one memory
part, every card offered; GPU actions serialize per card by the GPU lock and CPU actions share by the per-action memory
accounting; it amends 2026-11-29's "a local worker per listed GPU" plus a CPU worker): where `router.router.desk` names
`"platforms": ["host"]` (the default), the desk runs steps on ONE WORKER OF ITS OWN (`router.desk_workers`): the `DESK`
scheduler (every property ignored: the placer sends it CPU work and the GPU steps a card of it serves), its server on
`127.0.0.1:<port + 9>` (the worker API, the desk's CAS, the router's AC). It is [the one worker](worker.md#the-one-worker):
NativeLink's worker in one long-lived container of the one image (`router.worker_spec`, `fsla-worker-<port>-desk`)
holding every card of `machine.devices` (the runtime's GPUs by their uuids), its own disk under
`router/desk/workers/desk/state` (its CAS before the router's: `router.desk_worker_config`), its settings under `etc/`,
its one resource limit -- `cpus` (default every core of the machine) and `memory_gb`, its ONE PART of the machine's memory
budget ([the build's limit](../../guides/build-limit.md#the-builds-limit)), against which every action, CPU and GPU alike,
holds its memory need -- the router reached through its relays alone (`host-relays.json`, `fsla-worker host`), at most
`slots` CPU actions and each card's GPU-lock shared holders at once (NativeLink's `max_inflight_tasks`, the sum; a slot's
share of the part is the part over that sum), each action through the one entrypoint with the desk's `sandbox`
features. A GPU ACTION is pinned to ONE CARD: its entrypoint lists the cards that serve its needs (its `gpu_arch`, the
`gpu_card` it names; none refuses it, a routing bug) and holds the host agent's GPU lock of the first of them that grants
it (the agent's `gpu_lock` of several cards; an agent older than it, the first card), exclusive where its platform grants
`gpu_exclusive` or asks every slot, shared else, and runs under `CUDA_VISIBLE_DEVICES=<that card>` -- so GPU actions
serialize per card by the lock, the agent's lock the guarantee (amendment 6), the slots the scheduler's accounting. A CPU
ACTION holds no card and sees none (`CUDA_VISIBLE_DEVICES` empty, no device node in its sandbox). The older per-card
keys, `gpu_cpus` and `gpu_memory_gb`, are taken for an older pin's sake and never read; the supervisor removes the
containers of the workers before the one worker (`fsla-worker-<port>-cpu`, `-gpu<i>`) where an older router left them.
THE SUPERVISOR (`router.DeskWorkers`) starts the worker's relays and container once NativeLink is healthy, looks at
them every 3 s and starts again the one that ended -- its last log lines in `router/supervisor.log` -- holds a
connection to the host agent (the actions' locks) and stops them with the router. AN EXECUTOR NEVER OVERRIDES THE
IMAGE'S USER: the worker and its actions run as the user the image names (the pinned devbox_base names none: root),
part of an action's environment and in its key through the image's digest; nothing hands an action's files back, since
the worker that wrote them removes them. Every action holds this machine's quiet lock shared, so a measurement here
(the lock exclusive) has the desk to itself.

<a id="the-desk-s-cards"></a>**The desk's cards** (Blake, 2026-11-29: under the router the desk is one more provider,
offering each listed card's architecture and capabilities, placed by cost like any provider; a machine may list GPUs of
different kinds): where the desk runs steps, each card of `machine.devices` is the desk's worker's (`router.desk_gpus`). A
card offers its architecture (of its compute capability), its model (`router.card_name`: `rtx_3080_ti`, a platform's
`card`) and the grants `machine.device_grants` declares (default `gpu_exclusive`), `gpu_clock_lock` exactly where the host
agent offers its clock lock and `host_quiet` where it offers its quiet lock. The desk is every GPU route's first
candidate, and the placer refuses it where no card of it serves a need, naming why (`router.card_serves`: "its card
(NVIDIA GeForce RTX 3080 Ti) is sm_86, the step needs sm_90a"), and queues a step it takes on the serving card that
frees first ([placement](placement.md#placement)); a declared need set no provider serves and no BuildBuddy pool names
is the desk's route where a card serves it, and each card kind's need sets that no `router.gpu_platforms` entry declares
are platforms of their own (`router.desk_platforms`: the shared one, its architecture and its grants but
`gpu_exclusive` and what needs it, `sm_86`; and the exclusive one, every grant, `sm_86_gpu_clock_lock_gpu_exclusive`),
so a machine whose cards are the router's keeps a platform for every device test. `local` then holds no device ([GPU
routing](gpu-routing.md#gpu-routing)); a desk that runs no step keeps its device there. The GPU lock is one a card, so
on a machine of several cards an exclusive step on one card holds back no other card's steps; a holder naming no card
(an older client) waits for every card's.

The providers' key reaches a box in memory alone: a Nebius box's filled worker config goes over ssh into its tmpfs
(`gpu.BOX_MEMORY_CONFIG`; the disk's config path a link to it), and Modal's sandbox holds it as Modal's secret (made
from the key file by Modal's client), filled into a copy of the config in `/dev/shm`; its outbound network then lets
BuildBuddy's addresses out beside the loopback. What a box read from BuildBuddy is counted (`gpu.buildbuddy_egress`:
the blobs its CAS took since its worker started that neither the router's copy nor its Volume held) at `bazel --gpu
status`, `stop` and `destroy`, appended to `gpu/<kind>-buildbuddy.log` and booked with the session.

**No local fallback** (Blake, 2026-11-29: under the router the desk is one more provider, so a BuildBuddy outage needs no
Bazel fallback): under a router that serves an executor (its desk's worker, the default's, or an entry) the machine rc writes
`--noremote_local_fallback` after the user rc (a
BuildBuddy rc sets the fallback): a step the router refuses fails naming why, never runs here outside placement --
Bazel 9.3.1 runs a fallen-back action here whatever its platform (an H100 test on this machine's card, its result under
the H100's key) -- and BuildBuddy down, its CPU work goes to the desk's worker by the CPU route's health.

**Credentials are key files**, mode 0600, named by path, never a value of the config. NativeLink's store headers are
filled by its supervisor, which reads the key files at start and hands NativeLink its config through a pipe
(`nativelink /dev/fd/N`): no key is in a file, a command line, NativeLink's environment or the process list, and
NativeLink's output is scrubbed of every key and header value before `router/nativelink.log` holds it. The BuildBuddy
executor's key is its grpc scheduler's own (the fork's `header_files`, v1.9.0-fsla.7): the scheduler reads the entry's
`key_file` itself and sets the header on every Execute, WaitExecution and GetCapabilities it sends, a client's header of
that name never forwarded -- so Bazel holds no key, and the machine rc names no credential helper.
The machine check (fsla's `bazel run //:check`,
`router.checks`) names what is missing: an absent or unwritable tier, a key file absent or readable by others -- by its
existence and mode, never its bytes (a provider's too, which no start needs) -- a route refused, a platform this
machine does not declare, the release, and whether NativeLink runs.

<a id="provider-resources"></a>**Provider resources** (Blake, 2026-12-02, 2026-12-02-p93-each-provider-manages-its-own-provider-side-reso;
it supersedes "the router owns its provider apps"): each provider manages its own provider-side resources inside the
existing provider interface (start and stop machines, warm-up, idle end, prices, books, and the `reconcile` the router
calls each poll, `boxpoll`); the router knows only boxes and never the word "app". Modal's apps are the Modal provider's:
only its current app (`app`, `fsla-box`) stays deployed, and its `reconcile` stops every older app of its own making
(`<app>-...`, and the task-named `fsla-t<N>` of before the router dropped task names; no other app of the workspace),
sandboxes with them, logging each like an orphan box (`router: stopped orphan Modal app ...`). A reconcile that fails or
does not answer stops nothing and never fails the poll. The Nebius provider has no provider-side resource beyond its boxes
and its saved images, which it already prunes itself at a save (`prune_images`).

<a id="affinity"></a>**Affinity** (Blake, 2026-12-03: "Actions may declare a box affinity"): an action may declare an affinity key, its `device` group's exec property `box_affinity` (`router.AFFINITY`, bazel/private/build/device.bzl's `AFFINITY`, `device_routing(affinity = ...)`), and every action that declares the same key runs on ONE BOX -- the VM, so a resumed spot box with a new worker process is the same box, with its card and disk. The property is part of the action's cache key (it is in the command's platform), so a rerun of an unchanged group on the same box still hits its cache. It is ENFORCED BY THE PLACER, `placement.Placer.place`: the fork's platform router hands the placer every exec property of an action unread, so the fork is unchanged by it. The first action of a key picks its executor by the rule above and the placer binds the group (`placement.Group`) to it and to its box once the provider's state names one (`state["box"]["id"]`); every later action of the key is offered that executor alone (its candidates cut to it), refused by the usual filter and cost there. The desk is one box. A GROUP IS STRICT, and its box is LOST when its executor is gone from the router, when the provider's state names no box or another id (destroyed, preempted, replaced), when the start that was to bring its box failed, or when the box cannot take the next action (its end comes first). A MEMBER JOINING ITS GROUP'S BOX HOLDS NO MONEY OF ITS OWN (T402): a session's rounds are placed in one burst, each with a timeout of 30 minutes, and their worst cases summed passed the box's cap at the third, which moved the group to another box with two rounds already running; the first member holds the group's worst case and the rest ride the box, whose end the cap sets. A member waiting in a queue when its group moves is faulted by the placer's check (the fork places it again). A lost box INVALIDATES THE GROUP (`affinity_lost` in the placer's log, with the key, the box, the operations it discards and the ones in flight): the group forgets its executor, the placer's next `place` of any action of it -- an in-flight one placed again after its box's fault, a new one -- picks one executor for the whole group again, and every later action follows it. The rounds a lost box had finished are discarded by the assembly, not by the cache: a cache key is stated when the target is declared and the box is known only when an action has run, so the box cannot be in the key; each action of a timing session records the box it ran on (its machine's cards, `fsla_devtools.timing.session.box_identity`) and [the assembly of a split session's actions](../measurement/timing.md#timing) REFUSES actions from more than one box, naming each action's box, so a session mixing a lost box's actions and its replacement's can never be stored. THE RERUN IS AUTOMATIC (T394, Blake, 2026-12-03: strict affinity end to end): the refusal of mixed boxes prints one marker line naming the session's key, the front door (`fsla_devtools.graph.front_door`'s `building`) reads it, bumps the key's EPOCH in the workspace's epoch file (`fsla_devtools/graph/epochs.py`) and runs the build again (twice at most), every build of the workspace carrying the epochs as `--action_env`; a split session's actions read their own key's epoch from the configuration into their environment (from epoch 1), so exactly that session's rounds -- all of them, together -- are keyed anew: no cache, Bazel's own or the router's, serves the lost box's results, the group runs again on the placer's one box, and the fresh results are cached under the new key (a session never refused keeps its keys). The cache holds no box (a key is stated before the box is known), and `--noremote_accept_cached` does not reach Bazel's own action cache, runs every action of the build and stores nothing scoped, so the epoch is in the key instead. A session split over several actions (`actions` above one; a one-action session, the default, declares none: it is on one box already) declares the key on every action (`device_session`: its label), a perf_run row's pieces do not (its profiled and timed pieces are separate measurements, each whole on one box, and the timed piece's plain and stamped runs are one action).

<a id="configuration"></a>**The configuration is one file a reader** (T406; Blake, 2026-12-03: "the fix is more granular config files, scoped around what actually needs them. front_door.json, router.json, etc", after the router-only key `max_boxes` (T401) was refused by every front door and minder pinned before it, because each read and validated the whole `host.json`, the router's section included). Each program reads, and strictly validates (an undeclared key is refused: a typo fails, as ruled), the files it is the reader of and NO OTHER; the files are in `readers/` of the config directory (`~/.config/fsla/readers/`, or under `FSLA_DEV_CONFIG`), where a reader from before the split, which globs the directory's own `*.json` and refuses one it does not declare, never sees them:

| file | read by | keys |
|---|---|---|
| `machine.json` | the router, the front door, the box tooling and the host agent: the coordinates they share | `devtools`, `build_cache`, `scratch`, `devices`, `device_grants`, `tools_dir`, `memory_headroom_gb`, `build_limit` |
| `agent.json` | the host agent and every client of its locks (the lock library of every program, a test tier's sandbox) | `agent_dir`, `agent_idle_secs`, `gpu_shared_slots`, `nice`, `locks_trace` |
| `front_door.json` | the front door and what only it runs: the disk's bounds, the bundles, the build's rc, the bootstrap | `build_reserve_gb`, `build_swap_gb`, `disk_cache`, `disk_cache_gc_max_size`, `repository_cache`, `repo_contents_cache`, `server_idle_secs`, `server_gc_interval_secs`, `server_heap_max_free_percent`, `server_heap_min_free_percent`, `repo_contents_cache_gc_max_age`, `repo_contents_max_gb`, `bundles_max_gb`, `bazel`, `repositories`, `worktree_cap`, `bazel_output_roots`, `free_floor_gb`, `downloads_max_age_days`, `watched_filesystems`, `windows_system32`, `wsl_lib` |
| `router.json` | the router and what only it runs: the placer, the desk's worker, the box providers, the gpu tool and its minder | `remote`, `router`, `container_runtime`, `remote_jobs`, `remote_upload`, `remote_exec_properties`, `gpu_platforms`, `gpu_time_value_dph` |

`clock.json` (`levels`, the host agent's) and `store.json` (`root`) keep their place beside them. THE RULE FOR A NEW KEY: it goes in the file of the one program that reads it, and in that file alone -- a router-only key (`max_boxes`) in `router.json` -- so no other program, at any version, ever reads or refuses it; a key that two programs read goes in `machine.json` (or `agent.json`, for the agent and its clients), whose readers all know it, which is a change of every reader, followed by every repository's pin bump (the ruling of 2026-12-02, [unknown keys refuse](../machine/config-and-locks.md#unknown-keys-refuse), kept for these two files alone). NO PROGRAM BUT THE OWNER'S CODE READS `router.json`: any other commit's code (a front door, a repository's `//:check`) may predate a key the file holds, so where `machine.devtools` names an owner whose code is not its own it asks that code (`python -m fsla_devtools.config facts router`, run in the owner's checkout) for the router's values -- every `router.*` key it needs, `router.settings()` and the rest, are the owner's answer -- and refuses an owner that predates the files, naming the `devtools` key of `machine.json`; the router's own code, the owner's, reads the file itself. The owner commit, which sat inside the router's value (`router.devtools`), is the machine's: `machine.devtools`, the commit every machine service (the router, the host agent) runs from; `router.json` refuses it.

<a id="configuration-migration"></a>THE MIGRATION (Blake, 2026-12-03: "the config split should still be global config, just better structure so changes are more isolated. Ultimately you need to upgrade at some point. The way to do it is upgrade dependencies first, then set the new config"): it stays ONE machine-global configuration, `~/.config/fsla/`, structured into the per-reader files. THE ORDER: (1) land the reading code; (2) repin every repository and live worktree to it (T409 makes that automatic) and move the owner (the `devtools` of the router's value in the legacy file) to it too, the owner being code that answers `facts`; (3) THEN write the files: `python -m fsla_devtools.config migrate [--devtools COMMIT] [--dry-run]` writes `readers/*.json` from `host.json` (each key to the file that owns it, the router's `devtools` to `machine.json`), checks them by reading them back, and keeps a copy of `host.json` as `host.json.pre-split`; it refuses to run twice. Between (2) and (3) the new code reads, for a reader with no file of its own, its own keys out of `host.json` (a bridge for that gap alone, `config._legacy_doc`), so the machine keeps working; after (3) `host.json` is no one's -- no pin that reads it is left -- and is DELETED, and the bridge removed from the code in the next change.

**The samples** (`samples/dev-config/`): `local/readers/router.json` is the default, the local-only router spelled out: one tier
and the desk's worker, no account. `router/readers/router.json` is the router: an SSD tier (`ssd`, 5 GiB) and a larger one (`e`, 100 GiB) before
BuildBuddy's (`buildbuddy`); the BuildBuddy executor for Bazel's host platform; a Nebius entry for an `h100` platform
(`router.gpu_platforms`), its key file the provider's own config's, its `h100` routed to the Nebius boxes' scheduler; the
desk an executor of 8 slots and the Nebius box running Bazel's host platform too (the CPU route placed among the desk,
BuildBuddy and a box already up); the desk, BuildBuddy and the box declaring the reach table's reads and writes. `modal/readers/router.json` is a router of Modal and
Nebius beside BuildBuddy's cache (Modal reading its `volume`, then `ssd`, then `buildbuddy`). `box/readers/router.json` is a router
of a Nebius box alone, for a shared and an exclusive H100 platform ([GPU boxes](gpu-boxes.md#gpu-boxes)).

## Why

No why is stated beyond the what.
