"""THE MODAL PROVIDER'S CALLS (fsla_devtools.graph.box_modal), run by the interpreter of Modal's own client
(`settings["python"]`, `python -I box_modal_sdk.py VERB JSON`): this file imports `modal`, which reads its token from
its own config; nothing in devtools does. Each call prints one JSON object on stdout and nothing else there.

- `create {app, name, image, gpu, cpu, memory_mib, timeout_s, volume, mount, pubkey[, buildbuddy, baked_image]}` ->
  `{id, app_id, host, port}`: a Sandbox of the thin image (`image`: the pinned devbox_base by its digest,
  openssh-server added without upgrading any of its packages, the pinned NativeLink under /opt/fsla-box) or, with
  `baked_image`, the warm-up's snapshot of it holding the worker's store (`warm`; the thin image where Modal no longer
  holds it), the Volume (v2) at `mount`, sshd on an unencrypted port taking `pubkey` for root, its outbound network cut
  but for its loopback, ended by Modal at `timeout_s`; with `buildbuddy` (`{endpoint, key_file, env}`: the providers'
  read-only key, the presence rule's last tier) the key file read here into Modal's secret, the sandbox's `env`
  variable, and the endpoint's addresses let out;
- `status {id, app}` -> `{poll, listed, host, port}`: the sandbox's exit code (null while it runs) by its id, and whether
  the app's listing of running sandboxes names it -- two independent reads;
- `terminate {id}` -> `{terminated}`;
- `apps {}` -> `{apps}`: the workspace's deployed apps, each `{app_id, name}`;
- `stop_app {name}` -> `{stopped}`: the app by its name stopped, its sandboxes with it;
- `warmed {volume, path}` -> `{marks}`: the warm-up's markers in the Volume's folder `path`, each an archive's sha256
  (none where the folder is not there);
- `warm {app, name, image, cpu, memory_mib, timeout_s, volume, mount, program_file[, snapshot]}` -> `{id, returncode,
  out, err, secs[, image_id, snapshot_secs]}`: the warm-up's sandbox (fsla_devtools.graph.box_modal: cores alone, the
  Volume at `mount`, its network open), the program in `program_file` run in it by bash from its stdin, waited for; its
  streams' tails; with `snapshot` and the program's success, the sandbox's filesystem snapshot as an image (its id);
- `rates {}` -> `{rates}`: the workspace's current rates (`Workspace.billing.rates()`), each a decimal string by its
  key;
- `billing {app, start}` -> `{app_id, end, items}`: the workspace's hourly cost report (`Workspace.billing.report`)
  from `start` (an ISO date) to today's start (UTC; a partial day is excluded), its items of the app alone (by its id
  or its name), each `{object_id, description, interval_start, cost}`;
- `summary {}` -> `{start, metered, billed, adjustments}`: this month's cycle (`Workspace.billing.summary()`): the
  metered cost, the cost billed after adjustments (its plan's credits among them), each adjustment.
"""
from __future__ import annotations

import contextlib
import json
import sys

#: the sandbox's ssh port, opened through Modal's TCP tunnel
SSH_PORT = 22
#: the box's own command: root's key, the host keys, sshd; the sandbox lives while it does (`fsla-box-end` stops it)
#: the set-up runs before sshd is backgrounded, so its pid file's directory exists when the pid is written (the idle
#: end kills sshd by it); its second argument, lines for /etc/hosts: BuildBuddy's addresses by its name (`hosts`), so the
#: sandbox's worker reaches the one host its allowlist lets out with no resolver to ask
BOOT = ("mkdir -p /root/.ssh /run/sshd /run/fsla-box && printf '%s\\n' \"$1\" > /root/.ssh/authorized_keys && "
        "printf '%s' \"${2:-}\" >> /etc/hosts && "
        "chmod 600 /root/.ssh/authorized_keys && ssh-keygen -A >/dev/null || exit 1; "
        "/usr/sbin/sshd -D -e -o PermitRootLogin=prohibit-password -o AllowTcpForwarding=yes -o ClientAliveInterval=30 "
        "& echo $! > /run/fsla-box/sshd.pid; wait")


