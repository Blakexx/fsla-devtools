"""THE BOX'S SANDBOX PROFILES (fsla_devtools.graph.gpu's action container): Bazel's linux-sandbox, run inside an
action's container on a box, needs user namespaces: `clone` with CLONE_NEWUSER (then NEWNS, NEWPID, NEWNET, NEWIPC,
NEWUTS; never `unshare`, which the desk's proof found it does not call) and, inside the new namespace, `mount`,
`pivot_root`, `umount2` and the hostname calls (each one the proof shows the hermetic sandbox fails without). Docker's default
seccomp profile allows those only to a container holding CAP_SYS_ADMIN, and on a host with AppArmor 4
(`kernel.apparmor_restrict_unprivileged_userns=1`, Ubuntu 24.04's default) docker's AppArmor profile denies the user
namespace and `mount` outright. The two profiles here give the action container exactly that and nothing else, so the
container stays unprivileged (no capability added, no CAP_SYS_ADMIN), never `seccomp=unconfined`, `apparmor=unconfined`
or `systempaths=unconfined`, and the host's sysctl stays at its default:

- the SECCOMP profile is docker's default (`box_seccomp_default.json`, moby/profiles seccomp/default.json at
  `DEFAULT_SECCOMP_COMMIT`, verbatim) with `USERNS_SYSCALLS` allowed unconditionally, taken out of the default's
  CAP_SYS_ADMIN group, which keeps every other syscall in it (`setns`, `fsopen`, `bpf`, `perf_event_open`, ...) denied;
- the APPARMOR profile `APPARMOR_NAME` is docker's own template (the same denials of /proc and /sys writes, kcore, the
  firmware and the security filesystem) with `deny mount` replaced by `mount, pivot_root, umount` and `userns,` added:
  the sysctl's restriction is lifted for this container's profile alone, never for the host.

`bazel --gpu prepare` installs both (`gpu.prepare_script`) and the action's `docker run` names them (`security_opts`).
`prove` is the desk's proof: the pinned image under docker, Bazel's linux-sandbox running a trivial action with the
profiles and failing without them (`python -m fsla_devtools.graph.box_sandbox prove BAZEL`).
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT_SECCOMP_COMMIT = "9ee3204f0d0cfa19ca2c6a7b0fcf5a2b353954ae"
APPARMOR_NAME = "fsla-box-action"
BOX_SECCOMP = "/etc/fsla-box/seccomp.json"
BOX_APPARMOR = f"/etc/apparmor.d/{APPARMOR_NAME}"

#: what Bazel's linux-sandbox calls that docker's default allows only with CAP_SYS_ADMIN, or not at all (pivot_root)
USERNS_SYSCALLS = ("clone", "mount", "pivot_root", "sethostname", "setdomainname", "umount2")


def seccomp_profile() -> dict:
    """Docker's default profile with `USERNS_SYSCALLS` allowed without a capability."""
    profile = json.loads((HERE / "box_seccomp_default.json").read_text())
    for group in profile["syscalls"]:
        if "CAP_SYS_ADMIN" in str(group.get("includes")) and group["action"] == "SCMP_ACT_ALLOW":
            group["names"] = [n for n in group["names"] if n not in USERNS_SYSCALLS]
    profile["syscalls"] = [g for g in profile["syscalls"] if g["names"]]
    profile["syscalls"].append({"names": list(USERNS_SYSCALLS), "action": "SCMP_ACT_ALLOW"})
    return profile


def seccomp_text() -> str:
    return json.dumps(seccomp_profile(), indent=1) + "\n"


def apparmor_profile(abi4: bool = True) -> str:
    """Docker's default AppArmor profile (moby's template) with the namespace and its mounts allowed. `abi4`: the
    host's AppArmor has the 4.0 policy ABI (the `userns` rule and the sysctl that needs it); a host without it has
    neither, and the profile only allows the mounts."""
    text = f"""abi <abi/4.0>,
#include <tunables/global>
# THE BOX'S ACTION CONTAINER (fsla_devtools.graph.box_sandbox): docker-default plus user namespaces and the mounts in them
profile {APPARMOR_NAME} flags=(attach_disconnected,mediate_deleted) {{
  #include <abstractions/base>
  network,
  capability,
  file,
  umount,
  mount,
  pivot_root,
  userns,
  signal (receive) peer=unconfined,
  signal (send,receive) peer={APPARMOR_NAME},
  deny @{{PROC}}/* w,
  deny @{{PROC}}/{{[^1-9],[^1-9][^0-9],[^1-9s][^0-9y][^0-9s],[^1-9][^0-9][^0-9][^0-9]*}}/** w,
  deny @{{PROC}}/sys/[^k]** w,
  deny @{{PROC}}/sys/kernel/{{?,??,[^s][^h][^m]**}} w,
  deny @{{PROC}}/sysrq-trigger rwklx,
  deny @{{PROC}}/kcore rwklx,
  deny /sys/[^f]*/** wklx,
  deny /sys/f[^s]*/** wklx,
  deny /sys/fs/[^c]*/** wklx,
  deny /sys/fs/c[^g]*/** wklx,
  deny /sys/fs/cg[^r]*/** wklx,
  deny /sys/firmware/** rwklx,
  deny /sys/devices/virtual/powercap/** rwklx,
  deny /sys/kernel/security/** rwklx,
  ptrace (trace,read,tracedby,readby) peer={APPARMOR_NAME},
}}
"""
    return text if abi4 else text.replace("abi <abi/4.0>,\n", "").replace("  userns,\n", "")


