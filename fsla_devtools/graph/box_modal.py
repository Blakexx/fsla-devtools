"""THE MODAL BOX PROVIDER (fsla_devtools.graph.boxes' interface): a Modal Sandbox holding one GPU, billed by the
second, reached like any box (docs/specs/router/gpu-boxes.md#gpu-boxes). Its calls go through Modal's own client, run by
that client's interpreter (`box_modal_sdk`, `settings["python"]`), which reads its token from its own config: this module
reads no credential.

THE SANDBOX (measured 2026-11-29, fsla-scratch workflows/c7074ef4/modal-provider-progress.md): the thin image -- the
pinned devbox_base by its digest, openssh-server added without upgrading any of its packages, the pinned NativeLink --
so it changes only with those pins; sshd on an unencrypted port through Modal's TCP tunnel (an H100 sandbox answers
ssh about 3 s after the ask), its outbound network cut but for its loopback (an action has no network, as on a box);
Modal ends it at the start's cap (`minutes`), whatever this machine does. Everything else -- the action's entrypoint,
the worker's launcher, the idle watcher and the end of a session -- goes in over ssh at start (`setup_script`), so
devtools' code is never an image layer.

THE CAS THE WORKER EXECUTES FROM is its entry's reach (fsla_devtools.graph.cache_reach, its `reads` and `writes`,
fsla_devtools.graph.gpu.worker_config): the sandbox's own disk first, its own tier `volume` -- a filesystem store on a
Modal Volume (`settings["volume"]`, v2, mounted at `MOUNT`: it outlives every sandbox, so a blob crosses the home link
once) -- where the entry reads it, then the tiers of this machine and BuildBuddy it reads. Its outputs go to the tiers
it writes, its action results to the router.

THE VOLUME'S BOUND (`cache_max_gb`): NativeLink evicts nothing there (its filesystem store keys eviction on the files'
atime, which it never sets). At a session's end (`fsla-box-end`: `bazel --gpu destroy`, or the sandbox's own idle end)
the sandbox stops its worker, records each blob's last use as its mtime on the Volume -- every blob its own disk's CAS
holds, which is what the session read or wrote -- evicts the least recently used until the Volume's CAS is under the
cap, and syncs the Volume. No in-flight read loses a blob: the worker is stopped first, and another sandbox sees only
its mount's snapshot (Modal refuses a reload while a file is open, and NativeLink never reloads).

THE WARM-UP (fsla_devtools.graph.warmup, `warm`): the sandbox's outbound network is cut, so the provider warms its
Volume from a sandbox of its own -- cores alone, `WARM_CPU` and `WARM_MEMORY_GIB`, ended by Modal at `WARM_MINUTES`, the
Volume mounted, its network open and nothing in it but the warm-up -- before the GPU sandbox is made, whose mount then
holds what it stored (a mount is the Volume as it was then). The Volume's markers (`warm/<sha256>.json`, read by Modal's
client: `Volume.listdir`) name the archives it holds whole, so a start whose archives are all marked makes no sandbox;
the session's end drops the marker of an archive the sweep evicted a blob of. The warm-up's sandbox is booked as its
own session (its cores and memory at `cpu_dph` and `mem_dph`), refused like a start past the book's ceiling or caps.

THE BAKED IMAGE (T430, Blake 2026-12-03): a cold sandbox's first action staged the environment's inputs from the Volume
onto its empty disk, each executable input written again as NativeLink's executable variant (T416: 60 s of a 94 s cold
session). The warm-up's sandbox therefore also copies every blob of the archives it warms from the Volume onto its own
disk at the worker's store (`BAKE_ROOT`/cas) with its variant beside it (`BAKE_ROOT`/cas.exec/d2/<sha256>-<size>, mode
0o555: `fsla_devtools.graph.bake_store`), and Modal's filesystem snapshot of that sandbox is the image the GPU sandbox
starts from: the thin image plus the store, so the worker finds its blobs indexed and its variants kept (the pinned
NativeLink keeps a variant whose name is a digest, whose length and mode are right and whose blob it indexed, and drops
any other) and an executable input is a hardlink of a variant, not a copy. THE KEY (`warmup.bake_key`): the digests of
the archives, the thin image's spec and the bake's form; an image is kept for its key in `modal-baked.json` beside the
log, used only for the current key, and not past `BAKED_TTL_DAYS` (Modal drops a snapshot at 30 days; a dropped or
unreadable image starts the sandbox from the thin one). A stale variant therefore cannot serve: another archive set or
pin is another key and another image, and within an image the worker's own startup check drops a variant that is not
its blob's whole bytes. Costs: the image holds the blobs and their variants (twice the archives' bytes on its layer),
the Volume nothing more, the warm-up's sandbox the bake and the snapshot (once for a key, billed as the warm-up).
A hardlink of a variant copies the file up from the lazily loaded image (T430's C2: 60.5 s of staging with no copy made), so the
setup reads the variants in parallel, detached (`PREFETCH`), overlapping the worker's boot and the queue.

THE IDLE END: with no action in flight and none started for the idle hold it is given at start
(fsla_devtools.graph.gpu.start: the median of the provider's last cold starts of a sandbox on the warm Volume,
`COLD_START_SECS` (60 s) until three exist, clamped and bounded), the sandbox ends its session itself and stops; its tunnel
closes, so its platforms stop registering, and `bazel --gpu destroy` books it.

THE MONEY: the book counts ACTUAL DOLLARS (Blake, 2026-12-02): every running minute at Modal's own rates (as `price`
last read them; the settings' `gpu_dph`, `cpu_dph` a core, `mem_dph` a GiB where its rates do not answer), against the
spend book's ceiling, a start's own cap `run_usd` and the calendar month's
`month_usd`. ITS PRICE (`price`) is Modal's own rates (`Workspace.billing.rates()`: a sandbox's GPU-hour, core-hour and
GiB-hour, each by its key, `rate_keys`), a key its rates lack the settings' rate, and the settings' estimate where its
rates do not answer. ITS CREDITS (`credits_usd`, the plan's monthly credits) price a step at
0 while what is left of them this month covers the step's worst case, and at the list price after (Blake, 2026-11-29),
under the caps; the month's use is Modal's metered cost of the cycle (`billing.summary()`) where it answers, else the
book's. ITS BILLED TOTAL (`billed`) is Modal's hourly cost report of the app (`billing.report`), from the book's first
day to the start of today.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from fsla_devtools.graph.boxes import (
    DEADLINE_BIN,
    HOLD_FILE,
    Billed,
    Box,
    Price,
    Setting,
    Status,
    arm_watchdog,
    box_name,
    deadline_script,
    idle_guard,
)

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
    "credits_usd": Setting("float", 30.0, "the plan's monthly credits: a step is priced at 0 while what is left of them "
                           "covers its worst case, at the list price after"),
    "python": Setting("path", "~/.local/share/uv/tools/modal/bin/python", "the interpreter of Modal's own client"),
}

#: MODAL'S SANDBOX MAXIMUM: a sandbox lives at most 24 hours (Modal's limit on a Sandbox's `timeout`); a start's
#: `minutes` past it is refused
MAX_MINUTES = 24 * 60
#: MODAL'S RATES BY THEIR KEYS (`Workspace.billing.rates()`, client 1.6.4: a mapping of the server's own key names to
#: decimal strings, which the client's types do not name; T140 read them from T117's and T128's logged replies,
#: 2026-11-29): `gpu_hour_cost_<gpu>` (t4, l4, l40s, a100_40gb, a100_80gb, h200, b200, b300 in the logs' tails),
#: `cpu_hour_cost` and `mem_gib_hour_cost` (a Function's), `cpu_hour_cost_sandbox` and `mem_gib_hour_cost_sandbox` (a
#: Sandbox's), `egress_gib_cost`, `volume_storage_gib_month_cost` and the endpoints' token prices. A sandbox is priced
#: by its GPU-hour, core-hour and GiB-hour, each in dollars an hour, its GPU's key named from the settings' `gpu`
#: (`rate_keys`)
GPU_RATE, CPU_RATE, MEM_RATE = "gpu_hour_cost_{gpu}", "cpu_hour_cost_sandbox", "mem_gib_hour_cost_sandbox"
#: THE MEASURED COLD START (T430, 2026-12-03; was T79's 175 s, 23 s to the worker and 150 s of staging 27,416 inputs):
#: T416's cold session on the thin image took 94.0 s from the ask to the step done (queue 24.0, staging 60.4, torch
#: 4.1, CUDA 1.3; fsla-scratch workflows/c7074ef4/T416-progress.md). From the baked image (`Modal.warm`) the staging
#: is links: a sandbox from it was up in about 2 s and hardlinking 18,000 variants took 10.5 s (T430-progress.md, probes
#: B2), so 94.0 - 60.4 + 10.5 = 44 s, declared at 60 s with a margin for the image's first pull. The placer's prior and
#: the idle hold until three pinned samples of the book's own exist (`placement.cold_medians`, `boxes.hold`)
COLD_START_SECS = 60
#: where the Volume is mounted in the sandbox (the worker's middle CAS tier is under it)
MOUNT = "/vol"
#: the sandbox's own scripts (`setup_script`) and its worker's log
LOG = "/var/log/fsla-box-worker.log"
SDK = Path(__file__).with_name("box_modal_sdk.py")
#: how long a create or a terminate may take before it counts as failed
WAIT_SECS = 600

#: THE WARM-UP'S SANDBOX (`warm`): its cores, memory and cap, the markers' folder on the Volume, where its program is
#: written in it
WARM_CPU = 4
WARM_MEMORY_GIB = 8
WARM_MINUTES = 20
WARM_MARKS = "/warm"
WARM_AT = "/tmp/fsla-warm"
#: THE BAKED IMAGE (`Modal.warm`): the warm-up sandbox's own store at `BAKE_ROOT` (the GPU sandbox's `gpu.BOX_ROOT`), its
#: filesystem snapshot kept five days short of its retention (a snapshot's ttl is 30 days), the snapshot's own cap
BAKE_ROOT = "/var/lib/fsla-box"
BAKED_TTL_DAYS = 25
SNAPSHOT_SECS = 1200

#: THE WORKER'S COMMANDS (fsla_devtools.graph.gpu's): no systemd in a sandbox
WORKER = {
    "restart": "/usr/local/bin/fsla-box-worker restart",
    "registered": f"grep -ciE 'connected to scheduler|worker registered|registered with' {LOG} || true",
    "active": "/usr/local/bin/fsla-box-worker status",
    "end": "/usr/local/bin/fsla-box-end",
}


def _script(path: str, text: str) -> str:
    return f"cat > {path} <<'FSLA_EOF'\n{text.strip()}\nFSLA_EOF\nchmod 0755 {path}\n"


#: AN ACTION IN THE SANDBOX is the one entrypoint every worker runs (fsla_devtools.graph.worker: its layer written in at
#: setup, `layer_script`), no linux-sandbox feature (`Provider.sandbox_holds`), the locks its needs name of the
#: sandbox's host agent: its one card's GPU lock and the quiet lock
#: THE SANDBOX'S HOST AGENT (Blake, 2026-11-29: one host agent serves every lock, on every machine that builds): the
#: agent's own file (fsla_devtools.agent.server: the standard library alone) as root, its clock backend none (a Modal
#: sandbox withholds `gpu_clock_lock`), started detached at setup and serving until the sandbox ends
_AGENT_START = ("if ! pgrep -f '@AGENT_BIN@ serve' >/dev/null; then\n"
                "  setsid nohup @AGENT_BIN@ serve --idle-secs 0 --clock none >> @LOG@ 2>&1 < /dev/null &\n"
                "fi\nfor i in $(seq 50); do @AGENT_BIN@ offers >/dev/null && break; sleep 0.2; done\n"
                "@AGENT_BIN@ offers\n")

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
    # an ssh session holds none of the environment the sandbox began with: the secret is in its first process
    try:
        first = dict(e.split("=", 1) for e in open(sys.argv[4]).read().split("\\0") if "=" in e)
    except OSError:
        first = {}
    key = first.get(sys.argv[1], "")
if sys.argv[3] in text and not key:
    sys.exit("the config needs the key and the sandbox holds no " + sys.argv[1])
sys.stdout.write(text.replace(json.dumps(sys.argv[3]), json.dumps(key)))' @KEY_ENV@ /etc/fsla-box/worker.json \
      @KEY_PLACE@ /proc/1/environ > @CONFIG@) || exit 9
    # detached, no stream of the caller's held (else the caller's ssh waits on them)
    RUST_LOG=info NO_COLOR=1 setsid nohup @LAYER@/bin/fsla-worker run --nativelink /opt/fsla-box/nativelink @CONFIG@ \
      >> @LOG@ 2>&1 < /dev/null &
    if ! pgrep -f '^/bin/bash /usr/local/bin/fsla-box-idle' >/dev/null; then
      setsid nohup /usr/local/bin/fsla-box-idle >> @LOG@ 2>&1 < /dev/null &
    fi
    # nativelink is the worker's child, spawned after its own start: on a slow sandbox it is not there after 1 s (T429:
    # a silent exit 1 here, three starts in a day); wait for it, and say what the worker's log holds if it never comes
    for i in $(seq 75); do [ -n "$(pid)" ] && exit 0; sleep 0.2; done
    echo "restart: the worker's nativelink is not running 15 s after its start; the log's last lines:" >&2
    tail -n 15 @LOG@ >&2; exit 1 ;;
  stop)
    p=$(pid); [ -z "$p" ] && exit 0; kill $p; for i in $(seq 50); do [ -z "$(pid)" ] && exit 0; sleep 0.2; done; kill -9 $p ;;
  status)
    [ -n "$(pid)" ] && echo active || echo inactive ;;
esac
"""

