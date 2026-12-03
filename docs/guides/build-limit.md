# <a id="the-builds-limit"></a>The build's limit

`machine.build_limit` chooses how the machine's Bazel servers are held (`fsla_devtools.graph.build_limit`); it is set, never
detected.

<a id="one-machine-memory-budget"></a>**ONE MACHINE MEMORY BUDGET** (Blake, 2026-12-02): the machine's memory less THE HEADROOM (`machine.memory_headroom_gb`:
the router and its supervisor, the host agent, the shells and agents driving the builds and the kernel; null an eighth
of the memory, at least 2 GiB) is split into THE DESK'S ONE PART and the builds
(`fsla_devtools.graph.build_limit.split`; Blake, 2026-12-02: the desk runs one worker, all its cores, one memory part,
every card offered): `router.router.desk.memory_gb` (null a third of the budget, whole 256 MiB), the desk's worker's
container, CPU and GPU actions alike, and the builds the rest; `gpu_memory_gb`, a card worker's part before the one
worker, is an older pin's and never read. Every part is a ceiling the kernel holds (the container's `--memory`, the
slice's MemoryMax), so the parts sum under the machine's memory and none can take another's: on 2026-12-02 the slice's
18.6 GiB and the containers' 11.7 + 16 GiB summed to ~46 GiB of a 23.5 GiB machine. Inside the desk's part each action
holds its MEMORY NEED -- its
`EstimatedMemory` exec property (a test's `memory_gb`: `pytest_tier`, `device_lane`, `device_routing`), else its slot's
share of the part (the part over its CPU slots and every card's GPU-lock slots) -- which the router's placer counts as it counts slots and the worker's entrypoint holds from the
host agent first (`memory_lock`): one that does not fit beside the others waits, one past the whole part is refused.

The builds' budget is sized from their part: the machine's CPUs less two, MemoryMax the builds' part and MemoryHigh a
GiB below it, the backstop above the throttle (on 2026-11-30 a cargo build of the NativeLink fork beside a dozen Bazel
servers filled the desk's memory and swap, the router's start hung in its stores' metadata scan and every build failed
for ~5 minutes). Their swap is capped too
(`front_door.build_swap_gb`, MemorySwapMax; null a third of the machine's swap), so the builds never fill it: past
MemoryHigh they are throttled, and only a build is killed, past MemoryMax with its swap full -- never the router.

- **"server"** (the default: a rented box, CI, a container -- one server building at a time). Each command's server is
  told the budget (`--local_resources` cpu, memory, and `gpu` = `agent.gpu_shared_slots`), and nothing is set up. A
  command is refused while another server on the machine is busy with one (its output base's lock held), naming
  "machine"; the override says why, `BUILD_LIMIT_OVERRIDE="<why>"`. An idle server is never a refusal (a bundle
  is built by the front door before its workspace's server starts, never from inside a build).
- **"machine"** (a desk, where several checkouts build at once). Every server runs inside one systemd user slice,
  `fsla-build.slice`, whose `MemoryHigh=`, `MemoryMax=` and `CPUQuota=` are the budget, so the sum over every server is
  the kernel's to hold: memory past MemoryHigh is throttled and reclaimed, a process is killed only past MemoryMax. Each
  server is still told the whole budget, so a lone build is the fastest one and several at once share the slice. The
  front door starts a workspace's server through `systemd-run --user --scope` in a scope of the slice of its own
  (`fsla-bazel-<key>.scope`: a shell's process cannot move itself into the user manager's tree), the server carrying
  `--experimental_cgroup_parent` naming that scope; a server it finds running elsewhere -- started before the slice, or
  by a command whose startup options differ -- it shuts down and starts again there, and says so.

  **Heavy work that is no Bazel action** runs in the slice too: `bazel --heavy [-C DIR] -- <command...>`, from any
  FSLA checkout, runs the command in `DIR` as an action runs -- the quiet lock shared, niced, in a scope of the slice
  -- so its memory is the builds' budget's. It is the route for a cargo build of the NativeLink fork, which builds outside
  Bazel: fsla's action hook (`graph_only`) names it when it refuses a bare `cargo build` or `cargo test`.

  **The router is protected**: its supervisor -- NativeLink, the placer and the desk worker's relays with it -- starts
  in a scope of `fsla-router.slice`, which with its scope and `fsla.slice` above holds the router's MemoryLow
  (`ROUTER_LOW_MB`, 1 GiB: NativeLink's resident set and its scan's dentries and inodes, measured), so a reclaim takes
  the builds' memory first and a start (after a moved pin or a crash) reads its files' metadata from memory. Measured on a spare
  port (`python3 -m fsla_devtools.graph.limit_trial start`): under a load that filled a 2.5 GB parent standing for the
  machine, the router's scan metadata (175 MB at 128,000 files) went to 7-43 MB unprotected; with MemoryLow alone it
  stayed while the load could swap and went once the swap was full (the start 17.3 s against 1.6 s warm: the kernel
  breaks a MemoryLow rather than kill); with the builds held below their part it stayed in both (the start 1.65-1.9
  s). The cap is the protection, MemoryLow the second line, and the builds' swap cap keeps the swap MemoryLow
  needs.

Every compile declares what it takes (a repository's `resource_set`), and a device test takes the server's `gpu`
resource (`resources:gpu:1`, `pytest_tier` and `device_lane`); the GPU lock holds the machine's device.

<a id="setting-machine-up"></a>**Setting "machine" up.** Once, as root (the owner's step; both are read at WSL's next start, `wsl.exe --shutdown`):

```ini
# /etc/wsl.conf
[boot]
systemd=true
```

```ini
# /etc/systemd/system/user@.service.d/delegate.conf -- systemd 249 delegates only pids and memory to a user's manager
[Service]
Delegate=cpu cpuset io memory pids
```

The router's MemoryLow holds against a reclaim across the whole machine only where the system's levels above the user
manager hold it too (this kernel protects no level whose ancestors do not), once, as root, in force at once:

```bash
sudo systemctl set-property user.slice MemoryLow=1024M
sudo systemctl set-property user-$(id -u).slice MemoryLow=1024M
sudo systemctl set-property user@$(id -u).service MemoryLow=1024M
```

Then `"build_limit": "machine"` in the dev config's `machine.json` and `bazel run //:dev_slice` in any repository: it writes
`~/.config/systemd/user/fsla-build.slice` sized from the machine, and `fsla.slice` and `fsla-router.slice` holding the
router's MemoryLow, reloads the user's manager and starts the slices (rewritten when the machine changes). The machine
check (fsla's `bazel run //:check`) holds it: the memory budget's split (each part at least its floor: the builds a
MemoryHigh of 4 GiB, a desk worker 1 GiB), systemd running, the user manager answering, the cpu and memory
controllers delegated, the slice installed and its limits in force, every live server inside its scope, the headroom
covering the router's MemoryLow, the router's slices and the system's levels holding it, and the running router inside
its slice, each failure with its fix.
