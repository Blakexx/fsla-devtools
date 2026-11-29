"""THE GPU BOX, on the router (README.md#gpu-boxes): a box of a router's provider (fsla_devtools.graph.boxes) whose
NativeLink worker serves that provider's GPU platforms, `bazel --gpu start|status|stop|destroy|image|prepare|ssh`.

The router serves each provider entry (`host.router`'s `{"<kind>": {settings}, "platforms": [names]}`) as a simple
scheduler and one server on 127.0.0.1 at `worker_port` (the router's port + 10 + the entry's index): the worker API,
and the router's own copy of its cache as the boxes' CAS and AC, never written through to BuildBuddy
(fsla_devtools.graph.router: `providers`, `worker_properties`, the contract this module writes the worker from). The
box runs NativeLink's worker (`worker_config`), which dials that server through the tunnel the front door opens, and
keeps the CAS it executes from on its own disk (seeded by the prepared image, so the environment's gigabytes do not
cross the home link again): a blob it lacks it reads from the router, and its outputs and action results it writes
there. The box's platforms register only while its box is up (`up`); under a router of boxes alone (no default route)
an action of Bazel's host platform stays on this machine (fsla_devtools.graph.platforms.rc_lines).

THE TUNNEL is ssh from this machine, the box needing no port but ssh: `-R <worker_port>`, so the worker reaches the
router's server at 127.0.0.1 on the box. It is opened after the box is verified up and closed before it stops or is
destroyed.

THE PREPARED IMAGE (`prepare_script`, run on a box by `bazel --gpu prepare`, saved by `bazel --gpu image FAMILY`): the
provider's GPU image (its driver) with Docker and the NVIDIA runtime, the pinned devbox_base an action runs in
(`fsla-box-action`, the worker's entrypoint: the GPU's libraries and devices mounted read-only by the runtime, no
network), the pinned NativeLink, and the box's guards at boot per its platforms' grants: the SM clock held at its
maximum (`gpu_clock_lock`) and the driver's counters open to every user (`gpu_counters`). An action never gets a
privilege.

A PROVIDER WITH NO PREPARED IMAGE (Modal, fsla_devtools.graph.box_modal) brings its own: its `setup` script goes in
over ssh before the worker starts, its `worker` commands replace systemd's, its `volume` (a filesystem that outlives the
box) is a CAS tier between the box's disk and the router, and its session's end (`worker["end"]`: the Volume's last use
and its bound) runs before it is destroyed.

THE LIFETIME (minimal; the front door's start on demand and idle hold are the next part): `start` is refused when the
provider's spend book plus its worst case passes the ceiling (or the provider's own caps, `limits`); the provider's
watchdog ends the box at `minutes`, and the box holds its own `shutdown -h` at the same cap; `stop` keeps its disk where
the provider bills a stopped box for its disk alone, and `start` resumes it; `destroy` books the session. One box a
provider entry: `--provider KIND` names one, by default the router's first; each has its state
(`host.build_cache`'s `gpu/<kind>.json`), and the platforms of every box up register.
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
from fsla_devtools.graph import boxes

#: the box's layout: its CAS and the actions' directories on one filesystem (the worker hardlinks between them)
BOX_ROOT = "/var/lib/fsla-box"
BOX_CONFIG = "/etc/fsla-box/worker.json"
BOX_CAS_GB = 40
#: the box worker's health listener, on the box's loopback
BOX_HEALTH = 50081
#: the worker's connections to the router through the tunnel: a blob it lacks costs a round trip or two to the desk, so
#: its fetches are many in flight at once over several connections, not one (measured on Modal, 2026-11-29: one
#: connection fetched 36 blobs a second)
TUNNEL_CONNECTIONS = 16
#: an action's longest run on the box, seconds (NativeLink's default is 20 minutes)
ACTION_SECS = 3600
GIB = 1024**3
LOCK = "gpu"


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
    """The grants of the `host.gpu_platforms` entries named."""
    return {g for p in config.machine("host.gpu_platforms") or [] if p["name"] in names for g in p.get("grants", [])}


def worker_config(provider: dict, volume: str | None = None) -> dict:
    """NativeLink's config on the box, from the router's contract: its CAS a filesystem store over the router's copy
    (the provider's server, through the tunnel) -- with a `volume` (a filesystem that outlives the box), a filesystem
    store there between the two, evicting nothing itself (its provider bounds it) --, its action results written to the
    router's AC there, the worker on that server's worker API with `router.worker_properties`, each action through
    `fsla-box-action`."""
    from fsla_devtools.graph import router

    desk = f"grpc://127.0.0.1:{provider['worker_port']}"
    grpc = {"instance_name": "", "endpoints": [{"address": desk}], "connections_per_endpoint": TUNNEL_CONNECTIONS}
    names = [p["name"] for p in provider["platforms"]]
    slow: dict = {"ref_store": {"name": "ROUTER_CAS"}}
    if volume:
        slow = {"fast_slow": {"fast": {"filesystem": {"content_path": f"{volume}/cas", "temp_path": f"{volume}/tmp-cas",
                                                      "eviction_policy": {"max_bytes": 0}}},
                              "slow": slow}}
    return {
        "stores": [
            {"name": "ROUTER_CAS", "grpc": {**grpc, "store_type": "cas"}},
            {"name": "ROUTER_AC", "grpc": {**grpc, "store_type": "ac"}},
            {"name": "BOX_CAS", "fast_slow": {
                "fast": {"filesystem": {"content_path": f"{BOX_ROOT}/cas", "temp_path": f"{BOX_ROOT}/tmp-cas",
                                        "eviction_policy": {"max_bytes": BOX_CAS_GB * GIB}}},
                "slow": slow}},
        ],
        "workers": [{"local": {
            "name": "-".join(names) + "-",
            "worker_api_endpoint": {"uri": desk},
            "cas_fast_slow_store": "BOX_CAS",
            "upload_action_result": {"ac_store": "ROUTER_AC"},
            "work_directory": f"{BOX_ROOT}/work",
            "entrypoint": "/usr/local/bin/fsla-box-action",
            "max_action_timeout_s": ACTION_SECS,
            "platform_properties": router.worker_properties(provider),
        }}],
        "servers": [{"name": "health", "listener": {"http": {"socket_address": f"127.0.0.1:{BOX_HEALTH}"}},
                     "services": {"health": {}}}],
    }


# -- the prepared image ----------------------------------------------------------------------------------------------

_ACTION = r"""#!/bin/bash
# AN ACTION ON THE BOX (NativeLink's entrypoint, written by fsla_devtools.graph.gpu.prepare_script): the action's command
# in the pinned devbox_base image, its directory at the same path, its environment (NativeLink clears the worker's), the
# GPU's libraries and devices mounted read-only by the NVIDIA runtime, no network, no privilege
set -euo pipefail
env_args=()
while IFS= read -r -d '' kv; do
  case ${kv%%=*} in PWD|OLDPWD|SHLVL|_) ;; *) env_args+=(--env "${kv%%=*}") ;; esac