#: THE SANDBOX'S IDLE END: the box-side idle guard (fsla_devtools.graph.boxes.IDLE_GUARD), which ends the session and
#: then sshd, which ends the sandbox
_IDLE_END = '/usr/local/bin/fsla-box-end; kill "$(cat /run/fsla-box/sshd.pid)"'

#: THE SESSION'S END: the worker stopped, last use recorded on the Volume, the LRU sweep to the cap, the Volume synced
_END = r'''#!/usr/bin/python3 -I
# THE SESSION'S END IN THE MODAL SANDBOX (fsla_devtools.graph.box_modal): stop the worker; record each Volume blob this
# session read or wrote (its local CAS) as used now (mtime); evict the least recently used until the Volume's CAS is
# under @CAP@ GiB, and the warm-up's markers of what it evicted; sync the Volume. Prints one JSON line.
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
before, evicted, gone = total, 0, set()
for p, (mtime, size) in sorted(on_vol.items(), key=lambda kv: kv[1][0]):
    if total <= cap or mtime >= now:
        break
    try:
        os.remove(p)
        total -= size
        evicted += 1
        gone.add(p)
    except OSError:
        pass
# a warm-up's marker (fsla_devtools.graph.warm_store) naming a blob the sweep evicted goes too: the Volume's markers
# then name exactly the archives it holds whole, which the next start's warm-up reads
held = {key(p, vol)[1] for p in on_vol if p not in gone and key(p, vol)[0] == "d2"}
unmarked = 0
for name in (os.listdir("@MOUNT@/warm") if gone and os.path.isdir("@MOUNT@/warm") else []):
    try:
        with open(os.path.join("@MOUNT@/warm", name)) as f:
            blobs = json.load(f)["blobs"]
    except (OSError, ValueError, KeyError):
        blobs = None
    if blobs is None or any(s and f"{h}-{s}" not in held for h, s in blobs):
        try:
            os.remove(os.path.join("@MOUNT@/warm", name))
            unmarked += 1
        except OSError:
            pass
t = time.time()
sync = subprocess.run(["sync", "@MOUNT@"]).returncode
print(json.dumps({"used_local": len(used), "volume_blobs": len(on_vol), "touched": len(touched), "evicted": evicted,
                  "volume_gib_before": round(before / 1024**3, 3), "volume_gib_after": round(total / 1024**3, 3),
                  "cap_gib": @CAP@, "unmarked": unmarked, "sync_rc": sync, "sync_s": round(time.time() - t, 2),
                  "end_s": round(time.time() - t0, 1)}))
'''


