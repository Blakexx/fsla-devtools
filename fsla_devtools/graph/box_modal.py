"""THE MODAL BOX PROVIDER (fsla_devtools.graph.boxes' interface): a Modal Sandbox holding one GPU, billed by the
second, reached like any box (README.md#gpu-boxes). Its calls go through Modal's own client, run by that client's
interpreter (`box_modal_sdk`, `settings["python"]`), which reads its token from its own config: this module reads no
credential.

THE SANDBOX (measured 2026-11-29, fsla-scratch workflows/c7074ef4/modal-provider-progress.md): the thin image -- the
pinned devbox_base by its digest, openssh-server added without upgrading any of its packages, the pinned NativeLink --
so it changes only with those pins; sshd on an unencrypted port through Modal's TCP tunnel (an H100 sandbox answers
ssh about 3 s after the ask), its outbound network cut but for its loopback (an action has no network, as on a box);
Modal ends it at the start's cap (`minutes`), whatever this machine does. Everything else -- the action's entrypoint,
the worker's launcher, the idle watcher and the end of a session -- goes in over ssh at start (`setup_script`), so
devtools' code is never an image layer.

THE CAS THE WORKER EXECUTES FROM, three tiers (fsla_devtools.graph.gpu.worker_config with `volume`): the sandbox's
own disk, then a filesystem store on a Modal Volume (`settings["volume"]`, v2, mounted at `MOUNT`: it outlives every
sandbox, so a blob crosses the home link once), then the router's own copy through the tunnel. Its outputs and action
results go to the router.

THE VOLUME'S BOUND (`cache_max_gb`): NativeLink evicts nothing there (its filesystem store keys eviction on the files'
atime, which it never sets). At a session's end (`fsla-box-end`: `bazel --gpu destroy`, or the sandbox's own idle end)
the sandbox stops its worker, records each blob's last use as its mtime on the Volume -- every blob its own disk's CAS
holds, which is what the session read or wrote -- evicts the least recently used until the Volume's CAS is under the
cap, and syncs the Volume. No in-flight read loses a blob: the worker is stopped first, and another sandbox sees only
its mount's snapshot (Modal refuses a reload while a file is open, and NativeLink never reloads).

THE IDLE END: with no action in flight and none started for the idle hold it is given at start
(fsla_devtools.graph.gpu.start: the median of the provider's last cold starts of a sandbox on the warm Volume,
`COLD_START_SECS` until three exist, clamped and bounded), the sandbox ends its session itself and stops; its tunnel
closes, so its platforms stop registering, and `bazel --gpu destroy` books it.

THE MONEY: every running minute at the settings' prices (`gpu_dph`, and `cpu_dph` a core, `mem_dph` a GiB, Modal's
sandbox rates), against the spend book's ceiling, a start's own cap `run_usd` and the calendar month's `month_usd`.
"""
from __future__ import annotations

import datetime as dt
import json
import subprocess
import time
from pathlib import Path

from fsla_devtools.graph.boxes import ACTION_MARKS, Box, Setting, Status, arm_watchdog

SETTINGS = {
    "key_file": Setting("path", None, "Modal's own token file (its client's config: checked by existence and mode, "
                        "never read here)"),
    "book": Setting("path?", None, "the spend book (fsla_devtools.graph.boxes.Book): its ceiling and sessions; by "
                    "default books/<kind>.json in the dev config's directory, made with `ceiling`"),
    "log": Setting("path", None, "the API log: every call to Modal, its arguments, exit code and reply"),
    "ssh_key": Setting("path", None, "the ssh key root in the sandbox takes (its `.pub` beside it)"),
    "app": Setting("str", "fsla-box", "the Modal app the sandboxes belong to"),
    "volume": Setting("str", "fsla-box-cas", "the Modal Volume (v2) holding the CAS between sandboxes"),
    "cache_max_gb": Setting("int", 200, "the Volume's CAS is evicted to this many GiB, least recently used first, at "
                            "each session's end (Modal bills a Volume above 1 TiB)"),
    "gpu": Setting("str", "H100!", "Modal's GPU type (the ! takes no automatic upgrade to another card); \"none\": a "
                   "sandbox of cores alone, which fills the Volume at a fraction of a GPU's price (`gpu_dph` 0)"),
    "cpu": Setting("int", 4, "the sandbox's cores"),
    "memory_gib": Setting("int", 32, "the sandbox's memory, GiB"),
    "gpu_dph": Setting("float", 3.95, "dollars a GPU-hour (Modal's rate), at which every running minute is booked"),
    "cpu_dph": Setting("float", 0.1419, "dollars a core-hour (Modal's sandbox rate)"),
    "mem_dph": Setting("float", 0.024, "dollars a GiB-hour (Modal's sandbox rate)"),
    "minutes": Setting("int", 15, "a start's maximum lifetime: Modal ends the sandbox at it, whatever runs (an "
                       "H100 minute is about $0.09 with its cores and memory)"),
    "run_usd": Setting("float", 2.0, "a start's worst case is refused above this"),
    "month_usd": Setting("float", 30.0, "the calendar month's booked sessions plus a start's worst case are refused "
                         "above this (the account's monthly credits)"),
    "python": Setting("path", "~/.local/share/uv/tools/modal/bin/python", "the interpreter of Modal's own client"),
}