done < <(env -0)
exec docker run --rm --init --gpus all --ipc=host --network none --ulimit memlock=-1 \
  -v @ROOT@/work:@ROOT@/work -w "$PWD" "${env_args[@]}" "$(cat /etc/fsla-box/action-image)" "$@"
"""

_WORKER_UNIT = """[Unit]
Description=fsla box: NativeLink's worker, dialing the router through the front door's tunnel
After=docker.service network-online.target
ConditionPathExists=@CONFIG@

[Service]
ExecStart=/usr/local/bin/nativelink @CONFIG@
Restart=always
RestartSec=3
Environment=RUST_LOG=info NO_COLOR=1

[Install]
WantedBy=multi-user.target
"""

_CLOCK = """#!/bin/bash
# THE BOX'S CLOCK GUARD (fsla-box-clock.service, at boot): the SM clock held at the card's maximum, what it reads after
nvidia-smi -pm 1
f=$(nvidia-smi --query-gpu=clocks.max.sm --format=csv,noheader,nounits | head -1 | tr -dc 0-9)
nvidia-smi -lgc "$f,$f"
nvidia-smi --query-gpu=clocks.sm,clocks.max.sm --format=csv,noheader > @ROOT@/clock.txt
"""

_CLOCK_UNIT = """[Unit]
Description=fsla box: the SM clock held at its maximum (the platform grants gpu_clock_lock)
After=nvidia-persistenced.service

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/usr/local/bin/fsla-box-clock

