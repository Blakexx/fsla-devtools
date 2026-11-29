"""THE CLOCK LOCK (moved from fsla's `tools/clock_lock.py`): each step that needs a fixed clock locks it and unlocks it
itself, on every platform, through this one counted lock (Blake, 2026-11-29); the host says how its clock is locked.

A GPU's boost governor moves the SM clock with power, and a kernel number is comparable
across runs only at one clock (fsla's `docs/internals/common/sm_clock.md`). How a clock is locked
is a fact about the HOST, so it lives in the dev config's `clock.json` (`fsla_devtools.config`): on Linux `sudo -n
nvidia-smi -lgc F,F` and `sudo -n nvidia-smi -rgc`, which a platform's `gpu_clock_lock` grant means (a sudoers rule
allowing exactly those two commands, README.md#gpu-boxes); under WSL an elevated scheduled task on the Windows host
(fsla's `python tools/dev.py clock --mhz N` writes it); nothing at all on a host that forbids it:

    {"ghz": 1.98,
     "lock":   ["sudo", "-n", "nvidia-smi", "-lgc", "1980,1980"],
     "unlock": ["sudo", "-n", "nvidia-smi", "-rgc"]}

No host holds its clock locked between steps (a box locks nothing at boot), so no work runs on a clock another step
left locked.

ONE LOCK FOR THE MACHINE, COUNTED BY ITS HOLDERS. The clock is the machine's, so `held()` is too: every holder, in any
process of any repository or container sharing `host.lock_dir`, keeps a holder file there locked for as long as it holds,
its pid and the boot it holds in written in it. The first holder runs the lock command and only the last one out runs
the unlock, so one process finishing never unlocks the clock under another's session.

A DEAD HOLDER'S CLOCK IS RESET. A holder that dies without releasing leaves its file unlocked (the kernel drops a dead
process's lock); the next count finds it dead and removes it, and where it held in this boot and no live holder is
left, the unlock (`-rgc`) runs at once (`reset_orphaned`), so the clock it left locked is reset before anything runs on
it. A file of an earlier boot is removed alone: the boot reset the clock. Every GPU lock's holder runs that check
(`fsla_devtools.locks.gpu.gpu_lock`), so a step that never locks the clock never runs on a dead one's lock either.

The proof is the caller's: it reads the device's clock and judges the reading with `within`. Without a clock a host
runs UNLOCKED, which a caller states rather than assumes.
"""
from __future__ import annotations

import contextlib
import fcntl
import json
import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

from ..config import directory, machine

TOLERANCE = 0.01
#: the kernel's id of this boot (proc(5)): a holder file of another boot is a dead holder's whose clock the boot reset
BOOT_ID = Path("/proc/sys/kernel/random/boot_id")


def load() -> dict | None:
    cfg = {key: machine(f"clock.{key}") for key in ("ghz", "lock", "unlock")}
    if cfg["ghz"] is None:
        return None
    missing = [key for key in ("lock", "unlock") if not cfg[key]]
    if missing:
        raise SystemExit(f"{directory() / 'clock.json'}: ghz is set but {missing} is not")
    return cfg


def _run(cmd: list[str]) -> None:
    try:
        done = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        code, said = done.returncode, (done.stderr or done.stdout).strip()[-400:]
    except OSError as missing:
        code, said = "not run", str(missing)
    if code:
        raise SystemExit(f"CLOCK: `{' '.join(cmd)}` failed ({code}): {said}; this host's clock lock (its dev config's "
                         "clock.json) does not run -- on Linux the gpu_clock_lock grant is a sudoers rule allowing the "
                         "step's user exactly `nvidia-smi -lgc *` and `nvidia-smi -rgc` (run as `sudo -n`); under WSL "
                         "fsla's python tools/dev.py clock --mhz N re-registers the host's task and proves it")


def within(ghz: float | None, cfg: dict | None) -> bool:
    """whether a measured clock sits on the declared lock; an unlocked run is not judged."""
    return cfg is None or (ghz is not None and abs(ghz - cfg["ghz"]) <= TOLERANCE * cfg["ghz"])


def _dir() -> Path:
    path = Path(machine("host.lock_dir")) / "fsla_clock"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _boot() -> str:
    try:
        return BOOT_ID.read_text().strip()
    except OSError:
        return ""


def _count() -> tuple[int, list[dict]]:
    """The machine's live holders, and the dead ones that held in this boot (each `pid`, `boot`), every dead holder's
    file removed."""
    live, dead = 0, []
    for path in _dir().glob("holder.*"):
        try:
            fd = os.open(path, os.O_RDWR)
        except FileNotFoundError:
            continue
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            live += 1
        else:
            try:
                record = json.loads(os.pread(fd, 4096, 0) or b"{}")
            except ValueError:
                record = {}
            if record.get("boot") in (None, _boot()):
                dead.append({"pid": record.get("pid"), "boot": record.get("boot")})
            path.unlink(missing_ok=True)
        finally:
            os.close(fd)
    return live, dead


def holders() -> int:
    """How many live holders the machine's clock lock has; a dead holder's file is removed."""
    return _count()[0]


@contextlib.contextmanager
def _admission() -> Iterator[None]:
    """Counting and engaging, or leaving and releasing, one holder at a time."""
    fd = os.open(_dir() / "admission.lock", os.O_CREAT | os.O_RDWR, 0o666)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def reset_orphaned() -> list[dict]:
    """The clock a dead holder left locked, reset: where no holder lives and one died holding in this boot, the unlock
    command runs, and says so on stderr; the dead holders returned. Nothing on a host that runs unlocked."""
    cfg = load()
    if cfg is None:
        return []
    with _admission():
        live, dead = _count()
        if live or not dead:
            return []
        print(f"CLOCK: holder pid {', '.join(str(d['pid']) for d in dead)} died holding the clock lock: resetting the "
              f"clock (`{' '.join(cfg['unlock'])}`)", file=sys.stderr)
        _run(cfg["unlock"])
    return dead


#: this process's holds: a nested hold opens no second holder file
_HELD: list[int] = []


@contextlib.contextmanager
def held() -> Iterator[dict | None]:
    """The host's clock lock held for the block -- engaged by the machine's first holder, released by its last -- and
    the declared lock yielded; None on a host that runs unlocked, where nothing is held."""
    cfg = load()
    if cfg is None:
        yield None
        return
    if _HELD:
        _HELD.append(_HELD[-1])
        try:
            yield cfg
        finally:
            _HELD.pop()
        return
    path = _dir() / f"holder.{os.getpid()}"
    with _admission():
        #: the first holder locks, which also sets anew a clock a dead holder left locked
        first = holders() == 0
        fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_TRUNC, 0o666)
        fcntl.flock(fd, fcntl.LOCK_EX)
        os.write(fd, json.dumps({"pid": os.getpid(), "boot": _boot()}).encode())
        try:
            if first:
                _run(cfg["lock"])
        except BaseException:
            path.unlink(missing_ok=True)
            os.close(fd)
            raise
    _HELD.append(fd)
    try:
        yield cfg
    finally:
        _HELD.pop()
        with _admission():
            #: the last one out unlocks while its own file stands: a holder dying in the unlock leaves its file, which
            #: the next count finds dead and resets
            try:
                if holders() == 1:
                    _run(cfg["unlock"])
            finally:
                path.unlink(missing_ok=True)
                os.close(fd)


__all__ = ["TOLERANCE", "held", "holders", "load", "reset_orphaned", "within"]
