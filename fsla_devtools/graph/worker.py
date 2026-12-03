"""THE ONE WORKER (Blake, 2026-11-29: one shape on every provider; every worker its own process on the machine that
executes, one program, one worker protocol): ONE IMAGE -- the pinned action environment (devbox_base, by its digest)
and a thin layer in its own folder (`LAYER`) -- and ONE LONG-LIVED CONTAINER a worker of it: the desk's one worker
(fsla_devtools.graph.router; Blake, 2026-12-02: all its cores, one memory part, every card offered), a box's
(fsla_devtools.graph.gpu), Modal's sandbox (fsla_devtools.graph.box_modal, whose sandbox is the container). Each
action runs inside it, under Bazel's linux-sandbox where its provider's entry asks (`SANDBOX`). An action's key names
the action environment's digest alone (its `container-image` property, the pinned devbox_base): the layer is the
worker's, never the action's.

THE LAYER (`layer_files`, `LAYER` in the image):
- `bin/nativelink`, the pinned NativeLink (its worker), and `bin/fsla-worker`, its launcher and the relays to the router
  (fsla_devtools.graph.worker_program);
- `bin/linux-sandbox`, the pinned Bazel's (pins/linux_sandbox_pin.json);
- `bin/fsla-host-agent`, the host agent's own file (fsla_devtools.agent.server): the entrypoint's client of the machine's
  agent, whose directory is mounted at its own path -- every action's locks are taken by its entrypoint, on every
  provider (amendment 5), and Modal runs the agent in its sandbox from the same file;
- `bin/fsla-action`, every action's entrypoint (`ACTION`), `bin/fsla-group` (its process group, `GROUP`) and
  `bin/fsla-deadline` (a box's end, fsla_devtools.graph.boxes.DEADLINE).

AN ACTION (`ACTION`), always hardened (amendment 2): the container's root filesystem is read-only and its network the
router's alone (fsla_devtools.graph.container); the action gets a fresh HOME and TMPDIR inside its own directory, runs
in a process group of its own, killed whole at its end, under its step's timeout (and a box's end).

THE WORKER ENFORCES EACH ACTION'S DECLARED NEEDS, IN ONE PLACE (Blake, 2026-11-29): before the action runs, its
entrypoint reads the needs in the action's own exec properties (`NEEDS_ENV`, handed by NativeLink as its environment)
and takes exactly those locks of the machine's host agent, on its own machine, for the whole action (`fsla-host-agent
hold`): the quiet lock, shared by every action and exclusive under `host_quiet`; on a GPU worker its card's GPU lock,
exclusive where the action asks the card to itself (`gpu_exclusive`, or every slot), shared else -- on the desk's one
worker, which holds every card (`action_env`'s `cards`), A GPU ACTION'S CARD is one that serves its needs (its
`gpu_arch`, the `gpu_card` it names), the first of them whose lock grants it (the agent's `gpu_lock` of several
cards), and it runs pinned to that card (CUDA_VISIBLE_DEVICES), so GPU actions serialize per card by the lock, while
an action needing no GPU holds no card and sees none; and the SM clock
lock under `gpu_clock_lock`, at the card's default level or the one `gpu_clock_mhz` states -- and before them all, on a
desk worker, ITS MEMORY (Blake, 2026-12-02): the action's `EstimatedMemory` (fsla_devtools.needs.MEMORY), else its
slot's share, held against the worker's part of the machine's memory budget (its container's limit,
fsla_devtools.graph.build_limit.split), so an action that does not fit beside the others waits for them: the desk's CPU
and GPU actions share its one part. A lock another holds WAITS, the wait naming its holder (the worker and the action);
a need this worker can never grant -- a GPU on a worker of none, an architecture or card no card of it is, a clock
lock its agent does not offer, more memory than the worker's whole part -- is REFUSED at once with
its reason (exit `fsla_devtools.agent.server.REFUSED`),
which the router's placer logs as a routing bug (fsla_devtools.graph.placement), so a routing mistake is a refused
action, never a quietly wrong result. The router uses needs only to place work cheaply; the slots and the memory are
its accounting, the agent's lock the machine's guarantee (amendment 6). No action takes a lock of its own.

THE SANDBOX'S FEATURES (amendment 6: `sandbox` in each provider entry and the desk's): `filesystem`,
linux-sandbox's mount namespace (the action's directory, which holds its declared inputs, and the image's /bin, /usr,
/lib and /lib64 and its user database, the agent's directory and a GPU worker's device nodes; nothing else of the
container), and `network`, its own network namespace; none, the hardened container alone. The desk and a box run both;
Modal none (`box_modal.Modal.sandbox_holds`: under gVisor linux-sandbox's read-only binds do not hold and its own network
namespace mounts a sysfs gVisor refuses; its sandbox's firewall holds it to the router). A provider's entry names only
features its actions hold.

Each worker's settings reach its entrypoint in a file beside its config (`action_env`, mounted at `ETC`), since
NativeLink clears the worker's environment for an action.
"""
from __future__ import annotations

