"""THE GPU BOX, on the router (docs/specs/router/gpu-boxes.md#gpu-boxes): a box of a router's provider
(fsla_devtools.graph.boxes) whose NativeLink worker serves that provider's GPU platforms,
`bazel --gpu start|status|stop|destroy|image|prepare|ssh`.

The router serves each provider entry (`router.router`'s `{"<kind>": {settings}, "platforms": [names], "reads": [tiers],
"writes": [tiers]}`) as a simple scheduler and one server on 127.0.0.1 at `worker_port` (the router's port + 10 + the
entry's index): the worker API, the tiers of this machine the entry reads as the boxes' CAS, and the router's AC
(fsla_devtools.graph.router: `providers`, `worker_properties`, the contract this module writes the worker from; the
store chains, fsla_devtools.graph.cache_reach). The box runs NativeLink's worker (`worker_config`), which dials that
server through the tunnel the front door opens, and keeps the CAS it executes from on its own disk (seeded by the
prepared image, so the environment's gigabytes do not cross the home link again): a blob it lacks it reads from the
tiers its entry reads, nearest first, and its outputs it writes to the tiers its entry writes -- never BuildBuddy's,
which the router fills on demand -- its action results to the router's AC. Which provider's box runs a step is the
router's at dispatch (fsla_devtools.graph.placement), which starts a box on demand (`start --for-secs`, the step's
timeout); under a router of boxes alone (no default route) an action of Bazel's host platform stays on this machine
(fsla_devtools.graph.platforms.rc_lines).

A STEP'S TIME on a box: its own timeout, which the worker enforces (a test's REAPI timeout; a device action's
`action_timeout_s`, by the entrypoint: `boxes.STEP_TIMEOUT`), and at most the box's lifetime, its start's `minutes`
(the worker's `max_action_timeout_s`) -- never a constant of its own -- and never past the box's end: the placer places a
step by its expected run, so the entrypoint kills one still running at the box's end, less `boxes.END_MARGIN_SECS`, as a
timeout (`boxes.DEADLINE`, the end each start writes on the box, `boxes.END_FILE`).

THE TUNNEL is ssh from this machine, the box needing no port but ssh: `-R <worker_port>`, so the worker reaches the
router's server at 127.0.0.1 on the box, and on the first, `-L <own_port>`, so the router reaches the box's own disk
(its worker's NativeLink serves it read-only at `BOX_OWN`: a live copy of what the box made, which Bazel reads last,
fsla_devtools.graph.cache_reach). It is opened after the box is verified up and closed before it stops or is destroyed.

CPU WORK ON A BOX: an entry that serves Bazel's host platform (`"host"`) takes CPU steps the router places on its box
while it is up, in the same image, at most `cpu_slots` of them beside its GPU slots (the worker's `max_inflight_tasks`).

THE PREPARED IMAGE (`prepare_script`, run on a box by `bazel --gpu prepare`, saved by `bazel --gpu image FAMILY`): the
provider's GPU image (its driver) with Docker and the NVIDIA runtime, the pinned devbox_base an action runs in
(`fsla-box-action`, the worker's entrypoint: the GPU's libraries and devices mounted read-only by the runtime, no
network; the host agent's directory mounted at its own path, its socket the one host input an action reaches beside the
driver and devices; each step run holding the agent's quiet lock, exclusive for a step whose platform grants
`host_quiet` and shared for every other, `boxes.QUIET_HOLD`), the pinned NativeLink, the host agent as a system service
on every box (fsla_devtools.agent, root: the quiet lock, so a quiet host is the box's guarantee and not only the
router's model), and what its platforms grant: the driver's counters open to every user at boot (`gpu_counters`), and
the agent's clock lock (`gpu_clock_lock`; else its clock backend is none -- the worker's entrypoint locks it for each
action that needs it, fsla_devtools.graph.worker, and nothing locks it at boot; an earlier recipe's sudoers rule for
the clock is removed). An action never gets another
privilege. THE BOX-SIDE IDLE GUARD (`fsla-box-idle.service`, `boxes.IDLE_GUARD`): the box powers itself off once no
action is in flight and none began for its idle hold (written to the box at its start and at each change of it,
`boxes.HOLD_FILE`) plus `boxes.IDLE_MARGIN_SECS`, whatever becomes of this machine -- the minder and the watchdog run
here, and a desk asleep, rebooted or shut down runs neither; the box's own `shutdown -h` at its start's cap is its
absolute end. A box an earlier recipe prepared (`RECIPE_MARK`) is prepared again before its worker starts, and its
start reads what its agent offers (its state's `agent`): the router places a step that locks the clock only on a box whose
agent offers the clock lock (fsla_devtools.graph.placement).

A PROVIDER WITH NO PREPARED IMAGE (Modal, fsla_devtools.graph.box_modal) brings its own: its `setup` script goes in
over ssh before the worker starts, its `worker` commands replace systemd's, its `volume` (a filesystem that outlives the
box) is a CAS tier between the box's disk and the router, and its session's end (`worker["end"]`: the Volume's last use
and its bound) runs before it is destroyed.

THE WARM-UP (fsla_devtools.graph.warmup, `warm`): a cold start -- the provider makes or resumes the box -- has the
provider fetch the workspaces' pinned archives from their origins, unpack them and store their files by digest in its
own store before its worker starts (a box over ssh into its worker's CAS; Modal into its Volume from a sandbox of its
own, before the GPU sandbox mounts it); its window is the start's `warm`, out of the cold start's samples.

THE IDLE HOLD (Blake, 2026-11-29: a box holds idle about its measured cold start, and as that start goes down the hold
comes down too): a start is cold exactly when its provider's `start` or `resume` runs; every start arms a minder on
this machine (`mind`), which records its cold start (`cold_start`: the request to its first action beginning its
command), labelled by its kind and environment (`boxes.START_KINDS`, `environment_digest`), and, for a box that does
not end itself, stops it once no action ran for the hold: the median of the last five cold starts of the kind it avoids
(`boxes.hold`; the provider's declared `cold_start_secs` until three exist), clamped to [30 s, `idle_max_secs`],
`idle_secs` in its place, never past the box's lifetime or the money left (`hold_bound`). The session's record in the
spend book carries its cold starts and its idle time. Modal's sandbox is given its hold at start and ends itself there.

THE LIFETIME: a start on demand (the router's placement) is for one step (`--for-secs`, its timeout), and is refused
when the provider's spend book plus its worst case -- the cold start, the step and the idle hold, at the provider's
booked price -- passes the ceiling (or the provider's own caps, `limits`); a start by hand, for its whole cap. The
provider's watchdog ends the box at `minutes`, and the box holds its own `shutdown -h` at the same cap; `stop` keeps
its disk where the provider bills a stopped box for its disk alone, and `start` resumes it; `destroy` books the
session. One box a provider entry: `--provider KIND` names one, by default the router's first; each has its state
(`machine.build_cache`'s `gpu/<kind>.json`), which the router's placement reads (a box up is a warm worker).
"""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

from fsla_devtools import config, pinned
from fsla_devtools.graph import box_sandbox, boxes, boxlog, warmup

#: the box's layout: its CAS and the actions' directories on one filesystem (the worker hardlinks between them)
BOX_ROOT = "/var/lib/fsla-box"
BOX_CONFIG = "/etc/fsla-box/worker.json"
BOX_CAS_GB = 40
#: the box worker's health listener, on the box's loopback
BOX_HEALTH = 50081
#: THE BOX'S OWN DISK AS A LIVE COPY (the presence rule's, for outputs: fsla_devtools.graph.cache_reach): its worker's
#: NativeLink serves its working store read-only here, on the box's loopback, and the first tunnel forwards the router's
#: `own_port` to it (`tunnel_argv`)
BOX_OWN = 50082
#: the worker's connections to the router through the tunnel: a blob it lacks costs a round trip or two to the desk, so
#: its fetches are many in flight at once over several connections, not one (measured on Modal, 2026-11-29: one
#: connection fetched 36 blobs a second)
TUNNEL_CONNECTIONS = 16
#: THE WORKER'S OWN PING ON ITS CONNECTIONS TO THE ROUTER (T393): its client pings every interval and drops a connection
#: whose answer takes past the timeout; the fork's default, 20 s, is what killed healthy uploads behind a queued window
#: (`router.ping_wait_secs`), so the timeout is several times that wait; a dead tunnel is still found by ssh's
#: `ServerAlive` (`TUNNEL_OPTIONS`) and the router's own pings (`router.upload_listener`)
WORKER_PING_SECS, WORKER_PING_TIMEOUT_SECS = 30, 60
#: THE TUNNELS: ssh connections, each its own TCP flow (one flow carried ~10 MB/s at Modal's 77 ms, the channels of one
#: connection sharing it; 16 connections 18 MB/s, and the line ~50 MB/s to a near edge: fsla-scratch workflows/c7074ef4/
#: cold-inputs-progress.md, 2026-11-29); the first forwards the worker API's port, each other its own port on the box
TUNNELS = 16
#: the box's loopback ports of the tunnels past the first: this plus the tunnel's index
TUNNEL_PORT_BASE = 51100
#: the times a start opens a tunnel that sshd closed at once (`open_tunnel`)
TUNNEL_TRIES = 4
GIB = 1024**3
LOCK = "gpu"


def _lock(name: str) -> str:
    """The file lock over one box's state: the provider's first box holds `LOCK`, each other `LOCK-<name>`, so a second box
    of a provider starts while the first does (`max_boxes`)."""
    from fsla_devtools.graph import router

    return LOCK if router.kind_of_name(name) == name else f"{LOCK}-{name}"


# -- what the router serves ------------------------------------------------------------------------------------------


def provider_entry(routing: dict | None) -> dict | None:
    """The router's first provider entry (`router.providers`: kind, settings, platforms, scheduler, worker_port), or
    None."""
    from fsla_devtools.graph import router

    if not routing:
        return None
    found = router.providers(routing)
    return found[0] if found else None


def grants_of(names: list[str]) -> set[str]:
    """The grants of the `router.gpu_platforms` entries named."""
    return {g for p in config.machine("router.gpu_platforms") or [] if p["name"] in names for g in p.get("grants", [])}


def tunnel_ports(provider: dict) -> list[int]:
    """The box's loopback ports the tunnels forward to the provider's server, the worker API's first."""
    return [provider["worker_port"], *(TUNNEL_PORT_BASE + i for i in range(1, TUNNELS))]