#: where `setup_script` writes the sandbox's own programs, and the host agent's file
BIN = "/usr/local/bin"
AGENT_BIN = f"{BIN}/fsla-host-agent"


#: THE PROVIDERS' KEY IN THE SANDBOX: Modal's secret, this variable of the sandbox's environment (made from the key file
#: by Modal's client, `box_modal_sdk`), filled into the worker's config in memory (`CONFIG`)
KEY_ENV = "FSLA_BUILDBUDDY_PROVIDERS_KEY"
CONFIG = "/dev/shm/fsla-box/worker.json"


def _fill(text: str, settings: dict, root: str, mount: str, worker_bin: str) -> str:
    from fsla_devtools.graph import gpu, worker

    worker_path = worker_bin
    return (text.replace("@ROOT@", root).replace("@MOUNT@", mount).replace("@LOG@", LOG).replace("@WORKER@", worker_path)
            .replace("@KEY_ENV@", KEY_ENV).replace("@CONFIG@", CONFIG).replace("@KEY_PLACE@", gpu.KEY_PLACE)
            .replace("@CAP@", str(settings["cache_max_gb"])).replace("@AGENT_BIN@", AGENT_BIN)
            .replace("@LAYER@", worker.LAYER))


def end_script(settings: dict, root: str, mount: str = MOUNT, worker: str = f"{BIN}/fsla-box-worker") -> str:
    """The session's end (`fsla-box-end`): the worker stopped, the Volume's last use recorded, its LRU sweep, its sync."""
    return _fill(_END, settings, root, mount, worker)


