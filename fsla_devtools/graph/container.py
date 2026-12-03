"""THE CONTAINER RUNTIME (Blake, 2026-11-29: a container-runtime interface with Docker first; one shape on every provider):
what starts a worker's long-lived container of the one image (fsla_devtools.graph.worker) -- on the desk (its CPU
worker and one a card, `fsla_devtools.graph.router`) and on a box (`fsla_devtools.graph.gpu`) -- and the one place that
names a runtime's commands: nothing else in fsla-devtools names Docker. The machine config names the runtime
(`router.container_runtime`); Docker is its only implementation (`RUNTIMES`).

A WORKER'S CONTAINER (`Spec`) is always hardened (amendment 2): its root filesystem read-only (`--read-only`, a tmpfs at
/tmp and /run), no network but its loopback (the router reached through the relays' sockets, a mount:
fsla_devtools.graph.worker_program), its own resource limit (cores, memory, processes), the GPU by its id or none, the
seccomp profile that lets Bazel's linux-sandbox make its namespaces (fsla_devtools.graph.box_sandbox) and the image's
own user, never overridden. A runtime gives the commands as an argument list (run here) or as shell text (a box's
recipe, its unit), the same options either way.
"""
from __future__ import annotations

import dataclasses
import shlex
import shutil
import subprocess
from pathlib import Path

from fsla_devtools import config


@dataclasses.dataclass
class Spec:
    """A worker's container: `name`, `image`, `command`, `mounts` [(source, target, read_only)], `gpu` (None, "all" or
    a card's uuid), `cpus`, `memory_gb`, `pids`, `env`, `seccomp` (a profile's path on the machine), `opts_file` (a
    file on the machine holding more security options, read when the container starts: a box's AppArmor options,
    fsla_devtools.graph.box_sandbox.BOX_OPTS), `ipc_host` (CUDA's IPC, a GPU worker's), `hosts` ({name: address}: the
    container's own host names, its network still none -- a name its relays carry, at its loopback), `cdi` (the GPU
    through the Container Device Interface, `--device nvidia.com/gpu=...`, never the NVIDIA runtime's hook: on Linux
    the hook mounts a populated tmpfs over /proc/driver/nvidia, and a proc mount in a user namespace -- every
    linux-sandbox's -- is refused while a populated mount covers part of the container's proc: GPU session 4, `"mount
    proc": Operation not permitted` on the box; the CDI spec mounts the device nodes and libraries alone)."""
    name: str
    image: str
    command: list[str]
    mounts: list[tuple[str, str, bool]] = dataclasses.field(default_factory=list)
    gpu: str | None = None
    cpus: float | None = None
    memory_gb: float | None = None
    pids: int | None = 32768
    env: dict[str, str] = dataclasses.field(default_factory=dict)
    seccomp: str | None = None
    opts_file: str | None = None
    ipc_host: bool = False
    hosts: dict[str, str] = dataclasses.field(default_factory=dict)
    cdi: bool = False