#: Modal ranks before a rented box: its platforms register first, so Bazel takes them for every need they meet
#: (Blake, 2026-11-29: Modal for every GPU action it can serve, the box for what Modal lacks: gpu_clock_lock)
RANK = 0
#: THE MEASURED COLD START (T79's runs, 2026-11-29, fsla-scratch workflows/c7074ef4/modal-provider-progress.md): a start
#: about 23 s from the ask to the worker registered, then about 150 s of its first action staging the environment's
#: 27,416 inputs from the Volume onto the sandbox's disk -- the idle hold until the book records one
COLD_START_SECS = 175
#: where the Volume is mounted in the sandbox (the worker's middle CAS tier is under it)
MOUNT = "/vol"
#: the sandbox's own scripts (`setup_script`) and its worker's log
LOG = "/var/log/fsla-box-worker.log"
SDK = Path(__file__).with_name("box_modal_sdk.py")
#: how long a create or a terminate may take before it counts as failed
WAIT_SECS = 600

#: THE WORKER'S COMMANDS (fsla_devtools.graph.gpu's): no systemd in a sandbox
WORKER = {
    "restart": "/usr/local/bin/fsla-box-worker restart",
    "registered": f"grep -ciE 'connected to scheduler|worker registered|registered with' {LOG} || true",
    "active": "/usr/local/bin/fsla-box-worker status",
    "end": "/usr/local/bin/fsla-box-end",
}


def _script(path: str, text: str) -> str:
    return f"cat > {path} <<'FSLA_EOF'\n{text.strip()}\nFSLA_EOF\nchmod 0755 {path}\n"


_ACTION = """#!/bin/bash
# AN ACTION IN THE MODAL SANDBOX (NativeLink's entrypoint, fsla_devtools.graph.box_modal): the sandbox is the pinned
# devbox_base with the GPU, its outbound network cut; NativeLink hands the action its directory and environment
""" + ACTION_MARKS + """exec "$@"
"""

_WORKER = """#!/bin/bash
# THE SANDBOX'S WORKER (fsla_devtools.graph.box_modal): NativeLink on the config the front door wrote, detached; the
# providers' BuildBuddy key (the sandbox's secret, @KEY_ENV@) filled into a copy in memory (/dev/shm), never on disk
set -u
pid() { pgrep -f '^/opt/fsla-box/nativelink @CONFIG@' || true; }
case "$1" in
  restart)
    p=$(pid); [ -n "$p" ] && kill $p && sleep 1
    mkdir -p @ROOT@/cas @ROOT@/tmp-cas @ROOT@/work @MOUNT@/cas @MOUNT@/tmp-cas /dev/shm/fsla-box
    [ "$(stat -f -c %T /dev/shm)" = tmpfs ] || { echo "no tmpfs at /dev/shm: the key is not written" >&2; exit 9; }
    (umask 077 && python3 -I -c 'import json, os, sys
key = os.environ.get(sys.argv[1], "")
text = open(sys.argv[2]).read()
if sys.argv[3] in text and not key:
    sys.exit("the config needs the key and the sandbox holds no " + sys.argv[1])
sys.stdout.write(text.replace(json.dumps(sys.argv[3]), json.dumps(key)))' @KEY_ENV@ /etc/fsla-box/worker.json \
      @KEY_PLACE@ > @CONFIG@) || exit 9
    # detached, no stream of the caller's held (else the caller's ssh waits on them)
    RUST_LOG=info NO_COLOR=1 setsid nohup /opt/fsla-box/nativelink @CONFIG@ >> @LOG@ 2>&1 < /dev/null &
    if ! pgrep -f '^/bin/bash /usr/local/bin/fsla-box-idle' >/dev/null; then
      setsid nohup /usr/local/bin/fsla-box-idle >> @LOG@ 2>&1 < /dev/null &
    fi
    sleep 1; [ -n "$(pid)" ] ;;
  stop)
    p=$(pid); [ -z "$p" ] && exit 0; kill $p; for i in $(seq 50); do [ -z "$(pid)" ] && exit 0; sleep 0.2; done; kill -9 $p ;;
  status)
    [ -n "$(pid)" ] && echo active || echo inactive ;;
esac
"""