#: THE BAKED IMAGE'S PREFETCH (T430, C2 run: a GPU sandbox's first action staged 60.5 s with every executable input a
#: variant hardlink and none copied): a hardlink of a variant in the image's lower layer copies the file up, reading it
#: from Modal's lazily loaded image at about 90 MB/s. The variants read in parallel, detached, from the setup on, so the
#: reads overlap the worker's boot and the queue and the action's links find them loaded (nothing where the image holds none)
PREFETCH = ("if [ -d @ROOT@/cas.exec/d2 ]; then\n"
            "  (cd @ROOT@/cas.exec/d2 && setsid nohup sh -c 'ls | xargs -P 32 -n 100 cat > /dev/null' "
            ">/dev/null 2>&1 < /dev/null &)\nfi\n")


def setup_script(settings: dict, root: str) -> str:
    """What goes into a fresh sandbox over ssh before its worker starts: the action's entrypoint and the step's
    deadline at the sandbox's end (`boxes.DEADLINE`), the worker's launcher, the idle watcher and the session's end."""
    worker = f"{BIN}/fsla-box-worker"
    hold = int(settings.get("idle_hold_secs", COLD_START_SECS))
    from fsla_devtools import agent

    return ("#!/bin/bash\nset -euo pipefail\nmkdir -p /etc/fsla-box /run/fsla-box\n"
            f"echo {hold} > {HOLD_FILE}\n"
            + _script(AGENT_BIN, agent.SERVER.read_text())
            + _fill(_AGENT_START, settings, root, MOUNT, worker)
            + _script(DEADLINE_BIN, deadline_script())
            + layer_script()
            + _script(worker, _fill(_WORKER, settings, root, MOUNT, worker))
            + _script(f"{BIN}/fsla-box-idle", idle_guard(root, _IDLE_END))
            + _script(f"{BIN}/fsla-box-end", end_script(settings, root))
            + PREFETCH.replace("@ROOT@", root)
            + "echo set-up\n")