class Docker:
    """THE DOCKER RUNTIME: `docker run --init --read-only --network none ...`, one container a worker by its name."""
    name = "docker"

    def __init__(self, binary: str | None = None):
        self.binary = binary or shutil.which("docker") or "/usr/bin/docker"

    def _options(self, spec: Spec) -> list[str]:
        out = ["--name", spec.name, "--init", "--read-only", "--tmpfs", "/tmp:exec", "--tmpfs", "/run",
               "--network", "none"]
        if spec.gpu and spec.cdi:
            out += ["--device", f"nvidia.com/gpu={spec.gpu}"]
        elif spec.gpu:
            out += ["--gpus", "all" if spec.gpu == "all" else f'"device={spec.gpu}"']
        if spec.ipc_host:
            out += ["--ipc=host"]
        if spec.cpus:
            out += [f"--cpus={spec.cpus:g}"]
        if spec.memory_gb:
            out += [f"--memory={int(spec.memory_gb * 1024)}m"]
        if spec.pids:
            out += [f"--pids-limit={spec.pids}"]
        if spec.seccomp:
            out += ["--security-opt", f"seccomp={spec.seccomp}"]
        for source, target, ro in spec.mounts:
            out += ["-v", f"{source}:{target}" + (":ro" if ro else "")]
        for k, v in spec.env.items():
            out += ["--env", f"{k}={v}"]
        for name, address in sorted(spec.hosts.items()):
            out += ["--add-host", f"{name}:{address}"]
        return out

    def run_argv(self, spec: Spec, detach: bool = True) -> list[str]:
        """The argument list that starts the container here (`opts_file` read now)."""
        extra = Path(spec.opts_file).read_text().split() if spec.opts_file else []
        return [self.binary, "run", *(["-d"] if detach else []), "--rm", *self._options(spec), *extra, spec.image,
                *spec.command]

    def run_shell(self, spec: Spec, detach: bool = False) -> str:
        """The shell text that starts it on another machine (a box's unit): `opts_file` read there at the start."""
        words = [shlex.quote(w) if not w.startswith('"device=') else f"'{w}'" for w in self._options(spec)]
        extra = [f"$(cat {shlex.quote(spec.opts_file)})"] if spec.opts_file else []
        return " ".join(["docker", "run", *(["-d"] if detach else []), "--rm", *words, *extra, shlex.quote(spec.image),
                         *map(shlex.quote, spec.command)])

    def stop_shell(self, name: str) -> str:
        return f"docker rm -f {shlex.quote(name)} >/dev/null 2>&1 || true"

    def start(self, spec: Spec) -> None:
        """The container started (one of its name before it removed)."""
        self.remove(spec.name)
        done = subprocess.run(self.run_argv(spec), capture_output=True, text=True, timeout=120)
        if done.returncode:
            raise SystemExit(f"container {spec.name} did not start: {done.stderr.strip()[-600:]}")

    def remove(self, name: str) -> None:
        subprocess.run([self.binary, "rm", "-f", name], capture_output=True, timeout=60)

    def running(self, name: str) -> bool:
        done = subprocess.run([self.binary, "inspect", "-f", "{{.State.Running}}", name], capture_output=True, text=True,
                              timeout=30)
        return done.returncode == 0 and done.stdout.strip() == "true"

    def logs(self, name: str, tail: int = 40) -> str:
        done = subprocess.run([self.binary, "logs", "--tail", str(tail), name], capture_output=True, text=True,
                              timeout=30)
        return (done.stdout + done.stderr).strip()

    def has_image(self, tag: str) -> bool:
        return subprocess.run([self.binary, "image", "inspect", tag], capture_output=True, timeout=60).returncode == 0

    def build(self, base: str, layer: Path, target: str, tag: str) -> None:
        """The image `tag`: `base` with the folder `layer` at `target`, its own user and entrypoint the base's."""
        dockerfile = f"FROM {base}\nCOPY . {target}/\n"
        done = subprocess.run([self.binary, "build", "-q", "-t", tag, "-f", "-", str(layer)], input=dockerfile,
                              capture_output=True, text=True, timeout=1800)
        if done.returncode:
            raise SystemExit(f"the worker image {tag} was not built: {done.stderr.strip()[-600:]}")

    def build_shell(self, base: str, layer: str, target: str, tag: str) -> str:
        """`build` as shell text on another machine (a box's recipe)."""
        return (f"printf 'FROM %s\\nCOPY . %s/\\n' {shlex.quote(base)} {shlex.quote(target)} | "
                f"docker build -q -t {shlex.quote(tag)} -f - {shlex.quote(layer)}")

    def has_image_shell(self, tag: str) -> str:
        return f"docker image inspect {shlex.quote(tag)} >/dev/null 2>&1"

    def pull_shell(self, image: str) -> str:
        return f"docker pull -q {shlex.quote(image)}"

    def check_shell(self, image: str, command: str) -> str:
        """A one-off run of `image` with every GPU and no network (a box's recipe's last check)."""
        return f"docker run --rm --gpus all --network none {shlex.quote(image)} bash -c {shlex.quote(command)}"

    def install_shell(self) -> str:
        """The runtime and its GPU support installed on a box where its image lacks them (Ubuntu's packages, the NVIDIA
        container toolkit)."""
        return (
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
            "docker --version\n")

    #: WHERE DOCKER READS THE GPUS' CDI SPEC FIRST: /var/run/cdi, where the toolkit's own refresh service
    #: (`nvidia-cdi-refresh`) writes one at every boot, over /etc/cdi's
    CDI_SPEC = "/var/run/cdi/nvidia.yaml"
    #: THE ONE CDI HOOK THE SPEC LEAVES OUT (A2, on the box): `disable-device-node-modification` bind-mounts a params file
    #: over /proc/driver/nvidia/params in the container (`/nvct-params`), and a proc mount in a user namespace -- every
    #: linux-sandbox's -- is refused while any mount covers part of the container's proc; the container cannot make
    #: device nodes anyway (no CAP_MKNOD use, no new nodes under its /dev)
    CDI_LEFT_OUT = "disable-device-node-modification"

    def cdi_shell(self) -> str:
        """The machine's CDI spec of its GPUs written (`Spec.cdi`) where Docker reads it first (`CDI_SPEC`), from its
        driver as it is now and without `CDI_LEFT_OUT`: at a box's prepare and before each start of its worker, after
        the toolkit's own refresh (which writes the spec with the hook)."""
        return (f"nvidia-ctk cdi generate --disable-hook {self.CDI_LEFT_OUT} --output={self.CDI_SPEC} >/dev/null && "
                "rm -f /etc/cdi/nvidia.yaml")

    def unit_after(self) -> str:
        """What a box's worker unit starts after: the runtime and the toolkit's CDI refresh (`cdi_shell` writes over its
        spec)."""
        return "docker.service nvidia-cdi-refresh.service"


RUNTIMES = {"docker": Docker}
#: the runtime a machine runs where its config names none (and a box's)
DEFAULT = "docker"


def runtime(name: str | None = None) -> Docker:
    """The machine's runtime (`router.container_runtime`), or the one `name`s."""
    name = name or config.machine("router.container_runtime")
    if name not in RUNTIMES:
        raise SystemExit(f"router.container_runtime is one of {sorted(RUNTIMES)}, got {name!r}")
    return RUNTIMES[name]()