[Install]
WantedBy=multi-user.target
"""


def prepare_script(grants: set[str]) -> str:
    """The prepared image's recipe, run as root on a box (idempotent): Docker and the NVIDIA runtime where the image
    lacks them, the pinned devbox_base, the pinned NativeLink, the action's entrypoint, the worker's unit, and the
    guards the platforms grant."""
    base = pinned.read_pin("devbox_base")
    image = f"{base['image']}@{base['digest']}"
    nl = pinned.read_pin("nativelink")

    def heredoc(path: str, text: str, mode: str = "0644") -> str:
        return f"cat > {path} <<'FSLA_EOF'\n{text.rstrip()}\nFSLA_EOF\nchmod {mode} {path}\n"

    clock = ("step clock\n" + heredoc("/usr/local/bin/fsla-box-clock", _CLOCK.replace("@ROOT@", BOX_ROOT), "0755")
             + heredoc("/etc/systemd/system/fsla-box-clock.service", _CLOCK_UNIT)
             + "systemctl daemon-reload; systemctl enable --now fsla-box-clock.service\ncat " + BOX_ROOT + "/clock.txt\n"
             ) if "gpu_clock_lock" in grants else ""
    counters = (
        "step counters\n"
        "echo 'options nvidia NVreg_RestrictProfilingToAdminUsers=0' > /etc/modprobe.d/fsla-box-profiling.conf\n"
        "if grep -q 'RmProfilingAdminOnly: 1' /proc/driver/nvidia/params 2>/dev/null; then\n"
        "  # the setting is read at the module's load: reloaded now where nothing holds it, else at the next boot\n"
        "  (systemctl stop nvidia-persistenced 2>/dev/null; rmmod nvidia_uvm nvidia_drm nvidia_modeset nvidia && "
        "modprobe nvidia && modprobe nvidia_uvm; systemctl start nvidia-persistenced 2>/dev/null; true)\n"
        "fi\n"
        "grep RmProfilingAdminOnly /proc/driver/nvidia/params || true\n") if "gpu_counters" in grants else ""
    return (
        "#!/bin/bash\n"
        "# THE BOX'S PREPARED IMAGE (fsla_devtools.graph.gpu.prepare_script, `bazel --gpu prepare`): run as root on a box\n"
        "# booted from the provider's GPU image or one this made; idempotent\n"
        "set -euo pipefail\nexport DEBIAN_FRONTEND=noninteractive\n"
        "step() { echo \"== $1 ($(date -u +%T))\"; }\n"
        f"mkdir -p {BOX_ROOT}/cas {BOX_ROOT}/tmp-cas {BOX_ROOT}/work /etc/fsla-box\n"
        "step docker\n"
        "if ! command -v docker >/dev/null; then apt-get update -qq && apt-get install -y -qq docker.io >/dev/null; "
        "systemctl enable --now docker; fi\n"
        "if ! docker info 2>/dev/null | grep -qi nvidia; then\n"
        "  if ! command -v nvidia-ctk >/dev/null; then\n"
        "    curl -fsSL https://nvidia.github.io/libnvidia-container/gpgkey | gpg --dearmor --yes -o "
        "/usr/share/keyrings/nvidia-container-toolkit-keyring.gpg\n"
        "    curl -fsSL https://nvidia.github.io/libnvidia-container/stable/deb/nvidia-container-toolkit.list | sed "
        "'s#deb https://#deb [signed-by=/usr/share/keyrings/nvidia-container-toolkit-keyring.gpg] https://#g' > "
        "/etc/apt/sources.list.d/nvidia-container-toolkit.list\n"
        "    apt-get update -qq && apt-get install -y -qq nvidia-container-toolkit >/dev/null\n"
        "  fi\n"
        "  nvidia-ctk runtime configure --runtime=docker >/dev/null && systemctl restart docker\n"
        "fi\n"
        "docker --version\n"
        "step image\n"
        f"docker pull -q {image}\n"
        f"echo {image} > /etc/fsla-box/action-image\n"
        "step nativelink\n"
        f"if ! /usr/local/bin/nativelink --version 2>/dev/null | grep -qx '{nl['version_string']}'; then\n"
        f"  curl -fsSL -o /tmp/nativelink.tar.gz {nl['release_url']}\n"
        f"  echo '{nl['asset_sha256']}  /tmp/nativelink.tar.gz' | sha256sum -c - >/dev/null\n"
        "  rm -rf /tmp/nativelink && mkdir -p /tmp/nativelink && tar -xzf /tmp/nativelink.tar.gz -C /tmp/nativelink\n"
        "  # a release with no folder of its own unpacks its binary at the top (fsla_devtools.pinned.install)\n"
        f"  b=/tmp/nativelink/{nl['archive_root']}/{nl['binary_path']}\n"
        f"  [ -f \"$b\" ] || b=/tmp/nativelink/{nl['binary_path']}\n"
        "  install -m 0755 \"$b\" /usr/local/bin/nativelink\n"
        "fi\n"
        "/usr/local/bin/nativelink --version\n"
        "step units\n"
        + heredoc("/usr/local/bin/fsla-box-action", _ACTION.replace("@ROOT@", BOX_ROOT), "0755")
        + heredoc("/etc/systemd/system/fsla-box-worker.service", _WORKER_UNIT.replace("@CONFIG@", BOX_CONFIG))
        + "systemctl daemon-reload; systemctl enable fsla-box-worker.service\n"
        + clock + counters
        + "step check\n"
        f"docker run --rm --gpus all --network none {image} bash -c 'nvidia-smi --query-gpu=name,driver_version "
        "--format=csv,noheader'\n"
        "echo prepared\n")


# -- the state -------------------------------------------------------------------------------------------------------


def _kinds() -> list[str]:
    """The kinds of the router's provider entries, in their order (none off the router)."""
    from fsla_devtools.graph import router

    routing = router.settings() if config.machine("host.remote") == "router" else None
    return [router.kind_of(e) for e in routing["executors"] if router.kind_of(e) in router.PROVIDERS] if routing else []