def security_opts() -> list[str]:
    """The action container's docker options: the two profiles, no capability."""
    return ["--security-opt", f"seccomp={BOX_SECCOMP}", "--security-opt", f"apparmor={APPARMOR_NAME}"]


# -- the desk's proof --------------------------------------------------------------------------------------------------

#: the hermetic sandbox the workspaces' rc holds (hermetic.SANDBOX_FLAGS), its layer here the image's own directories
HERMETIC = ["--experimental_use_hermetic_linux_sandbox", "--sandbox_default_allow_network=false",
            "--sandbox_fake_hostname", "--sandbox_fake_username",
            *(f"--sandbox_add_mount_pair={d}" for d in ("/bin", "/usr", "/lib", "/lib64"))]

_BUILD = 'genrule(name = "g", outs = ["g.txt"], cmd = "echo sandboxed > $@; id -u >> $@")\n'


def _run(image: str, bazel: Path, work: Path, opts: list[str], nonce: str) -> tuple[bool, str]:
    cmd = ["docker", "run", "--rm", "--init", "-u", f"{os.getuid()}:{os.getgid()}", "-e", "HOME=/h", "-e", "USER=u",
           "-v", f"{work}/h:/h", "-v", f"{work}/ws:/ws", "-v", f"{bazel}:/usr/local/bin/bazel:ro", "-w", "/ws", *opts,
           image, "bazel", "--output_user_root=/h/out", "build", "//:g", f"--action_env=NONCE={nonce}",
           "--spawn_strategy=linux-sandbox", "--genrule_strategy=linux-sandbox", "--noenable_workspace",
           "--lockfile_mode=off", *HERMETIC]
    done = subprocess.run(cmd, capture_output=True, text=True)
    out = done.stdout + done.stderr
    return done.returncode == 0 and " linux-sandbox" in out, out


def prove(image: str, bazel: Path) -> int:
    """Bazel's linux-sandbox runs a trivial action in `image` under docker with the profiles, and does not without them:
    under docker's default, with the seccomp profile alone, and with a profile lacking each syscall in turn. Needs the
    network (Bazel's registry, for its builtin modules' metadata) the first time."""
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        (work / "h").mkdir()
        (work / "ws").mkdir()
        (work / "ws" / "MODULE.bazel").write_text('module(name = "t104")\n')
        (work / "ws" / "BUILD.bazel").write_text(_BUILD)
        (work / "ws" / ".bazelversion").write_text("9.3.1\n")
        profile = work / "seccomp.json"
        profile.write_text(seccomp_text())
        cases: list[tuple[str, list[str], bool]] = [
            ("docker's default", [], False),
            ("the profile", ["--security-opt", f"seccomp={profile}"], True),
        ]
        for name in USERNS_SYSCALLS:
            lacking = seccomp_profile()
            lacking["syscalls"][-1]["names"].remove(name)
            path = work / f"without-{name}.json"
            path.write_text(json.dumps(lacking))
            cases.append((f"the profile without {name}", ["--security-opt", f"seccomp={path}"], False))
        bad = 0
        for i, (name, opts, want) in enumerate(cases):
            ok, out = _run(image, bazel, work, opts, str(i))
            verdict = "ran in linux-sandbox" if ok else "no linux-sandbox"
            note = "" if ok == want else "   <-- UNEXPECTED"
            bad += ok != want
            print(f"{name}: {verdict}{note}", flush=True)
            if ok != want:
                print(out[-1500:], file=sys.stderr)
        return 1 if bad else 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("prove", help="the desk's proof under docker")
    p.add_argument("bazel", type=Path, help="a Bazel binary (mounted into the container)")
    p.add_argument("--image", default=None, help="default: the pinned devbox_base")
    sub.add_parser("seccomp", help="print the seccomp profile")
    sub.add_parser("apparmor", help="print the AppArmor profile")
    args = ap.parse_args(argv)
    if args.cmd == "seccomp":
        sys.stdout.write(seccomp_text())
        return 0
    if args.cmd == "apparmor":
        sys.stdout.write(apparmor_profile())
        return 0
    from fsla_devtools import pinned
    base = pinned.read_pin("devbox_base")
    return prove(args.image or f"{base['image']}@{base['digest']}", args.bazel.resolve())


if __name__ == "__main__":
    raise SystemExit(main())
