"""THE CREDENTIAL HELPER: the one way a key reaches Bazel (Blake, 2026-11-29: credentials are key-file paths handed over
by a credential helper). The front door writes `--credential_helper=<host>=<wrapper>` lines into the machine's rc
(`rc_lines`), one a host the dev config gives a key for (`scopes`); the wrapper (`wrapper`, under `host.build_cache`)
names this checkout and the dev config's directory, never a key. Bazel runs it as `<wrapper> get` with the request
`{"uri": ...}` on stdin, and it prints `{"headers": {"x-buildbuddy-api-key": [<key>]}}` for a host in scope (`answer`),
reading the key file then -- so no key is in an rc, a command line, the process list or a log.

The scopes:
- `localhost`, under the router (`fsla_devtools.graph.router`) where it routes to BuildBuddy: the BuildBuddy executor
  entry's `key_file` (a provider's boxes need none: their workers dial the router). NativeLink's grpc scheduler
  holds no header of its own, so Bazel's Execute carries the key and NativeLink forwards it (`forward_headers`); the
  stores' key reaches NativeLink by the router's pipe, not here.
- BuildBuddy's host, where `host.buildbuddy_key_file` is set: the direct path (`host.remote_executor` on BuildBuddy)
  and a user rc's BuildBuddy cache, so a user rc's key line can go.
"""
from __future__ import annotations

import hashlib
import json
import os
import shlex
import sys
from pathlib import Path
from urllib.parse import urlparse

from fsla_devtools import config
from fsla_devtools.graph import router

LOCALHOST = "localhost"


def scopes() -> dict[str, str]:
    """Each host Bazel gets a key for, to its key file's path."""
    out = {}
    direct = config.machine("host.buildbuddy_key_file")
    if direct:
        out[urlparse(router.BUILDBUDDY).hostname] = direct
    settings = router.settings()
    bb = router.buildbuddy(settings) if settings else None
    if bb:
        out[LOCALHOST] = bb["key_file"]
    return out


def wrapper() -> Path:
    """The program Bazel runs: this checkout's `main` on the dev config the front door ran with, by this interpreter;
    named by its content, written through a rename."""
    from fsla_devtools.graph import front_door

    code = (f"import sys; sys.path.insert(0, {str(front_door.CHECKOUT)!r}); "
            "from fsla_devtools.graph import credentials; sys.exit(credentials.main(sys.argv[1:]))")
    text = ("#!/bin/sh\n# written by fsla_devtools.graph.credentials: Bazel's credential helper (no key here)\n"
            f"{config.POINTER}={shlex.quote(str(config.directory()))} exec {shlex.quote(sys.executable)} -I -c "
            f"{shlex.quote(code)} \"$@\"\n")
    path = Path(config.machine("host.build_cache")) / "bazel" / \
        f"credential-helper-{hashlib.sha256(text.encode()).hexdigest()[:12]}"
    if not path.is_file() or path.read_text() != text:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.{os.getpid()}")
        tmp.write_text(text)
        tmp.chmod(0o755)
        os.replace(tmp, path)
    return path


def rc_lines() -> list[str]:
    """The machine rc's helper lines, one a scope."""
    hosts = sorted(scopes())
    if not hosts:
        return []
    helper = wrapper()
    return [f"common --credential_helper={host}={helper}" for host in hosts]


def answer(request: dict) -> dict:
    """The helper's answer to Bazel's request: the key header for a host in scope, else no header."""
    host = urlparse(request.get("uri", "")).hostname
    path = scopes().get(host or "")
    if not path:
        return {"headers": {}}
    try:
        key = Path(path).read_text().strip()
    except OSError as ex:
        raise SystemExit(f"credential helper: the key file for {host} cannot be read: {path} ({ex.strerror})") from None
    if not key:
        raise SystemExit(f"credential helper: the key file for {host} is empty: {path}")
    return {"headers": {router.HEADER: [key]}}


def main(argv: list[str]) -> int:
    """Bazel's credential helper protocol: `get`, the request on stdin, the answer on stdout."""
    if argv != ["get"]:
        print(f"credential helper: Bazel asks `get`, got {argv}", file=sys.stderr)
        return 2
    json.dump(answer(json.loads(sys.stdin.read() or "{}")), sys.stdout)
    return 0


__all__ = ["LOCALHOST", "answer", "main", "rc_lines", "scopes", "wrapper"]