def image(spec: dict):
    import modal

    nl = spec["nativelink"]
    return modal.Image.from_registry(spec["devbox_base"]).run_commands(
        "apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends "
        "--no-upgrade openssh-server && rm -rf /var/lib/apt/lists/* && mkdir -p /run/sshd",
        f"mkdir -p /opt/fsla-box/nl && curl -fsSL -o /tmp/nl.tgz {nl['url']} && echo '{nl['sha256']}  /tmp/nl.tgz' | "
        "sha256sum -c - && tar -xzf /tmp/nl.tgz -C /opt/fsla-box/nl && rm /tmp/nl.tgz && "
        f"b=/opt/fsla-box/nl/{nl['root']}/{nl['binary']}; [ -f \"$b\" ] || b=/opt/fsla-box/nl/{nl['binary']}; "
        "install -m 0755 \"$b\" /opt/fsla-box/nativelink && rm -rf /opt/fsla-box/nl && /opt/fsla-box/nativelink --version",
        *([f"mkdir -p $(dirname {ls['to']}) && curl -fsSL -o /tmp/bz {ls['url']} && echo '{ls['sha256']}  /tmp/bz' | "
           "sha256sum -c - && python3 -I -c 'import sys, zipfile; open(sys.argv[3], \"wb\").write(zipfile.ZipFile("
           f"sys.argv[1]).read(sys.argv[2]))' /tmp/bz {ls['member']} {ls['to']} && rm /tmp/bz && "
           f"echo '{ls['member_sha256']}  {ls['to']}' | sha256sum -c - && chmod 0755 {ls['to']}"]
          if (ls := spec.get("linux_sandbox")) else []),
    )


def baked_image(a: dict):
    """The baked image (`a["baked_image"]`, a warm-up's filesystem snapshot: the thin image with the worker's store on
    its disk) by its id, None where the start names none."""
    import modal

    return modal.Image.from_id(a["baked_image"]) if a.get("baked_image") else None


def addresses(endpoint: str) -> set[str]:
    """The IPv4 addresses of a grpc(s):// endpoint's host, the sandbox's only way out but its loopback."""
    import socket
    from urllib.parse import urlsplit

    url = urlsplit(endpoint)
    return {i[4][0] for i in socket.getaddrinfo(url.hostname, url.port or 443, socket.AF_INET, socket.SOCK_STREAM)}


def hosts(endpoint: str, found: set[str]) -> str:
    """/etc/hosts lines naming the endpoint's host by each of its addresses (A0, GPU session 4: a worker that reads
    BuildBuddy directly asks no resolver, which the sandbox's allowlist would not let out)."""
    from urllib.parse import urlsplit

    name = urlsplit(endpoint).hostname
    return "".join(f"{ip} {name}\n" for ip in sorted(found))


def create(a: dict) -> dict:
    import modal

    app = modal.App.lookup(a["app"], create_if_missing=True)
    volume = modal.Volume.from_name(a["volume"], create_if_missing=True, version=2)
    allowed, secrets, named = ["127.0.0.1/32"], [], ""
    if a.get("buildbuddy"):
        bb = a["buildbuddy"]
        with open(bb["key_file"]) as f:
            secrets.append(modal.Secret.from_dict({bb["env"]: f.read().strip()}))
        found = addresses(bb["endpoint"])
        allowed += sorted({f"{ip}/32" for ip in found})
        named = hosts(bb["endpoint"], found)

    def make(picture):
        return modal.Sandbox.create(
            "bash", "-c", BOOT, "boot", a["pubkey"], named, app=app, name=a["name"], image=picture, gpu=a["gpu"] or None,
            cpu=a["cpu"], memory=a["memory_mib"], timeout=a["timeout_s"], volumes={a["mount"]: volume},
            unencrypted_ports=[SSH_PORT], outbound_cidr_allowlist=allowed, secrets=secrets)

    try:
        sb = make(baked_image(a) or image(a["image"]))
    except modal.exception.Error:
        #: an image Modal dropped (its ttl) or cannot start: the sandbox is made from the thin one
        if not a.get("baked_image"):
            raise
        sb = make(image(a["image"]))
    tunnel = sb.tunnels()[SSH_PORT]
    return {"id": sb.object_id, "app_id": app.app_id, "host": tunnel.unencrypted_host, "port": tunnel.unencrypted_port}


def status(a: dict) -> dict:
    import modal

    sb = modal.Sandbox.from_id(a["id"])
    poll = sb.poll()
    app = modal.App.lookup(a["app"], create_if_missing=False)
    listed = any(s.object_id == a["id"] for s in modal.Sandbox.list(app_id=app.app_id))
    out = {"poll": poll, "listed": listed, "host": None, "port": None}
    if poll is None:
        try:
            tunnel = sb.tunnels(timeout=20)[SSH_PORT]
            out["host"], out["port"] = tunnel.unencrypted_host, tunnel.unencrypted_port
        except Exception:  # noqa: BLE001 -- a sandbox ending as it is read has no tunnel: the address stays unknown
            pass
    return out


def listing(a: dict) -> dict:
    """The app's sandboxes Modal lists (the router's poll, fsla_devtools.graph.boxpoll)."""
    import modal

    app = modal.App.lookup(a["app"], create_if_missing=False)
    return {"boxes": [{"id": s.object_id} for s in modal.Sandbox.list(app_id=app.app_id)]}


