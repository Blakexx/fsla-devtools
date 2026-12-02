"""THE NEBIUS BOX PROVIDER (fsla_devtools.graph.boxes' interface): a preemptible GPU VM made with the provider's own CLI,
acting as the profile the settings name, whose credentials stay in the CLI's own config. Moved from the rented-box
sessions' tool (2026-11-15 to 2026-11-29: 301 sessions), with its safeguards: every CLI call logged whole, a box or a
disk counted gone (or stopped) only when its record by id and a successful listing agree, the delete repeated until
then, a detached watchdog at the cap.

The box: `settings["platform"]` / `["preset"]` (default `gpu-h100-sxm` / `1gpu-16vcpu-200gb`), its boot disk a
`network_ssd` of `disk_gib` from the image family `image` of the project's own, preemptible at the spot price under
the pricing policy `policy` (its cap `max_dph` a GPU-hour), stopped (never deleted)
when preempted, and never restarted after a guest power-off (`--recovery-policy FAIL`). Cloud-init gives root the
settings' ssh key (its public half, `<ssh_key>.pub`).

ITS PRICE (`price`) is Nebius's spot price of the platform (`billing v1alpha1 spot-price list`, the CLI as the
profile; the highest of its regions'), capped at the policy's `max_dph` -- a preemptible VM pays the market price under
its policy's cap -- plus the disk's `disk_dph`; else the cap itself, the estimate. THE BOOK COUNTS ACTUAL DOLLARS (Blake,
2026-12-02): `cost` is the running minutes at that price (the spot price last read by `price`, else the cap) and every
minute's disk, `capped` the same at the cap alone (what a session was once booked at).
ITS BILLED TOTAL (`billed`) is a contract's billing export (`billing v1alpha1 one-time-export`, FOCUS 1.2 CSV: the
BilledCost of the project's rows), where the settings name the contract (`billing_contract`); none without it. Its
billing begins when the VM is RUNNING (`Box.billing_began`).
"""
from __future__ import annotations

import json
import re
import subprocess
import time
from pathlib import Path

from fsla_devtools.graph.boxes import Billed, Box, Preempted, Price, Setting, Status, arm_watchdog, box_name

SETTINGS = {
    "key_file": Setting("path", None, "the CLI profile's credentials file (its own config; checked by existence and "
                        "mode, never read here)"),
    "image": Setting("str", None, "the image family the box boots from, the project's own (the prepared image)"),
    "policy": Setting("str", None, "the spot pricing policy's id (its cap is `max_dph`)"),
    "profile": Setting("str", None, "the CLI profile the calls act as"),
    "project": Setting("str", None, "the project (its id) the box, its disk and the images live in"),
    "subnet": Setting("str", None, "the subnet (its id) the box's interface joins"),
    "book": Setting("path?", None, "the spend book (fsla_devtools.graph.boxes.Book): its ceiling and sessions; by "
                    "default books/<kind>.json in the dev config's directory, made with `ceiling`"),
    "log": Setting("path", None, "the API log: every CLI call, its arguments, exit code and reply"),
    "ssh_key": Setting("path", None, "the ssh key root on the box takes (its `.pub` beside it goes into cloud-init)"),
    "platform": Setting("str", "gpu-h100-sxm", "the compute platform"),
    "preset": Setting("str", "1gpu-16vcpu-200gb", "the platform's preset"),
    "disk_gib": Setting("int", 100, "the boot disk's size in GiB (an image saved from it is this large at most)"),
    "max_dph": Setting("float", 2.50, "the pricing policy's cap, dollars a GPU-hour, at which every running minute is "
                       "booked"),
    "disk_dph": Setting("float", 0.02, "the boot disk's dollars an hour, booked for every minute the box exists"),
    "minutes": Setting("int", 720, "a start's maximum lifetime, its absolute end: its watchdog deletes the box at it, "
                       "whatever runs, and the box powers itself off at it (12 hours: both idle guards proven on a "
                       "real box, 2026-11-29)"),
    "cli": Setting("path", "~/.local/bin/nebius", "the provider's CLI"),
    "billing_contract": Setting("str?", None, "the billing contract (its id) whose export reconciles the book; none: the "
                                "book is not reconciled"),
}