_IDLE = """#!/bin/bash
# THE SANDBOX'S IDLE END (fsla_devtools.graph.box_modal): no action in flight and none started for @IDLE@ s -> the
# session's end, then sshd stopped, which ends the sandbox
touch -a /run/fsla-box/last-action
while sleep 30; do
  [ -n "$(ls -A @ROOT@/work 2>/dev/null)" ] && continue
  age=$(( $(date +%s) - $(stat -c %Y /run/fsla-box/last-action) ))
  if [ "$age" -ge @IDLE@ ]; then
    echo "fsla-box-idle: $(date -u +%FT%TZ) idle ${age} s: the session ends"
    /usr/local/bin/fsla-box-end
    kill "$(cat /run/fsla-box/sshd.pid)"
    exit 0
  fi
done
"""

#: THE SESSION'S END: the worker stopped, last use recorded on the Volume, the LRU sweep to the cap, the Volume synced
_END = r'''#!/usr/bin/python3 -I
# THE SESSION'S END IN THE MODAL SANDBOX (fsla_devtools.graph.box_modal): stop the worker; record each Volume blob this
# session read or wrote (its local CAS) as used now (mtime); evict the least recently used until the Volume's CAS is
# under @CAP@ GiB; sync the Volume. Prints one JSON line.
import json, os, subprocess, sys, time
from concurrent.futures import ThreadPoolExecutor
t0 = time.time()
subprocess.run(["@WORKER@", "stop"])
local, vol, cap = "@ROOT@/cas", "@MOUNT@/cas", @CAP@ * 1024**3

def blobs(root):
    for d, _, files in os.walk(root):
        for f in files:
            yield os.path.join(d, f)

def key(path, root):
    rel = os.path.relpath(path, root)
    head, _, tail = rel.rpartition("/")
    # a generation's suffix (NativeLink's d2/<hash>-<size>-<generation>, s2/<key>-<generation>) is no part of the blob
    return (head, tail.rsplit("-", 1)[0] if head in ("d2", "s2") else tail)

used = {key(p, local) for p in blobs(local)}
on_vol = {}
for p in blobs(vol):
    try:
        st = os.stat(p)
    except OSError:
        continue
    on_vol[p] = (st.st_mtime, st.st_size)
now = time.time()
touched = [p for p in on_vol if key(p, vol) in used]
with ThreadPoolExecutor(16) as ex:
    list(ex.map(lambda p: os.utime(p, (now, now)), touched))
for p in touched:
    on_vol[p] = (now, on_vol[p][1])
total = sum(s for _, s in on_vol.values())
before, evicted = total, 0
for p, (mtime, size) in sorted(on_vol.items(), key=lambda kv: kv[1][0]):
    if total <= cap or mtime >= now:
        break
    try:
        os.remove(p)
        total -= size
        evicted += 1
    except OSError:
        pass
t = time.time()
sync = subprocess.run(["sync", "@MOUNT@"]).returncode
print(json.dumps({"used_local": len(used), "volume_blobs": len(on_vol), "touched": len(touched), "evicted": evicted,
                  "volume_gib_before": round(before / 1024**3, 3), "volume_gib_after": round(total / 1024**3, 3),
                  "cap_gib": @CAP@, "sync_rc": sync, "sync_s": round(time.time() - t, 2),
                  "end_s": round(time.time() - t0, 1)}))
'''


#: where `setup_script` writes the sandbox's own programs
BIN = "/usr/local/bin"


#: THE PROVIDERS' KEY IN THE SANDBOX: Modal's secret, this variable of the sandbox's environment (made from the key file
#: by Modal's client, `box_modal_sdk`), filled into the worker's config in memory (`CONFIG`)
KEY_ENV = "FSLA_BUILDBUDDY_PROVIDERS_KEY"
CONFIG = "/dev/shm/fsla-box/worker.json"