import hashlib
import json
import shlex
from pathlib import Path

from fsla_devtools import config, pinned

#: the layer's folder in the image, and the worker's settings folder in its container
LAYER = "/opt/fsla-worker"
ETC = "/etc/fsla-worker"
#: THE SANDBOX'S FEATURES a provider entry's `sandbox` may name (amendment 6)
SANDBOX = ("filesystem", "network")
#: the image's directories an action sees under `filesystem` (each where the image has it)
IMAGE_DIRS = ("/bin", "/usr", "/lib", "/lib64", "/sbin")
#: and the image's user database, read-only (the image's own user has a name: `whoami`, a tool's `getpwuid`)
IMAGE_FILES = ("/etc/passwd", "/etc/group")
#: THE ACTION'S NEEDS AS ITS ENTRYPOINT READS THEM: each exec property NativeLink hands it as a variable (absent from
#: the action: empty) -- a GPU's architecture (any GPU need), its card to itself, the clock lock and its stated level
NEEDS_ENV = {"FSLA_GPU_ARCH": {"property": "gpu_arch"}, "FSLA_GPU_EXCLUSIVE": {"property": "gpu_exclusive"},
             "FSLA_GPU_SLOTS": {"property": "gpu_slots"}, "FSLA_GPU_CLOCK_LOCK": {"property": "gpu_clock_lock"},
             "FSLA_GPU_CLOCK_MHZ": {"property": "gpu_clock_mhz"}, "FSLA_HOST_QUIET": {"property": "host_quiet"},
             "FSLA_MEMORY": {"property": "EstimatedMemory"}, "FSLA_GPU_CARD": {"property": "gpu_card"}}
#: the worker's container's own ports: its own store (fsla_devtools.graph.cache_reach's live copy) and its health
OWN_PORT = 50082
HEALTH_PORT = 50081

#: THE WORKER'S DIRECTORY CACHE (T157; NativeLink's `directory_cache`, every worker's one config): each input directory -- the
#: venv, a tree artifact -- is laid out once per REAPI `Directory` digest under `<state>/directory_cache` (the work
#: directory's sibling, so one filesystem) and hardlinked into each action's directory, not walked and linked file by
#: file again; `experimental_subtree_caching` keys every subdirectory by its own digest, so a changed input leaves the
#: venv's subtrees reused. Bounded by size, least recently used evicted first, entries counted at `DIRECTORY_CACHE_ENTRIES`;
#: a cached file is a hardlink of the worker's CAS file, so the bound is the most the cache pins beyond the CAS's own
#: bound. Not `experimental_readonly_input_mounts` (it needs NativeLink's own namespaces; ours are linux-sandbox's).
DIRECTORY_CACHE_ENTRIES = 20000


def directory_cache(root: str, gb: int) -> dict:
    """The `directory_cache` of a worker whose state folder is `root`, bounded at `gb` GiB (at least 1)."""
    return {"max_entries": DIRECTORY_CACHE_ENTRIES, "max_size_bytes": max(1, int(gb)) * 1024**3,
            "cache_root": f"{root}/directory_cache", "experimental_subtree_caching": True}


GROUP = r"""#!/bin/bash
# THE ACTION'S PROCESS GROUP (fsla_devtools.graph.worker.GROUP): CMD in a session and process group of its own, every
# process of it killed at its end -- whatever ended it, a signal to this one included; CMD's exit code
setsid "$@" &
pid=$!
trap 'kill -TERM -- "-$pid" 2>/dev/null' TERM INT HUP
rc=0
while :; do
  if wait "$pid"; then rc=0; else rc=$?; fi
  kill -0 "$pid" 2>/dev/null || break
done
kill -KILL -- "-$pid" 2>/dev/null || true
exit "$rc"
"""