#: how long a billing export may take to be ready, seconds
EXPORT_SECS = 900

#: how long a create, a stop or a start may take before it counts as failed
WAIT_SECS = 600


#: THE BOX IMAGE IS A CACHED BUILD OUTPUT (amendment 8): an image a start saves after the recipe prepared its box is named
#: by the recipe's digest after this label (`save_image`), and a family keeps its newest `KEEP_IMAGES` (`prune_images`)
IMAGE_LABEL = "r"
KEEP_IMAGES = 2


def as_json(text: str) -> dict:
    """The JSON object in a CLI reply (a waiting line may precede it), {} if none."""
    at = text.find("{")
    try:
        return json.loads(text[at:]) if at >= 0 else {}
    except json.JSONDecodeError:
        return {}


def user_data(public_key: str) -> str:
    """Cloud-init: the key for ubuntu and root, root's login by key alone."""
    return ("#cloud-config\ndisable_root: false\nusers:\n  - name: ubuntu\n    sudo: ALL=(ALL) NOPASSWD:ALL\n"
            f"    shell: /bin/bash\n    ssh_authorized_keys:\n      - {public_key}\n"
            "write_files:\n  - path: /etc/ssh/sshd_config.d/00-fsla-box-root.conf\n"
            "    content: \"PermitRootLogin prohibit-password\\n\"\n"
            "  - path: /root/.ssh/authorized_keys\n    permissions: \"0600\"\n"
            f"    content: \"{public_key}\\n\"\n"
            "runcmd:\n  - [systemctl, restart, ssh]\n")


