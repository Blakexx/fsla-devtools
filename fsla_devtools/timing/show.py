"""A SESSION'S TIMES, SHOWN (`device_session(split_store = True)`'s run target, bazel/private/build/session.bzl): the sample
directory one session action wrote, read and printed, nothing stored -- the iterative run of a kernel's loop, on any tree.

    python -m fsla_devtools.timing.show DIR

Each member: its owner and cell, its median over every timed call (`pooled`), each round's median and their spread, the
calls; then the clock the session ran at (before and after, whether it was locked) and the box. A member that failed is named
with its error. The stored form of the same session is its `.store` target's, which refuses a tree with uncommitted changes.
"""
from __future__ import annotations

import json
import statistics
import sys
from pathlib import Path


def lines(session: dict) -> list[str]:
    """The printed lines of a session's record (`session.json`)."""
    out = []
    by_member: dict[str, list[dict]] = {}
    for s in session.get("samples", []):
        by_member.setdefault(s["member"], []).append(s)
    for m in session.get("members", []):
        name = f"{m.get('owner')} on {m.get('cell')}"
        if m.get("status") != "ok":
            out.append(f"{name}: {m.get('status')}: {m.get('error')}")
            continue
        samples = by_member.get(m["id"], [])
        rounds: dict[int, list[float]] = {}
        for s in samples:
            rounds.setdefault(s["round"], []).append(s["ms"])
        per_round = [statistics.median(v) * 1000 for _, v in sorted(rounds.items())]
        median = statistics.median([s["ms"] for s in samples]) * 1000 if samples else float("nan")
        spread = (max(per_round) - min(per_round)) / median if per_round and median else 0.0
        out.append(f"{name}: {median:.2f} us median of {len(samples)} calls; "
                   f"rounds {min(per_round):.2f}-{max(per_round):.2f} us ({spread:.1%} spread)")
    clock = session.get("clock") or {}
    before, after = clock.get("before"), clock.get("after")
    at = f"{before:.3f}-{after:.3f} GHz" if before and after else "not read"
    out.append(f"clock {at}, {'locked' if clock.get('locked') else 'unlocked'}; box {session.get('box')}; "
               f"{session.get('rounds')} rounds x {session.get('reps')} reps")
    return out


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        raise SystemExit("usage: python -m fsla_devtools.timing.show DIR (a session action's sample directory)")
    path = Path(argv[0]) / "session.json"
    if not path.is_file():
        raise SystemExit(f"{argv[0]}: no session.json: not a session action's sample directory")
    print("\n".join(lines(json.loads(path.read_text()))))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
