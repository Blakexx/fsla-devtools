---
id: machine/host-agent
spec: One host agent a machine serves every lock over a unix socket, a fixed list of operations.
applies-to:
  - "fsla_devtools/agent/**"
  - "fsla_devtools/services.py"
---
## What

### <a id="the-host-agent"></a>The host agent

One host agent a machine, serving every lock (Blake, 2026-11-29), owned here (`fsla_devtools.agent`; the process is
`fsla_devtools/agent/server.py`, started on demand from the machine's pinned fsla-devtools -- `fsla_devtools.services`:
the one pin, `machine.devtools`'s checkout under the build cache, for the router and the host agent
alike -- and its root-owned copy installed from that checkout): a small process offering a fixed list of operations over a unix socket in
`agent.agent_dir` (`/var/tmp/fsla-agent/agent.sock`), one JSON object a line each way -- `hello {protocol}` (the
protocol the connection speaks, the protocols the agent speaks, root or not, the machine's cards by uuid and model, its
offers), `gpu_lock {mode, card}` / `gpu_unlock {card}`, `quiet_lock {mode}` / `quiet_unlock`, `file_lock {name}` /
`file_unlock {name}`, `memory_lock {pool, mb, budget_mb}` / `memory_unlock {pool}`, `lock_clock {mhz, card}` /
`unlock_clock`, `status` (the GPU lock summed as one lock, as before,
and each card's under `cards`), `retire`. **The protocol is versioned**: the agent speaks 1 and 2 (`server.PROTOCOLS`)
and answers each hello in the client's own -- 1 to a client that names none, an older client, which refuses any other
and whose every GPU request is the whole machine's -- so an older client still works; this checkout's client names 2,
and an agent of protocol 1 is replaced like one lacking a lock (`agent.lacking`). The agent learns the machine's cards at
its start from nvidia-smi (`--query-gpu=uuid,name`; a test's `--uuid`, never under sudo); one that knows none (no
driver: CI) has the machine's one GPU lock, and a request naming a card is refused there. A new privileged operation is a new listed function, never a general shell, and
nothing a config names is run. Its file is also EVERY ACTION'S CLIENT, `fsla-host-agent hold [--memory NEED
--memory-budget MB --memory-slots N --memory-pool WORKER] [--gpu MODE [--card UUID|machine]...] --quiet shared|exclusive
[--clock default|MHZ] [--holder NAME] -- COMMAND` (never under sudo: it runs a command), the worker layer's `bin/fsla-host-agent`, by which every action's entrypoint, where no fsla_devtools is
installed, holds the locks its action's needs name ([the machine's locks](config-and-locks.md#the-dev-config-and-the-machines-locks)): a
lock another holds waits, the agent telling the waiter what it waits for and who holds it (a request's `holder`, its
`report_wait`; a clock request's `wait`, where an older client's is refused); a need the agent can never grant is
refused at once, exit `server.REFUSED`, a routing bug; the command sees the clock's level (`FSLA_GPU_CLOCK_MHZ`).
Naming several cards (the desk's one worker: the cards that serve the step), it holds the GPU lock of the first that
grants it (`gpu_lock` with `cards`, offered as `gpu_lock_any`, its reply naming the card), the command pinned to that
card (`CUDA_VISIBLE_DEVICES`) and its clock lock that card's; an agent older than it gets the first card alone, said on
stderr. That
socket is an action's one lock input: the worker's container mounts the agent's directory, and its sandbox reaches it
through the worker's door ([the one worker](../router/worker.md#the-one-worker)); `status` names each lock's holders.

**A WORKER'S MEMORY** (Blake, 2026-12-02: actions declare a memory need that the router places on and the worker
enforces): `memory_lock` holds `mb` of a pool -- the desk's worker, by its name -- of `budget_mb`, its part of the
machine's memory budget ([the build's limit](../../guides/build-limit.md#the-builds-limit)), granted in the requests'
order while it fits beside the holders: a larger request at the head holds back the smaller ones after it, so it is
never starved, and one larger than the whole budget is refused. `hold` takes it FIRST, before the GPU, the quiet lock
and the clock, so a step waiting for memory holds nothing else: its action's `EstimatedMemory` (`--memory`), else its
slot's share of the budget (`--memory-budget` over `--memory-slots`), a need past the whole budget or no size refused
at once. The memory lock is one of the locks the front door requires of the agent (`agent.NEEDED`, T299): an agent older than
the lock (it offers no `memory_lock`) is retired and replaced at the next command's start once nothing is held of it,
never killed, so no step runs without it past that command (a step run by an agent that predates it still runs without
it, said on its stderr, its container's limit the ceiling).

**Every hold is a connection's.** A holder that dies closes its connection, which releases its GPU, quiet, file and memory locks and
drops its clock hold; the last clock holder's end resets the clock at once. An agent that dies holding the clock leaves its mark
(`clock.locked` in its directory), and the next agent resets the clock before it serves.

**The clock backends**, a fixed list the agent picks at its start: `nvidia-smi` (Linux, as root: `nvidia-smi -lgc M,M`,
`nvidia-smi -rgc`, ONE A CARD: each card's SM clock is its own, `-i <uuid>` locking or resetting that card alone and
no `-i` every card, so a holder naming a card counts on that card's clock and one naming none on every card's);
`windows-task` (THE MACHINE'S ONE CLOCK: its tasks run `nvidia-smi -lgc M,M` / `-rgc` with no `-i`, every card of the
Windows host at once, so a card named is the machine's clock; WSL, whose driver refuses a lock from Linux: the elevated scheduled tasks
`gpu-lock`/`gpu-unlock` fsla's `bazel run //:clock -- --mhz N` registers, which lock at the one level the task's launcher
names, so a step asking another is refused naming the re-registration); none (the agent then offers no `lock_clock`).
The level a step asks none for is its card's default, `clock.levels` by the model nvidia-smi names (handed to the agent
as `--level`: the RTX 3080 Ti at 1665 MHz, the H100 SXM at 1980 MHz). **A platform grants `gpu_clock_lock` exactly when
its machine's agent offers `lock_clock`**: this machine's own (`local`) from the running agent's offer (never
`machine.device_grants`, which refuses it); a providers' platform keeps the grant its need set declares, and the router
places a step that locks the clock only on a box whose agent offered `lock_clock` when its start read it (`bazel --gpu
start`, its state's `agent`, [placement](../router/placement.md#placement)); a Modal sandbox's agent has no clock backend, and Modal withholds
it.

**On a box** the agent is a system service (a Modal sandbox's setup starts it), its quiet lock held by every action.
**On every machine that builds** -- a desk, CI -- the front door starts the agent on demand before every command and
holds a connection to it for the command's whole run -- the Bazel it execs inherits the descriptor -- so the agent
idles out only between commands (`agent.agent_idle_secs` with no connection). It starts as root through one sudoers rule
naming only its installed copy, `/usr/local/sbin/fsla-host-agent` (a root-owned copy of `server.py`, so no file the user
can write runs as root; under sudo it serves `/var/tmp/fsla-agent` alone, a directory root makes and refuses where another user
made it, its socket the sudo user's with mode 0600, a peer of another user refused); without the rule (CI, where no
privileged operation is offered) it runs as the user from the machine's pinned fsla-devtools (this checkout where none
is pinned), offering the GPU and quiet locks, and the clock lock where its backend needs no root (WSL's tasks). An agent an older checkout started that offers fewer locks than
this one takes (`agent.NEEDED`) or speaks an older protocol (`server.PROTOCOL`) is retired and replaced at the next command's start once nothing is held of it (the
front door says it waits while something is).

```sh
bazel --agent status   # the running agent: root or not, its offers, its holds
bazel --agent start    # start it where none answers (any bazel command does)
bazel --agent stop     # retire it, where nothing is held
bazel --agent rule     # the sudoers rule and the install, which the machine's owner runs once as root
```

The machine check's row is `fsla_devtools.agent.checks()` (a repository's `bazel run //:check`), on every machine: the
agent answers (started where none does), what it offers, whether its installed root copy is the machine's pinned agent, and
a card the agent offers the clock lock for with no default level.

**On a box** it is a system service of the prepared image (`fsla-host-agent.service`, root, never idling out:
[GPU boxes](../router/gpu-boxes.md#gpu-boxes)), where a box's platforms grant the clock lock. Its `fsla-host-agent offers` prints the running
agent's hello.

## Why

No why is stated beyond the what.