def apps(a: dict) -> dict:
    from modal.experimental import list_deployed_apps

    return {"apps": [{"app_id": i.app_id, "name": i.name} for i in list_deployed_apps()]}


def stop_app(a: dict) -> dict:
    import modal

    modal.App.lookup(a["name"], create_if_missing=False).stop()
    return {"stopped": a["name"]}


def terminate(a: dict) -> dict:
    import modal

    modal.Sandbox.from_id(a["id"]).terminate()
    return {"terminated": a["id"]}


def warmed(a: dict) -> dict:
    import modal

    volume = modal.Volume.from_name(a["volume"], create_if_missing=True, version=2)
    try:
        entries = volume.listdir(a["path"])
    except modal.exception.NotFoundError:
        return {"marks": []}
    names = (e.path.rsplit("/", 1)[-1] for e in entries)
    return {"marks": sorted(n[:-len(".json")] for n in names if n.endswith(".json"))}


def warm(a: dict) -> dict:
    import time

    import modal

    began = time.time()
    app = modal.App.lookup(a["app"], create_if_missing=True)
    volume = modal.Volume.from_name(a["volume"], create_if_missing=True, version=2)
    #: the sandbox idles and the program runs in it (`exec`), so the sandbox is still there to snapshot when it ends
    sb = modal.Sandbox.create("sleep", str(a["timeout_s"]), app=app, name=a["name"], image=image(a["image"]),
                              cpu=a["cpu"], memory=a["memory_mib"], timeout=a["timeout_s"], volumes={a["mount"]: volume})
    out = {"id": sb.object_id}
    try:
        proc = sb.exec("bash", "-s")
        with open(a["program_file"], "rb") as f:
            proc.stdin.write(f.read())
        proc.stdin.write_eof()
        proc.stdin.drain()
        proc.wait()
        out.update(returncode=proc.returncode, out=proc.stdout.read()[-4000:], err=proc.stderr.read()[-2000:])
        #: THE BAKED IMAGE: the sandbox's filesystem (the thin image and the store the bake wrote on its disk; the
        #: Volume is no part of it) as an image of its own, which the GPU sandbox's start is made from
        if a.get("snapshot") and proc.returncode == 0:
            snapped = time.time()
            out["image_id"] = sb.snapshot_filesystem(timeout=a.get("snapshot_timeout_s", 1200)).object_id
            out["snapshot_secs"] = round(time.time() - snapped, 1)
    finally:
        with contextlib.suppress(Exception):  # the sandbox ends at its own timeout anyway
            sb.terminate()
    out["secs"] = round(time.time() - began, 1)
    return out


def rates(a: dict) -> dict:
    import modal

    found = modal.Workspace.from_context().billing.rates()
    return {"rates": {k: str(v) for k, v in found.items()}}


#: the longest span of one hourly billing report Modal answers
REPORT_DAYS = 7


def billing(a: dict) -> dict:
    import datetime as dt

    import modal

    end = dt.datetime.now(dt.timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    start = dt.datetime.fromisoformat(a["start"]).replace(tzinfo=dt.timezone.utc)
    try:
        app_id = modal.App.lookup(a["app"], create_if_missing=False).app_id
    except Exception:  # noqa: BLE001 -- an app never deployed has no id; its name still matches its rows
        app_id = None
    #: Modal refuses an hourly report spanning more than 7 days (2026-11-29, live): a week a request
    items, at = [], start
    while at < end:
        upto = min(end, at + dt.timedelta(days=REPORT_DAYS))
        items += modal.Workspace.from_context().billing.report(start=at, end=upto, resolution="h")
        at = upto
    mine = [{"object_id": i.object_id, "description": i.description, "interval_start": i.interval_start.isoformat(),
             "cost": str(i.cost)} for i in items if i.object_id == app_id or i.description == a["app"]]
    return {"app_id": app_id, "end": end.isoformat(), "items": mine}


def summary(a: dict) -> dict:
    import modal

    found = modal.Workspace.from_context().billing.summary()
    return {"start": found.start.isoformat(), "metered": str(found.metered_cost), "billed": str(found.billed_cost),
            "adjustments": {k: str(v) for k, v in found.adjustments.items()}}


def main(argv: list[str]) -> int:
    verb, arg = argv[0], json.loads(argv[1])
    out = {"create": create, "status": status, "terminate": terminate, "rates": rates, "billing": billing,
           "summary": summary, "listing": listing, "apps": apps, "stop_app": stop_app,
           "warmed": warmed, "warm": warm}[verb](arg)
    sys.stdout.write(json.dumps(out) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