def layer_script() -> str:
    """THE WORKER LAYER in the sandbox (fsla_devtools.graph.worker), written at setup: every file of it but the pinned
    releases, which the image holds (`image_spec`), each linked into the layer's folder."""
    from fsla_devtools.graph import worker

    out = f"mkdir -p {worker.LAYER}/bin\nln -sfn /opt/fsla-box/nativelink {worker.LAYER}/bin/nativelink\n"
    for name, (data, _mode) in sorted(worker.layer_files(releases=False).items()):
        out += _script(f"{worker.LAYER}/{name}", data.decode())
    return out


def image_spec() -> dict:
    """The thin image by its pins: devbox_base's digest, NativeLink's release and Bazel's linux-sandbox (the worker
    layer's releases: fsla_devtools.graph.worker)."""
    from fsla_devtools import pinned
    from fsla_devtools.graph import worker

    base, nl, ls = pinned.read_pin("devbox_base"), pinned.read_pin("nativelink"), pinned.read_pin("linux_sandbox")
    return {"devbox_base": f"{base['image']}@{base['digest']}",
            "nativelink": {"url": nl["release_url"], "sha256": nl["asset_sha256"], "root": nl["archive_root"],
                           "binary": nl["binary_path"]},
            "linux_sandbox": {"url": ls["release_url"], "sha256": ls["asset_sha256"], "member": ls["member"],
                              "member_sha256": ls["member_sha256"], "to": f"{worker.LAYER}/bin/linux-sandbox"}}


def stale_app(name: str, current: str) -> bool:
    """A deployed app this provider made earlier: not `current`, and named by its own forms -- `<current>-...`, or the
    task-named `fsla-t<N>` of before the router dropped task names. Any other app in the workspace is not ours."""
    return name != current and (name.startswith(current + "-") or re.fullmatch(r"fsla-t\d+", name) is not None)