def _fill(text: str, settings: dict, root: str, mount: str, worker: str) -> str:
    from fsla_devtools.graph import gpu

    return (text.replace("@ROOT@", root).replace("@MOUNT@", mount).replace("@LOG@", LOG).replace("@WORKER@", worker)
            .replace("@KEY_ENV@", KEY_ENV).replace("@CONFIG@", CONFIG).replace("@KEY_PLACE@", gpu.KEY_PLACE)
            .replace("@IDLE@", str(settings.get("idle_hold_secs", COLD_START_SECS)))
            .replace("@CAP@", str(settings["cache_max_gb"])))


def end_script(settings: dict, root: str, mount: str = MOUNT, worker: str = f"{BIN}/fsla-box-worker") -> str:
    """The session's end (`fsla-box-end`): the worker stopped, the Volume's last use recorded, its LRU sweep, its sync."""
    return _fill(_END, settings, root, mount, worker)


def setup_script(settings: dict, root: str) -> str:
    """What goes into a fresh sandbox over ssh before its worker starts: the action's entrypoint, the worker's
    launcher, the idle watcher and the session's end."""
    worker = f"{BIN}/fsla-box-worker"
    return ("#!/bin/bash\nset -euo pipefail\nmkdir -p /etc/fsla-box /run/fsla-box\ntouch /run/fsla-box/last-action\n"
            + _script(f"{BIN}/fsla-box-action", _fill(_ACTION, settings, root, MOUNT, worker))
            + _script(worker, _fill(_WORKER, settings, root, MOUNT, worker))
            + _script(f"{BIN}/fsla-box-idle", _fill(_IDLE, settings, root, MOUNT, worker))
            + _script(f"{BIN}/fsla-box-end", end_script(settings, root))
            + "echo set-up\n")


def image_spec() -> dict:
    """The thin image by its pins: devbox_base's digest and NativeLink's release."""
    from fsla_devtools import pinned

    base, nl = pinned.read_pin("devbox_base"), pinned.read_pin("nativelink")
    return {"devbox_base": f"{base['image']}@{base['digest']}",
            "nativelink": {"url": nl["release_url"], "sha256": nl["asset_sha256"], "root": nl["archive_root"],
                           "binary": nl["binary_path"]}}