class Nebius:
    kind = "nebius"
    stops = True
    #: THE MEASURED COLD START (T53's trial, 2026-11-29, fsla-scratch workflows/c7074ef4/gpu-t1-progress.md): a resume
    #: 75 s from the ask to the worker registered, then its first run about 245 s longer than a warm one (288 s against
    #: 43 s: the worker staging the environment's tree from its own disk) -- the idle hold until the book records one
    cold_start_secs = 320
    #: its idle hold avoids a resume: an idle box is stopped, and the next start resumes it
    avoids = {"kind": "resume_stopped"}

    def __init__(self, settings: dict):
        self.s = settings
        #: the spot price (capped) a running hour pays as last read by `price`, else None: the cap stands in
        self.spot: float | None = None
        #: the real price `price` last read (None until it reads one, and where it only estimates)
        self.price_read: Price | None = None

    # -- the CLI ---------------------------------------------------------------------------------------------------

    def cli(self, *args: str, timeout: int = 300) -> tuple[int | None, str, str]:
        """One CLI call as the profile, logged whole (its time, arguments, exit code and the head of each stream)."""
        argv = [self.s["cli"], "--profile", self.s["profile"], *args]
        code, out, err = None, "", ""
        try:
            done = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
            code, out, err = done.returncode, done.stdout, done.stderr
        except subprocess.TimeoutExpired as e:
            err = f"timeout after {timeout} s: {e!r}"
        finally:
            log = Path(self.s["log"])
            log.parent.mkdir(parents=True, exist_ok=True)
            with open(log, "a") as f:
                f.write(json.dumps({"utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "args": list(args),
                                    "exit": code, "stdout": out[:4000], "stderr": err[:1500]}) + "\n")
        return code, out, err

    def _get(self, kind: str, rid: str) -> tuple[bool, dict, bool]:
        """`(answered, record, not_found)` of one get by id."""
        code, out, err = self.cli("compute", kind, "get", "--id", rid, "--format", "json", timeout=120)
        gone = code != 0 and "notfound" in (out + err).lower().replace(" ", "").replace("_", "")
        return code == 0, as_json(out) if code == 0 else {}, gone

    def _list(self, kind: str) -> list[dict] | None:
        """A successful listing's items, or None."""
        code, out, _ = self.cli("compute", kind, "list", "--parent-id", self.s["project"], "--format", "json",
                                timeout=120)
        return as_json(out).get("items", []) if code == 0 else None

    def listing(self) -> list[dict] | None:
        """The instances the project lists, each `{"id", "name", "state"}` (the router's poll), or None where it did not
        answer."""
        items = self._list("instance")
        return None if items is None else [
            {"id": i.get("metadata", {}).get("id"), "name": i.get("metadata", {}).get("name", ""),
             "state": i.get("status", {}).get("state", "?")} for i in items]

    def absent(self, kind: str, rid: str) -> bool:
        """`kind` ("instance" or "disk") `rid` is gone: its record says NotFound AND a successful listing lacks it."""
        _, _, gone = self._get(kind, rid)
        if not gone:
            return False
        items = self._list(kind)
        return items is not None and rid not in {i.get("metadata", {}).get("id") for i in items}

    def _disk(self, box: Box) -> str | None:
        """The box's boot disk id by its name ("" where a successful listing has none), None where unknown."""
        items = self._list("disk")
        if items is None:
            return None
        return next((i["metadata"]["id"] for i in items if i["metadata"].get("name") == f"{box.name}-boot"), "")

    @staticmethod
    def _address(record: dict) -> str | None:
        for n in record.get("status", {}).get("network_interfaces", []):
            address = n.get("public_ip_address", {}).get("address")
            if address:
                return address.split("/")[0]
        return None

    # -- the interface ---------------------------------------------------------------------------------------------

    def cost(self, running_minutes: float, minutes: float) -> float:
        """ACTUAL DOLLARS: the running minutes at the spot price last read (`price`; the cap where none has been) and
        every minute's disk. Never calls the provider (the placer asks under its lock)."""
        rate = self.s["max_dph"] if self.spot is None else self.spot
        return round((rate * running_minutes + self.s["disk_dph"] * minutes) / 60.0, 3)

    def capped(self, running_minutes: float, minutes: float) -> float:
        """The same minutes at the policy's cap: the figure the book once booked every session at."""
        return round((self.s["max_dph"] * running_minutes + self.s["disk_dph"] * minutes) / 60.0, 3)

    def price(self) -> Price:
        """The platform's spot price (the highest of its regions'), capped at the policy's `max_dph`, and the disk's;
        else the cap, the estimate."""
        estimate = round(self.s["max_dph"] + self.s["disk_dph"], 4)
        code, out, err = self.cli("billing", "v1alpha1", "spot-price", "list", "--all", "--format", "json", timeout=120)
        items = as_json(out).get("items", []) if code == 0 else []
        spot = spot_price(items, self.s["platform"])
        if spot is None:
            why = f"exit {code}: {err.strip()[-200:]}" if code else f"no item of platform {self.s['platform']}"
            return Price(estimate, f"estimate: the policy's cap and the disk (Nebius's spot price: {why})")
        self.spot = min(spot, self.s["max_dph"])
        self.price_read = Price(round(self.spot + self.s["disk_dph"], 4),
                                "Nebius's spot price (billing v1alpha1 spot-price list) under the policy's cap, and the "
                                "disk", time.time())
        return self.price_read

    def billed(self, since: str | None) -> Billed:
        """The project's billed total over the months from `since`'s to this one, by the contract's FOCUS export."""
        source = "Nebius's billing export (one-time-export, FOCUS 1.2)"
        contract = self.s.get("billing_contract")
        if not contract:
            return Billed(None, None, source, "no billing_contract setting: Nebius bills a contract, whose export this "
                          "reads")
        now = time.gmtime()
        start, end = (since or time.strftime("%Y-%m", now))[:7], time.strftime("%Y-%m", now)
        code, out, err = self.cli("billing", "v1alpha1", "one-time-export", "create", "--parent-id", contract,
                                  "--start-period", start, "--end-period", end, "--format", "export_format_focus_1_2_csv",
                                  timeout=300)
        #: the export's own --format takes the output's flag, so its reply is the CLI's default form, YAML (2026-11-29:
        #: the export succeeded, exit 0, and a JSON parse of its reply found nothing): read by `export_reply`
        export, url = export_reply(out)
        if code != 0 or not export:
            return Billed(None, None, source, f"the export was not made (exit {code}): {(out + err)[-300:]}")
        deadline = time.time() + EXPORT_SECS
        while not url and time.time() < deadline:
            time.sleep(15)
            code, out, _ = self.cli("billing", "v1alpha1", "one-time-export", "get", "--id", export, timeout=120)
            url = export_reply(out)[1] if code == 0 else None
        if url:
            import urllib.request

            with urllib.request.urlopen(url, timeout=300) as reply:
                data = reply.read()
            dollars, as_of, items = focus_totals(export_csvs(data), self.s["project"])
            if as_of:
                return Billed(dollars, as_of, f"{source} of contract {contract}, {start}..{end}", items=items)
            return Billed(None, None, source, "the export holds no row of the project: " + export_shape(export_csvs(data)))
        return Billed(None, None, source, f"the export {export} was not ready in {EXPORT_SECS} s")

    def watchdog_script(self, box: Box) -> str:
        cli = f"{self.s['cli']} --profile {self.s['profile']}"
        return (f"{cli} compute instance delete --id {box.id}; sleep 60; for d in $({cli} compute disk list --parent-id "
                f"{self.s['project']} --format json | python3 -c \"import json,sys;print(' '.join(i['metadata']['id'] "
                f"for i in json.load(sys.stdin).get('items',[]) if i['metadata'].get('name')=='{box.name}-boot'))\"); "
                f"do {cli} compute disk delete --id $d; done")

    def start(self, image: str, minutes: int, command: str | None = None) -> Box:
        name = box_name(self.kind, time.strftime("%Y%m%d-%H%M%S", time.gmtime()), command)
        public = Path(self.s["ssh_key"] + ".pub").read_text().strip()
        started = time.time()
        code, out, err = self.cli(
            "compute", "instance", "create", "--parent-id", self.s["project"], "--name", name,
            "--resources-platform", self.s["platform"], "--resources-preset", self.s["preset"],
            "--boot-disk-managed-disk-name", f"{name}-boot", "--boot-disk-managed-disk-type", "network_ssd",
            "--boot-disk-managed-disk-size-gibibytes", str(self.s["disk_gib"]),
            "--boot-disk-managed-disk-source-image-family-image-family", image,
            "--boot-disk-managed-disk-source-image-family-parent-id", self.s["project"],
            "--boot-disk-attach-mode", "READ_WRITE",
            "--network-interfaces", json.dumps([{"name": "eth0", "ip_address": {}, "public_ip_address": {},
                                                 "subnet_id": self.s["subnet"]}]),
            "--cloud-init-user-data", user_data(public), "--spot-pricing-policy-id", self.s["policy"],
            "--preemptible-on-preemption", "stop", "--recovery-policy", "FAIL", "--format", "json", timeout=WAIT_SECS)
        made = as_json(out)
        vm = made.get("metadata", {}).get("id") or made.get("resource_id")
        if not vm:
            #: a create whose reply names no VM: found by its name, so nothing is left unaccounted for
            vm = next((i["metadata"]["id"] for i in self._list("instance") or [] if i["metadata"].get("name") == name),
                      None)
        if not vm:
            raise SystemExit(f"the create gave no VM (exit {code}): {(out + err)[:600]}")
        box = Box(kind=self.kind, id=vm, name=name, created=started, phases={"created": round(time.time() - started, 1)},
                  start_kind="from_image")
        box.phases["watchdog pid"] = arm_watchdog(self.watchdog_script(box), (minutes + 5) * 60,
                                                  Path(self.s["log"]).with_name("watchdog.log"))
        return self._running(box, started, "running")

    #: the start CLI's words for a spot resume refused for want of capacity (a new VM is the way on)
    CAPACITY = ("capacity", "resource exhausted", "resource_exhausted", "quota", "insufficient", "no available",
                "not enough")

    @classmethod
    def refused_for_capacity(cls, code: int | None, out: str, err: str) -> bool:
        text = (err or out).lower()
        return bool(code) and "preempt" not in text and any(w in text for w in cls.CAPACITY)

    @staticmethod
    def _why_not(code: int | None, out: str, err: str) -> str:
        """Why a start's own CLI call failed, in a clause (empty where it succeeded): Nebius's preemption (spot capacity
        reclaimed the VM while it started: exit 62, `operation was aborted due to vm preemption`, 2026-12-02) named as
        such, any other failure by its exit code and the tail of its message."""
        if not code:
            return ""
        text = " ".join((err or out).split())
        if "preempt" in text.lower():
            return (f" (Nebius preempted it during the start, exit {code}: spot capacity reclaimed it; its disk is kept "
                    "and a later start resumes it)")
        return f" (the start's CLI call failed, exit {code}: {text[-300:]})"

    def _running(self, box: Box, since: float, phase: str, why: str = "") -> Box:
        """The box once its record says RUNNING with an address; refused on STOPPED or ERROR once it has run, or two
        minutes after the ask (a new VM reports STOPPED before it starts) -- at once where the start's own CLI call
        failed (`why`, `_why_not`), its reason in the refusal. A PREEMPTION is told from a fault: the box ran (STARTING or
        RUNNING seen) and is STOPPED with no stop of ours, or the start CLI said `preempted`: `Preempted`, never a fault."""
        ran = False
        while time.time() - since < WAIT_SECS:
            ok, record, _ = self._get("instance", box.id)
            state = record.get("status", {}).get("state", "?") if ok else "?"
            ran = ran or state in ("RUNNING", "STARTING")
            address = self._address(record)
            if state == "RUNNING" and address:
                box.address = address
                box.running_since = time.time()
                #: a VM is billed from RUNNING: the cold start's billing_begins
                box.billing_began = box.running_since
                box.phases[phase] = round(time.time() - box.created, 1)
                return box
            if state in ("STOPPED", "STOPPING", "ERROR", "DELETING") and (ran or why or time.time() - since > 120):
                if state in ("STOPPED", "STOPPING") and (ran or "preempt" in why):
                    said = why or " (preempted: it ran, and is STOPPED with no stop of ours)"
                    raise Preempted(f"box {box.id} did not start: {state}{said}", box)
                raise SystemExit(f"box {box.id} did not start: {state}{why}")
            time.sleep(10)
        raise SystemExit(f"box {box.id} not RUNNING after {WAIT_SECS} s")

    def status(self, box: Box) -> Status:
        ok, record, gone = self._get("instance", box.id)
        items = self._list("instance")
        if gone and items is not None and box.id not in {i.get("metadata", {}).get("id") for i in items}:
            return Status("GONE", None, True)
        state = record.get("status", {}).get("state", "?") if ok else "?"
        listed = next((i.get("status", {}).get("state") for i in items or [] if i.get("metadata", {}).get("id") == box.id),
                      None)
        return Status(state, self._address(record), ok and items is not None and listed == state)

    def stop(self, box: Box) -> Status:
        self.cli("compute", "instance", "stop", "--id", box.id, timeout=WAIT_SECS)
        deadline = time.time() + WAIT_SECS
        while time.time() < deadline:
            status = self.status(box)
            if status.state == "STOPPED" and status.verified:
                if box.running_since:
                    box.running_secs += time.time() - box.running_since
                    box.running_since = None
                box.address = None
                return status
            time.sleep(5)
        raise SystemExit(f"box {box.id} not STOPPED (by two reads) after {WAIT_SECS} s")

    def resume(self, box: Box) -> Box:
        asked = time.time()
        code, out, err = self.cli("compute", "instance", "start", "--id", box.id, timeout=WAIT_SECS)
        box.start_kind = "resume_stopped"
        if self.refused_for_capacity(code, out, err):
            raise Preempted(f"box {box.id} not resumed: Nebius refused the start for capacity (exit {code}: "
                            f"{' '.join((err or out).split())[-200:]})", box, capacity=True)
        return self._running(box, asked, f"resumed {round(asked - box.created)}", self._why_not(code, out, err))

    def save_image(self, box: Box, family: str, recipe: str | None = None) -> str:
        """The box's boot disk saved as the newest image of `family` (the box stopped first), its name labelled with the
        recipe that prepared it (`recipe`, its digest: `IMAGE_LABEL`)."""
        if self.status(box).state != "STOPPED":
            self.stop(box)
        disk = self._disk(box)
        if not disk:
            raise SystemExit(f"box {box.id}'s boot disk {box.name}-boot is not listed: no image saved")
        name = f"{family}-{IMAGE_LABEL}{recipe[:12]}-{box.name}" if recipe else f"{family}-{box.name}"
        code, out, err = self.cli("compute", "image", "create", "--parent-id", self.s["project"],
                                  "--name", name, "--image-family", family, "--source-disk-id", disk,
                                  "--format", "json", timeout=2400)
        image = as_json(out).get("metadata", {}).get("id") if code == 0 else None
        if not image:
            raise SystemExit(f"image not saved (exit {code}): {(out + err)[:600]}")
        return image

    def prune_images(self, family: str, keep: int = KEEP_IMAGES) -> list[str]:
        """The images of `family` but the newest `keep` deleted (amendment 8: the box image is a cached build output, its
        last two kept); the ids deleted. A listing that fails deletes nothing."""
        code, out, _ = self.cli("compute", "image", "list", "--parent-id", self.s["project"], "--format", "json")
        if code != 0:
            return []
        mine = [i for i in as_json(out).get("items", [])
                if (i.get("spec", {}).get("image_family") == family
                    or str(i.get("metadata", {}).get("name", "")).startswith(f"{family}-"))]
        mine.sort(key=lambda i: str(i.get("metadata", {}).get("created_at", "")), reverse=True)
        gone = []
        for image in mine[keep:]:
            ident = image.get("metadata", {}).get("id")
            if ident and self.cli("compute", "image", "delete", "--id", ident)[0] == 0:
                gone.append(ident)
        return gone

    def destroy(self, box: Box) -> bool:
        """The VM, then its boot disk, each gone only when both answers agree; the delete repeated until then."""
        if box.running_since:
            box.running_secs += time.time() - box.running_since
            box.running_since = None
        gone_vm = gone_disk = False
        disk: str | None = None
        for attempt in range(48):
            if not gone_vm:
                if attempt % 6 == 0:
                    self.cli("compute", "instance", "delete", "--id", box.id, "--async", timeout=120)
                gone_vm = self.absent("instance", box.id)
                if gone_vm:
                    box.phases["vm gone"] = round(time.time() - box.created, 1)
            if gone_vm and not gone_disk:
                if disk is None:
                    disk = self._disk(box)
                if disk == "":
                    gone_disk = self._disk(box) == ""
                elif disk:
                    if attempt % 6 == 0:
                        self.cli("compute", "disk", "delete", "--id", disk, "--async", timeout=120)
                    gone_disk = self.absent("disk", disk)
            if gone_vm and gone_disk:
                box.phases["disk gone"] = round(time.time() - box.created, 1)
                return True
            time.sleep(10)
        return False