def worker_config(provider: dict, volume: str | None = None) -> dict:
    """NativeLink's config on the box, from the router's contract: its CAS derived from its entry's reach
    (fsla_devtools.graph.cache_reach.worker_chain: `provider["reach"]`) -- its own disk (the working store) first, its
    own tiers (a `volume`, a filesystem that outlives the box, evicting nothing itself: its provider bounds it), this
    machine's tiers it reads through the router's server (the tunnels), BuildBuddy itself last where it reads it
    (`router.direct`: read-only, on the providers' key, its place `router._key`, filled at the worker's start into
    memory alone: `_worker_up`), what it reads there never copied to the router; its outputs written to the tiers it
    writes and its action results to the router's AC, the worker on that server's worker API with
    `router.worker_properties`, each action through the one entrypoint (fsla_devtools.graph.worker), in the box's worker
    container (`worker_spec`) or Modal's sandbox."""
    from fsla_devtools.graph import cache_reach, router
    from fsla_devtools.graph import worker as one

    desk = f"grpc://127.0.0.1:{provider['worker_port']}"
    #: one endpoint a tunnel (`tunnel_ports`): each its own TCP flow, which one ssh connection's channels share
    grpc = {"instance_name": "", "endpoints": [{"address": f"grpc://127.0.0.1:{port}",
                                                "http2_keepalive_interval_s": WORKER_PING_SECS,
                                                "http2_keepalive_timeout_s": WORKER_PING_TIMEOUT_SECS}
                                               for port in tunnel_ports(provider)],
            "connections_per_endpoint": max(1, TUNNEL_CONNECTIONS // TUNNELS)}
    names = [p["name"] for p in provider["platforms"]]
    #: a step's longest run on the box: the box's lifetime (its start's cap), each step's own timeout enforced within it
    lifetime = boxes.filled(boxes.schemas()[provider["kind"]], provider["settings"])["minutes"] * 60
    direct = provider.get("buildbuddy")
    disk = {"filesystem": {"content_path": f"{BOX_ROOT}/cas", "temp_path": f"{BOX_ROOT}/tmp-cas",
                           "eviction_policy": {"max_bytes": BOX_CAS_GB * GIB}}}
    own = {"disk": {"ref_store": {"name": "BOX_DISK"}}}
    #: the volume's store is a named store the chain reaches by ref_store: NativeLink's ref_store does not claim
    #: file-update optimization and a bare filesystem store does, which would have the action's output file moved into
    #: the Volume out of `work_directory`, a rename across devices; behind a ref the chain streams a copy to it
    volume_store = None
    if volume:
        volume_store = {"name": "VOLUME", "filesystem": {"content_path": f"{volume}/cas", "temp_path": f"{volume}/tmp-cas",
                                                         "eviction_policy": {"max_bytes": 0}}}
        own["volume"] = {"ref_store": {"name": "VOLUME"}}
    missing = [n for n in provider["reach"]["reads"] if n in cache_reach.OWN[provider["kind"]] and n not in own]
    if missing:
        raise SystemExit(f"the {provider['kind']} entry reads {missing}, which its boxes do not have")
    bb_cas = {"grpc": {"instance_name": "", "endpoints": [router._endpoint(direct["endpoint"])], "store_type": "cas",
                       "connections_per_endpoint": TUNNEL_CONNECTIONS,
                       "headers": {router.HEADER: router._key(direct["key_file"])}}} if direct else None
    box_cas = cache_reach.worker_chain(provider["kind"], provider["reach"], own, {"ref_store": {"name": "ROUTER_CAS"}},
                                       bb_cas)
    settings = boxes.filled(boxes.schemas()[provider["kind"]], provider["settings"])
    gpu_slots = max((int(v["values"][0]) for k, v in router.worker_properties(provider).items()
                     if k in router.CONSUMABLE), default=1)
    return {
        "stores": [
            {"name": "BOX_DISK", **disk},
            *([volume_store] if volume_store else []),
            {"name": "ROUTER_CAS", "grpc": {**grpc, "store_type": "cas"}},
            {"name": "ROUTER_AC", "grpc": {**grpc, "store_type": "ac"}},
            {"name": "BOX_CAS", **box_cas},
        ],
        "workers": [{"local": {
            "name": "-".join(names) + "-",
            "worker_api_endpoint": {"uri": desk},
            "cas_fast_slow_store": "BOX_CAS",
            "upload_action_result": {"ac_store": "ROUTER_AC"},
            "work_directory": f"{BOX_ROOT}/work",
            #: the venv laid out once per digest: half the CAS's bound again, on the same disk (worker.directory_cache)
            "directory_cache": one.directory_cache(BOX_ROOT, BOX_CAS_GB // 2),
            "entrypoint": f"{one.LAYER}/bin/fsla-action",
            "max_action_timeout_s": lifetime,
            "additional_environment": {**boxes.STEP_ENV, **one.NEEDS_ENV},
            "platform_properties": router.worker_properties(provider),
            #: a box running CPU work runs its CPU slots beside its GPU slots, and no more
            **({"max_inflight_tasks": settings["cpu_slots"] + gpu_slots} if provider.get("cpu") else {}),
        }}],
        "servers": [{"name": "health", "listener": {"http": {"socket_address": f"127.0.0.1:{BOX_HEALTH}"}},
                     "services": {"health": {}}},
                    {"name": "own", "listener": {"http": {"socket_address": f"127.0.0.1:{BOX_OWN}"}},
                     "services": {"cas": [{"instance_name": "", "cas_store": "BOX_DISK"}],
                                  "bytestream": [{"instance_name": "", "cas_store": "BOX_DISK"}],
                                  "capabilities": [{"instance_name": ""}]}}],
    }


# -- the prepared image ----------------------------------------------------------------------------------------------

#: THE BOX'S WORKER CONTAINER (the one shape, fsla_devtools.graph.worker): its name, where its image's tag is written by
#: the recipe, the layer's folder on the box (what the image copies), and the worker's settings folder mounted at
#: `worker.ETC` and the relays' sockets
WORKER_CONTAINER = "fsla-worker"
WORKER_IMAGE_FILE = "/etc/fsla-box/worker-image"
LAYER_DIR = "/var/lib/fsla-box-layer"
WORKER_ETC = "/etc/fsla-box/worker-etc"
SOCK = f"{BOX_ROOT}/sock"
HOST_RELAYS = "/etc/fsla-box/host-relays.json"
#: BUILDBUDDY THROUGH THE BOX'S RELAY (A0, GPU session 4: under `--network none` the container resolved no BuildBuddy, so
#: an input held there alone was MISSING): its endpoint's name is the container's loopback, where its relay listens
#: (`BUILDBUDDY_PORT`) and carries each connection to the box's own `remote` relay, which connects to BuildBuddy itself
#: (fsla_devtools.graph.worker_program.ALLOWED_REMOTES, an allowlist of one); TLS end to end
BUILDBUDDY_HOST, BUILDBUDDY_PORT = "remote.buildbuddy.io", 443
BUILDBUDDY_HOSTS = {BUILDBUDDY_HOST: "127.0.0.1"}


def worker_spec(image: str = "@IMAGE@"):
    """THE BOX'S WORKER CONTAINER (fsla_devtools.graph.container.Spec): the one image (`image`: the recipe's tag, read
    from `WORKER_IMAGE_FILE` when it starts), every GPU, the box's root and its marks, its settings and the host agent's
    directory mounted, the box's security options (`box_sandbox.BOX_OPTS`), its worker on `BOX_CONFIG`."""
    from fsla_devtools.graph import container, worker

    agent = server_dir()
    return container.Spec(
        name=WORKER_CONTAINER, image=image,
        command=[f"{worker.LAYER}/bin/fsla-worker", "run", "--nativelink", f"{worker.LAYER}/bin/nativelink", BOX_CONFIG,
                 f"{worker.ETC}/relays.json"],
        mounts=[(BOX_ROOT, BOX_ROOT, False), (boxes.MARKS, boxes.MARKS, False), ("/etc/fsla-box", "/etc/fsla-box", True),
                (WORKER_ETC, worker.ETC, True), (agent, agent, True)],
        gpu="all", pids=None, opts_file=box_sandbox.BOX_OPTS, ipc_host=True, hosts=dict(BUILDBUDDY_HOSTS), cdi=True)


#: THE SANDBOX'S CHECK in the worker's own container shape (the recipe's `sandbox-check` step): Bazel's linux-sandbox
#: running a trivial command with the entrypoint's features (`worker.ACTION`: its own mount, pid, user and network
#: namespaces, a fresh proc), refused at the prepare with the container's proc mounts where it cannot -- on stderr,
#: which the start's report keeps (`refreshed`) -- never first found by an action (GPU session 4)
SANDBOX_CHECK = ("mkdir -p /tmp/r/w && @LS@ -h /tmp/r -W /tmp/r/w -M /bin -m /bin -M /usr -m /usr -M /lib -m /lib "
                 "-M /lib64 -m /lib64 -N -H -R -- /bin/true || { echo 'the sandbox check failed; the proc mounts:' >&2; "
                 "grep ' /proc' /proc/self/mountinfo >&2; exit 1; }")


def sandbox_check_spec(image: str = "@IMAGE@"):
    """The worker container's spec (`worker_spec`) running the sandbox's check (`SANDBOX_CHECK`) once."""
    import dataclasses

    from fsla_devtools.graph import worker

    return dataclasses.replace(worker_spec(image), name="fsla-sandbox-check", command=[
        "/bin/sh", "-c", SANDBOX_CHECK.replace("@LS@", f"{worker.LAYER}/bin/linux-sandbox")])


#: A BOX'S CARD as its entrypoint names it: the machine's one card, by the uuid its host agent knows (a Modal sandbox's,
#: a one-card box's), so its GPU lock is that card's as on the desk; every card where the box has several
MACHINE_CARD = "machine"


def worker_files(provider: dict) -> dict[str, str]:
    """The box worker's settings, written at each start beside its config: its entrypoint's (`worker.action_env`: its
    provider's sandbox, its card (`MACHINE_CARD`), its slots, the idle marks) and its relays, the container's and the
    box's."""
    from fsla_devtools.graph import router, worker

    slots = max((int(v["values"][0]) for k, v in router.worker_properties(provider).items() if k in router.CONSUMABLE),
                default=1)
    dial = tunnel_ports(provider)
    expose = {BOX_OWN: BOX_OWN, BOX_HEALTH: BOX_HEALTH}
    remote = buildbuddy_remote(provider)
    return {f"{WORKER_ETC}/action.env": worker.action_env(f"{BOX_ROOT}/work", provider.get("sandbox", []),
                                                          server_dir(), MACHINE_CARD, slots, marks=True,
                                                          name=f"the {provider['kind']} box"),
            f"{WORKER_ETC}/relays.json": worker.relays(SOCK, dial, expose, server_dir(), remote),
            HOST_RELAYS: worker.relays(SOCK, dial, expose, remote=remote)}


def buildbuddy_remote(provider: dict) -> dict[int, str] | None:
    """The box worker's relay to BuildBuddy itself where its entry reads it directly (`provider["buildbuddy"]`:
    `router.direct`), {port: "host:port"}; None else. An endpoint other than `BUILDBUDDY_HOST` is refused: the
    container's host name for it and the relay's allowlist name that one."""
    from urllib.parse import urlsplit

    direct = provider.get("buildbuddy")
    if not direct:
        return None
    url = urlsplit(direct["endpoint"])
    if (url.hostname, url.port or BUILDBUDDY_PORT) != (BUILDBUDDY_HOST, BUILDBUDDY_PORT):
        raise SystemExit(f"the {provider['kind']} entry reads BuildBuddy at {direct['endpoint']}: a box's worker reaches "
                         f"grpcs://{BUILDBUDDY_HOST} alone, through its relay (its container has no network)")
    return {BUILDBUDDY_PORT: f"{BUILDBUDDY_HOST}:{BUILDBUDDY_PORT}"}


#: THE BOX-SIDE IDLE GUARD's unit: from every boot, whatever this machine does (`boxes.IDLE_GUARD`)
_IDLE_UNIT = """[Unit]
Description=fsla box: power off once no action ran for the idle hold, whatever the desk does

[Service]
ExecStart=/usr/local/bin/fsla-box-idle
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
"""

_WORKER_UNIT = """[Unit]
Description=fsla box: the worker's container (NativeLink's worker of the one image), dialing the router through its relays
After=@AFTER@ network-online.target fsla-box-relay.service
ConditionPathExists=@CONFIG@

[Service]
ExecStartPre=-@STOP@
ExecStartPre=@CDI@
ExecStart=/bin/bash -c 'exec @RUN@'
ExecStop=@STOP@
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
"""
#: the box's end of the worker container's relays (fsla_devtools.graph.worker_program `host`): the tunnels' ports and the
#: worker's own store and health, through the sockets in the box's root
_RELAY_UNIT = """[Unit]
Description=fsla box: the worker container's relays to the tunnels (its only way out)
ConditionPathExists=@RELAYS@

[Service]
ExecStart=/usr/bin/python3 -I @LAYER@/bin/fsla-worker host @RELAYS@
Restart=always
RestartSec=2

[Install]
WantedBy=multi-user.target
"""

#: THE gpu_clock_lock GRANT on a box: steps here may lock the SM clock (Blake, 2026-11-29) -- the host agent as a system
#: service (fsla_devtools.agent: root, its socket in the agent's directory, counted by its holders' connections: the
#: first locks, the last one out resets, a dead holder's clock reset at once); nothing locks it at boot. An earlier
#: recipe's grant, a sudoers rule allowing the worker's user nvidia-smi -lgc and -rgc, is removed
CLOCK_SUDOERS = "/etc/sudoers.d/fsla-box-clock"
AGENT_UNIT = "/etc/systemd/system/fsla-host-agent.service"
_AGENT_UNIT = """[Unit]
Description=fsla box: the host agent (the box's quiet lock and, granted, its SM clock lock, over its socket in @DIR@)
Before=fsla-box-worker.service

[Service]
ExecStart=@ARGV@
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
"""
#: the worker's user: the image names none, so root (an executor never overrides the image's user)
WORKER_USER = "root"
#: the guard a box of an earlier recipe held at boot (the clock locked at its maximum), removed and its clock reset
_OLD_CLOCK = ("systemctl disable --now fsla-box-clock.service 2>/dev/null || true\n"
              "rm -f /usr/local/bin/fsla-box-clock /etc/systemd/system/fsla-box-clock.service\n"
              "systemctl daemon-reload\n")
#: the recipe's digest on a prepared box: a box whose image an earlier recipe prepared is prepared again
RECIPE_MARK = "/etc/fsla-box/recipe"
#: the NativeLink release a box holds, its archive's digest (the pin's `asset_sha256`)
NATIVELINK_MARK = "/etc/fsla-box/nativelink-release"


#: THE BOX'S TCP (T396): one upload flow through a tunnel moved 0.3 MB/s at ~175 ms (T393: ~60 KB in flight, two flows
#: each at the rate, so per flow, not the line; the relays copy 256 KiB blocks unwaited, ssh's channel window is 2 MiB =
#: 11 MB/s at 175 ms, so neither is the limit). The sender of an upload is the box's sshd: its CUBIC window collapses
#: on the WAN's loss/reordering (Mathis: 1448 B / 0.175 s * 1.22 / sqrt(p) = 0.3 MB/s at p = 0.1 %), so the box sends
#: with BBR (a rate estimate, not a loss halving) under fq, and its buffers may grow to what 175 ms of 100 MB/s holds
BOX_NET_CONF = "/etc/sysctl.d/90-fsla-box-net.conf"
BOX_NET_SYSCTL = (
    "net.core.default_qdisc = fq",
    "net.ipv4.tcp_congestion_control = bbr",
    "net.core.rmem_max = 67108864",
    "net.core.wmem_max = 67108864",
    "net.ipv4.tcp_rmem = 4096 131072 67108864",
    "net.ipv4.tcp_wmem = 4096 262144 67108864",
)


def net_step() -> str:
    """The recipe's `net` step: BBR under fq and large TCP buffers, now and at every boot (a kernel without BBR keeps its
    congestion control; the step says which one the box has)."""
    lines = "\n".join(BOX_NET_SYSCTL)
    return ("step net\n"
            "modprobe tcp_bbr 2>/dev/null || true\n"
            "echo tcp_bbr > /etc/modules-load.d/fsla-box-net.conf\n"
            f"cat > {BOX_NET_CONF} <<'FSLA_EOF'\n{lines}\nFSLA_EOF\n"
            f"sysctl -q -p {BOX_NET_CONF} 2>&1 || true\n"
            "dev=$(ip -o route show default 2>/dev/null | sed -n 's/.* dev \\([^ ]*\\).*/\\1/p' | head -1); "
            "[ -z \"$dev\" ] || tc qdisc replace dev \"$dev\" root fq 2>/dev/null || true\n"
            "echo \"tcp: $(sysctl -n net.ipv4.tcp_congestion_control) $(sysctl -n net.core.default_qdisc)\"\n")


def prepare_script(grants: set[str]) -> str:
    """The prepared image's recipe, run as root on a box (idempotent): the container runtime and its GPU support where
    the image lacks them, the pinned devbox_base, the pinned NativeLink, the worker image (the base and the worker layer,
    fsla_devtools.graph.worker), the worker's and its relays' units, and the guards the platforms grant."""
    from fsla_devtools.graph import container, worker

    #: a box's runtime is the default one (a provider's machine is its own; this machine's config names its own)
    runtime = container.runtime(container.DEFAULT)
    image = worker.base_image()
    tag = worker.image_tag()
    nl = pinned.read_pin("nativelink")

    def heredoc(path: str, text: str, mode: str = "0644") -> str:
        return f"cat > {path} <<'FSLA_EOF'\n{text.rstrip()}\nFSLA_EOF\nchmod {mode} {path}\n"

    from fsla_devtools import agent

    argv = " ".join([str(agent.INSTALLED), "serve", "--idle-secs", "0", "--gpu-slots",
                     str(config.MACHINE["agent"]["gpu_shared_slots"].default),
                     *(f'"--level={card}={mhz}"' for card, mhz in sorted(config.LEVELS.items()))])
    #: THE HOST AGENT ON EVERY BOX (Blake, 2026-11-29: one host agent serves every lock, on every machine that builds):
    #: the quiet lock every action's entrypoint holds (`boxes.QUIET_HOLD`), and the clock lock where the platforms grant
    #: `gpu_clock_lock` -- else its clock backend is none, so it offers no clock lock
    if "gpu_clock_lock" not in grants:
        argv += " --clock none"
    clock = ("step agent\n" + _OLD_CLOCK + f"rm -f {CLOCK_SUDOERS}\nnvidia-smi -rgc >/dev/null\n"
             "command -v python3 >/dev/null || (apt-get update -qq && apt-get install -y -qq python3-minimal >/dev/null)\n"
             + heredoc(str(agent.INSTALLED), agent.SERVER.read_text(), "0755")
             + heredoc(AGENT_UNIT, _AGENT_UNIT.replace("@DIR@", server_dir()).replace("@ARGV@", argv))
             + "systemctl daemon-reload; systemctl enable fsla-host-agent.service; systemctl restart "
             "fsla-host-agent.service\n"
             f"for i in $(seq 50); do {agent.INSTALLED} offers >/dev/null && break; sleep 0.2; done\n"
             f"{agent.INSTALLED} offers\n")
    counters = (
        "step counters\n"
        "echo 'options nvidia NVreg_RestrictProfilingToAdminUsers=0' > /etc/modprobe.d/fsla-box-profiling.conf\n"
        "if grep -q 'RmProfilingAdminOnly: 1' /proc/driver/nvidia/params 2>/dev/null; then\n"
        "  # the setting is read at the module's load: reloaded now where nothing holds it, else at the next boot\n"
        "  (systemctl stop nvidia-persistenced 2>/dev/null; rmmod nvidia_uvm nvidia_drm nvidia_modeset nvidia && "
        "modprobe nvidia && modprobe nvidia_uvm; systemctl start nvidia-persistenced 2>/dev/null; true)\n"
        "fi\n"
        "grep RmProfilingAdminOnly /proc/driver/nvidia/params || true\n") if "gpu_counters" in grants else ""
    body = (
        "#!/bin/bash\n"
        "# THE BOX'S PREPARED IMAGE (fsla_devtools.graph.gpu.prepare_script, `bazel --gpu prepare`): run as root on a box\n"
        "# booted from the provider's GPU image or one this made; idempotent\n"
        "set -euo pipefail\nexport DEBIAN_FRONTEND=noninteractive\n"
        "step() { echo \"== $1 ($(date -u +%T))\"; }\n"
        f"mkdir -p {BOX_ROOT}/cas {BOX_ROOT}/tmp-cas {BOX_ROOT}/work /etc/fsla-box\n"
        f"step {runtime.name}\n"
        + runtime.install_shell() +
        "step image\n"
        f"{runtime.pull_shell(image)}\n"
        "step nativelink\n"
        #: the release installed is named by its archive's digest: every fork release says the same `--version` (live,
        #: 2026-11-29: a box's image held fsla.1 under a pin of fsla.5, and a version check never replaced it)
        f"if [ \"$(cat {NATIVELINK_MARK} 2>/dev/null)\" != {nl['asset_sha256']} ]; then\n"
        f"  curl -fsSL -o /tmp/nativelink.tar.gz {nl['release_url']}\n"
        f"  echo '{nl['asset_sha256']}  /tmp/nativelink.tar.gz' | sha256sum -c - >/dev/null\n"
        "  rm -rf /tmp/nativelink && mkdir -p /tmp/nativelink && tar -xzf /tmp/nativelink.tar.gz -C /tmp/nativelink\n"
        "  # a release with no folder of its own unpacks its binary at the top (fsla_devtools.pinned.install)\n"
        f"  b=/tmp/nativelink/{nl['archive_root']}/{nl['binary_path']}\n"
        f"  [ -f \"$b\" ] || b=/tmp/nativelink/{nl['binary_path']}\n"
        "  install -m 0755 \"$b\" /usr/local/bin/nativelink\n"
        f"  echo {nl['asset_sha256']} > {NATIVELINK_MARK}\n"
        "fi\n"
        "/usr/local/bin/nativelink --version\n"
        "step worker-image\n"
        "command -v python3 >/dev/null || (apt-get update -qq && apt-get install -y -qq python3-minimal >/dev/null)\n"
        + worker.layer_shell(LAYER_DIR)
        + f"{runtime.has_image_shell(tag)} || {runtime.build_shell(image, LAYER_DIR, worker.LAYER, tag)}\n"
        f"echo {tag} > {WORKER_IMAGE_FILE}\n"
        f"mkdir -p {WORKER_ETC} {SOCK}\n"
        "step profiles\n"
        + heredoc(box_sandbox.BOX_SECCOMP, box_sandbox.seccomp_text())
        #: docker's masks move into the AppArmor profile only where it is loaded; a host without AppArmor keeps them
        + "if [ -d /sys/module/apparmor ]; then\n"
        "  if [ -e /etc/apparmor.d/abi/4.0 ]; then\n"
        + heredoc(box_sandbox.BOX_APPARMOR, box_sandbox.apparmor_profile(True))
        + "  else\n"
        + heredoc(box_sandbox.BOX_APPARMOR, box_sandbox.apparmor_profile(False))
        + "  fi\n"
        f"  apparmor_parser -r {box_sandbox.BOX_APPARMOR}\n"
        f"  echo '{' '.join(box_sandbox.security_opts(True))}' > {box_sandbox.BOX_OPTS}\n"
        "else\n"
        f"  echo '{' '.join(box_sandbox.security_opts(False))}' > {box_sandbox.BOX_OPTS}\n"
        "fi\n"
        f"cat {box_sandbox.BOX_OPTS}\n"
        "step gpu-cdi\n"
        f"{runtime.cdi_shell()}\n"
        "step sandbox-check\n"
        + runtime.run_shell(sandbox_check_spec()).replace("'@IMAGE@'", "@IMAGE@").replace(
            "@IMAGE@", f"$(cat {WORKER_IMAGE_FILE})") + "\n"
        "step units\n"
        + heredoc(boxes.DEADLINE_BIN, boxes.deadline_script(), "0755")
        + "rm -f /usr/local/bin/fsla-box-action /etc/fsla-box/action-image\n"
        + heredoc("/etc/systemd/system/fsla-box-worker.service", _WORKER_UNIT.replace("@CONFIG@", BOX_CONFIG).replace(
            "@AFTER@", runtime.unit_after()).replace("@STOP@", runtime.stop_shell(WORKER_CONTAINER)).replace(
            "@CDI@", f"/bin/bash -c '{runtime.cdi_shell()}'").replace(
            "@RUN@", runtime.run_shell(worker_spec()).replace("'@IMAGE@'", "@IMAGE@").replace(
                "@IMAGE@", f"$(cat {WORKER_IMAGE_FILE})")))
        + heredoc("/etc/systemd/system/fsla-box-relay.service", _RELAY_UNIT.replace("@RELAYS@", HOST_RELAYS).replace(
            "@LAYER@", LAYER_DIR))
        + heredoc("/usr/local/bin/fsla-box-idle", boxes.idle_guard(BOX_ROOT, "systemctl poweroff"), "0755")
        + heredoc("/etc/systemd/system/fsla-box-idle.service", _IDLE_UNIT)
        + "systemctl daemon-reload; systemctl enable fsla-box-relay.service fsla-box-worker.service fsla-box-idle.service\n"
        #: the guard runs from now on a box prepared while it runs, not only from its next boot
        + "systemctl restart fsla-box-idle.service\n"
        + net_step()
        + clock + counters
        + "step check\n"
        f"{runtime.check_shell(tag, 'nvidia-smi --query-gpu=name,driver_version --format=csv,noheader')}\n"
        "echo prepared\n")
    return body + f"echo {recipe_digest(body)} > {RECIPE_MARK}\n"


def server_dir() -> str:
    """The host agent's directory on a box: the default, root's alone (fsla_devtools.agent.server.DEFAULT_DIR)."""
    from fsla_devtools.agent import server

    return server.DEFAULT_DIR


def recipe_digest_of(grants: set[str]) -> str:
    """The digest a box the recipe for `grants` prepared holds."""
    script = prepare_script(grants)
    return script.rsplit("\n", 2)[-2].split()[1]


def recipe_digest(body: str) -> str:
    """The recipe's digest, which a box it prepared holds (`RECIPE_MARK`)."""
    import hashlib

    return hashlib.sha256(body.encode()).hexdigest()[:16]


# -- the state -------------------------------------------------------------------------------------------------------


def _kinds() -> list[str]:
    """The kinds of the router's provider entries, in their order (none off the router)."""
    from fsla_devtools.graph import router

    routing = router.settings()
    return [router.kind_of(e) for e in routing["executors"] if router.kind_of(e) in router.PROVIDERS] if routing else []


def _kind(kind: str | None) -> str:
    if kind:
        return kind
    kinds = _kinds()
    return kinds[0] if kinds else "box"


def state_path(kind: str | None = None) -> Path:
    """A provider's box's state (`gpu/<kind>.json` in THE ROUTER'S state directory, `router.state_dir()`), its tunnel's,
    minder's and transfer's logs beside it.

    A BOX IS ITS ROUTER'S (T52, 2026-11-29): a router places steps on the boxes its state names, so two routers on
    one machine -- the machine's and a session's private one on a dev config of its own -- must never see each other's
    boxes, or one places a step on (and pays for, extends, stops) a box the other started. The router's state
    directory is already what makes a router one (its file lock, `state.json`, the placer's socket, the desk's work),
    so the box's state lives there too: a router of another dev config, another build cache or another port has its
    own, and a shared build cache's folders (a session that links its `gpu/` to the machine's) share no box. It is
    kept by the router, never refused by it: a private router may start boxes while the machine's runs."""
    from fsla_devtools.graph import router

    return router.state_dir() / "gpu" / f"{_kind(kind)}.json"


def legacy_path(kind: str | None = None) -> Path:
    """Where a box's state was before it was its router's (`machine.build_cache`'s `gpu/<kind>.json`): read by no router,
    so a box recorded there is one an older devtools started, and a start refuses while it is (`start`)."""
    return Path(config.machine("machine.build_cache")) / "gpu" / f"{_kind(kind)}.json"


#: the state of the one box a machine had before a provider entry held one each, in the older place (`legacy_record`)
LEGACY = "state.json"


def legacy_record(kind: str | None = None) -> Path | None:
    """A box's state an older devtools wrote (`legacy_path`, or the single `LEGACY` state of its kind beside it), or None:
    no router adopts it (a shared build cache's `gpu/` may hold another router's box), so a start refuses while it is."""
    path = legacy_path(kind)
    if path.is_file():
        return path
    try:
        single = json.loads(path.with_name(LEGACY).read_text())
    except (OSError, ValueError):
        return None
    return path.with_name(LEGACY) if single.get("kind") == _kind(kind) else None


def read_state(kind: str | None = None) -> dict | None:
    try:
        return json.loads(state_path(kind).read_text())
    except (OSError, ValueError):
        return None


def write_state(state: dict | None, kind: str | None = None) -> None:
    path = state_path(kind)
    if state is None:
        path.unlink(missing_ok=True)
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.{os.getpid()}")
        tmp.write_text(json.dumps(state, indent=1) + "\n")
        tmp.replace(path)


def _alive(pid: int | None) -> bool:
    if not pid:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] != "Z"
    except (OSError, IndexError):
        return True


#: `up`'s state where its caller gives none: read from this machine's state (a state read as None is no box)
_READ: dict = {}


def _stopped_under(provider, box) -> bool:
    """The provider says (by two reads) that a box that stops is STOPPED."""
    seen = provider.status(box)
    return bool(provider.stops and seen.state == "STOPPED" and seen.verified)


def up(state: dict | None = _READ, kind: str | None = None) -> bool:
    """Whether the box is up for its platforms: running, by this machine's state, and its tunnel open. A state given as
    None is no box -- never the first provider's, which a second provider's start once read as its own."""
    state = read_state(kind) if state is _READ else state
    return bool(state) and state.get("state") == "running" and _alive(state.get("tunnel"))


# -- ssh and the tunnel ----------------------------------------------------------------------------------------------

SSH_OPTIONS = ("-o", "IdentitiesOnly=yes", "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null",
               "-o", "LogLevel=ERROR", "-o", "ConnectTimeout=10", "-o", "ServerAliveInterval=15")


#: A TUNNEL'S SSH SURVIVES A STALLED FLOW (T379): it pings every 15 s and is given 8 unanswered (two minutes) before it is
#: dropped, not ssh's default 3 (45 s), which a busy home link's stall (an upload beside others' builds) can exceed
TUNNEL_OPTIONS = ("-o", "ServerAliveCountMax=8", "-o", "TCPKeepAlive=yes")


def _host_port(address: str) -> tuple[str, list[str]]:
    """A box's address, `host` or `host:port` (a box reached through its provider's TCP tunnel), as ssh takes it."""
    host, _, port = address.rpartition(":") if address.count(":") == 1 else (address, "", "")
    return host, (["-p", port] if port else [])


def ssh_argv(settings: dict, address: str, *command: str, user: str = "root") -> list[str]:
    host, port = _host_port(address)
    return ["ssh", "-i", settings["ssh_key"], *port, *SSH_OPTIONS, f"{user}@{host}", *command]


def ssh(settings: dict, address: str, command: str, timeout: int = 600, stdin: str | None = None,
        user: str = "root") -> subprocess.CompletedProcess:
    return subprocess.run(ssh_argv(settings, address, command, user=user), input=stdin, capture_output=True, text=True,
                          timeout=timeout)


def reach(settings: dict, address: str, tries: int = 40, ended=None) -> bool:
    """Root's ssh answers; where only the image's user does, root is given its key. `ended` (a callable, asked every third
    try) says the box is gone from under the ssh (a spot box preempted, 2026-12-02: the loop ran 11 minutes against a
    stopped box): True ends the wait."""
    for i in range(tries):
        if ended and i % 3 == 2 and ended():
            return False
        try:
            if ssh(settings, address, "true", 30).returncode == 0:
                return True
            if i % 3 == 2 and ssh(settings, address, "sudo mkdir -p /root/.ssh && sudo cp ~/.ssh/authorized_keys "
                                  "/root/.ssh/ && sudo systemctl restart ssh", 60, user="ubuntu").returncode == 0:
                continue
        except subprocess.TimeoutExpired:
            pass
        time.sleep(6)
    return False


def tunnel_argv(settings: dict, address: str, worker_port: int, box_port: int | None = None,
                own_port: int | None = None) -> list[str]:
    """A tunnel: the provider's server on the router (its worker API, CAS and AC), at `box_port` (by default the same
    port) on the box's loopback; with `own_port`, the box's own disk (`BOX_OWN`) at that port on this machine's."""
    host, port = _host_port(address)
    own = ["-L", f"127.0.0.1:{own_port}:127.0.0.1:{BOX_OWN}"] if own_port else []
    return ["ssh", "-i", settings["ssh_key"], *port, *SSH_OPTIONS, *TUNNEL_OPTIONS, "-N", "-o", "ExitOnForwardFailure=yes",
            "-R", f"{box_port or worker_port}:127.0.0.1:{worker_port}", *own, f"root@{host}"]


def open_tunnel(settings: dict, address: str, entry: dict, kind: str | None = None) -> list[int]:
    """THE TUNNELS (`tunnel_ports`), each an ssh of its own; their pids, the worker API's first."""
    log = state_path(kind).with_name(f"tunnel-{_kind(kind)}.log")
    log.parent.mkdir(parents=True, exist_ok=True)
    ports = tunnel_ports(entry)
    procs: list = [None] * len(ports)
    with open(log, "ab") as out:
        #: sshd drops connections past its MaxStartups (10 unauthenticated, by default) that arrive together, so a
        #: tunnel that closed at once is opened again, `TUNNEL_TRIES` times in all, before the start counts it failed
        for _ in range(TUNNEL_TRIES):
            for i, box_port in enumerate(ports):
                if procs[i] is None or procs[i].poll() is not None:
                    procs[i] = subprocess.Popen(tunnel_argv(settings, address, entry["worker_port"], box_port,
                                                            entry.get("own_port") if i == 0 else None),
                                                stdin=subprocess.DEVNULL, stdout=out, stderr=out,
                                                start_new_session=True)
            time.sleep(3)
            if all(p.poll() is None for p in procs):
                break
    closed = [p for p in procs if p.poll() is not None]
    if closed:
        for p in procs:
            if p.poll() is None:
                p.terminate()
        raise SystemExit(f"{len(closed)} of the {len(procs)} tunnels to {address} closed at once (exit "
                         f"{closed[0].returncode}); {log}")
    return [p.pid for p in procs]


def close_tunnel(state: dict) -> None:
    pids = [state.get("tunnel"), *state.get("tunnels", [])]
    for pid in pids:
        if _alive(pid):
            os.kill(pid, signal.SIGTERM)
    for pid in pids:
        for _ in range(50):
            if not _alive(pid):
                break
            time.sleep(0.1)
    state["tunnel"], state["tunnels"] = None, []


# -- the lifecycle ---------------------------------------------------------------------------------------------------


def _reap_holds() -> None:
    """THE HOLDS' RECONCILE (T320): the router's placer lets go the placed steps whose end it never heard (past their
    worst case's end, or their Bazel client gone) and says what it still holds of each executor's budget."""
    from fsla_devtools.graph import placement, router

    answer = placement.ask(router.state_dir(), {"op": "reap"})
    if "refused" in answer:
        print(f"gpu: the placer's holds not reconciled: {answer['refused']}")
        return
    held = ", ".join(f"{k} ${v:.2f}" for k, v in sorted(answer["holding"].items())) or "nothing"
    print(f"gpu: the placer let go {answer['released']} hold(s) of steps whose client is gone or whose time is past; "
          f"{answer['in_flight']} step(s) in flight hold {held}")


def _served(kind: str | None = None) -> tuple[str, dict, list[str], dict]:
    """A provider entry of the router (`kind`'s, by default the first): its kind, its settings filled, its platforms'
    names, and the entry. `kind` may name one of an entry's boxes (`max_boxes`, `router.instance_name`: `nebius-2`); the
    kind alone is its first. The entry's `name` is the box's, its state's and its logs' (`state_path`)."""
    from fsla_devtools.graph import router

    routing = router.settings()
    found = [e for e in (router.providers(routing) if routing else []) if kind in (None, e["kind"], e["name"])]
    if not found:
        raise SystemExit(f"bazel --gpu: router.router serves no {kind or 'box'} provider "
                         "(docs/specs/router/gpu-boxes.md#gpu-boxes)")
    entry = found[0]
    kind = entry["kind"]
    return kind, boxes.filled(boxes.schemas()[kind], entry["settings"]), [p["name"] for p in entry["platforms"]], entry


def _commands(provider: object) -> dict:
    """The worker's commands on the provider's boxes (`boxes.WORKER`, systemd's, unless the provider has its own)."""
    return getattr(provider, "worker", boxes.WORKER)


def _mark(state: dict, phase: str) -> None:
    box = state["box"]
    #: a phase seen again (a second start's reach) keeps its first time, the later one numbered
    n = sum(1 for k in box["phases"] if k == phase or k.startswith(phase + " "))
    phase = phase if not n else f"{phase} {n + 1}"
    box["phases"][phase] = round(time.time() - box["created"], 1)
    print(f"gpu: {phase} at {box['phases'][phase]:.0f} s", file=sys.stderr)


#: THE PROVIDERS' KEY ON A BOX (Blake, 2026-11-29: in memory alone, never its disk): the filled config in a tmpfs, the
#: worker's config path a link to it; a provider whose box holds the key itself (`key_env`, Modal's secret) gets the
#: config with this place for it, filled there
BOX_MEMORY_CONFIG = "/run/fsla-box/worker.json"
KEY_PLACE = "@@BUILDBUDDY_KEY@@"
#: the worker's start, on the box (the BuildBuddy count's epoch: `buildbuddy_egress`)
STARTED = "/run/fsla-box/worker-started"


def _worker_failed(done: subprocess.CompletedProcess) -> str:
    """What a failed worker start says (T429: it said nothing but 'did not start' for an empty stderr): the ssh's exit
    code (255 is ssh's own: the connection), its stdout and stderr, bounded, and the step the box's command reached
    (its exit code: 9 the key's place, else the restart's)."""
    step = {255: "the ssh connection (dropped or refused)", 9: "the config's key place (no tmpfs, or no key)"}.get(
        done.returncode, "the box's command (config written, worker restart or its check)")
    out, err = (done.stdout or "")[-600:].strip(), (done.stderr or "")[-600:].strip()
    return (f"the worker did not start on the box: ssh exit {done.returncode} at {step}; "
            f"stderr: {err or '(empty)'}; stdout: {out or '(empty)'}")


def _worker_up(settings: dict, address: str, entry: dict, provider: object | None = None) -> None:
    """The worker's config on the box and the worker restarted on it; a config holding the providers' key
    (`router.direct`) goes to the box's memory, never its disk (`BOX_MEMORY_CONFIG`, `KEY_PLACE`)."""
    from fsla_devtools.graph import router
    from fsla_devtools.graph import worker as one

    text = json.dumps(worker_config(entry, getattr(provider, "volume", None)), indent=1)
    #: the worker's settings beside its config (no key in them): the container's and its relays' on a box, the
    #: entrypoint's alone in a sandbox that is the container (Modal's)
    files = worker_files(entry)
    if hasattr(provider, "setup"):
        files = {f"{one.ETC}/action.env": files[f"{WORKER_ETC}/action.env"]}
    written = "".join(f"mkdir -p {Path(path).parent} && cat > {path} <<'FSLA_WORKER_EOF'\n{body}FSLA_WORKER_EOF\n"
                      for path, body in files.items())
    restart = f"touch {STARTED} && {_commands(provider)['restart']}"
    restart = f"{{ {written}}} && {restart}"
    if not router._PLACEHOLDER.search(text):
        command, stdin = f"mkdir -p /etc/fsla-box /run/fsla-box && cat > {BOX_CONFIG} && {restart}", text
    elif getattr(provider, "key_env", None):
        command = f"mkdir -p /etc/fsla-box /run/fsla-box && cat > {BOX_CONFIG} && {restart}"
        stdin = router._PLACEHOLDER.sub(json.dumps(KEY_PLACE), text)
    else:
        stdin, _ = router.filled(text)
        command = (f"mkdir -p /etc/fsla-box /run/fsla-box && [ \"$(stat -f -c %T /run/fsla-box)\" = tmpfs ] || "
                   "{ echo 'the box has no tmpfs at /run: the key is not written' >&2; exit 9; }; "
                   f"(umask 077 && cat > {BOX_MEMORY_CONFIG}) && ln -sfn {BOX_MEMORY_CONFIG} {BOX_CONFIG} && {restart}")
    done = ssh(settings, address, command, 120, stdin=stdin)
    del stdin
    if done.returncode:
        raise SystemExit(_worker_failed(done))


#: THE WARM-UP ON A BOX (fsla_devtools.graph.warmup): where its program is written, and how long it may take before the
#: start goes on without it (what it has not stored comes over the link, as without it)
WARM_AT = "/run/fsla-box/warm"
WARM_SECS = 1200


def warm(kind: str, provider: object, settings: dict, book: boxes.Book, address: str | None = None,
         command: str | None = None) -> dict | None:
    """THE PROVIDER'S WARM-UP, a step of its start before its worker starts (fsla_devtools.graph.warmup): every
    archive the workspaces recorded (`warmup.manifest`) fetched from its origin by the provider itself and stored by
    digest in its own store that outlives a box -- a box's in its worker's CAS on its disk (`BOX_ROOT`, over ssh at
    `address`); a provider that warms its own (`warm`: Modal's Volume, by a sandbox of its own) before its box. Its
    window (`began`, `ended`) and what it did, for the start's state and the cold start (`cold_start` takes it out);
    None where nothing is recorded. A failed warm-up fails no start."""
    held = warmup.manifest()
    if not held["archives"]:
        return None
    began = time.time()
    if hasattr(provider, "warm"):
        found = provider.warm(held, book, command)
    else:
        try:
            done = ssh(settings, address, "bash -s", WARM_SECS,
                       stdin=warmup.program(held, f"{BOX_ROOT}/cas", BOX_CAS_GB * GIB, WARM_AT))
            found = warmup.report(done.stdout) or {"error": f"exit {done.returncode}: {done.stderr.strip()[-300:]}"}
        except subprocess.TimeoutExpired:
            found = {"error": f"not done in {WARM_SECS} s: the worker starts on what it stored"}
    ended = time.time()
    out = {"began": round(began, 1), "ended": round(ended, 1), "secs": round(ended - began, 1),
           **{k: found[k] for k in ("archives", "skipped", "fetched", "failed", "bound", "fetched_bytes",
                                     "blobs_written", "bytes_written", "bytes_after", "error", "by", "baked", "snapshot_secs",
                                     "image") if k in found}}
    said = (f"error: {found['error']}" if "error" in found else
            f"{found.get('fetched', 0)} of {found.get('archives', 0)} archives fetched "
            f"({found.get('fetched_bytes', 0) / 1e6:.0f} MB from their origins), {found.get('skipped', 0)} held, "
            f"{found.get('failed', 0)} failed; {found.get('bytes_written', 0) / 1e6:.0f} MB stored"
            + (f"; image {found['image']} holds {found['baked']['baked']} blobs baked with their executable variants "
               f"({found['baked']['secs']} s, snapshot {found.get('snapshot_secs')} s)"
               if isinstance(found.get("baked"), dict) and found.get("image") else ""))
    print(f"gpu: the {kind} provider's warm-up, {out['secs']:.0f} s: {said}", file=sys.stderr)
    return out


#: THE BUILDBUDDY COUNT on the box: the blobs its own CAS took since the worker started (`STARTED`) that a Volume did
#: not hold before it, by name (`<hash>-<size>-<generation>`); the router's copy is subtracted on this machine
_EGRESS = r"""
import json, os, sys
root, volume, started = sys.argv[1], sys.argv[2], os.stat(sys.argv[3]).st_mtime
def names(top, newer):
    out = {}
    for d, _, files in os.walk(top):
        for f in files:
            try:
                st = os.stat(os.path.join(d, f))
            except OSError:
                continue
            if (st.st_mtime >= started) == newer:
                out[f.rsplit("-", 1)[0]] = st.st_size
    return out
taken = names(root + "/cas", True)
held = names(volume + "/cas", False) if volume != "-" else {}
print(json.dumps({k: v for k, v in taken.items() if k not in held}))
"""


def router_blobs(routing: dict) -> set[str]:
    """The names (`<hash>-<size>`) of every blob the router's own copy holds: its tiers on this machine."""
    out: set[str] = set()
    for t in routing["cache"]:
        if "path" in t:
            with contextlib.suppress(OSError):
                out.update(n.rsplit("-", 1)[0] for n in os.listdir(Path(t["path"]) / "cas" / "d2"))
    return out


def buildbuddy_egress(settings: dict, address: str, provider: object | None = None) -> dict | None:
    """THE BUILDBUDDY COUNT (Blake, 2026-11-29: count and log what the providers read from BuildBuddy): what the box's
    CAS took since its worker started that neither the router's copy nor a Volume held -- read from BuildBuddy
    directly, its egress -- `{"blobs", "bytes"}`; None where the box does not answer."""
    from fsla_devtools.graph import router

    volume = getattr(provider, "volume", None) or "-"
    done = ssh(settings, address, f"python3 -I - {BOX_ROOT} {volume} {STARTED}", 300, stdin=_EGRESS)
    try:
        taken = json.loads(done.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return None
    held = router_blobs(router.settings())
    direct = {k: v for k, v in taken.items() if k not in held}
    return {"blobs": len(direct), "bytes": sum(direct.values())}


def _log_egress(name: str, kind: str, settings: dict, state: dict, provider: object) -> None:
    """The count, printed and appended to `gpu/<kind>-buildbuddy.log` (one JSON line a reading)."""
    from fsla_devtools.graph import router

    box = state["box"]
    if state.get("state") != "running" or not box.get("address") or not router.direct(router.settings(), kind):
        return
    count = buildbuddy_egress(settings, box["address"], provider)
    if count is None:
        print("gpu: the BuildBuddy count: the box did not answer", file=sys.stderr)
        return
    print(f"gpu: read from BuildBuddy since the worker started: {count['bytes'] / 1e6:.1f} MB in {count['blobs']} "
          "blobs", file=sys.stderr)
    with open(state_path(name).with_name(f"{name}-buildbuddy.log"), "a") as log:
        log.write(json.dumps({"t": round(time.time()), "box": box["id"], **count}) + "\n")
    state["buildbuddy"] = count


def registered(settings: dict, address: str, secs: int = 120, provider: object | None = None) -> bool:
    """The box's worker connected to the router's worker API (its own log says so)."""
    deadline = time.time() + secs
    while time.time() < deadline:
        done = ssh(settings, address, _commands(provider)["registered"], 60)
        if done.returncode == 0 and done.stdout.strip() not in ("", "0"):
            return True
        time.sleep(3)
    return False


# -- the cold start and the idle hold --------------------------------------------------------------------------------

#: how often the minder reads a box's marks, seconds
MIND_SECS = 15


def marks_command() -> str:
    """What the minder reads on a box: its first action's mark, its last action's time, whether an action is in its
    work directory, and the box's clock."""
    m = boxes.MARKS
    #: one line a mark, whatever newline each command ends in (`$(...)` drops it)
    return (f"echo \"$(cat {m}/first-action 2>/dev/null)\"; echo \"$(stat -c %Y {m}/last-action 2>/dev/null)\"; "
            f"echo \"$(ls -A {BOX_ROOT}/work 2>/dev/null | head -1)\"; date +%s")


def read_marks(text: str) -> dict:
    """`marks_command`'s reply: `first` (its start and its inputs' staging, seconds, or None), `last` (or None),
    `busy`, `now` (the box's clock), every time on this machine's clock."""
    lines = (text.split("\n") + [""] * 4)[:4]
    first, last, busy, now = (line.strip() for line in lines)
    offset = time.time() - float(now) if now else 0.0
    began = first.split()
    return {"first": (float(began[0]) + offset, float(began[1])) if len(began) == 2 else None,
            "last": float(last) + offset if last else None, "busy": bool(busy), "now": time.time()}


def cold_start(state: dict, marks: dict) -> dict | None:
    """A start's COLD START, by four times (this machine's clock): `asked` (its request), `billing_begins` (when its
    provider began billing it, as the provider declares: `Box.billing_began`), `worker_ready` (its worker registered)
    and `first_step` (its first step beginning its command: the worker ready plus that step's staging, so the wait for
    work after a start by hand is not counted); `secs` the WAIT (asked to first step, the time value's) and
    `billed_secs` the BILLED START (billing begins to first step, the money's: the wait where the provider declares no
    billing start), each with the start's warm-up taken out (`warm_secs` beside them). None until the first action
    began."""
    asked = (state.get("start") or {}).get("asked")
    if not marks["first"] or not state.get("registered_at") or not asked:
        return None
    first = state["registered_at"] + marks["first"][1]
    billing = (state.get("start") or {}).get("billing_begins") or asked
    #: THE WARM-UP'S WINDOW is not the cold start's (fsla_devtools.graph.warmup): it runs once a lock changes, and an
    #: idle hold that learnt it would hold every box for it
    warm = (state.get("start") or {}).get("warm")
    return {"asked": round(asked, 1), "billing_begins": round(billing, 1), "worker_ready": round(state["registered_at"], 1),
            "first_step": round(first, 1), "secs": round(warmup.outside(asked, first, warm), 1),
            "billed_secs": round(warmup.outside(billing, first, warm), 1),
            **({"warm_secs": round(warm["ended"] - warm["began"], 1)} if warm else {})}


def write_hold(settings: dict, address: str, hold: int) -> bool:
    """The idle hold written to the box (`boxes.HOLD_FILE`), which its own idle guard reads."""
    try:
        return ssh(settings, address, f"mkdir -p {Path(boxes.HOLD_FILE).parent} && echo {int(hold)} > {boxes.HOLD_FILE}",
                   60).returncode == 0
    except subprocess.TimeoutExpired:
        return False


def _arm_minder(name: str) -> int:
    """The minder, detached on this machine: `mind`."""
    from fsla_devtools.graph import front_door, router

    env = router.service_env(front_door.CHECKOUT)
    log = state_path(name).with_name(f"minder-{name}.log")
    with open(log, "ab") as out:
        proc = subprocess.Popen([sys.executable, "-m", "fsla_devtools.graph.gpu", "--provider", name, "mind"],
                                stdin=subprocess.DEVNULL, stdout=out, stderr=out, env=env, start_new_session=True)
    return proc.pid


def environment_digest(where: Path | None = None) -> str | None:
    """THE ENVIRONMENT a start stages, by the digest of the locks of the workspace it runs in (its `requirements.lock`
    and `MODULE.bazel.lock`, at the checkout's root): a cold start whose digest differs from its provider's previous
    one stages a new environment (`boxes.labelled`). None outside a checkout holding either."""
    import hashlib

    done = subprocess.run(["git", "-C", str(where or Path.cwd()), "rev-parse", "--show-toplevel"], capture_output=True,
                          text=True)
    if done.returncode:
        return None
    root = Path(done.stdout.strip())
    locks = [root / name for name in ("requirements.lock", "MODULE.bazel.lock") if (root / name).is_file()]
    if not locks:
        return None
    digest = hashlib.sha256()
    for lock in locks:
        digest.update(lock.name.encode() + b"\0" + lock.read_bytes())
    return digest.hexdigest()[:16]


def priced_provider(kind: str, settings: dict) -> object:
    """The provider with its real price read (`price`: Nebius's spot price, Modal's rates), so that `cost` counts actual
    dollars (Blake, 2026-12-02); a price that is not read leaves `cost` at the provider's cap prices, said once."""
    provider = boxes.provider(kind, settings)
    if not hasattr(provider, "price"):
        return provider
    try:
        found = provider.price()
        if found.source.startswith("estimate"):
            print(f"gpu: {kind}'s real price was not read ({found.source}): its cap prices stand in", file=sys.stderr)
    except (OSError, SystemExit, ValueError, subprocess.SubprocessError) as unread:
        print(f"gpu: {kind}'s real price was not read ({unread}): its cap prices stand in", file=sys.stderr)
    return provider


def hold_bound(provider: object, settings: dict, book: boxes.Book, box: dict, minutes: float,
               now: float | None = None) -> float:
    """The most a box may hold idle, seconds: what is left of its lifetime (its start's `minutes` from its making) and
    of the money -- the book's ceiling and the provider's own cap on a start (`limits`), less this box's session so far
    -- at the provider's price of a running second."""
    now = now or time.time()
    life = box["created"] + minutes * 60 - now
    running = box.get("running_secs", 0.0) + (now - box["running_since"] if box.get("running_since") else 0.0)
    so_far = provider.cost(running / 60, (now - box["created"]) / 60)
    left = book.left() - so_far
    run = (provider.limits() if hasattr(provider, "limits") else {}).get("run")
    if run is not None:
        left = min(left, run - so_far)
    per_sec = provider.cost(1, 1) / 60
    return max(0.0, min(life, left / per_sec if per_sec > 0 else life))


def mind(kind: str | None = None) -> int:
    """THE MINDER of a provider's box, from its start until it is down (`bazel --gpu start` arms it): it records the
    start's cold start once its first action began its command (`cold_start`, in the box's state until its session is
    booked); for a box that ends itself (`ends_idle`) it watches for its end and books it, clearing its state
    (`settle_gone`); for one that does not, it stops it -- or destroys one its provider never stops -- once no action is
    in flight and none began for the idle hold (`boxes.hold` of the cold starts its hold
    avoids, the provider's `avoids`, bounded by `hold_bound`)."""
    from fsla_devtools.locks import host

    kind, settings, _, entry = _served(kind)
    name = entry["name"]
    provider = priced_provider(kind, settings)
    book = boxes.book(kind, settings)
    first = read_state(name)
    if not first:
        return 0
    box, since, said = first["box"]["id"], time.time(), None
    #: the idle holds commands asked, from the router's log (`--gpu_idle_hold`)
    watch = boxlog.HoldWatch()
    shown, shown_busy = "unset", None
    while True:
        time.sleep(MIND_SECS)
        state = read_state(name)
        #: a box that ended itself closed its own tunnel: its end is looked for BEFORE the tunnel's closing ends the
        #: minder, or its session is never booked nor its end logged (T241: Modal's sandbox, ended by its guard)
        if getattr(provider, "ends_idle", False) and state and state["box"]["id"] == box \
                and settle_gone(name, provider, settings, box):
            return 0
        if not up(state) or state["box"]["id"] != box:
            print(f"gpu: the {name} box {box} is down: the minder ends", flush=True)
            return 0
        bound = hold_bound(provider, settings, book, state["box"], state.get("minutes") or settings["minutes"])
        asked = watch.asked(name)
        hold = commanded(book.hold(provider.cold_start_secs, settings, provider.avoids, bound, state.get("cold_starts", [])),
                         asked, bound)
        if hold != said:
            #: the box's own guard holds the same hold, whatever becomes of this minder
            wrote = getattr(provider, "ends_idle", False) or write_hold(settings, state["box"]["address"], hold)
            print(f"gpu: the {name} box {box}'s idle hold {hold} s" + ("" if wrote else " (not written to the box: "
                  "its guard keeps the last)"), flush=True)
            said = hold
            boxlog.event("hold", kind, box, state["box"].get("name", ""), hold=hold,
                         asked=None if asked is None else asked[0])
        try:
            done = ssh(settings, state["box"]["address"], marks_command(), 60)
        except subprocess.TimeoutExpired:
            continue
        if done.returncode:
            continue
        marks = read_marks(done.stdout)
        #: THE BOX'S IDLE TIME in the router's log: idle since its last action began (or the minder's start), and busy again
        seen = None if marks["busy"] else round(max(since, marks["last"] or 0.0))
        #: the box's clock is read in whole seconds against this machine's, so the same last action reads a second apart
        #: from one poll to the next: that is no new idle (T241: the idle counter that seemed to reset)
        if seen is not None and shown is not None and shown != "unset" and not shown_busy and abs(seen - shown) <= 2:
            seen = shown
        if (seen, marks["busy"]) != (shown, shown_busy):
            boxlog.event("busy" if marks["busy"] else "idle", kind, box, state["box"].get("name", ""),
                         **({} if marks["busy"] else {"since": seen, "hold": hold}))
            shown, shown_busy = seen, marks["busy"]
        if state.get("cold") is None and state.get("start"):
            times = cold_start(state, marks)
            if times is not None:
                with host.file_lock(_lock(name), label="gpu mind"):
                    state = read_state(name)
                    if not state or state["box"]["id"] != box:
                        return 0
                    sample = boxes.labelled({**{k: v for k, v in state["start"].items() if k != "warm"}, **times,
                                             "at": round(time.time())},
                                            [*book.samples(), *state.get("cold_starts", [])])
                    state["cold"], state["cold_starts"] = sample["secs"], [*state.get("cold_starts", []), sample]
                    write_state(state, name)
                print(f"gpu: the {name} box's cold start {sample}", flush=True)
        if getattr(provider, "ends_idle", False):
            #: it ends itself; the minder watches for its end (`settle_gone`), so its state never outlives it
            continue
        idle = time.time() - max(since, marks["last"] or 0.0)
        #: a command's hold of none waits for an action that began after the ask (the box's first step is still to come)
        waiting = bool(asked and asked[0] == 0 and (marks["last"] or 0.0) < asked[1])
        #: A STEP PLACED ON THE BOX, NOT YET BEGUN THERE (T404, `boxlog.PLACED_SECS`): in flight, though the box shows no
        #: action yet -- stopping the box under it sends it to another box and a cold start
        placed = watch.placed(entry.get("scheduler", ""))
        if not marks["busy"] and idle >= hold and not waiting and not placed:
            print(f"gpu: the {name} box {box} idle {idle:.0f} s, its hold {hold} s: "
                  f"{'stopping' if provider.stops else 'destroying'} it", flush=True)
            with host.file_lock(_lock(name), label="gpu mind"):
                state = read_state(name)
                if not up(state) or state["box"]["id"] != box:
                    return 0
                #: the hold's time is running time, booked with the session; its share is named in the session
                state["idle_secs"] = round(state.get("idle_secs", 0.0) + idle, 1)
                #: the box's last use (the scaler keeps the most recently used box: `is_extra`)
                state["last_used"] = round(time.time() - idle, 1)
                write_state(state, name)
            #: THE SCALER'S DOWN (T415): an extra box is destroyed at its idle hold's end, the provider's last is stopped
            return stop(name) if provider.stops and not is_extra(name) else destroy(name)


def last_used(state: dict | None) -> float:
    """WHEN A BOX WAS LAST USED, for the scaler's down: its recorded `last_used` (the minder writes it where it stops or
    destroys the box: the box's last action's begin), else its last cold start's first step, its worker's registration, its
    creation. A box RUNNING is in use: now."""
    if not state:
        return 0.0
    if state.get("state") == "running":
        return time.time()
    first = [c.get("first_step") or 0.0 for c in state.get("cold_starts") or []]
    return float(state.get("last_used") or max(first, default=0.0) or state.get("registered_at")
                 or (state.get("box") or {}).get("created") or 0.0)


def is_extra(name: str) -> bool:
    """Whether box `name` (`router.instance_name`) is an EXTRA box of its provider (T427, Blake 2026-12-03): another box of
    the entry's kind holding a state was USED MORE RECENTLY (`last_used`; a tie goes to the newer-created box), so the
    provider keeps that one -- the one holding the freshest copies of the staged inputs -- and ends this. The most
    recently used box is never extra (it is stopped, the provider's last)."""
    from fsla_devtools.graph import router

    routing = router.settings()
    kind = router.kind_of_name(name)
    names = [e["name"] for e in (router.providers(routing) if routing else []) if e["kind"] == kind]
    mine = read_state(name)

    def rank(state: dict | None) -> tuple[float, float]:
        return last_used(state), float(((state or {}).get("box") or {}).get("created") or 0.0)

    ours = rank(mine)
    return any(n != name and (other := read_state(n)) and rank(other) > ours for n in names)


def commanded(hold: int, asked: tuple[int, float] | None, bound: float | None = None) -> int:
    """The idle hold a box keeps: the default `hold`, or, where a recent command asked one (`boxlog.HoldWatch.asked`: the
    longest), that -- a 0 is `boxlog.ZERO_HOLD_SECS` -- never past `bound` (`hold_bound`)."""
    if asked is None:
        return hold
    secs = max(asked[0], boxlog.ZERO_HOLD_SECS) if asked[0] == 0 else asked[0]
    return int(min(secs, bound) if bound is not None else secs)


def settle_gone(name: str, provider: object, settings: dict, box_id: str) -> bool:
    """Whether the recorded box `box_id` of box `name` (`router.instance_name`) ended itself (its provider's two reads
    agree it is GONE): then its
    session is booked and its state cleared (GPU session 4: a Modal sandbox that ended itself stayed `running` in its
    state until a destroy by hand)."""
    from fsla_devtools.graph import router
    from fsla_devtools.locks import host

    kind = router.kind_of_name(name)
    state = read_state(name)
    if not state or state["box"]["id"] != box_id:
        return False
    box = boxes.Box.from_json(state["box"])
    seen = provider.status(box)
    if not (seen.state == "GONE" and seen.verified):
        return False
    with host.file_lock(_lock(name), label="gpu mind"):
        state = read_state(name)
        if not state or state["box"]["id"] != box_id:
            return True
        close_tunnel(state)
        box = boxes.Box.from_json(state["box"])
        if box.running_since:
            box.running_secs += max(0.0, time.time() - box.running_since)
            box.running_since = None
        _book_session(kind, settings, provider, state, box, True)
        write_state(None, name)
    print(f"gpu: the {name} box {box_id} ended itself (two reads): its session booked, its state cleared", flush=True)
    return True


def worst_minutes(provider: object, settings: dict, book: boxes.Book, minutes: int, for_secs: int | None) -> float:
    """A start's worst case, minutes: for one step (`for_secs`, a start on demand) its cold start (the median wait of
    the kind its hold avoids), the step and the idle hold after it -- the hold, the lease that ends the box, is bounded
    and the box's own guard holds it -- never past the cap; by hand, the cap and its margin past it (a minute where the
    provider ends the box itself, else five: its guest power-off, its watchdog)."""
    margin = 1 if getattr(provider, "ends_at_cap", False) else 5
    if not for_secs:
        return minutes + margin
    from fsla_devtools.graph import placement

    wait, _ = placement.cold_medians(book.samples(), provider.avoids, provider.cold_start_secs)
    hold = book.hold(provider.cold_start_secs, settings, provider.avoids)
    return min(minutes + margin, (wait + for_secs + hold + boxes.IDLE_MARGIN_SECS) / 60.0)


#: A PREEMPTION IS RETRIED AT ONCE (T373, Blake 2026-12-02: spot boxes stay, made resumable): a start whose box the provider
#: reclaimed (`boxes.Preempted`) resumes it again, or, where the resume is refused for capacity, starts a new box; this
#: many times, no hold between
PREEMPT_RETRIES = 3


def start(minutes: int | None, kind: str | None = None, for_secs: int | None = None, command: str | None = None,
          pid: int | None = None, idle_hold: int | None = None) -> int:
    """`_start_once`, a spot preemption under it retried at once (`PREEMPT_RETRIES`); one that outlasts the retries exits
    `boxes.PREEMPTED_EXIT`, which the placer holds no provider unhealthy for (a preemption is no fault)."""
    fresh = False
    for attempt in range(PREEMPT_RETRIES + 1):
        try:
            return _start_once(minutes, kind, for_secs, command, pid, idle_hold, new_box=fresh)
        except boxes.Preempted as gone:
            print(f"gpu: preempted (attempt {attempt + 1} of {PREEMPT_RETRIES + 1}): {gone}", file=sys.stderr)
            if attempt == PREEMPT_RETRIES:
                raise
            fresh = gone.capacity
            print("gpu: " + ("a new box (the resume was refused for capacity)" if fresh else "resuming it at once"),
                  file=sys.stderr)
    return 1


def _start_once(minutes: int | None, kind: str | None = None, for_secs: int | None = None, command: str | None = None,
                pid: int | None = None, idle_hold: int | None = None, new_box: bool = False) -> int:
    from fsla_devtools.locks import host

    asked = time.time()
    #: THE STARTING COMMAND's id (`--command`, which the router's placer passes: `placement.COMMAND_HEADER`) and its
    #: process: in the box's name (`boxes.box_name`) and the router's box log (`boxlog`); none owns the box
    kind, settings, names, entry = _served(kind)
    name = entry["name"]
    provider = priced_provider(kind, settings)
    minutes = minutes or settings["minutes"]
    book = boxes.book(kind, settings)
    limits = provider.limits() if hasattr(provider, "limits") else {}
    worst = worst_minutes(provider, settings, book, minutes, for_secs)
    with host.file_lock(_lock(name), label="gpu start"):
        state = read_state(name)
        #: a stopped box its provider refused to resume for capacity: its record dropped, a new box below, the old one
        #: ended once the new one runs
        orphan = None
        if new_box and state and state.get("state") == "stopped":
            orphan = boxes.Box.from_json(state["box"])
            write_state(None, name)
            state = None
        older = legacy_record(name) if state is None else None
        if older:
            raise SystemExit(f"gpu: a {kind} box is recorded at {older}, where an older fsla-devtools kept "
                             "a box's state (no router reads it now): end that box from the session that started it, "
                             f"then remove the file; this router's boxes are at {state_path(name).parent}")
        #: a start is cold when its provider makes or resumes the box (`warm` runs then)
        cold_now = False
        #: a box this machine already has, taken again (resumed, or reached again): the same box in the router's log
        resumed = False
        if up(state):
            print(f"gpu: the {kind} box {state['box']['id']} is up ({state['box']['address']})")
            return 0
        if state and state.get("state") == "running":
            #: a box this machine started whose tunnel is closed (a start that stopped short, a dropped tunnel): the
            #: same box, never a second one
            box = boxes.Box.from_json(state["box"])
            seen = provider.status(box)
            if seen.state == "GONE" and seen.verified:
                #: it ended itself (its idle end, its cap: a Modal sandbox, a box its guard powered off and its provider
                #: deleted) -- booked, its state cleared, and a new one started below, never a failed start (the placer
                #: would fault the provider for it: GPU session 4)
                close_tunnel(state)
                if box.running_since:
                    box.running_secs += max(0.0, time.time() - box.running_since)
                    box.running_since = None
                _book_session(kind, settings, provider, state, box, True)
                write_state(None, name)
                print(f"gpu: the {kind} box {box.id} ended itself (two reads): its session booked, a new one starts",
                      file=sys.stderr)
                state = None
            elif seen.state == "STOPPED" and seen.verified and provider.stops:
                #: its own idle guard (or its cap's shutdown) powered it off: stopped, its disk kept, resumed below
                close_tunnel(state)
                state["state"] = "stopped"
                box.running_secs += max(0.0, time.time() - box.running_since) if box.running_since else 0.0
                box.running_since = None
                state["box"] = box.to_json()
                print(f"gpu: the {kind} box {box.id} stopped itself (its idle guard, or its cap): resuming it",
                      file=sys.stderr)
        if state and state.get("state") == "running":
            resumed = True
            box = boxes.Box.from_json(state["box"])
            seen = provider.status(box)
            if seen.state != "RUNNING" or not seen.address:
                raise SystemExit(f"gpu: box {box.id} is {seen.state} (verified {seen.verified}), not running: "
                                 f"`bazel --gpu --provider {kind} status`, or `bazel --gpu --provider {kind} destroy`")
            box.address = seen.address
        elif state and state.get("state") == "stopped":
            resumed = True
            book.refuse(provider.cost(worst, worst), **limits)
            cold_now = True
            box = provider.resume(boxes.Box.from_json(state["box"]))
            state["state"], state["box"], state["cold"] = "running", box.to_json(), None
            state["start"] = {"kind": box.start_kind, "asked": asked, "billing_begins": box.billing_began,
                              "env": environment_digest(), "pin": worker_pin()}
            state["command"] = command
            _mark(state, "resumed, running")
        else:
            book.refuse(provider.cost(worst, worst), **limits)
            cold_now = True
            #: a provider that warms its own store (`warm`: Modal's Volume) warms it before its box mounts it
            warmed = warm(kind, provider, settings, book, command=command) if hasattr(provider, "warm") else None
            #: a provider whose box holds the providers' key itself (`key_env`) is handed the key file's path
            provider.direct = entry.get("buildbuddy")
            try:
                box = provider.start(settings.get("image"), minutes, command=command)
            except boxes.Preempted as gone:
                if gone.box is not None:
                    #: reclaimed while it booted: its record kept as stopped, so the retry resumes it
                    write_state({"kind": kind, "box": gone.box.to_json(), "state": "stopped", "platforms": names,
                                 "tunnel": None, "minutes": minutes, "cold": None, "command": command}, name)
                raise
            if orphan is not None:
                with contextlib.suppress(BaseException):
                    provider.destroy(orphan)
            state = {"kind": kind, "box": box.to_json(), "state": "running", "platforms": names, "tunnel": None,
                     "minutes": minutes, "cold": None, "command": command,
                     "recipe": saved_recipe(kind),
                     "start": {"kind": box.start_kind, "asked": asked, "billing_begins": box.billing_began,
                               "env": environment_digest(), "pin": worker_pin(), **({"warm": warmed} if warmed else {})}}
        write_state(state, name)
        boxlog.event("start", kind, box.id, box.name, command=command, pid=pid, minutes=minutes,
                     resumed=resumed)
        print(f"gpu: {kind} box {box.id} ({box.name}) at {box.address}: about ${provider.cost(worst, worst):.2f} at "
              f"most{' for its step and idle hold' if for_secs else ''}, capped at {minutes} min", file=sys.stderr)
        if not reach(settings, box.address, ended=lambda: _stopped_under(provider, box)):
            if provider.stops and _stopped_under(provider, box):
                #: PREEMPTED (a spot box its provider stopped, disk kept): its state says stopped, as the next start's own
                #: check would find, and nothing is destroyed
                close_tunnel(state)
                if box.running_since:
                    box.running_secs += max(0.0, time.time() - box.running_since)
                    box.running_since = None
                state["state"], state["box"] = "stopped", box.to_json()
                write_state(state, name)
                raise boxes.Preempted(f"gpu: the {kind} box {box.id} was stopped under the start (preempted: {kind} says "
                                      "STOPPED by two reads, no stop of ours): its disk is kept, its state set to stopped, "
                                      "and the next start resumes it", box)
            raise SystemExit(f"gpu: the box {box.id} took no ssh key: `bazel --gpu --provider {kind} destroy` ends it")
        _mark(state, "reached")
        #: THE BOX'S OWN BACKSTOP: a guest power-off at the cap (a stopped box, never restarted); and THE BOX'S END, the
        #: end the placer fits a step's expected run within, which every step on the box is killed before
        #: (`boxes.END_FILE`, `boxes.DEADLINE`)
        end = box.created + (state.get("minutes") or minutes) * 60
        ssh(settings, box.address, f"shutdown -h +{minutes} >/dev/null 2>&1 || true; {boxes.end_line(end)}", 60)
        if getattr(provider, "volume", None) and state.get("start") and state.get("cold") is None:
            listed = ssh(settings, box.address, f"ls -A {provider.volume}/cas/d2 2>/dev/null | head -1", 60)
            state["start"]["volume_warm"] = bool(listed.returncode == 0 and listed.stdout.strip())
        if hasattr(provider, "setup"):
            #: a box that ends itself holds the hold it is given now, bounded by its lifetime and the money
            bound = hold_bound(provider, settings, book, state["box"], minutes)
            hold = commanded(book.hold(provider.cold_start_secs, settings, provider.avoids, bound,
                                       state.get("cold_starts", [])),
                             None if idle_hold is None else (idle_hold, time.time()), bound)
            done = ssh(settings, box.address, "bash -s", 120, stdin=provider.setup(BOX_ROOT, hold))
            if done.returncode:
                raise SystemExit(f"gpu: the box's setup failed (exit {done.returncode}): {done.stderr[-600:]}")
        from fsla_devtools.graph import worker as one

        prepared = (f"test -x {one.LAYER}/bin/fsla-action" if hasattr(provider, "setup") else
                    f"test \"$(cat {RECIPE_MARK} 2>/dev/null)\" = {recipe_digest_of(grants_of(names))}")
        if ssh(settings, box.address, prepared, 60).returncode and refreshed(name, provider, settings, names, state, box):
            #: THE BOX IMAGE IS A CACHED BUILD OUTPUT (amendment 8): the start prepared the stale image's box itself and
            #: saved it as the family's newest; the box resumed from it, prepared
            box = boxes.Box.from_json(state["box"])
            if not reach(settings, box.address):
                raise SystemExit(f"gpu: the box {box.id} took no ssh key after its image was saved")
        if ssh(settings, box.address, prepared, 60).returncode:
            if state.get("start") and state.get("cold") is None:
                #: a box booted from an image this recipe has not prepared: its cold start, when it comes, is a fresh one
                state["start"]["kind"] = "fresh"
                #: and its warm-up is owed to the start that finds it prepared (it runs before the worker, never here)
                state["start"]["warm_owed"] = cold_now or state["start"].get("warm_owed", False)
            print("gpu: the box's image is not prepared by this recipe: `bazel --gpu prepare` runs it on the box",
                  file=sys.stderr)
            write_state(state, name)
            return 3
        if not hasattr(provider, "setup"):
            #: WHAT THE BOX'S HOST AGENT OFFERS: its platforms grant the clock lock exactly when it offers it
            from fsla_devtools import agent

            said = ssh(settings, box.address, f"{agent.INSTALLED} offers 2>/dev/null || true", 60).stdout.strip()
            state["agent"] = None
            with contextlib.suppress(ValueError, IndexError):
                state["agent"] = json.loads(said.splitlines()[-1])
            hello = state["agent"] or {}
            print(f"gpu: the box's host agent: {agent.describe(hello) if hello.get('ok') else 'none'}", file=sys.stderr)
            #: the box's own idle guard holds this hold from now, whatever becomes of this machine
            bound = hold_bound(provider, settings, book, state["box"], minutes)
            write_hold(settings, box.address, commanded(
                book.hold(provider.cold_start_secs, settings, provider.avoids, bound, state.get("cold_starts", [])),
                None if idle_hold is None else (idle_hold, time.time()), bound))
        owed = bool(state.get("start") and state["start"].pop("warm_owed", False))
        if (cold_now or owed) and not hasattr(provider, "warm"):
            #: THE WARM-UP on the box, before its worker starts (its store loads what is on its disk at its start); a
            #: start that stopped at an unprepared image owes it to this one (live, 2026-11-29: a fresh box from an
            #: image of an earlier recipe was prepared by hand and its worker started on a store nothing warmed)
            warmed = warm(kind, provider, settings, book, box.address)
            if warmed:
                state["start"]["warm"] = warmed
                write_state(state, name)
        #: NO ROUTER START HERE (T337): a start on demand is the router's own (its placer's child, the router's code), and
        #: a start by hand is the owner's code after the front door's `router.ensure` (`front_door.main`); box code that
        #: started the router would restart it from inside it, and ran the front door's hand-off under the router
        pids = open_tunnel(settings, box.address, entry, name)
        state["tunnel"], state["tunnels"] = pids[0], pids[1:]
        write_state(state, name)
        try:
            _worker_up(settings, box.address, entry, provider)
        except SystemExit:
            #: a box with no worker is no warm worker: its tunnel closed, so the router never places a step on it
            close_tunnel(state)
            write_state(state, name)
            raise
        if not registered(settings, box.address, provider=provider):
            print("gpu: the worker has not registered yet (`bazel --gpu status`)", file=sys.stderr)
        else:
            _mark(state, "worker registered")
            boxlog.event("ready", kind, box.id, box.name)
            #: the cold start's clock: its start's request, the worker registered; its first action's staging ends it
            #: (`mind`); a live worker reused (a tunnel reopened) is no cold start and records nothing
            if state.get("start") and state.get("cold") is None:
                state["registered_at"] = time.time()
        state["minder"] = _arm_minder(name)
        write_state(state, name)
    return 0


def _box(state: dict | None) -> boxes.Box:
    if not state:
        raise SystemExit("bazel --gpu: no box (bazel --gpu start)")
    return boxes.Box.from_json(state["box"])


def stop(kind: str | None = None) -> int:
    from fsla_devtools.locks import host

    kind, settings, _, entry = _served(kind)
    name = entry["name"]
    provider = priced_provider(kind, settings)
    with host.file_lock(_lock(name), label="gpu stop"):
        state = read_state(name)
        box = _box(state)
        if not provider.stops:
            raise SystemExit(f"a {kind} box is not stopped (its provider bills a stopped one, or has none): "
                             f"bazel --gpu --provider {kind} destroy")
        _log_egress(name, kind, settings, state, provider)
        close_tunnel(state)
        status = provider.stop(box)
        stopped = time.time()
        minutes = (stopped - box.created) / 60.0
        running = (box.running_secs + (stopped - box.running_since if box.running_since else 0.0)) / 60.0
        boxlog.event("stop", kind, box.id, box.name, minutes=round(minutes, 1), running_minutes=round(running, 1),
                     dollars=provider.cost(running, minutes))
        state["state"], state["box"] = "stopped", box.to_json()
        _mark(state, "stopped")
        write_state(state, name)
        print(f"gpu: box {box.id} {status.state} (verified {status.verified}); `bazel --gpu start` resumes it")
    return 0


def _end(settings: dict, provider: object, box: boxes.Box, state: dict) -> None:
    """The session's end on a running box whose provider has one (`worker["end"]`), its reply printed and kept."""
    command = _commands(provider).get("end")
    if not command or state.get("state") != "running" or not box.address:
        return
    try:
        done = ssh(settings, box.address, command, 900)
    except subprocess.TimeoutExpired:
        print("gpu: the session's end timed out on the box", file=sys.stderr)
        return
    reply = (done.stdout.strip().splitlines() or [""])[-1]
    print(f"gpu: the session's end (exit {done.returncode}): {reply or done.stderr[-300:]}", file=sys.stderr)
    with contextlib.suppress(ValueError):
        state["end"] = json.loads(reply)


def destroy(kind: str | None = None, *, expired: str | None = None) -> int:
    """Destroy the box. `expired` (the router's: T415) names why it is destroyed unasked -- it was stopped past its
    entry's limit -- and then the box is destroyed only if, under the box's lock, it is still STOPPED (two reads): a
    start that resumed it meanwhile wins."""
    from fsla_devtools.locks import host

    kind, settings, _, entry = _served(kind)
    name = entry["name"]
    provider = priced_provider(kind, settings)
    with host.file_lock(_lock(name), label="gpu destroy"):
        state = read_state(name)
        box = _box(state)
        if expired:
            seen = provider.status(box)
            if not (seen.state == "STOPPED" and seen.verified and state.get("state") in ("stopped", "running")):
                print(f"gpu: the {name} box {box.id} is no longer stopped ({seen.state}): not destroyed", flush=True)
                return 1
            state["destroyed_for"] = expired
        _log_egress(name, kind, settings, state, provider)
        _end(settings, provider, box, state)
        close_tunnel(state)
        gone = provider.destroy(box)
        minutes, running, dollars, book = _book_session(kind, settings, provider, state, box, gone)
        if not gone:
            state["box"] = box.to_json()
            write_state(state, name)
            raise SystemExit(f"gpu: box {box.id} or its disk STILL PRESENT after the deletes: its watchdog stays armed; "
                             "delete them by hand")
        write_state(None, name)
        print(f"gpu: {kind} box {box.id} gone (two reads), {minutes:.1f} min ({running:.1f} running), at most "
              f"${dollars:.2f}; {book.summary()}")
    return 0


def session_price(provider: object, running: float, minutes: float) -> dict:
    """How a session's dollars were made, for its record in the book (ACTUAL DOLLARS): `capped`, the same minutes at the
    cap prices the book once booked at; `price_dph`, the real price of a running hour it was counted at and its
    `price_source`, and `priced` "price" -- or none of the last three where the provider's price was not read, the
    session then at its cap prices, to be repriced by its provider's bill (`Book.reconcile`)."""
    capped = provider.capped(running, minutes) if hasattr(provider, "capped") else None
    out = {"capped": capped} if capped is not None else {}
    found = getattr(provider, "price_read", None)
    if found:
        out.update({"price_dph": found.dph, "price_source": found.source, "priced": "price"})
    return out


def _book_session(kind: str, settings: dict, provider: object, state: dict, box: boxes.Box,
                  gone: bool) -> tuple[float, float, float, boxes.Book]:
    """A box's session booked (`destroy`, and a start that finds its recorded box ended itself): its minutes, running
    minutes and dollars, and the book."""
    minutes = (time.time() - box.created) / 60.0
    running = box.running_secs / 60.0
    if getattr(provider, "ends_at_cap", False) and state.get("minutes"):
        #: a box its provider ends at the cap (Modal's sandbox) ran no longer than the cap, however late it is booked
        minutes, running = min(minutes, state["minutes"] + 1), min(running, state["minutes"] + 1)
    dollars = provider.cost(running, minutes)
    book = boxes.book(kind, settings)
    book.record({
        "vm": box.id, "name": box.name, "purpose": state.get("purpose", "bazel --gpu"), "minutes": round(minutes, 1),
        "running_minutes": round(running, 1), "dollars": dollars, "gone": gone, "phases": box.phases,
        **session_price(provider, running, minutes),
        **({"image": state["image"]} if state.get("image") else {}),
        **({"end": state["end"]} if state.get("end") else {}),
        **({"destroyed_for": state["destroyed_for"]} if state.get("destroyed_for") else {}),
        **({"cold_starts": state["cold_starts"]} if state.get("cold_starts") else {}),
        **({"idle_minutes": round(state["idle_secs"] / 60, 1)} if state.get("idle_secs") else {}),
        **({"buildbuddy": state["buildbuddy"]} if state.get("buildbuddy") else {})})
    boxlog.event("end", kind, box.id, box.name, minutes=round(minutes, 1), running_minutes=round(running, 1),
                 dollars=dollars, gone=gone, **({"by": "stopped_expiry", "reason": state["destroyed_for"]}
                                                 if state.get("destroyed_for") else {}))
    print(f"gpu: the book {book.path}: {book.publish(f'{kind} box {box.id}: its session booked')}", file=sys.stderr)
    return minutes, running, dollars, book


def worker_pin() -> str | None:
    """THE WORKER A START BRINGS UP, by the NativeLink release pinned (`pins/nativelink_pin.json`: the first 12 of its
    asset digest): a start sample carries it (`pin`), and a sample under another stands for another staging
    (fsla_devtools.graph.placement.start_medians)."""
    try:
        return str(pinned.read_pin("nativelink")["asset_sha256"])[:12]
    except (OSError, KeyError, ValueError):
        return None


def image_note(kind: str) -> Path:
    """The recipe the provider's newest saved image holds, noted beside the box states (`note_image`)."""
    return state_path(kind).with_name(f"image-{kind}.json")


def note_image(kind: str, recipe: str) -> None:
    """The recipe a saved image was prepared by, noted for the placer (it prices an image rebuild without listing the
    provider's images)."""
    image_note(kind).write_text(json.dumps({"recipe": recipe, "at": round(time.time())}))


def saved_recipe(kind: str) -> str | None:
    try:
        return json.loads(image_note(kind).read_text()).get("recipe")
    except (OSError, ValueError, AttributeError):
        return None


def rebuild_owed(entry: dict, state: dict | None) -> bool:
    """WHETHER A START ON THIS ENTRY WOULD REBUILD THE IMAGE: the recipe now (`recipe_digest_of` its platforms' grants)
    is not the one that prepared what the start boots -- a stopped box's own (`state["recipe"]`), else the provider's
    newest saved image (`note_image`; a box of no record is judged by it). False where none is recorded: unknown is not
    priced."""
    kind = entry["kind"]
    have = (state or {}).get("recipe") if (state or {}).get("state") == "stopped" else None
    have = have or saved_recipe(kind)
    if not have:
        return False
    names = [p["name"] for p in entry.get("platforms") or [] if isinstance(p, dict) and "name" in p]
    return have != recipe_digest_of(grants_of(names))


def image(family: str, kind: str | None = None) -> int:
    from fsla_devtools.locks import host

    kind, settings, names, entry = _served(kind)
    name = entry["name"]
    provider = priced_provider(kind, settings)
    with host.file_lock(_lock(name), label="gpu image"):
        state = read_state(name)
        box = _box(state)
        if state.get("state") == "running" and box.address:
            ssh(settings, box.address, "systemctl stop fsla-box-worker.service; docker ps -q | xargs -r docker stop; "
                "shutdown -c 2>/dev/null; sync", 180)
        close_tunnel(state)
        made = provider.save_image(box, family, recipe_digest_of(grants_of(names)))
        note_image(kind, recipe_digest_of(grants_of(names)))
        state["state"], state["box"], state["image"] = "stopped", box.to_json(), made
        state["recipe"] = recipe_digest_of(grants_of(names))
        boxlog.event("stop", kind, box.id, box.name, image=made)
        _mark(state, "image saved")
        write_state(state, name)
        print(f"gpu: image {made} of family {family} from box {box.id}'s disk; the box is stopped")
    return 0


def refreshed(name: str, provider: object, settings: dict, names: list[str], state: dict, box: boxes.Box) -> bool:
    """A STALE IMAGE PREPARED AND SAVED BY THE START ITSELF (amendment 8): a box of a provider that saves images
    (`save_image`, Nebius) booted from an image an earlier recipe prepared runs this recipe now (`prepare_script`), is
    saved as its family's newest image labelled by the recipe's digest, the family pruned to its last two
    (`prune_images`), and resumed from its own disk -- so the next start boots prepared; False where the provider saves
    no image (Modal's sandbox is set up at every start) or the recipe failed (the start then stops naming `prepare`)."""
    if hasattr(provider, "setup") or not hasattr(provider, "save_image") or not settings.get("image"):
        return False
    grants = grants_of(names)
    print("gpu: the box's image is of an earlier recipe: the start prepares it and saves the new image", file=sys.stderr)
    done = subprocess.run(ssh_argv(settings, box.address, "bash -s"), input=prepare_script(grants), text=True,
                          capture_output=True, timeout=1800)
    if done.returncode:
        #: the whole run kept beside the box's state, its last step's diagnosis (the sandbox check's proc mounts) printed
        kept = state_path(name).with_name(f"prepare-{name}.log")
        kept.write_text(done.stdout + "\n-- stderr --\n" + done.stderr)
        print(f"gpu: the recipe failed on the box (exit {done.returncode}); its output is in {kept}; the end of its "
              f"stderr:\n{done.stderr[-4000:]}", file=sys.stderr)
        return False
    close_tunnel(state)
    made = provider.save_image(box, settings["image"], recipe_digest_of(grants))
    pruned = provider.prune_images(settings["image"]) if hasattr(provider, "prune_images") else []
    resumed = provider.resume(box)
    state["box"], state["image"] = resumed.to_json(), made
    #: THE START REBUILT THE IMAGE: its sample is of that kind (`placement.start_medians`), and the placer finds the image
    #: and this box at the recipe now
    state["recipe"] = recipe_digest_of(grants)
    note_image(box.kind, recipe_digest_of(grants))
    if state.get("start"):
        state["start"]["rebuilt"] = True
    _mark(state, "image saved")
    write_state(state, name)
    print(f"gpu: image {made} saved to family {settings['image']} (recipe {recipe_digest_of(grants)[:12]}); "
          f"{len(pruned)} older deleted; the box resumed", file=sys.stderr)
    return True


def prepare(kind: str | None = None) -> int:
    kind, settings, names, entry = _served(kind)
    name = entry["name"]
    state = read_state(name)
    box = _box(state)
    if state.get("state") != "running" or not box.address:
        raise SystemExit("bazel --gpu prepare: the box is not running")
    grants = grants_of(names)
    t0 = time.time()
    done = subprocess.run(ssh_argv(settings, box.address, "bash -s"), input=prepare_script(grants), text=True,
                          timeout=1800)
    print(f"gpu: the recipe ran {time.time() - t0:.0f} s, exit {done.returncode}", file=sys.stderr)
    if done.returncode == 0:
        state["recipe"] = recipe_digest_of(grants)
        write_state(state, name)
    return done.returncode


def status(kind: str | None = None) -> int:
    kind, settings, names, entry = _served(kind)
    name = entry["name"]
    state = read_state(name)
    if not state:
        print(f"gpu: no {name} box")
        return 0
    box = boxes.Box.from_json(state["box"])
    provider = priced_provider(kind, settings)
    seen = provider.status(box)
    print(f"gpu: {name} box {box.id} ({box.name}): {seen.state} at {seen.address} (verified {seen.verified}); this "
          f"machine says {state['state']}; tunnel "
          f"{'open, pid ' + str(state['tunnel']) if _alive(state.get('tunnel')) else 'closed'}; "
          f"platforms {names} {'registered' if up(state) else 'not registered'}")
    print("gpu: phases (s from the ask): " + ", ".join(f"{k} {v}" for k, v in box.phases.items()))
    if seen.state == "RUNNING" and seen.address:
        worker = ssh(settings, seen.address, f"{_commands(provider)['active']}; "
                     f"curl -s -o /dev/null -w '%{{http_code}}' http://127.0.0.1:{BOX_HEALTH}/status", 60)
        print(f"gpu: worker {' '.join(worker.stdout.split())}")
        _log_egress(name, kind, settings, state, provider)
    book = boxes.book(kind, settings)
    if state.get("state") == "running":
        #: the session still running counts its minutes at the real price (it is booked when it ends)
        running = box.running_secs + (time.time() - box.running_since if box.running_since else 0.0)
        found = getattr(provider, "price_read", None)
        print(f"gpu: this session so far ${provider.cost(running / 60, (time.time() - box.created) / 60):.2f}, "
              f"counted at " + (f"${found.dph:.2f} a running hour ({found.source})" if found else "the cap prices"))
    print(f"gpu: {book.summary()}, ${book.month():.2f} this month")
    return 0


def main(argv: list[str]) -> int:
    """`bazel --gpu [--provider KIND] start [--minutes N] | boxes | status | stop | destroy | image FAMILY | prepare | ssh
    COMMAND`."""
    ap = argparse.ArgumentParser(prog="bazel --gpu", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--provider", help="the provider entry of this kind, or one of its boxes (`nebius-2`; default: the first)")
    sub = ap.add_subparsers(dest="action", required=True)
    p = sub.add_parser("start", help="start (or resume) the box, open the tunnel, start its worker")
    p.add_argument("--minutes", type=int, help="this start's cap (default: the provider's `minutes`)")
    p.add_argument("--command", help="the id of the command whose step this start is for (the router's placer passes "
                   "it): in the box's name and the router's box log")
    p.add_argument("--idle-hold", type=int, help="seconds this start's command asked the box to stay after its last step "
                   "(0: none; the router's placer passes it, `--gpu_idle_hold`): a box that ends itself is given it")
    p.add_argument("--pid", type=int, help="that command's front door's process, for the router's box log")
    p.add_argument("--for-secs", type=int, help="a start on demand for one step of this timeout: its worst case is the "
                   "cold start, the step and the idle hold (the router's placement)")
    p = sub.add_parser("boxes", help="the boxes the router's log says are up now, with their state and idle time")
    p.add_argument("--json", action="store_true")
    sub.add_parser("price", help="the provider's price: its source of truth's, else its estimate, and the config's")
    p = sub.add_parser("reconcile", help="reconcile the provider's book against its billed total, where its API gives "
                       "one (the sessions its bill names repriced at their billed dollars), and the placer's holds "
                       "against its live steps")
    p.add_argument("--force", action="store_true", help="read the bill again though it was read today")
    sub.add_parser("status", help="the box by its provider's two reads, the tunnel and the worker")
    sub.add_parser("stop", help="close the tunnel and stop the box, keeping its disk")
    sub.add_parser("destroy", help="end its session, close the tunnel, destroy the box and its disk (two reads) and "
                   "book the session")
    p = sub.add_parser("image", help="stop the box and save its boot disk as an image of FAMILY (the warm image)")
    p.add_argument("family")
    sub.add_parser("prepare", help="run the prepared image's recipe on the running box")
    sub.add_parser("mind", help="(armed by start) record the box's cold start and stop it after its idle hold")
    p = sub.add_parser("ssh", help="run a command on the box as root")
    p.add_argument("command", nargs=argparse.REMAINDER)
    a = ap.parse_args(argv)
    if a.action == "start":
        try:
            return start(a.minutes, a.provider, a.for_secs, a.command, a.pid, a.idle_hold)
        except boxes.Preempted as gone:
            print(f"gpu: {gone}", file=sys.stderr)
            return boxes.PREEMPTED_EXIT
    if a.action == "boxes":
        return boxlog.report(a.json)
    if a.action in ("price", "reconcile"):
        from fsla_devtools.graph import placement

        kind, settings, _, _ = _served(a.provider)
        provider = boxes.provider(kind, settings)
        if a.action == "price":
            found = provider.price()
            print(f"gpu: {kind}'s price ${found.dph:.4f} a running hour ({found.source})"
                  + (f"; the machine config's price_dph ${settings['price_dph']:.4f} replaces it"
                     if settings.get("price_dph") is not None else ""))
        else:
            print(f"gpu: {kind}'s book {placement.reconcile(kind, settings, provider, force=a.force)}")
            _reap_holds()
        return 0
    if a.action == "ssh":
        _, settings, _, entry = _served(a.provider)
        box = _box(read_state(entry["name"]))
        #: the words as one remote command line, as ssh takes it (a quoted word stays quoted)
        return subprocess.run(ssh_argv(settings, box.address, " ".join(a.command))).returncode
    if a.action == "image":
        return image(a.family, a.provider)
    if a.action == "status" and not a.provider:
        #: every box of every provider entry (`max_boxes`), each by its own name
        from fsla_devtools.graph import router

        routing = router.settings()
        found = [e["name"] for e in (router.providers(routing) if routing else [])]
        return max([status(name) for name in found] or [status(None)])
    return {"status": status, "stop": stop, "destroy": destroy, "prepare": prepare, "mind": mind}[a.action](a.provider)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))


__all__ = ["BOX_ROOT", "grants_of", "main", "prepare_script", "provider_entry", "tunnel_argv", "up",
           "worker_config"]