def _kind(kind: str | None) -> str:
    if kind:
        return kind
    kinds = _kinds()
    return kinds[0] if kinds else "box"


def state_path(kind: str | None = None) -> Path:
    """A provider's box's state (`gpu/<kind>.json`)."""
    return Path(config.machine("host.build_cache")) / "gpu" / f"{_kind(kind)}.json"


#: the state of the one box a machine had before a provider entry held one each: read as its kind's until rewritten
LEGACY = "state.json"


def read_state(kind: str | None = None) -> dict | None:
    path = state_path(kind)
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        pass
    try:
        legacy = json.loads(path.with_name(LEGACY).read_text())
    except (OSError, ValueError):
        return None
    return legacy if legacy.get("kind") == _kind(kind) else None


def write_state(state: dict | None, kind: str | None = None) -> None:
    path = state_path(kind)
    if state is None:
        path.unlink(missing_ok=True)
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.{os.getpid()}")
        tmp.write_text(json.dumps(state, indent=1) + "\n")
        tmp.replace(path)
    legacy = path.with_name(LEGACY)
    try:
        if json.loads(legacy.read_text()).get("kind") == _kind(kind):
            legacy.unlink()
    except (OSError, ValueError):
        pass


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


def up(state: dict | None = None, kind: str | None = None) -> bool:
    """Whether the box is up for its platforms: running, by this machine's state, and its tunnel open."""
    state = state if state is not None else read_state(kind)
    return bool(state) and state.get("state") == "running" and _alive(state.get("tunnel"))


def up_platforms() -> set[str]:
    """The platforms whose box is up, every provider's (`fsla_devtools.graph.platforms` registers them)."""
    out: set[str] = set()
    for kind in dict.fromkeys(_kinds()):
        state = read_state(kind)
        if up(state):
            out |= set(state.get("platforms", []))
    return out


# -- ssh and the tunnel ----------------------------------------------------------------------------------------------

SSH_OPTIONS = ("-o", "IdentitiesOnly=yes", "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null",
               "-o", "LogLevel=ERROR", "-o", "ConnectTimeout=10", "-o", "ServerAliveInterval=15")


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


def reach(settings: dict, address: str, tries: int = 40) -> bool:
    """Root's ssh answers; where only the image's user does, root is given its key."""
    for i in range(tries):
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


def tunnel_argv(settings: dict, address: str, worker_port: int) -> list[str]:
    """The tunnel: the provider's server on the router (its worker API, CAS and AC), at the same port on the box's
    loopback."""
    host, port = _host_port(address)
    return ["ssh", "-i", settings["ssh_key"], *port, *SSH_OPTIONS, "-N", "-o", "ExitOnForwardFailure=yes",
            "-R", f"{worker_port}:127.0.0.1:{worker_port}", f"root@{host}"]