def spot_price(items: list[dict], platform: str) -> float | None:
    """The highest spot price, dollars an hour, of `platform` among a spot-price listing's items (`SpotPrice`:
    `compute_instance.platform`, `price.value`), or None."""
    found = []
    for item in items:
        if (item.get("compute_instance") or {}).get("platform") != platform:
            continue
        try:
            found.append(float((item.get("price") or {}).get("value")))
        except (TypeError, ValueError):
            continue
    return max(found) if found else None


def export_shape(texts: list[str]) -> str:
    """What an export holds, for the reader of a refusal: each CSV's columns, row count and its distinct SubAccountIds
    and ResourceId heads (ids, never a credential)."""
    import csv
    import io

    out = []
    for text in texts:
        rows = list(csv.DictReader(io.StringIO(text)))
        subs = sorted({(r.get("SubAccountId") or "")[:48] for r in rows})[:5]
        res = sorted({(r.get("ResourceId") or "")[:24] for r in rows})[:5]
        out.append(f"{len(rows)} rows, columns {list(rows[0]) if rows else 'none'}, SubAccountIds {subs}, "
                   f"ResourceIds {res}")
    return "; ".join(out) or "no CSV"


def find_url(record: object) -> str | None:
    """The first https URL anywhere in a CLI record (an export's download URL), or None."""
    if isinstance(record, str):
        return record if record.startswith("https://") else None
    values = record.values() if isinstance(record, dict) else record if isinstance(record, list) else []
    return next((u for u in (find_url(v) for v in values) if u), None)


