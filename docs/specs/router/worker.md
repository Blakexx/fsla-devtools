---
id: router/worker
spec: One image and one long-lived hardened container a worker run every action on every provider, each action holding the locks its declared needs name.
applies-to:
  - "fsla_devtools/graph/worker.py"
  - "fsla_devtools/graph/worker_program.py"
  - "fsla_devtools/graph/container.py"
---
## What

### <a id="the-one-worker"></a>The one worker

ONE SHAPE ON EVERY PROVIDER (Blake, 2026-11-29; `fsla_devtools.graph.worker`): ONE IMAGE -- the pinned action
environment (`pins/devbox_base_pin.json`, by its digest) and a thin layer in its own folder, `/opt/fsla-worker`: the
pinned NativeLink, the pinned Bazel's linux-sandbox (`pins/linux_sandbox_pin.json`, the release binary's own member by
its digest), the host agent's file, the worker's launcher (`fsla-worker`, `fsla_devtools.graph.worker_program`) and
every action's entrypoint (`fsla-action`, with `fsla-group` and `fsla-deadline`) -- and ONE LONG-LIVED CONTAINER A
WORKER: the desk's one worker, all its cores, one memory part and every card ([the desk's worker](router.md#the-desk-worker)), a box's
([GPU boxes](gpu-boxes.md#gpu-boxes): a systemd unit runs its container), Modal's sandbox (the sandbox is the container; the layer
written in at setup, its releases in the sandbox's image). An action's key names the action environment's digest alone
(its `container-image` property): the layer is the worker's, never the action's. The image is built where it is not
(`worker.ensure_image`, `fsla-worker:<the layer's digest>`, the digest the base's, the releases' pins' and the files'),
through THE CONTAINER RUNTIME (`fsla_devtools.graph.container`; `router.container_runtime`, `"docker"`, its one
implementation; nothing else names a runtime's commands).

THE CONTAINER IS ALWAYS HARDENED (amendment 2): its root filesystem read-only (a tmpfs at `/tmp` and `/run`), no
network but its loopback -- the router is its only way out, through RELAYS: a folder of unix sockets mounted from the
machine, one a port it dials (the router's worker API and CAS, a box's tunnels) or serves (its own disk, its health),
carried by `fsla-worker run` in the container and `fsla-worker host` beside it -- its own resource limit, the seccomp
profile that lets linux-sandbox make its namespaces (`fsla_devtools.graph.box_sandbox`, no capability added), and the
image's own user. EVERY ACTION (`worker.ACTION`) gets a fresh HOME and TMPDIR inside its own directory, runs in a process
group of its own, killed whole at its end, under its step's timeout and a box's end, holding EVERY LOCK ITS DECLARED
NEEDS NAME ([the machine's locks](../machine/config-and-locks.md#the-dev-config-and-the-machines-locks): the quiet lock, shared or under `host_quiet`
exclusive; on a GPU worker its card's GPU lock -- on the desk's worker, which holds every card, a GPU action's card
is one that serves its needs, the first whose lock grants it, and it runs pinned to that card while an action needing
no GPU holds and sees none; the clock lock under `gpu_clock_lock`; first of all, on a desk worker,
its memory need -- its `EstimatedMemory`, else its slot's share -- of the worker's one part of the machine's memory budget
(its container's limit, [the build's limit](../../guides/build-limit.md#the-builds-limit)), held from the host agent
(`memory_lock`) so a step that does not fit beside the others waits for them; a need it can never grant -- more memory
than the worker's whole part among them -- refused at once, a routing bug) -- on the desk, a box and Modal alike, the agent's directory mounted at its own path -- inside
linux-sandbox with EXACTLY THE
FEATURES ITS PROVIDER'S ENTRY NAMES (amendment 6, `sandbox`): `filesystem`, linux-sandbox's mount namespace (the
action's directory, which holds its declared inputs, the image's `/bin`, `/usr`, `/lib`, `/lib64` and user database,
the agent's directory, a GPU worker's device nodes; nothing else of the container), and `network`, its own network
namespace; `[]`, the hardened container alone. The desk and a box run both; Modal `[]` -- under its gVisor runtime
neither holds (T166's live proof, 2026-11-29: an action wrote `/usr`, linux-sandbox's read-only binds not holding and the
sandbox's root not read-only; T52's check: its own network namespace mounts a sysfs gVisor refuses), so its actions run
in the hardened sandbox alone, its firewall holding it to the router and BuildBuddy. A provider's entry names only the
features its actions hold (`sandbox_holds`; an entry naming another is refused): a declared feature is a guarantee. Measured on the desk (2026-11-29, WSL, Docker Desktop): an action
under linux-sandbox in a warm worker container starts in 9-19 ms, against 0.45-0.7 s for a container an action.

**The desk worker's work directory is emptied when the worker starts** (T324; `worker_program.clear_work`, before NativeLink
runs): a folder a killed or crashed action left is never collected otherwise, and piled up. Its store is bounded by
`router.router.desk.work_gb` and evicts least recently used first ([where the caches live](../machine/disk.md#the-cache-tiers)).

### <a id="the-directory-cache"></a>The directory cache

**Every worker caches its input directories** (T157; `worker.directory_cache`, `directory_cache` in
each worker's NativeLink config, desk and providers alike): an input made of directories -- the venv -- is laid out once
per REAPI `Directory` digest under `<state>/directory_cache` (the work directory's sibling: one filesystem) and hardlinked
into each action's directory, its CAS files not looked up, fetched and linked one by one each action;
`experimental_subtree_caching` keys every subdirectory by its own digest, so a changed input leaves the venv's subtrees
reused. Bounded by size, least recently used evicted first, at most `DIRECTORY_CACHE_ENTRIES` entries: half the worker's
CAS bound, the desk's `work_gb // 2` (at least 1 GiB) and a box's `BOX_CAS_GB // 2` (20 GiB). A cached file is a hardlink
of the CAS file, so the bound is the most it pins beyond the CAS's own (an entry in use is pinned past it until its action
ends). The cache is rebuilt at a worker's start (NativeLink sweeps it), so a resumed box's first action does not gain from
it. Not `experimental_readonly_input_mounts` (it needs NativeLink's own mount namespaces; each action's are linux-sandbox's).

## Why

No why is stated beyond the what.