class Modal:
    kind = "modal"
    stops = False
    #: Modal ends the sandbox at the start's minutes itself (fsla_devtools.graph.boxes: the worst case is the cap)
    ends_at_cap = True
    rank = RANK
    volume = MOUNT
    worker = WORKER
    cold_start_secs = COLD_START_SECS
    #: its idle hold avoids a new sandbox on the warm Volume: an idle sandbox ends, and the next start makes one
    avoids = {"kind": "sandbox", "volume_warm": True}
    #: Modal's GPUs lock no clock (its gVisor runtime gives no host control; its VM runtime takes no GPU)
    withholds = ("gpu_clock_lock",)
    #: the sandbox ends itself after the idle hold (`_IDLE`)
    ends_idle = True
    #: the providers' key reaches the sandbox as Modal's secret, not over ssh (fsla_devtools.graph.gpu._worker_up)
    key_env = KEY_ENV
    #: the router's BuildBuddy tier for the workers (`router.direct`), set by `bazel --gpu start` before `start`
    direct: dict | None = None

    def __init__(self, settings: dict):
        self.s = settings

    # -- the calls -------------------------------------------------------------------------------------------------

    def call(self, verb: str, arg: dict, timeout: int = WAIT_SECS) -> tuple[int | None, dict, str]:
        """One call through Modal's client, logged whole (its time, arguments, exit code, reply and the error's tail)."""
        argv = [self.s["python"], "-I", str(SDK), verb, json.dumps(arg)]
        code, out, err = None, "", ""
        try:
            done = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
            code, out, err = done.returncode, done.stdout, done.stderr
        except subprocess.TimeoutExpired as late:
            err = f"timed out after {timeout} s: {late}"
        except OSError as missing:
            err = f"Modal's client did not run: {missing}"
        log = Path(self.s["log"])
        log.parent.mkdir(parents=True, exist_ok=True)
        with open(log, "a") as f:
            f.write(json.dumps({"t": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "verb": verb,
                                "arg": {k: v for k, v in arg.items() if k != "pubkey"}, "rc": code,
                                "out": out[-2000:], "err": err[-2000:]}) + "\n")
        try:
            reply = json.loads(out.strip().splitlines()[-1]) if code == 0 and out.strip() else {}
        except ValueError:
            reply = {}
        return code, reply, err

    # -- the interface -----------------------------------------------------------------------------------------------

    def cost(self, running_minutes: float, minutes: float) -> float:
        rate = self.s["gpu_dph"] + self.s["cpu"] * self.s["cpu_dph"] + self.s["memory_gib"] * self.s["mem_dph"]
        return round(rate * running_minutes / 60.0, 4)

    def limits(self) -> dict:
        """The start's own cap and the calendar month's (fsla_devtools.graph.boxes.Book.refuse)."""
        return {"run": self.s["run_usd"], "month": self.s["month_usd"]}

    def setup(self, root: str, hold: int = COLD_START_SECS) -> str:
        """The sandbox's scripts, its idle end at the idle hold it is given (fsla_devtools.graph.gpu.start)."""
        return setup_script({**self.s, "idle_hold_secs": hold}, root)

    def watchdog_script(self, box: Box) -> str:
        argv = [self.s["python"], "-I", str(SDK), "terminate", json.dumps({"id": box.id})]
        return " ".join(f"'{a}'" for a in argv)

    def start(self, image: str | None, minutes: int) -> Box:
        now = time.time()
        name = "fsla-box-" + dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d-%H%M%S")
        pub = Path(self.s["ssh_key"] + ".pub").read_text().strip()
        code, reply, err = self.call("create", {
            "app": self.s["app"], "name": name, "image": image_spec(),
            "gpu": None if self.s["gpu"] == "none" else self.s["gpu"], "cpu": self.s["cpu"],
            "memory_mib": self.s["memory_gib"] * 1024, "timeout_s": minutes * 60, "volume": self.s["volume"],
            "mount": MOUNT, "pubkey": pub,
            **({"buildbuddy": {"endpoint": self.direct["endpoint"], "key_file": self.direct["key_file"],
                               "env": KEY_ENV}} if self.direct else {})})
        if code != 0 or not reply.get("id"):
            raise SystemExit(f"modal: the sandbox was not created (exit {code}): {err[-800:]}")
        box = Box(kind=self.kind, id=reply["id"], name=name, address=f"{reply['host']}:{reply['port']}", created=now,
                  running_since=now, phases={"created": round(time.time() - now, 1)}, start_kind="sandbox")
        #: Modal ends the sandbox at `minutes`; this machine's watchdog terminates it a minute after, never disarmed
        box.phases["watchdog pid"] = arm_watchdog(self.watchdog_script(box), minutes * 60 + 60,
                                                  Path(self.s["log"]).with_suffix(".watchdog.log"))
        return box

    def status(self, box: Box) -> Status:
        code, reply, _ = self.call("status", {"id": box.id, "app": self.s["app"]}, timeout=120)
        if code != 0 or "poll" not in reply:
            return Status("UNKNOWN", None, False)
        running, listed = reply["poll"] is None, reply["listed"]
        address = f"{reply['host']}:{reply['port']}" if running and reply.get("host") else None
        if running:
            return Status("RUNNING", address, listed)
        return Status("GONE", None, not listed)

    def stop(self, box: Box) -> Status:
        raise SystemExit("a Modal sandbox is not stopped: it is billed by the second and ends (bazel --gpu destroy)")

    def resume(self, box: Box) -> Box:
        raise SystemExit("a Modal sandbox is not resumed: `bazel --gpu start` makes a new one (about 3 s)")

    def save_image(self, box: Box, family: str) -> str:
        raise SystemExit("a Modal sandbox saves no image: its image is the thin one of the pins, its cache the Volume")

    def destroy(self, box: Box) -> bool:
        for attempt in range(5):
            seen = self.status(box)
            if seen.state == "GONE" and seen.verified:
                break
            if seen.state != "GONE":
                self.call("terminate", {"id": box.id}, timeout=120)
            time.sleep(2 * (attempt + 1))
        else:
            seen = self.status(box)
        if box.running_since:
            box.running_secs += time.time() - box.running_since
            box.running_since = None
        return seen.state == "GONE" and seen.verified


__all__ = ["COLD_START_SECS", "MOUNT", "Modal", "RANK", "SETTINGS", "WORKER", "end_script", "image_spec", "setup_script"]