def _action() -> str:
    from fsla_devtools.graph import boxes

    marks = boxes.ACTION_MARKS.replace("@ROOT@/work", "$FSLA_WORK").replace("${PWD#", "${here#")
    return (r"""#!/bin/bash
# EVERY ACTION'S ENTRYPOINT (fsla_devtools.graph.worker, NativeLink's `entrypoint` on every provider): the action's
# command in its own directory, HOME and TMPDIR, in a process group killed whole at its end, under its step's timeout,
# the host agent's locks held, inside linux-sandbox with the features its worker's provider names (FSLA_SANDBOX)
set -euo pipefail
. @ETC@/action.env
work=$FSLA_WORK
# the directory itself, never the action's own PWD (a compile's is the fixed /proc/self/cwd)
here=$(pwd -P)
case "$here" in "$work"/*) ;; *) echo "fsla-action: $here is outside $work" >&2; exit 125 ;; esac
rel=${here#"$work"/}; root="$work/${rel%%/*}"
if [ "${FSLA_MARKS:-}" = 1 ]; then
""" + marks + r"""fi
mkdir -p "$root/home" "$root/tmp"
""" + boxes.STEP_TIMEOUT + boxes.box_end(f"{LAYER}/bin/fsla-deadline") + boxes.QUIET_HOLD
        + r"""lock=(@AGENT@ hold --dir "$FSLA_AGENT_DIR" --holder "${FSLA_WORKER_NAME:-worker} action ${rel%%/*}")
# THE ACTION'S DECLARED NEEDS (its exec properties: `NEEDS_ENV`), each a lock taken here for the whole action; a need
# this worker can never grant is refused at once (@REFUSED@, a routing bug the router's placer logs)
gpu_need=""
if [ -n "${FSLA_GPU_ARCH:-}" ] || [ "${FSLA_GPU_EXCLUSIVE:-}" = granted ] || [ "${FSLA_GPU_CLOCK_LOCK:-}" = granted ] \
    || [ -n "${FSLA_GPU_CLOCK_MHZ:-}" ]; then
  gpu_need=1
fi
# a GPU test's XML spawn carries its platform's properties and needs no GPU (the placer sends it to CPU work), nor its
# test's memory: a slot's share
if [[ "${1:-}" == */@XML@ ]]; then gpu_need=""; FSLA_MEMORY=""; fi
# THE GPU THE ACTION HOLDS: on the desk's one worker (its cards, FSLA_CARDS: uuid:arch:model each) the cards serving
# its needs, a GPU action's alone -- an action needing none sees no card -- else the worker's own (FSLA_GPU)
gpu=""
if [ -n "${FSLA_CARDS:-}" ]; then
  if [ -n "$gpu_need" ]; then
    for c in $FSLA_CARDS; do
      IFS=: read -r c_uuid c_arch c_model <<<"$c"
      if [ -n "${FSLA_GPU_ARCH:-}" ] && [ "$c_arch" != "$FSLA_GPU_ARCH" ]; then continue; fi
      if [ -n "${FSLA_GPU_CARD:-}" ] && [ "$c_model" != "$FSLA_GPU_CARD" ]; then continue; fi
      gpu="${gpu:+$gpu }$c_uuid"
    done
    if [ -z "$gpu" ]; then
      echo "fsla-host-agent: ROUTING BUG -- the step was refused before it ran: it needs a GPU" \
        "(gpu_arch ${FSLA_GPU_ARCH:-any}, card ${FSLA_GPU_CARD:-any}), and no card of this worker" \
        "(${FSLA_WORKER_NAME:-worker}: $FSLA_CARDS) is one" >&2
      exit @REFUSED@
    fi
  else
    export CUDA_VISIBLE_DEVICES=""
  fi
else
  gpu="${FSLA_GPU:-}"
fi
if [ -n "$gpu_need" ] && [ -z "$gpu" ]; then
  echo "fsla-host-agent: ROUTING BUG -- the step was refused before it ran: it needs a GPU" \
    "(gpu_arch ${FSLA_GPU_ARCH:-none}), and this worker (${FSLA_WORKER_NAME:-worker}) has none" >&2
  exit @REFUSED@
fi
if [ -n "$gpu" ]; then
  gpu_mode=shared
  if [ "${FSLA_GPU_EXCLUSIVE:-}" = granted ] || [ "${FSLA_GPU_SLOTS:-0}" -ge "${FSLA_GPU_CAPACITY:-1}" ] 2>/dev/null; then
    gpu_mode=exclusive
  fi
  lock+=(--gpu "$gpu_mode")
  # a card by its uuid -- of several, the first whose lock grants it, the agent's choice, which the step is pinned to --
  # the machine's one card (a box's: the agent names it, @MACHINE_CARD@), or every card
  case "$gpu" in
    all) ;;
    @MACHINE_CARD@) lock+=(--card @MACHINE_CARD@) ;;
    *" "*) for c in $gpu; do lock+=(--card "$c"); done ;;
    *) lock+=(--card "$gpu"); export CUDA_VISIBLE_DEVICES="$gpu" ;;
  esac
fi
# THE ACTION'S MEMORY (its `EstimatedMemory`, else its slot's share of the worker's part of the machine's memory
# budget), held first, against the worker's part: an action larger than the whole part is refused (@REFUSED@), one that
# does not fit beside the others waits for them
if [ -n "${FSLA_MEMORY_MB:-}" ]; then
  lock+=(--memory "${FSLA_MEMORY:-}" --memory-budget "$FSLA_MEMORY_MB" --memory-slots "${FSLA_SLOTS:-1}"
        --memory-pool "${FSLA_WORKER_NAME:-worker}")
fi
lock+=(--quiet "$quiet_mode")
if [ -n "${FSLA_GPU_CLOCK_MHZ:-}" ]; then
  lock+=(--clock "$FSLA_GPU_CLOCK_MHZ")
elif [ "${FSLA_GPU_CLOCK_LOCK:-}" = granted ]; then
  lock+=(--clock default)
fi
lock+=(--)
sandbox=()
case " ${FSLA_SANDBOX:-} " in
  *" filesystem "*)
    sandbox=(@LAYER@/bin/linux-sandbox -h "$root" -W "$here" -w "$here" -w "$root/tmp" -w "$root/home" -H)
    for d in @IMAGE_DIRS@; do
      if [ -e "$d" ]; then sandbox+=(-M "$d" -m "$d"); fi
    done
    if [ -n "$gpu" ]; then
      for d in /dev/nvidia* /dev/dxg; do
        if [ -e "$d" ]; then sandbox+=(-M "$d" -m "$d"); fi
      done
    fi
    # the host agent at its own path: through the worker's door (a socket the container's root owns, carried to the
    # agent's: fsla_devtools.graph.worker_program `agent`) where the worker has one -- the sandbox's user namespace maps
    # the container's root alone, and the desk's agent is the user's -- else its own directory
    if [ -n "${FSLA_AGENT_DOOR:-}" ] && [ -S "$FSLA_AGENT_DOOR/@SOCKET@" ]; then
      sandbox+=(-M "$FSLA_AGENT_DOOR" -m "$FSLA_AGENT_DIR")
    elif [ -d "$FSLA_AGENT_DIR" ]; then
      sandbox+=(-M "$FSLA_AGENT_DIR" -m "$FSLA_AGENT_DIR")
    fi
    # the sandbox's root is the action's directory: its HOME and TMPDIR there
    export HOME=/home TMPDIR=/tmp ;;
  *)
    export HOME="$root/home" TMPDIR="$root/tmp"
    if [[ " ${FSLA_SANDBOX:-} " == *" network "* ]]; then sandbox=(@LAYER@/bin/linux-sandbox -W "$here"); fi ;;
esac
if [[ " ${FSLA_SANDBOX:-} " == *" network "* ]]; then sandbox+=(-N); fi
if [ ${#sandbox[@]} -gt 0 ]; then sandbox+=(--); fi
unset FSLA_STEP_TIMEOUT_S FSLA_HOST_QUIET FSLA_GPU_EXCLUSIVE FSLA_GPU_SLOTS FSLA_GPU_CAPACITY FSLA_MARKS \
  FSLA_GPU_ARCH FSLA_GPU_CLOCK_LOCK FSLA_GPU_CLOCK_MHZ FSLA_MEMORY FSLA_MEMORY_MB FSLA_SLOTS FSLA_CARDS FSLA_GPU_CARD
""" + boxes.step_run('@LAYER@/bin/fsla-group "${sandbox[@]}" "$@"', '"${lock[@]}" ')).replace(
        "@ETC@", ETC).replace("@LAYER@", LAYER).replace("@AGENT@", f"{LAYER}/bin/fsla-host-agent").replace(
        "@IMAGE_DIRS@", " ".join((*IMAGE_DIRS, *IMAGE_FILES))).replace("@SOCKET@", _socket()).replace(
        "@REFUSED@", str(_refused())).replace("@XML@", boxes.XML_PROGRAM).replace("@MACHINE_CARD@", _machine_card())