def export_reply(text: str) -> tuple[str | None, str | None]:
    """An export's id and its download URL (None until it is ready) from the CLI's reply: JSON where the reply is
    JSON, else its YAML form's `metadata: id:` and `status: download_url:` (the create's reply, whose `--format` is the
    export's)."""
    made = as_json(text)
    if made:
        return made.get("metadata", {}).get("id") or made.get("resource_id"), find_url(made.get("status") or made)
    block = re.search(r"^metadata:\n((?:[ \t]+.*\n?)*)", text, re.M)
    found = re.search(r"^[ \t]+id:[ \t]*[\"']?([\w-]+)", block.group(1), re.M) if block else None
    url = re.search(r"^[ \t]+download_url:[ \t]*[\"']?(https://\S+?)[\"']?$", text, re.M)
    return (found.group(1) if found else None), (url.group(1) if url else None)


def export_csvs(data: bytes) -> list[str]:
    """The export's CSV texts: its download is a tar.gz of them (2026-11-29), a gzip of one, or one CSV."""
    import gzip
    import io
    import tarfile

    if data[:2] != b"\x1f\x8b":
        return [data.decode("utf-8", errors="replace")]
    try:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
            return [tar.extractfile(m).read().decode("utf-8", errors="replace") for m in tar.getmembers()
                    if m.isfile() and m.name.endswith(".csv")]
    except tarfile.ReadError:
        return [gzip.decompress(data).decode("utf-8", errors="replace")]