def open_tunnel(settings: dict, address: str, worker_port: int, kind: str | None = None) -> int:
    log = state_path(kind).with_name(f"tunnel-{_kind(kind)}.log")
    log.parent.mkdir(parents=True, exist_ok=True)
    with open(log, "ab") as out:
        proc = subprocess.Popen(tunnel_argv(settings, address, worker_port), stdin=subprocess.DEVNULL, stdout=out,
                                stderr=out, start_new_session=True)
    time.sleep(3)
    if proc.poll() is not None:
        raise SystemExit(f"the tunnel to {address} closed at once (exit {proc.returncode}); {log}")
    return proc.pid


def close_tunnel(state: dict) -> None:
    pid = state.get("tunnel")
    if _alive(pid):
        os.kill(pid, signal.SIGTERM)
        for _ in range(50):
            if not _alive(pid):
                break
            time.sleep(0.1)
    state["tunnel"] = None


# -- the lifecycle ---------------------------------------------------------------------------------------------------


def _served(kind: str | None = None) -> tuple[str, dict, list[str], dict]:
    """A provider entry of the router (`kind`'s, by default the first): its kind, its settings filled, its platforms'
    names, and the entry."""
    from fsla_devtools.graph import router

    routing = router.settings()
    found = [e for e in (router.providers(routing) if routing else []) if kind in (None, e["kind"])]
    if not found:
        raise SystemExit(f"bazel --gpu: host.router serves no {kind or 'box'} provider (README.md#gpu-boxes)")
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


def _worker_up(settings: dict, address: str, entry: dict, provider: object | None = None) -> None:
    """The worker's config on the box and the worker restarted on it."""
    text = json.dumps(worker_config(entry, getattr(provider, "volume", None)), indent=1)
    done = ssh(settings, address, f"mkdir -p /etc/fsla-box && cat > {BOX_CONFIG} && {_commands(provider)['restart']}",
               120, stdin=text)
    if done.returncode:
        raise SystemExit(f"the worker did not start on the box: {done.stderr[-600:]}")


def registered(settings: dict, address: str, secs: int = 120, provider: object | None = None) -> bool:
    """The box's worker connected to the router's worker API (its own log says so)."""
    deadline = time.time() + secs
    while time.time() < deadline:
        done = ssh(settings, address, _commands(provider)["registered"], 60)
        if done.returncode == 0 and done.stdout.strip() not in ("", "0"):
            return True
        time.sleep(3)
    return False


def start(minutes: int | None, kind: str | None = None) -> int:
    from fsla_devtools.graph import router
    from fsla_devtools.locks import host

    kind, settings, names, entry = _served(kind)
    provider = boxes.provider(kind, settings)
    minutes = minutes or settings["minutes"]
    book = boxes.Book(settings["book"])
    limits = provider.limits() if hasattr(provider, "limits") else {}
    #: the worst case past the cap: a minute where the provider ends the box itself, else five (its guest power-off,
    #: its watchdog)
    margin = 1 if getattr(provider, "ends_at_cap", False) else 5
    with host.file_lock(LOCK, label="gpu start"):
        state = read_state(kind)
        if up(state):
            print(f"gpu: the {kind} box {state['box']['id']} is up ({state['box']['address']})")
            return 0
        if state and state.get("state") == "running":
            #: a box this machine started whose tunnel is closed (a start that stopped short, a dropped tunnel): the
            #: same box, never a second one
            box = boxes.Box.from_json(state["box"])
            seen = provider.status(box)
            if seen.state != "RUNNING" or not seen.address:
                raise SystemExit(f"gpu: box {box.id} is {seen.state} (verified {seen.verified}), not running: "
                                 f"`bazel --gpu --provider {kind} status`, or `bazel --gpu --provider {kind} destroy`")
            box.address = seen.address
        elif state and state.get("state") == "stopped":
            book.refuse(provider.cost(minutes + margin, minutes + margin), **limits)
            box = provider.resume(boxes.Box.from_json(state["box"]))
            state["state"], state["box"] = "running", box.to_json()
            _mark(state, "resumed, running")
        else:
            book.refuse(provider.cost(minutes + margin, minutes + margin), **limits)
            box = provider.start(settings.get("image"), minutes)
            state = {"kind": kind, "box": box.to_json(), "state": "running", "platforms": names, "tunnel": None,
                     "minutes": minutes}
        write_state(state, kind)
        print(f"gpu: {kind} box {box.id} ({box.name}) at {box.address}: at most "
              f"${provider.cost(minutes + margin, minutes + margin):.2f}, capped at {minutes} min", file=sys.stderr)
        if not reach(settings, box.address):
            raise SystemExit(f"gpu: the box {box.id} took no ssh key: `bazel --gpu --provider {kind} destroy` ends it")
        _mark(state, "reached")
        #: THE BOX'S OWN BACKSTOP: a guest power-off at the cap (a stopped box, never restarted)
        ssh(settings, box.address, f"shutdown -h +{minutes} >/dev/null 2>&1 || true", 60)
        if hasattr(provider, "setup"):
            done = ssh(settings, box.address, "bash -s", 120, stdin=provider.setup(BOX_ROOT))
            if done.returncode:
                raise SystemExit(f"gpu: the box's setup failed (exit {done.returncode}): {done.stderr[-600:]}")
        if ssh(settings, box.address, "test -x /usr/local/bin/fsla-box-action", 60).returncode:
            print("gpu: the box's image is not prepared: `bazel --gpu prepare` runs the recipe on it", file=sys.stderr)
            write_state(state, kind)
            return 3
        router.ensure()
        state["tunnel"] = open_tunnel(settings, box.address, entry["worker_port"], kind)
        write_state(state, kind)
        _worker_up(settings, box.address, entry, provider)
        if not registered(settings, box.address, provider=provider):
            print("gpu: the worker has not registered yet (`bazel --gpu status`)", file=sys.stderr)
        else:
            _mark(state, "worker registered")
        write_state(state, kind)
    return 0