def _refused() -> int:
    from fsla_devtools.agent import server

    return server.REFUSED


def _machine_card() -> str:
    from fsla_devtools.agent import server

    return server.MACHINE_CARD


def _socket() -> str:
    from fsla_devtools.agent import server

    return server.SOCKET


#: THE LAYER'S PINNED RELEASES, each by its pin and the digest that names its bytes (an archive's, a member's)
RELEASES = {"bin/nativelink": ("nativelink", "asset_sha256"), "bin/linux-sandbox": ("linux_sandbox", "member_sha256")}


def layer_files(releases: bool = True) -> dict[str, tuple[bytes, int]]:
    """THE LAYER: each file's path under `LAYER`, its bytes and its mode -- with `releases` the pinned releases too
    (installed here first), else this checkout's files alone (what another machine is handed; it fetches the releases
    itself by their pins)."""
    from fsla_devtools import agent
    from fsla_devtools.graph import boxes

    here = Path(__file__).resolve().parent
    out = {}
    if releases:
        for name, (pin, _) in RELEASES.items():
            pinned.ensure(pin)
            out[name] = (pinned.installed(pin).read_bytes(), 0o755)
    return out | {
        "bin/fsla-host-agent": (agent.SERVER.read_bytes(), 0o755),
        "bin/fsla-worker": ((here / "worker_program.py").read_bytes(), 0o755),
        "bin/fsla-action": (_action().encode(), 0o755),
        "bin/fsla-group": (GROUP.encode(), 0o755),
        "bin/fsla-deadline": (boxes.deadline_script().encode(), 0o755),
    }


