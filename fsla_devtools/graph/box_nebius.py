"""THE NEBIUS BOX PROVIDER (fsla_devtools.graph.boxes' interface): a preemptible GPU VM made with the provider's own CLI,
acting as the profile the settings name, whose credentials stay in the CLI's own config. Moved from the rented-box
sessions' tool (2026-11-15 to 2026-11-29: 301 sessions), with its safeguards: every CLI call logged whole, a box or a
disk counted gone (or stopped) only when its record by id and a successful listing agree, the delete repeated until
then, a detached watchdog at the cap.

The box: `settings["platform"]` / `["preset"]` (default `gpu-h100-sxm` / `1gpu-16vcpu-200gb`), its boot disk a
`network_ssd` of `disk_gib` from the image family `image` of the project's own, preemptible at the spot price under
the pricing policy `policy` (its cap `max_dph` a GPU-hour; the book books every minute at it), stopped (never deleted)
when preempted, and never restarted after a guest power-off (`--recovery-policy FAIL`). Cloud-init gives root the
settings' ssh key (its public half, `<ssh_key>.pub`).
"""
from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path

from fsla_devtools.graph.boxes import Box, Setting, Status, arm_watchdog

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
    "minutes": Setting("int", 90, "a start's maximum lifetime: its watchdog deletes the box at it, whatever runs"),
    "cli": Setting("path", "~/.local/bin/nebius", "the provider's CLI"),
}

#: how long a create, a stop or a start may take before it counts as failed
WAIT_SECS = 600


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
        return round((self.s["max_dph"] * running_minutes + self.s["disk_dph"] * minutes) / 60.0, 3)

    def watchdog_script(self, box: Box) -> str:
        cli = f"{self.s['cli']} --profile {self.s['profile']}"
        return (f"{cli} compute instance delete --id {box.id}; sleep 60; for d in $({cli} compute disk list --parent-id "
                f"{self.s['project']} --format json | python3 -c \"import json,sys;print(' '.join(i['metadata']['id'] "
                f"for i in json.load(sys.stdin).get('items',[]) if i['metadata'].get('name')=='{box.name}-boot'))\"); "
                f"do {cli} compute disk delete --id $d; done")

    def start(self, image: str, minutes: int) -> Box:
        name = "fsla-box-" + time.strftime("%Y%m%d-%H%M%S", time.gmtime())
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

    def _running(self, box: Box, since: float, phase: str) -> Box:
        """The box once its record says RUNNING with an address; refused on STOPPED or ERROR once it has run, or two
        minutes after the ask (a new VM reports STOPPED before it starts)."""
        ran = False
        while time.time() - since < WAIT_SECS:
            ok, record, _ = self._get("instance", box.id)
            state = record.get("status", {}).get("state", "?") if ok else "?"
            ran = ran or state in ("RUNNING", "STARTING")
            address = self._address(record)
            if state == "RUNNING" and address:
                box.address = address
                box.running_since = time.time()
                box.phases[phase] = round(time.time() - box.created, 1)
                return box
            if state in ("STOPPED", "STOPPING", "ERROR", "DELETING") and (ran or time.time() - since > 120):
                raise SystemExit(f"box {box.id} did not start: {state}")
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
        self.cli("compute", "instance", "start", "--id", box.id, timeout=WAIT_SECS)
        box.start_kind = "resume_stopped"
        return self._running(box, asked, f"resumed {round(asked - box.created)}")

    def save_image(self, box: Box, family: str) -> str:
        if self.status(box).state != "STOPPED":
            self.stop(box)
        disk = self._disk(box)
        if not disk:
            raise SystemExit(f"box {box.id}'s boot disk {box.name}-boot is not listed: no image saved")
        code, out, err = self.cli("compute", "image", "create", "--parent-id", self.s["project"],
                                  "--name", f"{family}-{box.name}", "--image-family", family, "--source-disk-id", disk,
                                  "--format", "json", timeout=2400)
        image = as_json(out).get("metadata", {}).get("id") if code == 0 else None
        if not image:
            raise SystemExit(f"image not saved (exit {code}): {(out + err)[:600]}")
        return image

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


__all__ = ["Nebius", "SETTINGS", "as_json", "user_data"]