def _box(state: dict | None) -> boxes.Box:
    if not state:
        raise SystemExit("bazel --gpu: no box (bazel --gpu start)")
    return boxes.Box.from_json(state["box"])


def stop(kind: str | None = None) -> int:
    from fsla_devtools.locks import host

    kind, settings, _, _ = _served(kind)
    provider = boxes.provider(kind, settings)
    with host.file_lock(LOCK, label="gpu stop"):
        state = read_state(kind)
        box = _box(state)
        if not provider.stops:
            raise SystemExit(f"a {kind} box is not stopped (its provider bills a stopped one, or has none): "
                             f"bazel --gpu --provider {kind} destroy")
        close_tunnel(state)
        status = provider.stop(box)
        state["state"], state["box"] = "stopped", box.to_json()
        _mark(state, "stopped")
        write_state(state, kind)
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


def destroy(kind: str | None = None) -> int:
    from fsla_devtools.locks import host

    kind, settings, _, _ = _served(kind)
    provider = boxes.provider(kind, settings)
    with host.file_lock(LOCK, label="gpu destroy"):
        state = read_state(kind)
        box = _box(state)
        _end(settings, provider, box, state)
        close_tunnel(state)
        gone = provider.destroy(box)
        minutes = (time.time() - box.created) / 60.0
        running = box.running_secs / 60.0
        if getattr(provider, "ends_at_cap", False) and state.get("minutes"):
            #: a box its provider ends at the cap (Modal's sandbox) ran no longer than the cap, however late it is booked
            minutes, running = min(minutes, state["minutes"] + 1), min(running, state["minutes"] + 1)
        dollars = provider.cost(running, minutes)
        boxes.Book(settings["book"]).record({
            "vm": box.id, "name": box.name, "purpose": state.get("purpose", "bazel --gpu"), "minutes": round(minutes, 1),
            "running_minutes": round(running, 1), "dollars": dollars, "gone": gone, "phases": box.phases,
            **({"image": state["image"]} if state.get("image") else {}),
            **({"end": state["end"]} if state.get("end") else {})})
        if not gone:
            state["box"] = box.to_json()
            write_state(state, kind)
            raise SystemExit(f"gpu: box {box.id} or its disk STILL PRESENT after the deletes: its watchdog stays armed; "
                             "delete them by hand")
        write_state(None, kind)
        print(f"gpu: {kind} box {box.id} gone (two reads), {minutes:.1f} min ({running:.1f} running), at most "
              f"${dollars:.2f}; ${boxes.Book(settings['book']).spent():.2f} of the book's ceiling spent")
    return 0