def base_image() -> str:
    """The action environment: the pinned devbox_base, by its digest."""
    base = pinned.read_pin("devbox_base")
    return f"{base['image']}@{base['digest']}"


def layer_digest(files: dict[str, tuple[bytes, int]] | None = None) -> str:
    """The image's identity: the base's digest, each pinned release's digest and every other layer file's path, mode and
    bytes -- the same wherever it is computed, a release installed or not."""
    files = layer_files(releases=False) if files is None else files
    h = hashlib.sha256(base_image().encode() + b"\n")
    for name, (pin, key) in sorted(RELEASES.items()):
        h.update(f"{name} 755 {pinned.read_pin(pin)[key]}\n".encode())
    for name in sorted(n for n in files if n not in RELEASES):
        data, mode = files[name]
        h.update(f"{name} {mode:o} {hashlib.sha256(data).hexdigest()}\n".encode())
    return h.hexdigest()


def image_tag(digest: str | None = None) -> str:
    """The worker image's local name: the layer's digest names it."""
    return f"fsla-worker:{(digest or layer_digest())[:16]}"


def write_layer(folder: Path, files: dict[str, tuple[bytes, int]] | None = None) -> None:
    """The layer's files written under `folder` (what an image build copies to `LAYER`)."""
    files = layer_files() if files is None else files
    for name, (data, mode) in files.items():
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.is_file() or path.read_bytes() != data:
            path.write_bytes(data)
        path.chmod(mode)


def ensure_image(runtime=None) -> str:
    """The worker image built on this machine where it is not (its layer under the build cache's `worker/`), its tag."""
    from fsla_devtools.graph import container

    runtime = runtime or container.runtime()
    files = layer_files()
    digest = layer_digest(files)
    tag = image_tag(digest)
    if not runtime.has_image(tag):
        folder = Path(config.machine("machine.build_cache")) / "worker" / f"layer-{digest[:16]}"
        write_layer(folder, files)
        runtime.build(base_image(), folder, LAYER, tag)
    return tag