class Modal:
    kind = "modal"
    stops = False
    #: Modal ends the sandbox at the start's minutes itself (fsla_devtools.graph.boxes: the worst case is the cap)
    ends_at_cap = True
    #: its own tier `volume` (fsla_devtools.graph.cache_reach.OWN), the worker's where the entry reads it
    volume = MOUNT
    worker = WORKER
    cold_start_secs = COLD_START_SECS
    #: its idle hold avoids a new sandbox on the warm Volume: an idle sandbox ends, and the next start makes one
    avoids = {"kind": "sandbox", "volume_warm": True}
    #: Modal's GPUs lock no clock (its gVisor runtime gives no host control; its VM runtime takes no GPU)
    withholds = ("gpu_clock_lock",)
    #: THE SANDBOX FEATURES ITS ACTIONS CAN HOLD (amendment 6), none: under gVisor linux-sandbox's read-only binds of the
    #: image's /bin, /usr and /lib do not hold (T166's live proof, 2026-11-29: an action wrote /usr, mountinfo rw) and
    #: the sandbox's root is not read-only, so `filesystem` would be a claim, never a guarantee; its own network
    #: namespace mounts a sysfs gVisor refuses (T52's check), so `network` neither. An entry naming one is refused
    #: (fsla_devtools.graph.router); its actions run in the hardened sandbox alone, its firewall holding it to the router
    sandbox_holds: tuple[str, ...] = ()
    #: the sandbox ends itself after the idle hold (`_IDLE_END`, by the box-side idle guard)
    ends_idle = True
    #: the providers' key reaches the sandbox as Modal's secret, not over ssh (fsla_devtools.graph.gpu._worker_up)
    key_env = KEY_ENV
    #: BuildBuddy as the workers read it (`router.direct`, where the entry reads it), set by `bazel --gpu start`
    direct: dict | None = None

    def __init__(self, settings: dict):
        self.s = settings
        #: a running hour's dollars as Modal's rates last gave it (`price`), else None: the settings' rates stand in
        self.rate: float | None = None
        #: the real price `price` last read (None until it reads one, and where it only estimates)
        self.price_read: Price | None = None
        #: the image the GPU sandbox starts from: the warm-up's baked one (`warm`), None for the thin image
        self.image_id: str | None = None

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
        """ACTUAL DOLLARS: the running minutes at Modal's rates as last read (`price`), else the settings' rates. Never
        calls the provider (the placer asks under its lock)."""
        rate = self.capped_rate() if self.rate is None else self.rate
        return round(rate * running_minutes / 60.0, 4)

    def capped_rate(self) -> float:
        """The settings' own rates for the sandbox's shape, a running hour."""
        return self.s["gpu_dph"] + self.s["cpu"] * self.s["cpu_dph"] + self.s["memory_gib"] * self.s["mem_dph"]

    def capped(self, running_minutes: float, minutes: float) -> float:
        """The same minutes at the settings' rates: the figure the book once booked every session at."""
        return round(self.capped_rate() * running_minutes / 60.0, 4)

    def rate_keys(self) -> dict[str, str | None]:
        """The keys of Modal's rates this sandbox is priced by (`GPU_RATE`, `CPU_RATE`, `MEM_RATE`): its GPU's (none
        for a sandbox of cores alone) by the settings' `gpu`, lower case, `-` read `_`, its `!` dropped (`A100-80GB` is
        `gpu_hour_cost_a100_80gb`)."""
        card = self.s["gpu"].rstrip("!").lower().replace("-", "_")
        return {"gpu": None if card == "none" else GPU_RATE.format(gpu=card), "cpu": CPU_RATE, "mem": MEM_RATE}

    def price(self) -> Price:
        """Modal's own rates for the sandbox's shape (its GPU's, a core's, a GiB's: `rate_keys`), each key Modal's
        rates lack, or that is not a number, the settings' (`gpu_dph`, `cpu_dph`, `mem_dph`); all of them the settings'
        estimate where its rates do not answer."""
        settings = {"gpu": self.s["gpu_dph"], "cpu": self.s["cpu_dph"], "mem": self.s["mem_dph"]}
        estimate = settings["gpu"] + self.s["cpu"] * settings["cpu"] + self.s["memory_gib"] * settings["mem"]
        code, reply, err = self.call("rates", {}, timeout=120)
        rates = reply.get("rates") if code == 0 else None
        if not rates:
            return Price(round(estimate, 4), f"estimate: the settings' rates (Modal's rates did not answer, exit {code}: "
                         f"{err.strip()[-200:]})")
        found, absent = {"gpu": 0.0}, []
        for what, key in self.rate_keys().items():
            if key is None:
                continue
            try:
                found[what] = float(rates[key])
            except (KeyError, TypeError, ValueError):
                found[what] = float(settings[what])
                absent.append(f"{key} (the settings' {what}_dph)")
        dph = found["gpu"] + self.s["cpu"] * found["cpu"] + self.s["memory_gib"] * found["mem"]
        source = "Modal's rates (Workspace.billing.rates)"
        if absent:
            source += f"; absent from them: {', '.join(absent)}"
        self.rate = dph
        self.price_read = Price(round(dph, 4), source, time.time())
        return self.price_read

    def credits(self, month_used: float) -> float:
        """The month's credits left: `credits_usd` less the cycle's metered cost (Modal's summary, where it answers),
        else less `month_used` (the book's month)."""
        code, reply, _ = self.call("summary", {}, timeout=120)
        used = float(reply["metered"]) if code == 0 and reply.get("metered") is not None else month_used
        return max(0.0, round(self.s["credits_usd"] - used, 4))

    def billed(self, since: str | None) -> Billed:
        """The app's billed total from `since` (the book's first day) to the start of today, by Modal's hourly report."""
        start = (since or dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-01"))[:10]
        code, reply, err = self.call("billing", {"app": self.s["app"], "start": start}, timeout=300)
        if code != 0 or "items" not in reply:
            return Billed(None, None, "Modal's billing report", f"it did not answer (exit {code}): {err.strip()[-200:]}")
        end = dt.datetime.fromisoformat(reply["end"]).strftime("%Y-%m-%dT%H:%MZ")
        items = tuple({"start": i["interval_start"], "dollars": float(i["cost"]),
                       "end": (dt.datetime.fromisoformat(i["interval_start"]) + dt.timedelta(hours=1)).isoformat()}
                      for i in reply["items"])
        return Billed(round(sum(i["dollars"] for i in items), 4), end,
                      f"Modal's hourly billing report of app {self.s['app']} from {start}", items=items)

    # -- the baked image ---------------------------------------------------------------------------------------------

    def baked_file(self) -> Path:
        """This machine's record of the images a warm-up baked (`warmup.bake_key` -> {image, at})."""
        return Path(self.s["log"]).with_name("modal-baked.json")

    def baked_image(self, key: str, now: float | None = None) -> str | None:
        """The image baked for `key` that Modal still holds (younger than `BAKED_TTL_DAYS`), else None."""
        try:
            found = json.loads(self.baked_file().read_text()).get(key)
        except (OSError, ValueError):
            return None
        if isinstance(found, dict) and (now or time.time()) - found.get("at", 0) < BAKED_TTL_DAYS * 86400:
            return found.get("image")
        return None

    def record_baked(self, key: str, image: str) -> None:
        """`image` recorded as baked for `key`, each record older than its ttl dropped."""
        path = self.baked_file()
        try:
            held = json.loads(path.read_text())
        except (OSError, ValueError):
            held = {}
        now = time.time()
        held = {k: v for k, v in held.items() if isinstance(v, dict) and now - v.get("at", 0) < BAKED_TTL_DAYS * 86400}
        held[key] = {"image": image, "at": round(now, 1)}
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(held, indent=1) + "\n")
        tmp.replace(path)

    def warm(self, held: dict, book, command: str | None = None) -> dict:
        """THE WARM-UP of the Volume and the BAKED IMAGE (the module docstring): the archives its markers do not name
        stored by a sandbox of cores alone, booked as its own session, and -- where no image is baked for these
        archives (`warmup.bake_key`) -- their blobs and executable variants copied onto that sandbox's disk and its
        filesystem snapshot kept as the image the GPU sandbox starts from; the warm-up's report (`warm_store`), or
        `{"error"}`."""
        from fsla_devtools.graph import warmup

        self.image_id = None
        key = warmup.bake_key(held, image_spec())
        have = self.baked_image(key)
        code, reply, err = self.call("warmed", {"volume": self.s["volume"], "path": WARM_MARKS}, timeout=120)
        if code != 0:
            return {"error": f"the Volume's markers were not read (exit {code}): {err.strip()[-200:]}"}
        marked = set(reply.get("marks", []))
        todo = [a for a in held["archives"] if a["sha256"] not in marked]
        if not todo and have:
            self.image_id = have
            return {"archives": len(held["archives"]), "skipped": len(held["archives"]), "fetched": 0, "failed": 0,
                    "by": "the Volume's markers", "baked": "the image of an earlier warm-up"}
        rate = WARM_CPU * self.s["cpu_dph"] + WARM_MEMORY_GIB * self.s["mem_dph"]
        try:
            book.refuse(round(rate * WARM_MINUTES / 60.0, 4), **self.limits())
        except SystemExit as refused:
            return {"error": f"the warm-up's sandbox is refused: {refused}"}
        program = (warmup.program({"archives": todo}, f"{MOUNT}/cas", self.s["cache_max_gb"] * 1024**3, WARM_AT)
                   if todo else "")
        #: the bake follows the Volume's warm-up in the one sandbox; its files (the program's) are removed after it, and
        #: the Volume's `sync` comes before the bake's
        program += f"sync {MOUNT}\n" + warmup.bake_program(held, f"{MOUNT}/cas", f"{BAKE_ROOT}/cas", WARM_AT)
        #: named as a box is (`boxes.box_name`), for its start's command
        name = box_name(self.kind, "warm-" + dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d-%H%M%S"), command)
        #: the program in a file the client reads (its text is longer than an argument may be)
        with tempfile.NamedTemporaryFile("w", prefix="fsla-warm-", suffix=".sh") as text:
            text.write(program)
            text.flush()
            code, reply, err = self.call("warm", {
                "app": self.s["app"], "name": name, "image": image_spec(), "cpu": WARM_CPU,
                "memory_mib": WARM_MEMORY_GIB * 1024, "timeout_s": WARM_MINUTES * 60, "volume": self.s["volume"],
                "mount": MOUNT, "program_file": text.name, "snapshot": True},
                timeout=WARM_MINUTES * 60 + SNAPSHOT_SECS + 120)
        minutes = min(float(reply.get("secs", WARM_MINUTES * 60)) / 60.0, WARM_MINUTES + SNAPSHOT_SECS / 60 + 1)
        book.record({"vm": reply.get("id", "?"), "name": name, "purpose": "warm-up", "minutes": round(minutes, 1),
                     "running_minutes": round(minutes, 1), "dollars": round(rate * minutes / 60.0, 4)})
        found = warmup.report(reply.get("out", "")) if code == 0 else None
        if not found:
            #: the Volume's warm-up reports nothing where every archive was marked: the bake's line stands
            found = {"archives": len(held["archives"]), "skipped": 0,
                     "fetched": 0, "failed": 0} if code == 0 and not todo and reply.get("returncode") == 0 else None
        if not found:
            return {"error": f"the warm-up's sandbox gave no report (exit {code}, its exit {reply.get('returncode')}): "
                             f"{(reply.get('err') or err).strip()[-300:]}"}
        bake = warmup.baked(reply.get("out", ""))
        if reply.get("image_id") and bake is not None:
            self.record_baked(key, reply["image_id"])
            self.image_id = reply["image_id"]
        return {**found, "archives": len(held["archives"]), "skipped": found.get("skipped", 0) + len(marked & {
            a["sha256"] for a in held["archives"]}), "baked": bake, "snapshot_secs": reply.get("snapshot_secs"),
            "image": self.image_id}

    def limits(self) -> dict:
        """The start's own cap and the calendar month's (fsla_devtools.graph.boxes.Book.refuse)."""
        return {"run": self.s["run_usd"], "month": self.s["month_usd"]}

    def setup(self, root: str, hold: int = COLD_START_SECS) -> str:
        """The sandbox's scripts, its idle end at the idle hold it is given (fsla_devtools.graph.gpu.start)."""
        return setup_script({**self.s, "idle_hold_secs": hold}, root)

    def watchdog_script(self, box: Box) -> str:
        argv = [self.s["python"], "-I", str(SDK), "terminate", json.dumps({"id": box.id})]
        return " ".join(f"'{a}'" for a in argv)

    def start(self, image: str | None, minutes: int, command: str | None = None) -> Box:
        if minutes > MAX_MINUTES:
            raise SystemExit(f"modal: a sandbox lives at most {MAX_MINUTES} minutes (Modal's limit), asked {minutes}")
        now = time.time()
        name = box_name(self.kind, dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d-%H%M%S"), command)
        pub = Path(self.s["ssh_key"] + ".pub").read_text().strip()
        code, reply, err = self.call("create", {
            "app": self.s["app"], "name": name, "image": image_spec(),
            "gpu": None if self.s["gpu"] == "none" else self.s["gpu"], "cpu": self.s["cpu"],
            "memory_mib": self.s["memory_gib"] * 1024, "timeout_s": minutes * 60, "volume": self.s["volume"],
            "mount": MOUNT, "pubkey": pub, **({"baked_image": self.image_id} if self.image_id else {}),
            **({"buildbuddy": {"endpoint": self.direct["endpoint"], "key_file": self.direct["key_file"],
                               "env": KEY_ENV}} if self.direct else {})})
        if code != 0 or not reply.get("id"):
            raise SystemExit(f"modal: the sandbox was not created (exit {code}): {err[-800:]}")
        #: a sandbox is billed from its creation: the cold start's billing_begins
        box = Box(kind=self.kind, id=reply["id"], name=name, address=f"{reply['host']}:{reply['port']}", created=now,
                  running_since=now, phases={"created": round(time.time() - now, 1)}, start_kind="sandbox",
                  billing_began=time.time())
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

    def listing(self) -> list[dict] | None:
        """The sandboxes Modal lists for the app, each `{"id"}` (the router's poll), or None where it did not answer."""
        code, reply, _ = self.call("listing", {"app": self.s["app"]}, timeout=120)
        return [{"id": b["id"], "name": "", "state": "RUNNING"} for b in reply["boxes"]] \
            if code == 0 and "boxes" in reply else None

    def reconcile(self) -> list[str]:
        """THE PROVIDER'S OWN RESOURCES (Blake, 2026-12-02, docs/specs/router/router.md#provider-resources): only this
        provider's current app (`settings["app"]`) stays deployed; each older app of its own making (`stale_app`) is
        stopped, its sandboxes with it, and said like an orphan box. The router calls it each poll and knows no app.
        Returns the names stopped; a call that did not answer stops nothing."""
        code, reply, _ = self.call("apps", {}, timeout=120)
        if code != 0 or "apps" not in reply:
            return []
        stopped = []
        for found in reply["apps"]:
            name = found["name"]
            if not stale_app(name, self.s["app"]):
                continue
            code, _, err = self.call("stop_app", {"name": name}, timeout=120)
            if code == 0:
                stopped.append(name)
                print(f"router: stopped orphan Modal app {name} (the current is {self.s['app']})", file=sys.stderr,
                      flush=True)
        return stopped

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


__all__ = ["COLD_START_SECS", "MAX_MINUTES", "MOUNT", "Modal", "SETTINGS", "WARM_CPU", "WARM_MARKS", "WARM_MEMORY_GIB",
           "WARM_MINUTES", "WORKER", "end_script", "image_spec", "setup_script"]
