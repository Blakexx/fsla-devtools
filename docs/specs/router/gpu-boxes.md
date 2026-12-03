---
id: router/gpu-boxes
spec: A rented GPU box is reached through one interface: start, status, stop, resume and destroy, each verified by the provider's own listing.
applies-to:
  - "fsla_devtools/graph/boxes.py"
  - "fsla_devtools/graph/box_modal.py"
  - "fsla_devtools/graph/box_nebius.py"
  - "fsla_devtools/graph/box_sandbox.py"
  - "fsla_devtools/graph/gpu.py"
---
## What

### <a id="gpu-boxes"></a>GPU boxes

A rented GPU box is reached through one interface (`fsla_devtools.graph.boxes`, Blake, 2026-11-29): `start(image,
minutes)`, `status` (verified when the box's record by id and a successful listing agree), `stop` and `resume` (a
stopped box keeps its disk, where the provider bills it for its disk alone), `destroy` (gone by the same two reads, the
delete repeated until then), `save_image` and `cost` (actual dollars) against the provider's spend book, whose ceiling refuses a start
before anything is rented. Every implementation logs each call to its provider, arms a watchdog on this machine that
ends the box at its cap and is never disarmed, and reads no credential: the provider's own program does, from its own
config. Two implementations: Modal (`fsla_devtools.graph.box_modal`, below: a sandbox holding one GPU, billed by the
second) and Nebius (`fsla_devtools.graph.box_nebius`, from the rented-box sessions' tool: a preemptible H100 at the spot
price under a pricing policy's cap, stopped when preempted and never restarted after a guest power-off). A provider is
a router executor entry ([the router](router.md#the-router)), none ranked over another: which runs a step is the router's at
dispatch ([placement](placement.md#placement)), from each provider's `price()` and `billed()` (its source of truth where it has one)
and its book. A need set Modal cannot serve is the box's alone (`gpu_clock_lock`: Modal's GPUs lock no clock, and its
VM runtime takes no GPU). Every provider's entry may also name `price_dph` (its price in place of its own) and `card`
(the card model its boxes hold). A Nebius entry's settings,
which the router holds to the provider's schema (`box_nebius.SETTINGS`; `samples/dev-config/box/readers/router.json`):

| setting | what it is |
|---|---|
| `key_file`, `profile` | the CLI profile's credentials file (checked by existence and mode, never read) and the profile the calls act as |
| `image`, `policy`, `project`, `subnet` | the image family the box boots from (the project's own: the prepared image), the spot pricing policy, where the box lives |
| `book`, `ceiling`, `log` | the spend book (`{"ceiling", "billed"?, "sessions"}`, every session in actual dollars: [the budget](#budget); by default `books/nebius.json` in the dev config's directory, made with `ceiling`: the spend book, below) and the API log |
| `idle_secs`, `idle_max_secs` | every provider's: the idle hold in place of its cold starts' median, and its most (600 s): the idle hold, below |
| `stopped_keep_secs` | every provider's: how long its last box stays stopped before the router ends it (21600 s): [the scaler's down](#stopped-lifetime) |
| `ssh_key` | the key root on the box takes (its `.pub` goes into cloud-init) |
| `platform`, `preset`, `disk_gib`, `max_dph`, `disk_dph`, `minutes`, `cli` | the box's shape (`gpu-h100-sxm`, `1gpu-16vcpu-200gb`, 100 GiB), its cap price ($2.50 a GPU-hour, the most a running hour is counted at; $0.02 the disk), a start's cap, its absolute end (720 min, 12 hours: both idle guards proven on a real box, 2026-11-29 -- the minder stopping the idle box at its hold, and, the desk gone mid-session, the box powering itself off at its own; a start by hand books its whole cap as its worst case, so a book under $30 of headroom names a shorter `minutes`), the CLI |
| `max_boxes` | the boxes the entry runs at once (1; Blake, T401: "the same total time just on two boxes, that's fine"): the section below |
| `billing_contract` | the billing contract whose FOCUS export reconciles the book ([placement](placement.md#placement)); none: the book is not reconciled |

**More than one box of a provider** (`max_boxes`, T401; Blake: GPU steps that queued for one box's card -- clock-locked timed runs
hold it whole -- may as well run on a second box, "the same total time, just on two boxes"). An entry naming `max_boxes: N` is N
executors of its kind to the router (`router.providers`): the first named by the kind (`nebius`: its state, `gpu/nebius.json`, as
before), the others `<kind>-2`, ... (`router.instance_name`), each its own VM, state file and logs, scheduler and worker API
port (`NEBIUS_<n>`), `own_port`, tunnels and minder, and its own platform registration and file lock (`gpu._lock`), so a second
box starts while the first does. They share the entry's settings, its book and its budget: every box's minutes are counted in the one
book, and the steps placed on every box hold the one ceiling, the month's cap and the start's cap (`Placer._assess_box`); the
price and the credits are read once. Each platform's route is placed among all of them. No other rule is added: the placer's cost
of a cold box already weighs its start (the cold starts' median, ~5 min resumed, longer created) against the queue a busy box
has (`Placer._queue`), so a GPU step whose wait for the busy box exceeds a box's start goes to a box that is not up and starts it
on demand (`bazel --gpu --provider <kind>-2 start`, detached, for a GPU step alone), and a step whose wait is shorter queues; a
box already starting is waited for and never started again, and no more than `max_boxes` exist. Each box stops by the same idle
hold, its own minder's (`gpu.mind`: the hold from the cold starts, an idle box stopped, a box that ends itself booked). THE BOX
AFFINITY (T391) binds a group to one executor and its box id: a group on the second box stays there, and is lost only with that
box. `bazel --gpu status` lists each box, `--provider <kind>-2` names one, `bazel --gpu boxes` and the box watch list every
box by its provider's id and name. Modal's entry takes the same key (each sandbox a box: a sandbox's start is the box's); the
count is a ceiling on boxes the router runs, never a target. A change of `max_boxes` adds or drops executors, so the router
restarts for it (a drained restart: [the router](router.md#the-router)).

**The box's worker** is [the one worker](worker.md#the-one-worker) (`gpu.worker_spec`: the container `fsla-worker` of the one
image, every GPU through CDI (`container.Spec.cdi`; A2, found on a box: a proc mount in a user namespace -- every
linux-sandbox's -- is refused while any mount covers part of the container's proc, and the toolkit's own spec, in
/var/run/cdi, carries the `disable-device-node-modification` hook, which bind-mounts a params file over
/proc/driver/nvidia/params: the spec is written there without that hook before each start of the worker; and the box's
AppArmor profile denies every write under /proc/sys but the one linux-sandbox's `-N` makes in its own network namespace,
`net/ipv4/ping_group_range` -- docker's own template rule, whose negated classes match "/", had denied it too; the
prepare runs linux-sandbox in the worker's own container shape, `gpu.SANDBOX_CHECK`, failing with the proc mounts on
stderr where it cannot), the box's root, marks and settings mounted, the box's security options; its relays to the tunnels,
`fsla-box-relay.service`, and the tunnels' ports on the box's loopback its only way out -- and, where its entry reads
BuildBuddy directly (the presence rule's last tier), its `remote` relay to `remote.buildbuddy.io:443` alone, the
container's own name for that host its loopback (`gpu.BUILDBUDDY_HOSTS`), TLS end to end; a Modal sandbox names
BuildBuddy at its addresses in its own hosts file, no resolver asked; its entrypoint's settings,
`gpu.worker_files`, written at each start: its provider's `sandbox`, every GPU, its slots). Its NativeLink config
(`gpu.worker_config`) is written from the router's contract (`router.providers`,
`router.worker_properties`: each platform's properties with the routing ones, a resource's capacity the most any of its
platforms asks, so a shared platform's `gpu_slots=1` runs four correctness actions at once and an exclusive one's
`=4` runs alone). It dials its provider's server on the router (`worker_port`) through the tunnels the front door
opens (`gpu.tunnel_argv`: ssh `-R <port>:127.0.0.1:<worker_port>`, so the box needs no port but ssh) for the worker API
and the tiers of this machine its entry reads as its CAS, the router's AC as its AC. The tunnels are `gpu.TUNNELS` ssh connections, each one TCP flow (one sshd drops at once, as its MaxStartups drops
connections that arrive together, is opened again, `gpu.TUNNEL_TRIES` times in all), the
worker's stores dialing all of them (`gpu.tunnel_ports`): one flow carried ~10 MB/s at Modal's 77 ms whatever the
cipher, sixteen ~18 MB/s, and the line ~50 MB/s to a near edge (2026-11-29). The CAS it executes from lives on the box -- a filesystem store over the tiers its entry
reads ([the reach table](router.md#the-reach-table)), seeded by the prepared image -- so a blob it already holds never crosses the
home link; what it lacks it reads from the tiers it reads, nearest first, and its outputs it writes to the tiers it
writes, its action results to the router. A step's longest run there is the box's lifetime (the
worker's `max_action_timeout_s`, its start's `minutes`), each step's own timeout enforced within it: a test's by the
worker, a device action's `action_timeout_s` by the entrypoint (`boxes.STEP_TIMEOUT`: the worker hands it the property
and its side channel, so a step past it ends as the worker's timeout), and every step's run ends before the box's end
(`boxes.DEADLINE`: the step's timeout or the box's end less 90 s, whichever comes first; [placement](placement.md#placement)). A box up (`gpu.up`: started by this machine and
its tunnel open) is a warm worker to the router's placement. Under a router of boxes alone (no BuildBuddy entry, so no default route) the workspace rc
keeps every action of Bazel's host platform here (`platforms.HOST_RESOLVED`'s
`--allowed_strategies_by_exec_platform=@@platforms//host:host=linux-sandbox,local`; Bazel's alias of the host platform
names no resolved platform, and Bazel 9.3.1 names the module's repository `platforms` in every workspace). This
machine's own platform's line is the local sandbox's (`linux-sandbox`, [above](gpu-routing.md#the-local-sandbox)), by the injected
repository's canonical name, and it binds only the tests routed to `local`: Bazel 9.3.1 filters a test's spawn by its
`test` exec group's platform -- a line for the host platform moved a local test's build actions and not its test, and one
for `local` left a test routed to a pool's platform where it was (2026-11-29). A line naming `@host_platforms//:local`,
an apparent name, matches no platform (Modal's trial of 2026-11-29 ran its remote tiers here beside one, for a cause
not yet placed).

**The prepared image** (`gpu.prepare_script`, `bazel --gpu prepare` on a running box, saved by `bazel --gpu image
FAMILY`): the provider's GPU image (its driver), the container runtime and its GPU support
(`container.Docker.install_shell`), the pinned devbox_base, THE WORKER IMAGE (the base and the worker layer, written
under `/var/lib/fsla-box-layer` -- its releases fetched on the box by their pins -- and built there, its tag in
`/etc/fsla-box/worker-image`: [the one worker](worker.md#the-one-worker)), the pinned NativeLink (installed by its release archive's digest,
`gpu.NATIVELINK_MARK`: every fork release prints the same `--version`), the worker's and its relays' units, the box's own idle guard
(`fsla-box-idle.service`, below), and what its platforms
grant: the driver's counters open to every user at boot (`gpu_counters`, `NVreg_RestrictProfilingToAdminUsers=0`) and
the clock lock (`gpu_clock_lock`) of the host agent, which runs on every box as a system service
(`/usr/local/sbin/fsla-host-agent`, `fsla-host-agent.service`, root: the quiet lock every action holds, and the clock lock
at the card's default level where its platforms grant `gpu_clock_lock`, its clock backend none else; [the host
agent](../machine/host-agent.md#the-host-agent); a Modal sandbox runs the agent's file from its setup, its clock backend none), whose offer the
box's start reads and records, so the router places a step that locks the clock there exactly when it offers it. Nothing locks the clock at
boot: a box an earlier recipe prepared has its boot guard (`fsla-box-clock.service`) and its sudoers rule for the clock
(`/etc/sudoers.d/fsla-box-clock`) removed and its clock reset. No action gets another
privilege: the worker's container holds no capability, and Bazel's linux-sandbox in it gets its user namespaces from two
profiles (`fsla_devtools.graph.box_sandbox`), never `seccomp=` or `apparmor=unconfined`: a seccomp
profile (`/etc/fsla-box/seccomp.json`: docker's default, moby/profiles `box_seccomp_default.json`, with exactly `clone`,
`mount`, `pivot_root`, `sethostname`, `setdomainname` and `umount2` allowed, each one linux-sandbox fails without) and, on a host with AppArmor, a profile `fsla-box-action` (docker's own with `userns,` and the mounts allowed)
that lifts `kernel.apparmor_restrict_unprivileged_userns` for that container alone, the host's sysctl left at 1. The
sandbox also mounts a fresh proc, which the kernel allows in a user namespace only while the container's proc is fully
visible, so docker's masks over /proc and /sys move into that profile: `systempaths=unconfined` drops the masking mounts
and `fsla-box-action` denies every masked path and every write under a read-only one (docker's own lists), in the
container and in each sandbox in it. The recipe writes the host's options (`/etc/fsla-box/security-opts`; a host
without AppArmor keeps docker's masks) and the worker container's run reads them.
`python -m fsla_devtools.graph.box_sandbox prove BAZEL` is the desk's proof under docker (needs no AppArmor, which
WSL lacks). A box holds the digest of the recipe that prepared it (`/etc/fsla-box/recipe`). THE BOX IMAGE IS A CACHED BUILD
OUTPUT (amendment 8): a start whose box booted from an image of another recipe prepares it itself (`gpu.refreshed`: the
recipe over ssh), saves its disk as the family's newest image, named by the recipe's digest
(`box_nebius.IMAGE_LABEL`), deletes the family's images but its last two (`box_nebius.prune_images`, `KEEP_IMAGES`) and
resumes the box from its own disk, prepared -- so the next start boots prepared; where the recipe fails there the start
stops before its worker, naming `bazel --gpu prepare`. An image saved after warm runs holds the box's CAS, so a box booted from it reads its environment from its
own disk.

<a id="the-warm-up"></a>**The warm-up** (`fsla_devtools.graph.warmup`, Blake, 2026-11-29: a provider warms its own cache at start). The
extracted packages a step reads -- the lock's wheels, the CUDA toolkit, the host toolchain -- are gigabytes the
provider can fetch from their origins itself, so they never cross the home link. The front door records each workspace's pinned archives (`warmup.record`, in `machine.build_cache`'s `warm/`, rewritten when
its locks change): the lock's wheels (each `pip.parse`'s requirements lock, its digests matched to URLs by the pip
facts in MODULE.bazel.lock, the most specific wheel for CPython at the parse's `python_version` on linux x86_64, as
rules_python selects it) and the archives of the fsla-devtools pins the MODULE.bazel names (the CUDA toolkit's
components by its redistributable manifest, the host toolchain's RPMs, a pinned release). A cold start (the provider
makes or resumes the box) warms the archives of every workspace recorded within `warmup.WARM_DAYS` before the worker
starts (`gpu.warm`; a start that stopped at an image this recipe has not prepared owes it to the start after
`bazel --gpu prepare`): `warm_store.py` (standard library only, `rpm_root.py` beside it) runs on the provider, fetches each
archive by its URLs, checks its digest, unpacks it and stores every file as a blob of the provider's own store that
outlives a box, at NativeLink's layout (`d2/<sha256>-<size>-0`, which the store loads at its start) -- a box's worker
CAS on its disk; Modal's Volume, from a sandbox of cores alone with its network open (the GPU sandbox's is cut) before
the GPU sandbox mounts it, none made when the Volume's markers name every archive. It is idempotent (an archive whose
marker is there and whose blobs the store holds is not fetched; a held blob is never written again), bounded (no
archive is fetched once the store holds its bound: the box's `gpu.BOX_CAS_GB`, the Volume's `cache_max_gb`, whose sweep
drops the marker of an archive it evicted a blob of) and never fails a start (a failed archive comes over the link as
before). Its window is the start's `warm` (`began`, `ended`, what it fetched and stored), taken out of the cold start's
wait and billed start (`gpu.cold_start`'s `warm_secs`), so the idle hold never learns it; Modal's warm-up sandbox is
booked as its own session. A Modal start also bakes an image (`box_modal.Modal.warm`, `bake_store.py`): the warm-up's
sandbox copies the archives' blobs and their executable variants onto its own disk and its filesystem snapshot is the image
the GPU sandbox starts from (kept per `warmup.bake_key`, the archives' digests with the thin image's spec; a dropped image
starts the sandbox from the thin one), so a cold sandbox's executable inputs are hardlinks, not copies. What no lock names crosses the link as before: the workspace's own files and what it
builds, and rules_python's interpreter (its URL is in rules_python's source). Measured on the desk with a stand-in
box's worker (fsla-scratch `workflows/c7074ef4/provider-warmup-progress.md`, 2026-11-29): a cold start of fsla's
sm_90a tiers read 6,563 MB from the router with an empty store and 115 MB after the warm-up (111 archives, 3,391 MB
from their origins, 6,685 MB stored): the interpreter ~83 MB, fsla's own files ~28 MB.

**No page-cache read** (T404, in place of T390's): the cold first action's staging is the box's disk, not its page
cache -- every input of a Bazel action is executable, so the worker writes each its own 0555 copy, and the copies and
its directory cache are wiped at each worker start; on the 100 GiB network SSD (~60 MB/s read and write combined,
measured on a resume, fsla-scratch `workflows/c7074ef4/T404-climb.md`) the 5.7 GB environment's read and write are
~190 s, and a read of the whole CAS beside it (T390's, 16.7 GB) only shared that ceiling, for minutes after the resume.

**Modal** (`fsla_devtools.graph.box_modal`; `samples/dev-config/modal/readers/router.json`; measured 2026-11-29 in
fsla-scratch `workflows/c7074ef4/modal-provider-progress.md`). Its calls go through Modal's own client, run by that
client's interpreter (`box_modal_sdk`), which reads its token from its own config. A box is a Modal Sandbox:
- **the thin image**: the pinned devbox_base by its digest, openssh-server added without upgrading any of its
  packages, the pinned NativeLink; it changes only with those pins. The action's entrypoint, the worker's launcher,
  the idle watcher and the session's end go in over ssh at start (`box_modal.setup_script`), never as an image layer.
  An action runs in the sandbox itself (the pinned devbox_base with the GPU), its outbound network cut but for the
  loopback, as on a box; the worker reaches the router through the same tunnel, sshd on Modal's TCP tunnel;
- **the CAS the worker executes from**, its entry's reach: the sandbox's disk, its own tier `volume` (a filesystem
  store on a Modal Volume, v2: it outlives every sandbox, so a blob crosses the home link once), then the tiers of this
  machine and BuildBuddy it reads. Outputs go to the tiers it writes, results to the router. Two sandboxes may share the Volume: its names are digests, so its last-write-wins is
  harmless, and a sandbox sees only its mount's snapshot;
- **the Volume's bound** (`cache_max_gb`, 200; Modal bills a Volume above 1 TiB): at each session's end the sandbox
  stops its worker, records the last use of every Volume blob its disk holds (its mtime), evicts the least recently
  used until the Volume's CAS is under the cap, and syncs. No in-flight read loses a blob: the worker is stopped
  first, and another sandbox sees no delete until a reload, which Modal refuses while a file is open;
- **its end**: Modal ends it at the start's cap (`minutes`); it ends itself after the idle hold with no action
  (the idle hold, below: its cold starts' median, 60 s until it has one); it is never stopped (`bazel --gpu destroy` ends it); `gpu` `"none"` makes a sandbox of cores alone, which fills the Volume
  at a GPU's fraction of the price;
- **the money**: every running minute at Modal's own rates (`Workspace.billing.rates`; the settings' `gpu_dph`,
  `cpu_dph` a core, `mem_dph` a GiB where they do not answer), in actual dollars ([the budget](#budget)), refused past the book's ceiling, a start's `run_usd` or the calendar month's `month_usd`.

| setting | what it is |
|---|---|
| `key_file` | Modal's token file (its client's config; checked by existence and mode, never read) |
| `book` or `ceiling`, `log`, `ssh_key` | the spend book (its path, or the ceiling of the default one), the call log, the key root in the sandbox takes |
| `idle_secs`, `idle_max_secs` | the idle hold in place of its cold starts' median, its most (600 s) |
| `app`, `volume`, `cache_max_gb` | the Modal app the sandboxes belong to (`fsla-box`), the Volume (`fsla-box-cas`), its bound |
| `gpu`, `cpu`, `memory_gib` | the sandbox's shape (`H100!`, 4, 32) |
| `gpu_dph`, `cpu_dph`, `mem_dph` | the fallback rates ($3.95, $0.1419, $0.024 an hour), counted only where Modal's own rates do not answer |
| `minutes`, `run_usd`, `month_usd` | a start's cap (15, the trial cap; Modal's sandbox maximum is 24 hours, `box_modal.MAX_MINUTES`, a longer cap refused), its own dollar cap ($2), the month's ($30) |
| `credits_usd` | the plan's monthly credits ($30): a step is priced at 0 while what is left of them this month covers its worst case, at the list price after ([placement](placement.md#placement)) |
| `python` | the interpreter of Modal's own client |

**The spend book** (`boxes.Book`, `boxes.book`): each provider entry's `book` path (an explicit one, such as a book in
a scratch checkout, keeps working), or by default `books/<kind>.json` in the dev config's directory, made on first use
with the entry's `ceiling` -- a start with no book and no ceiling is refused. Every read-modify-write holds the book's own
file lock (`.<book>.lock`), so two worktrees booking at once lose no session, and its new text is synced, renamed over
it and its directory synced. When `bazel --gpu destroy` books a session, the book is committed in the git checkout that
holds it, found from the book's own absolute path (never the command's directory or a `GIT_*` variable: a booking made
by a command running in another repository's worktree commits nowhere else; T344), that file alone, and pushed where
that commit is the branch's only one ahead of its upstream; a book in no checkout is left as it is (`Book.publish`). Shown both ways in `samples/dev-config/modal/readers/router.json` (Modal by its
ceiling, the box by its path).

<a id="budget"></a>**The budget counts actual dollars** (Blake, 2026-12-02: "The budget should be actual dollars"). The book's
ceiling, its spent, the month's spend, a start's worst case and `bazel --gpu status` are all in dollars the provider
actually charges, never minutes booked at a cap price (which ran about three times the bill). Where each figure comes from:
- **a session when it ends** is its running minutes at the provider's real price of a running hour -- Nebius's spot price
  of the platform (`billing v1alpha1 spot-price list`) under the policy's cap, plus the boot disk's hour for every minute
  the box existed; Modal's own rates (`Workspace.billing.rates`) -- as `price` reads it at that moment, and the session
  records `price_dph`, `price_source` and `priced: "price"`, with `capped`, the same minutes at the cap prices, beside it. A
  price that cannot be read counts the cap, never less, and the session has no `priced` (said by `status`).
- **a session once a bill covers it** counts the bill: `bazel --gpu reconcile` (at most a day apart) reads the provider's
  bill (Nebius's FOCUS billing export; Modal's hourly cost report), gives each of its parts to the session it names (by VM)
  or the one session its interval overlaps, and sets that session's `dollars` to its billed dollars, `priced: "billed"`,
  `capped` keeping the figure it was booked at; a session no part names, or that several share, stays as it was. The
  `billed` record keeps the bill's total as of its date and its months (`by_month`).
- **spent** is the bill's total as of its date plus every session since; **the month** is the bill's own month (by its
  parts) plus the month's sessions since, else the month's sessions; **the ceiling** refuses a start whose worst case --
  the start's cap minutes (a start on demand's: its cold start, the step and the hold) at the real price -- passes the spend.
- **the session still running** counts its minutes so far at the real price (`bazel --gpu status`, the idle hold's bound),
  though it is booked only when it ends.
The price a start's worst case counts is read at the start; a spot price that rises under the policy's cap during a long
session is caught by the bill, which replaces the session's figure at the next reconcile.

**The idle hold** (Blake, 2026-11-29: a box holds idle about its measured cold start, and as that start comes down the
hold comes down too). A start is COLD exactly when the provider's `start` or `resume` runs (a live worker reused, a
tunnel reopened, records nothing), and its cold start is the time from the start's request to its first action
beginning its command: its boot, its worker registered, then the time that action's inputs took to stage (the age of
its directory when the action's entrypoint began, marked on the box under `/run/fsla-box`) -- never the action's own
run, nor the wait for work after a start by hand. Each is labelled by its kind, which the provider's `start` and
`resume` return (`Box.start_kind`, `boxes.START_KINDS`: a Nebius box `from_image`, `fresh` where this recipe had not
prepared its image, `resume_stopped`; a Modal `sandbox`, with whether its Volume held the cache, `volume_warm`), and by
the digest of the locks of the workspace it ran in (`gpu.environment_digest`): one whose digest differs from its
provider's previous one is `new_environment` and never counted. Each sample holds four times -- `asked` (the start's
request), `billing_begins` (when its provider began billing it, as the provider declares: a Nebius VM's RUNNING, a
Modal sandbox created), `worker_ready` (its worker registered) and `first_step` -- its wait (`secs`, asked to first
step: the time value's, [placement](placement.md#placement)) and its billed start (`billed_secs`, billing's start to first step:
the money's); a sample from before the split is its wait. The minder (`gpu.mind`, armed by every start, logged
beside the box's state) records it in the box's state, and its session's record in the book carries it
(`cold_starts`), with the time the box was held idle (`idle_minutes`, booked as running time). The hold is the median
of the last five cold starts of the kind it avoids (the provider's `avoids`: a Nebius box's is a resume, since an idle
one is stopped; Modal's a sandbox on the warm Volume), its provider's declared cold start until three exist
(`cold_start_secs`: Modal 60 s, from T416's measured 94 s on the thin image less its 60 s of staging, plus the 10.5 s of linking from the baked image; a Nebius box
320 s, a resume's 75 s and a first run's 245 s over a warm one), clamped to [30 s, `idle_max_secs`, 600 by default];
the entry's `idle_secs` replaces it; and no hold passes what is left of the box's lifetime (its start's `minutes`) or
of the money (the book's ceiling and a start's own cap, less the session so far, at the provider's price of a running
second: `gpu.hold_bound`). The minder stops a box that does not end itself -- its disk kept -- once no action is in
flight and none began for the hold -- a step the router placed on the box and that has not begun there yet (its inputs'
survey, its scheduler's queue) is in flight, for `boxlog.PLACED_SECS` after its place (T404: a box stopped 25 s after a
step was placed on it sent the step to a second, new box and a cold staging); a Modal sandbox is given its hold at its start and ends itself at it.
**What the placer prices a start at** (T427; T414 found it placing a new VM at 261 s on a mixed median, then the start took 535 s,
245 s of it re-preparing the image a pin had changed). Each start is priced from the samples of its own kind alone
(`placement.start_medians`): a resume of a stopped box (`resume_stopped`), a create from the image (`from_image`), and a
create or resume that REBUILDS the image (a sample the start labelled `rebuilt`: `gpu.refreshed` re-prepared and saved
it), each the median of its last five and the provider's declared start until three exist. Every sample carries the
NativeLink release the worker ran (`pin`, `gpu.worker_pin`: the first 12 of the pinned asset's digest), and a sample
under another release, or from before the label, is DROPPED, not decayed: the staging it timed (220 s of copies under
fsla.10, hardlinks under fsla.11) is not the staging after, so no fraction of it is right, and the kind waits for three of
its own. The rebuild is priced where the placer's choice would trigger it (`gpu.rebuild_owed`): the recipe now
(`recipe_digest_of` the platforms' grants) is not the one recorded for what the start boots -- a stopped box's own
(`state["recipe"]`, set where a start or `prepare` prepared it), else the newest saved image's (`gpu.note_image`, written
where an image is saved) -- and a start with no rebuild sample of its own is priced at the plain start's plus
`placement.IMAGE_REBUILD_SECS` (245 s, T414). Unknown is not priced. The idle hold above is unchanged.

<a id="a-commands-idle-hold"></a>A COMMAND MAY NAME ITS OWN HOLD: the front door's `--gpu_idle_hold=<minutes>` (0: none) reaches
the router as a header of each of the command's actions, and a box those steps ran on is held that long after its last
one in place of the default, then ended by the router; no recipe starts or destroys a box by hand.

**The box's own idle guard** (`boxes.IDLE_GUARD`, `fsla-box-idle`: a unit of the prepared image from every boot, and
the sandbox's watcher): the minder and the watchdog run on this machine, and a desk asleep, rebooted or shut down runs
neither, so the box ends itself once no action is in flight and none began for its idle hold plus two minutes
(`boxes.IDLE_MARGIN_SECS`) -- a box powers itself off (stopped, its disk kept; the next start resumes it), a sandbox
ends its session and stops -- the hold written to the box at its start and at each change (`/etc/fsla-box/idle-hold`);
a hold absent or not a number ends nothing, and the box's own `shutdown -h` at its start's cap is its absolute end.
Proven on real boxes (2026-11-29, fsla-scratch `workflows/c7074ef4/gpu-night-progress.md`): a Nebius H100 cut off from
the desk mid-session (its minder and tunnels killed) powered itself off at its hold of 320 s and the margin after its
last action, the guest's own power-off and the provider's STOPPING then 4 minutes more; a Modal sandbox ended itself
at its hold of 60 s and the margin. `bazel --gpu prepare` starts the guard on the box it prepares, not only from its
next boot. Modal offers
no `gpu_clock_lock` (`withholds`): a Modal entry serving a platform that grants it is refused.

**The lifetime** (`fsla_devtools.graph.gpu`, one box a provider entry, the router's first unless `--provider KIND`
names one; the router's placement starts a box on demand, `start --for-secs`):

```bash
bazel --gpu [--provider KIND] start [--command ID] [--pid N] [--idle-hold S] [--minutes N] [--for-secs S]   # rent (or resume) the box, reach it, open the tunnel, start its worker
bazel --gpu boxes [--json]        # the boxes the router's log says are up, their state and idle time
bazel --gpu status                # the box by its provider's two reads, the tunnel, the worker, the book
bazel --gpu prepare               # run the prepared image's recipe on the running box
bazel --gpu image FAMILY          # stop the box and save its disk as an image of FAMILY
bazel --gpu stop                  # close the tunnel, stop the box (its disk kept); `start` resumes it
bazel --gpu destroy               # end its session, close the tunnel, destroy the box and its disk, book it
bazel --gpu ssh COMMAND           # a command on the box as root
bazel --gpu mind                  # (armed by start) record the cold start, stop the box after its idle hold
bazel --gpu price                 # the provider's price: its source of truth's, else its estimate
bazel --gpu reconcile             # the book against the provider's billed total, where its API gives one
```

A start is refused when the book plus its worst case passes the ceiling, or a provider's own caps (`limits`): a start
by hand's is the cap's minutes at the cap price; a start on demand's (`--for-secs`, one step's timeout) its cold start,
the step and the idle hold after it (`gpu.worst_minutes`), never past the cap. <a id="no-task-owns-a-box"></a>NO TASK OR AGENT OWNS A BOX (Blake,
2026-12-01: the router knows Bazel, not our tasks; boxes are the router's resource, shared as it decides): a box is named
for its provider, its start time and the id of the command that started it (`fsla-box-<provider>-<time>-<command>`;
`hand` for a start by hand, `--command ID --pid N` as the placer passes them; `router` where the step carried no
command id), and the router's log is its record. The
front door sends each build, test and run command's id and process to the router (`x-fsla-command`, `x-fsla-pid`
headers); it prints on the command's own output each box started on demand for its steps (provider, the step, what sent
it there: `gpu_counters`, `gpu_clock_lock`, ... else a GPU, and the box's name), reading the placer's `start` records by
the command's id. THE BOX LOG is `placements.jsonl` in the router's state directory (graph/boxlog.py), the
placer's own log extended rather than a SQLite beside it: each process that rents a box (the start, its minder, a stop)
appends one whole line with one `O_APPEND` write, which needs no lock, and the front door already tails it. It holds each
action placed (`place`: step digest, `program` its mnemonic, `needs`, the `box` provider and `chosen` executor, the
`command` and `pid` that asked, the time, the idle hold it asked; `done` ends it) and each box's lifecycle (`box` lines:
`start`, `ready`, `idle` since and its hold, `busy`, `hold`, `stop`, `end` with the session's minutes and dollars).
`bazel --gpu boxes [--json]` prints the boxes the log says are up now, each with its state (`starting`, `busy`, `idle`,
`stopped`) and idle time, and flags one idle past its hold (its minder gone: its hold, the guard's 120 s margin, the guard's
30 s poll and the minder's 15 s, `boxlog.SLACK_SECS`); the machine's box watch reads it.
<a id="the-router-polls"></a>THE ROUTER POLLS ITS PROVIDERS (Blake, 2026-12-01; `graph/boxpoll.py`): its supervisor reads each provider's listing every
60 s (one API call, no money; the minute a box can run unlogged is under the 195 s at which a box is called abandoned) and
reconciles the log with it: a box the log has up that the listing lacks and the provider's own status read confirms gone
is recorded `end` (`by` `poll`; where this machine's state names it, `gpu.settle_gone` books its session, else its dollars
are the provider's rate over its minutes, `estimated`: the providers bill by the hour for the whole app or project, never
by the box); a box the provider lists that the log never knew, seen in two polls running and named by no state of this
machine, is recorded as a `start` with `found` and flagged by `bazel --gpu boxes`. A listing that did not answer is skipped,
never read as empty.
A COMMAND'S OWN IDLE HOLD: `--gpu_idle_hold=<minutes>` on a build or test command (0: none) is how long a box its steps ran
on stays after its last step, carried as the `x-fsla-idle-hold` header (no part of any action's key) and logged on the
`place` line. The box keeps the longest hold any command asked within the last hour (the log's `HoldWatch`), else the default
hold, never past the box's lifetime or the money left; a hold of 0 is 30 s (`ZERO_HOLD_SECS`: the settle between
a command's steps) and waits for an action that began after the ask. The minder (and a Modal sandbox, given its hold at
its start by `--idle-hold`) ends the box itself, so no recipe starts or destroys one by hand.
The provider's watchdog deletes the box
at the cap, and the box holds its own `shutdown -h` at the same cap. The state (`gpu/<kind>.json` in the router's state
directory, `gpu.state_path`) names each provider's box, so
a second start takes the same box, never a second one; a box its own guard stopped is resumed. A BOX IS ITS ROUTER'S
(T52): the router's state directory is what makes a router one (its lock, its state, its placer, its desk), so a session's
private router (a dev config and build cache of its own) and the machine's never see each other's boxes, and neither
refuses the other's starts; a box recorded where an older devtools kept the state (`machine.build_cache`'s `gpu/`,
`gpu.legacy_path`) refuses a start of its kind until that box is ended and its file removed.

### <a id="preemption"></a>Preemption

A SPOT PREEMPTION IS NORMAL, NOT A FAULT (Blake, 2026-12-02: "Spot boxes stay, made resumable"; T373). A preemption is told from a
fault by the provider's own record: the box ran (STARTING or RUNNING read) and reads STOPPED by two reads with no stop of ours, or the
provider's CLI says it preempted the start (Nebius's `instance was preempted`, exit 62). Any other STOPPED, an ERROR, or a refusal that
is no capacity is a fault. A start that meets a preemption (`boxes.Preempted`) keeps the box's state `stopped` (its disk kept, no
destroy), holds no hold, and retries at once, up to `gpu.PREEMPT_RETRIES` times: it resumes the box, or, where the resume is refused for
capacity, starts a new box and ends the old one. A start still preempted past its retries exits `boxes.PREEMPTED_EXIT` (75), and the
placer records no fault for it (the provider stays healthy; the step's retry places a start again); the `FAULT_SECS` hold (600 s) stays
for real faults. No preemption rate is priced into the router's cost.

## Why

Blake (2026-12-01): "Why do we have to manually kill the box, why can't we like tell the router the box timeout or
something and override the default per command".

THE UPLOAD PATH (T379, T393, 2026-12-02: outputs a GPU action uploaded failed, `KeepAliveTimedOut` in the worker's
`GrpcStore::write`, the router's bytestream write ending "broken pipe"): a worker's output crosses its relays and one ssh
tunnel's TCP flow into the router's worker-API server. T393's box run measured that flow at 0.30-0.36 MB/s at a 175 ms
round trip, the WAN flow's own limit (~60 KB in flight) whatever the HTTP/2 window; T379's 8 MiB stream and 32 MiB
connection windows only let the worker queue ~7 MB in the relays and ssh buffers ahead of its own ping, which then waited
~20 s, the worker's client timeout, and a healthy upload died while the router answered in under 0.25 s. So the server's
windows are 2 MiB a stream and 2 MiB a connection, the queue a ping waits behind (`router.ping_wait_secs`, 7 s at the
measured rate), with pings of 15 s and a 120 s timeout (`router.upload_listener`); the worker's own client pings every
30 s with a 60 s timeout on each endpoint (`gpu.WORKER_PING_SECS`, `gpu.WORKER_PING_TIMEOUT_SECS`); the tunnels' ssh has
a two-minute `ServerAlive` budget (`gpu.TUNNEL_OPTIONS`). A blob is one stream of one flow, counted at `router.UPLOAD_MB_S`
= 2.5 MB/s (0.3 MB/s under CUBIC, T393; the box sends with BBR and fq, `gpu.net_step`, T396): the largest output an action uploads in its time is `router.largest_upload_mb` (600 s, the worker's upload
limit: 1500 MB).

### <a id="stopped-lifetime"></a>The scaler's down

A box's lifetime is the router's alone (Blake, 2026-12-03, T415). Scale-up is T401's (`max_boxes`: another box where steps
wait on a busy one longer than a box starts). Scale-down has no timer: when a box's idle hold ends (the minder's check) it is DESTROYED if it is an extra box -- another box of its provider's entry holding a state was USED MORE RECENTLY (`gpu.is_extra`, T427,
Blake 2026-12-03: `gpu.last_used`, the box's last action's begin as the minder records it, a running box in use now, a tie to
the newer-created box, so the box holding the freshest copies of the staged inputs is the one kept) -- and STOPPED if it is the provider's most recently used. The provider's last
box is therefore never destroyed for being idle: it stops (a running box lives to its lifetime, `minutes`, 12 hours, and is retired as ever), and the next demand resumes it or creates from the image. A box already stopped and extra (a spare left by a
burst) is destroyed by the same rule at the router's next poll (`boxpoll.expired`, every 60 s). The provider's last box,
once STOPPED longer than `stopped_keep_secs` (21600 s, 6 hours), is ended too, by the same destroy; a running box is never
ended by it and lives to its lifetime cap. The number: a stopped Nebius VM bills its 100 GiB disk, $0.02 an hour; a new VM
in place of a resume costs about 3 minutes of a running hour ($2.50 at the cap) for its create-to-worker time and its cold
first action, about $0.12 and the wait, so the disk costs as much as one create's extra after 6 hours. Stopped since its
`stop` event in the box log, else (its guard powered it off; an image saved from it) since the poll first saw it so. The poll's destroy is `gpu.destroy` with
`expired`: under the box's lock, only while two reads of the provider still say STOPPED (a start that resumed it meanwhile
wins); it books the session (`destroyed_for`), writes the `end` (`by` `stopped_expiry`), and leaves the box's image, a
family's resource of its own, untouched. A box no state names is never destroyed. `bazel --gpu boxes` shows how long a
stopped box has been stopped.