def focus_totals(texts: list[str], project: str) -> tuple[float, str | None, tuple]:
    """`focus_total` over each of an export's CSVs: their totals summed, the latest end, every part."""
    total, last, items = 0.0, None, ()
    for text in texts:
        dollars, end, parts = focus_total(text, project)
        total, items = total + dollars, items + parts
        last = end if end and (last is None or end > last) else last
    return round(total, 4), last, items


def focus_total(text: str, project: str) -> tuple[float, str | None, tuple]:
    """A FOCUS CSV's BilledCost summed over the rows naming `project` (its SubAccountId, x_ProjectId, or a ResourceId
    under it), the
    latest ChargePeriodEnd among them (the book's date form), and each row as a part (its charge period and resource:
    `boxes.attribute`); (0, None, ()) where none names it."""
    import csv
    import io

    total, last, items = 0.0, None, []
    for row in csv.DictReader(io.StringIO(text)):
        if project not in " ".join((row.get("SubAccountId") or "", row.get("x_ProjectId") or "",
                                    row.get("ResourceId") or "")):
            continue
        try:
            cost = float(row.get("BilledCost") or 0)
        except ValueError:
            continue
        total += cost
        if row.get("ChargePeriodStart") and row.get("ChargePeriodEnd"):
            items.append({"start": row["ChargePeriodStart"], "end": row["ChargePeriodEnd"], "dollars": cost,
                          "resource": " ".join(filter(None, (row.get("ResourceId"), row.get("ResourceName"))))})
        end = (row.get("ChargePeriodEnd") or "")[:16].replace(" ", "T")
        if end and (last is None or end > last):
            last = end
    return round(total, 4), (last + "Z" if last and not last.endswith("Z") else last), tuple(items)


__all__ = ["Nebius", "SETTINGS", "as_json", "export_csvs", "export_reply", "export_shape", "find_url", "focus_total",
           "focus_totals", "spot_price", "user_data"]