def layer_shell(folder: str) -> str:
    """Shell text writing the layer under `folder` on another machine (a box's recipe): each file by its bytes, the
    pinned releases fetched there by their digests (never carried over the link)."""
    files = layer_files(releases=False)
    out = [f"mkdir -p {folder}/bin"]
    ls = pinned.read_pin("linux_sandbox")
    out.append(f"install -m 0755 /usr/local/bin/nativelink {folder}/bin/nativelink")
    out.append(
        f"if ! echo '{ls['member_sha256']}  {folder}/bin/linux-sandbox' | sha256sum -c - >/dev/null 2>&1; then\n"
        f"  curl -fsSL -o /tmp/fsla-bazel {ls['release_url']}\n"
        f"  echo '{ls['asset_sha256']}  /tmp/fsla-bazel' | sha256sum -c - >/dev/null\n"
        "  python3 -I -c 'import sys, zipfile; "
        "open(sys.argv[3], \"wb\").write(zipfile.ZipFile(sys.argv[1]).read(sys.argv[2]))' "
        f"/tmp/fsla-bazel {ls['member']} {folder}/bin/linux-sandbox\n"
        f"  rm -f /tmp/fsla-bazel\n"
        f"  echo '{ls['member_sha256']}  {folder}/bin/linux-sandbox' | sha256sum -c - >/dev/null\n"
        f"fi\nchmod 0755 {folder}/bin/linux-sandbox")
    for name, (data, mode) in sorted(files.items()):
        out.append(f"cat > {folder}/{name} <<'FSLA_LAYER_EOF'\n{data.decode().rstrip()}\nFSLA_LAYER_EOF\n"
                   f"chmod {mode:o} {folder}/{name}")
    return "\n".join(out) + "\n"


#: THE WORKER'S DOOR TO THE HOST AGENT, in its container (fsla_devtools.graph.worker_program `run`'s `agent`)
AGENT_DOOR = "/run/fsla-agent-door"


def action_env(work: str, sandbox: list[str], agent_dir: str, gpu: str | None = None, capacity: int = 1,
               marks: bool = False, door: bool = True, name: str = "worker", memory_mb: int | None = None,
               slots: int = 1, cards: list[dict] | None = None) -> str:
    """A worker's settings as its entrypoint reads them (`ETC`/action.env): its work directory, its provider's sandbox
    features, the host agent's directory, the GPU it holds (a card's uuid; the machine's one card, as its agent names it,
    `fsla_devtools.agent.server.MACHINE_CARD`: a box's; "all"; or none) and each card's slots (`capacity`, the GPU
    lock's shared holders), whether its actions mark a box's idle clock, its name (what a waiter for one of its actions'
    locks is told), the desk's one worker's `cards` (fsla_devtools.graph.router.desk_gpus' entries: each `uuid:arch:card`,
    `FSLA_CARDS`, of which a GPU action holds one that serves it) and, a desk worker, its part of the machine's memory
    budget (`memory_mb`, its container's limit) and its actions at once (`slots`, a share's divisor): the memory its
    actions hold (none: no memory is held)."""
    listed = " ".join(f"{c['uuid']}:{c['arch'] or 'none'}:{c['card']}" for c in cards or [])
    values = {"FSLA_WORK": work, "FSLA_SANDBOX": " ".join(sandbox), "FSLA_AGENT_DIR": agent_dir, "FSLA_WORKER_NAME": name,
              "FSLA_GPU": gpu or "", "FSLA_GPU_CAPACITY": str(capacity), "FSLA_MARKS": "1" if marks else "",
              "FSLA_AGENT_DOOR": AGENT_DOOR if door else "", "FSLA_MEMORY_MB": str(memory_mb or ""),
              "FSLA_SLOTS": str(slots), "FSLA_CARDS": listed}
    return "".join(f"{k}={shlex.quote(v)}\n" for k, v in values.items())


def invalid_sandbox(value: object) -> str | None:
    """Why a `sandbox` value is refused, or None: a list of `SANDBOX`'s features, each once."""
    if not isinstance(value, list) or not all(isinstance(v, str) and v in SANDBOX for v in value) \
            or len(set(value)) != len(value):
        return f"sandbox is a list of the features {list(SANDBOX)} (each at most once; [] the hardened container " \
               f"alone), got {value!r}"
    return None


def relays(sock: str, dial: list[int], expose: dict[int, int], agent_dir: str | None = None,
           remote: dict[int, str] | None = None) -> str:
    """A worker's relays (fsla_devtools.graph.worker_program): its socket folder, the ports it dials, the ports it
    serves {inside: outside}, BuildBuddy itself where it reads it directly (`remote`, {port: "host:port"}), and in the
    container its door to the host agent's socket in `agent_dir` (`AGENT_DOOR`)."""
    door = {"agent": {"listen": f"{AGENT_DOOR}/{_socket()}", "target": f"{agent_dir}/{_socket()}"}} if agent_dir else {}
    far = {"remote": {str(k): v for k, v in remote.items()}} if remote else {}
    return json.dumps({"sock": sock, "dial": sorted(dial), "expose": {str(k): v for k, v in expose.items()}, **door,
                       **far}, indent=1, sort_keys=True) + "\n"
