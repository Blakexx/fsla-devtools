"""THE MACHINE'S DEVICES, chosen in the dev config and never detected by the graph (`host.devices`, as `host.build_limit`
is): each device's name, UUID, driver, compute capability and memory. The front door hands them to the graph
(`--repo_env=FSLA_HOST_DEVICES=<json>`), and the `host_gpu` repository writes the identity every instrument and diff
side on the device is keyed on from that alone; this machine's execution platform carries them as its `gpu_devices`
exec property, which keys every device tier and lane run here (fsla_devtools.graph.platforms) -- no repository rule
runs nvidia-smi, so the identity is the config's and moves only when the config does.

The machine check (`checks`, a row of a workspace's `bazel run //:check`) holds the config to the machine: it reads
nvidia-smi and refuses a config whose devices differ from what the driver names, printing the exact line to set. A rented
box's image or the fleet's provisioning writes that line from the instance's GPU: setup, outside the graph.
"""
from __future__ import annotations

import json
import shutil
import subprocess

from fsla_devtools import config

#: one device, as the config names it and the identity records it
FIELDS = ("name", "uuid", "driver", "compute_cap", "memory_mib")
#: what nvidia-smi is asked for, in `FIELDS`' order
QUERY = "name,uuid,driver_version,compute_cap,memory.total"
#: the repository environment variable the front door writes the devices into (`host_gpu`'s one input)
VARIABLE = "FSLA_HOST_DEVICES"


def configured() -> list[dict]:
    """The config's devices, `[]` where it names none."""
    return config.machine("host.devices") or []


def encoded(devices: list[dict]) -> str:
    """The devices as the repository environment carries them: compact JSON, its keys sorted."""
    return json.dumps(devices, sort_keys=True, separators=(",", ":"))


def rc_line(devices: list[dict]) -> str:
    """The machine rc's line handing the devices to every repository rule (one token, quoted: a name has spaces)."""
    return f"common '--repo_env={VARIABLE}={encoded(devices)}'\n"


def detected() -> list[dict] | str:
    """The devices as nvidia-smi names them, or why it cannot."""
    smi = shutil.which("nvidia-smi")
    if not smi:
        return "no nvidia-smi on PATH"
    done = subprocess.run([smi, f"--query-gpu={QUERY}", "--format=csv,noheader,nounits"], capture_output=True,
                          text=True, timeout=60)
    if done.returncode:
        return f"nvidia-smi exited {done.returncode}: {done.stderr.strip()}"
    devices = []
    for line in done.stdout.splitlines():
        if line.strip():
            name, uuid, driver, cap, memory = [w.strip() for w in line.split(",")]
            devices.append({"name": name, "uuid": uuid, "driver": driver, "compute_cap": cap, "memory_mib": int(memory)})
    return devices


def checks(found: list[dict] | str | None = None) -> list[tuple[bool, str, str]]:
    """The machine check's row: the config's devices are the machine's. `found` stands in for nvidia-smi in a test."""
    want, found = configured(), detected() if found is None else found
    where = config.directory() / "host.json"
    if isinstance(found, str):
        #: a machine with no driver: a config naming no device holds; one naming devices cannot be checked here
        return [(not want, f"host.devices: {len(want)} configured; the machine's cannot be read ({found})",
                 "" if not want else f"run the check where the driver is, or set \"devices\": [] in {where}")]
    ok = want == found
    line = json.dumps(found)
    return [(ok, f"host.devices names the machine's {len(found)} device(s)" + ("" if ok else f" (it names {len(want)}: "
             f"{', '.join(d['name'] + ' ' + d['uuid'] for d in want) or 'none'})"),
             "" if ok else f"set \"devices\": {line} in {where}")]


__all__ = ["FIELDS", "QUERY", "VARIABLE", "checks", "configured", "detected", "encoded", "rc_line"]