def image(family: str, kind: str | None = None) -> int:
    from fsla_devtools.locks import host

    kind, settings, _, _ = _served(kind)
    provider = boxes.provider(kind, settings)
    with host.file_lock(LOCK, label="gpu image"):
        state = read_state(kind)
        box = _box(state)
        if state.get("state") == "running" and box.address:
            ssh(settings, box.address, "systemctl stop fsla-box-worker.service; docker ps -q | xargs -r docker stop; "
                "shutdown -c 2>/dev/null; sync", 180)
        close_tunnel(state)
        made = provider.save_image(box, family)
        state["state"], state["box"], state["image"] = "stopped", box.to_json(), made
        _mark(state, "image saved")
        write_state(state, kind)
        print(f"gpu: image {made} of family {family} from box {box.id}'s disk; the box is stopped")
    return 0


def prepare(kind: str | None = None) -> int:
    kind, settings, names, _ = _served(kind)
    state = read_state(kind)
    box = _box(state)
    if state.get("state") != "running" or not box.address:
        raise SystemExit("bazel --gpu prepare: the box is not running")
    grants = grants_of(names)
    t0 = time.time()
    done = subprocess.run(ssh_argv(settings, box.address, "bash -s"), input=prepare_script(grants), text=True,
                          timeout=1800)
    print(f"gpu: the recipe ran {time.time() - t0:.0f} s, exit {done.returncode}", file=sys.stderr)
    return done.returncode


def status(kind: str | None = None) -> int:
    kind, settings, names, _ = _served(kind)
    state = read_state(kind)
    if not state:
        print(f"gpu: no {kind} box")
        return 0
    box = boxes.Box.from_json(state["box"])
    provider = boxes.provider(kind, settings)
    seen = provider.status(box)
    print(f"gpu: {kind} box {box.id} ({box.name}): {seen.state} at {seen.address} (verified {seen.verified}); this "
          f"machine says {state['state']}; tunnel "
          f"{'open, pid ' + str(state['tunnel']) if _alive(state.get('tunnel')) else 'closed'}; "
          f"platforms {names} {'registered' if up(state) else 'not registered'}")
    print("gpu: phases (s from the ask): " + ", ".join(f"{k} {v}" for k, v in box.phases.items()))
    if seen.state == "RUNNING" and seen.address:
        worker = ssh(settings, seen.address, f"{_commands(provider)['active']}; "
                     f"curl -s -o /dev/null -w '%{{http_code}}' http://127.0.0.1:{BOX_HEALTH}/status", 60)
        print(f"gpu: worker {' '.join(worker.stdout.split())}")
    book = boxes.Book(settings["book"])
    print(f"gpu: the book: ${book.spent():.2f} spent of ${book.read()['ceiling']:.2f}, ${book.month():.2f} this month")
    return 0


def main(argv: list[str]) -> int:
    """`bazel --gpu [--provider KIND] start [--minutes N] | status | stop | destroy | image FAMILY | prepare | ssh
    COMMAND`."""
    ap = argparse.ArgumentParser(prog="bazel --gpu", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--provider", help="the router's provider entry of this kind (default: the first)")
    sub = ap.add_subparsers(dest="action", required=True)
    p = sub.add_parser("start", help="start (or resume) the box, open the tunnel, start its worker")
    p.add_argument("--minutes", type=int, help="this start's cap (default: the provider's `minutes`)")
    sub.add_parser("status", help="the box by its provider's two reads, the tunnel and the worker")
    sub.add_parser("stop", help="close the tunnel and stop the box, keeping its disk")
    sub.add_parser("destroy", help="end its session, close the tunnel, destroy the box and its disk (two reads) and "
                   "book the session")
    p = sub.add_parser("image", help="stop the box and save its boot disk as an image of FAMILY (the warm image)")
    p.add_argument("family")
    sub.add_parser("prepare", help="run the prepared image's recipe on the running box")
    p = sub.add_parser("ssh", help="run a command on the box as root")
    p.add_argument("command", nargs=argparse.REMAINDER)
    a = ap.parse_args(argv)
    if a.action == "start":
        return start(a.minutes, a.provider)
    if a.action == "ssh":
        kind, settings, _, _ = _served(a.provider)
        box = _box(read_state(kind))
        #: the words as one remote command line, as ssh takes it (a quoted word stays quoted)
        return subprocess.run(ssh_argv(settings, box.address, " ".join(a.command))).returncode
    if a.action == "image":
        return image(a.family, a.provider)
    return {"status": status, "stop": stop, "destroy": destroy, "prepare": prepare}[a.action](a.provider)


__all__ = ["BOX_ROOT", "grants_of", "main", "prepare_script", "provider_entry", "tunnel_argv", "up", "up_platforms",
           "worker_config"]
