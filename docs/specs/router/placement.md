---
id: router/placement
spec: Placement lives in the router, not Bazel: every executor is a provider offering the platforms it runs, and a result is one cache entry whichever executor ran it.
applies-to:
  - "fsla_devtools/graph/placement.py"
  - "fsla_devtools/graph/platforms.py"
---
## What

### <a id="placement"></a>Placement: which executor runs a step

Placement lives in the router, not Bazel (Blake, 2026-11-29), and every executor is a provider offering the platforms
it runs (Blake, 2026-11-29: "why are providers only a gpu thing"): Bazel sees one execution platform per need set and
never a provider ([GPU routing](gpu-routing.md#gpu-routing)), so a result is one cache entry whichever executor ran it, and the router
places each step, CPU and GPU, at dispatch by lowest expected cost (`fsla_devtools.graph.placement`, the placer the
router's supervisor serves on a Unix socket, `router/placer.sock`, which our NativeLink fork's placed routes ask: [the
router](router.md#the-router)). The executors (`router.placed`): **the desk** where it runs steps, its one worker (CPU
at 0, and GPU work a card of it serves at 0: [the desk's worker](router.md#the-desk-worker)), **BuildBuddy** (CPU at its plan's price, 0 by default; <a id="buildbuddy-transfer"></a>its monthly transfer cap is a soft
limit, never a hard stop: past it a gigabyte of the cache's transfer is priced at the plan's price and the step still runs), **each provider's box** (its GPU
platforms, and CPU work where its entry serves `"host"`, only on a box already up). For each step the fork first
**surveys** every candidate's reach (one walk of the step's inputs, each store asked once, nearest first: per
candidate the blobs and bytes its reads lack, `absent` in the place request, and the program the step runs), then:

1. **the filter**: the executors that run its kind of work (CPU work: Bazel's host platform's actions and a test's XML
   spawn; a GPU step its needs: every entry listing its platform) and its needs (a quiet host, `host_quiet`, only a
   box's and the desk's); the desk a card serving it (its architecture, its grants, the card it names: one that no
   card serves is refused there, naming each card's reason); the desk's worker **has room for its memory** (Blake, 2026-12-02: actions declare a memory need that the router
   places on and the worker enforces): the step's `EstimatedMemory` -- a test's XML spawn, and a step stating none,
   the worker's slot's share -- at most the worker's whole part of the machine's memory budget ([the build's
   limit](../../guides/build-limit.md#the-builds-limit)), which its entrypoint would refuse; a box **fits its expected run** (below) -- the step, after its start and its queue, ends 90 s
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
   and just pick the smallest"): the time value (`router.gpu_time_value_dph`, dollars an hour of waiting, default 30 --
   a placeholder: set what your time is worth) times the expected time to the result -- the queue's wait on that
   executor (until the slots the step asks free, its GPU slots or a CPU slot -- on the desk's worker a CPU slot, or the
   GPU slots of the serving card that frees first, each card's its own, the GPU lock's shared holders, all of them for
   a step asking the card to itself -- and on the desk's worker its memory, CPU and GPU steps alike, counted like slots
   in 256 MiB units of its one part, by the expected ends of the steps placed
   there; 0 where they are free; a step placed and not ended past its expected end still holds its slots, queued
   again for its run behind the others), the start's wait (0 on a warm worker, else the median of the waits of the start's own kind -- a resume, a create from the image, one that rebuilds it -- under the worker's present release, [gpu-boxes](gpu-boxes.md#a-commands-idle-hold)),
   **the data movement** (the bytes its reads lack, which the presence rule copies first, at `cache_reach.copy_rate`)
   and the expected run (the step's recorded durations' median, by its command's digest, else for CPU work the recent
   CPU steps' median of its program on that executor (a test's `test-setup.sh`, `python3`, `gcc`), else of every
   program there -- the desk's docker start is not BuildBuddy's -- else its own runs on any executor, else every
   executor's recent CPU steps; for GPU work the recent GPU steps' median, never past the step's timeout, so a warm box's queue is what its steps take; else its
   timeout, the default only with no run recorded) -- plus **the money, marginal**: the desk 0; BuildBuddy its plan's price of
   the run and of the copy's transfer; a box already up only the time the step extends its life -- its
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
platform's grant ([GPU routing](gpu-routing.md#gpu-routing): its exec property `host_quiet=granted`, so its pass's key), granted by
the platforms of every machine whose host agent offers its quiet lock -- a rented box's, the desk's cards' -- and never
BuildBuddy's. The router models it: a quiet step asks every slot of its executor -- on the desk, its one worker's CPU
slots and every card's -- so its wait is the machine's drain, and while it runs the executor counts
as full and other steps go elsewhere; the host agent's quiet lock is the machine's own guarantee: each action's
entrypoint holds the quiet lock (`fsla-host-agent hold`, `boxes.QUIET_HOLD`), exclusive for a step that needs
`host_quiet` (`FSLA_HOST_QUIET`, the worker's environment from the property) and shared for every other.

**The settings follow the machine config**: the placer looks at the router's file (`readers/router.json`) at most every half second and, where it
changed, reads it again (`Placer.reload`: whole first, a config it refuses leaving the one in use) -- a provider's
prices, caps and book, BuildBuddy's plan, the desk's slots, the time value -- with no restart of the router; an
executor added or dropped is NativeLink's config, which restarts the router. The socket's ops are `place`, `check`, `done`, `drain` and `reap` (`{"op": "drain", "on": true|false}`: the restart's drain, [the restart](router.md#the-restart), holds new steps and counts `reserved`).

**A test's XML spawn** (Bazel's `generate-xml.sh`, run on the test's own platform with no timeout: T108's finding) is CPU
work: its program, which the fork names in the place request, places it on the desk's worker as CPU work (every GPU
route's first candidate), else on a box already up, never starting one; an executor's entrypoint runs it under
`boxes.XML_SECS` (300 s) where it has no timeout of its own, so it never holds a box without one.

**Fast enough for every action** (the budget, before the code: the placer's answer at most 2 ms at the median and 10 ms
at the 99th percentile, the survey beyond the presence check at most 5 ms and 50 ms): the placer reads no file on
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

**<a id="holds"></a>The money's holds** (T320, 2026-12-02: session 6 was refused on every GPU step -- "its book has $0.35 left
of its $113.30 ceiling (placed steps hold $35.47)" -- with ~$1.40 spent: 34 placed steps whose end was never heard held
their worst cases, their Bazel clients long gone): a placed step holds its worst case against its provider's ceiling, the
month's cap and a start's cap until **it ends**, and every way it can end releases the hold: the fork's `done` (a
result, a timeout, a fault, `cancelled`: Bazel closed the Execute stream or the operation's last watcher went); **its
client gone** -- the front door's process the step names (`x-fsla-pid`) no longer exists, looked at every
`CLIENT_LOOK_SECS` (5 s) and at a drain, because the fork's report can be lost (its connection to the placer refused when
a burst of placements filled the socket's backlog: 482 reports lost in a day; the backlog is now `BACKLOG`, 1024); **its
time past** -- the step's timeout (its box's end where that kills it first) and `RESERVE_GRACE_SECS`; and **a restart**:
holds live only in the placer's memory, so a restarted router's placer holds exactly the steps placed since, never the
old one's. Each release the placer itself makes is logged as a `done` with `outcome: released` and `released:
client_gone|expired` in `router/placements.jsonl`, so a `place` without a `done` there is a step still in flight. The
one-shot reconcile is `bazel --gpu reconcile` (the placer's `reap` op: it lets go what is stale now and says what the
steps still in flight hold of each executor); the drain counts only steps whose client lives.

**<a id="deadline"></a>The place path answers from memory, in milliseconds** (T342, 2026-12-02: "router placer did not answer
within 10 s" rejected four gates and 2,190 `BrokenPipeError` tracebacks filled `placer.log`: the fork's scheduler gave up
on a place, and the placer wrote its answer to a closed pipe). Measured in the placer's own log (`waited_us`, the time a
place waited for the placer's lock): 2,920 places arrived in about two seconds, each one's work was a pass over every
step already placed -- 0.6 ms with 500 in flight, 2.5 ms with 3,000 -- and they queued on the one lock, the last waiting
7.6 s. The same burst replayed against the code before (2,900 places, 32 clients over the socket): 12.1 s, 4.2 ms a place
serialized. Now: **a place reads indexes kept as steps come and go** (`placement._Held`: the steps by executor and by
box kind, the earliest hold end, and each executor's holders of each kind of slot sorted by expected end, so the queue
is one search in a running sum, `queue_wait_held`, equal to `queue_wait` of `overdue_ends` over every step -- tested
against it), only the kinds of slot the step asks of are looked at, `_expire` scans only when a hold can have ended or
the clients are due a look (`CLIENT_LOOK_SECS`), and a place record lists the last `QUEUED_LOGGED` operations queued
ahead and their count, not every one: a place costs 0.2 ms at 100 steps in flight and at 3,000, and the 2,900-place burst
answers in 3.3 s, the slowest place 92 ms. **Nothing slow runs under the lock or on a request**: the providers' prices
and billed totals are the refresh thread's (`Placer.refresh`), Modal's credits (`credits`, a call of seconds) are read by
the upkeep thread every `CREDITS_SECS` (`Placer.refresh_credits`; none read counts none, the list price) and the steps'
durations are written by it every `HISTORY_WRITE_SECS` from a snapshot (`History.flush`: 90 ms of the 2.5 MB file, no
longer under the lock). A client gone before its answer (`BrokenPipeError`, a closed socket) is counted and said once
(`Placer.client_left`), never a traceback a request. Tests (`tests/test_placement.py`, `Burst`): a burst answers every
place inside the client's 10 s; a credits read, a price read and a history write that hang delay no place.

**The runaway guards** (Blake asked how spend is bounded): the budget filter above; at most two retries of one step
across providers (`placement.MAX_RETRIES`), only for an attempt that ended without a result -- a lost worker, no
worker for 30 minutes, a store fault, a box whose start failed while the step waited -- each booked in its provider's
book (`retries`); a non-zero exit is a result and a command's timeout is the step's own, never retried; every start's
own guards ([GPU boxes](gpu-boxes.md#gpu-boxes): the book's refusal, the watchdog, the box's own idle guard and its `shutdown -h`
at its cap); and each provider's book **reconciled daily** against its billed total where its API gives one
(`placement.reconcile`, `bazel --gpu reconcile`): Modal's hourly cost report of its app (`billing.report`), a Nebius
contract's FOCUS export (`billing v1alpha1 one-time-export`, where its entry names `billing_contract`); the book's
`billed` holds the total as of its date, what was booked to then, and each session's billed part beside its booking
(so a start whose billing begins before its provider declares shows as a session billed above its booking).

## Why

Blake (2026-12-01): "the bb is not a hard stop".
