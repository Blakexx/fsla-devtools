"""A TIMING SESSION'S ROUNDS ASSEMBLED (a spot box can be preempted under a long action, so a session is not one
action): each round is its own device action (`device_session`'s `<name>.round<i>`, the session program on a manifest
of one round, bazel/private/build/session.bzl), cached on its own, and this program turns the rounds' sample
directories into the session's one sample, which the target's store step stores.

    python -m fsla_devtools.timing.rounds --action DIR ROUND_DIR...

A ROUND IS SAME-BOX: every member of every bundle is timed inside it, interleaved in one set of processes on one card,
so a ratio between two members of a round is a same-box ratio, and the rounds ran on one box (below). What the
assembled record holds, against the one-action session's (`fsla_devtools.timing.session`):

- `rounds` is the number of rounds, and every sample's `round` is the index of the round action that timed it, in the
  order the session names them (each round action is told its index, `first_round`, so the processes' shares of calls
  balance across the session as they do in one action) -- so the verdict's per-round ratios
  (`fsla_devtools.results.verdict`: each round's median ratio, the median of the ratios and their spread across
  rounds) are the same quantities, each from its own round. `reps`, `warmup`, `processes_per_bundle` and the member
  list are the rounds'.
- `per_round` names each round: its `run`, its `host` (the machine it reported), its devices (`machine`), the `seed` its
  orders were drawn from (each round draws its own, from its run's identity; the record has no one `seed`), its
  `clock` (declared, locked, mhz, before and after) and its `split`. The session's `clock` is the first round's
  `before` and the last round's `after`, and `split` the rounds' seconds summed.
- a member's `pooled` (the median over every timed call, each process's median, their spread) is over every round's
  calls: a number to read the processes' spread by (`spread_ms`: process 0's calls and process 1's
  are drawn from every round alike), never one round's time. A member's `by_round` holds each round's own pooled time
  (`ms`, `processes`, `calls`, `spread_ms`).
- a member that failed in any round is failed in the session, naming the round; `cell_s` and `reset_s` are summed.
- the rounds must agree on what ran: the same session, label, semantics (every entry, its bundle's digest and
  environment, the timing parameters, the clock it ran at) and checkouts, the same members, and boxes of the same
  devices (name and compute capability; a driver may differ and is named in `per_round`). A round that disagrees is
  refused, naming it: nothing is stored.
- THE ROUNDS ARE ONE BOX'S (Blake, 2026-12-03: actions that declare one affinity key run on one box, and a box lost
  discards the group): each round's record names its `box` (`fsla_devtools.timing.session.box_identity`: the machine's
  cards), and rounds from more than one box, or a round that names none, are refused -- nothing is stored, and the
  refusal names each round's box. A refusal of MIXED boxes also prints `fsla-affinity-stale <the session's key>`, which
  the front door reads to re-run the build with this session's rounds keyed anew (`fsla_devtools/graph/epochs.py`: the
  rounds a lost box finished are discarded and the group restarts together; no cache serves the old box's results). The form is
  the assembly's refusal, not the box in a cache key (a key is stated when the target is declared, the box is known only
  when a round has run), so a session of rounds from a lost box and
  its replacement can never be assembled. The record's `box` is that one box, in `per_round` and in the provenance.
- the sample's provenance names `hosts` (each round's box, in round order) and `host` (the one box, or the boxes
  joined by `+`).
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from ..graph.epochs import MARKER
from ..results.store import run_id
from ..results.store_step import read, write_sample
from .session import pooled

#: the session's output in a round's directory, which the session program writes
OUTPUT = "session.json"


class Disagree(RuntimeError):
    """Rounds that are not one session's: nothing is assembled."""


class MixedBoxes(Disagree):
    """Rounds from more than one box: a box was lost under the session. `key` is the session's affinity key; the front
    door re-runs the build with the session's rounds keyed anew (`fsla_devtools.graph.epochs`)."""

    def __init__(self, message: str, key: str):
        super().__init__(message)
        self.key = key


def _identity(sample: dict) -> dict:
    """What a round must share with every other: its semantics but the machine's drivers, and its checkouts."""
    semantics = dict(sample["semantics"])
    semantics["machine"] = {"devices": [{k: d.get(k) for k in ("name", "compute_cap")}
                                        for d in semantics["machine"]["devices"]]}
    return {"label": sample["label"], "semantics": semantics, "checkouts": sample["provenance"]["checkouts"]}


def assemble(parts: list[Path], out: Path, *, run: str | None = None) -> dict:
    """The session of the `parts` (round directories, in round order) written into `out` as its `session.json` and its
    `sample.json`; the session's record."""
    if not parts:
        raise Disagree("no round to assemble")
    samples = [read(p) for p in parts]
    docs = [json.loads((p / OUTPUT).read_text()) for p in parts]
    for i, (p, s, d) in enumerate(zip(parts, samples, docs, strict=True)):
        if s.get("output") != OUTPUT or s.get("error") is not None:
            raise Disagree(f"round {i} ({p.name}) is no measured round: its sample holds {s.get('output')!r}")
        if d["rounds"] != 1:
            raise Disagree(f"round {i} ({p.name}) timed {d['rounds']} rounds: a round action times one")
        if d.get("first_round") != i or {x["round"] for x in d["samples"]} - {i}:
            raise Disagree(f"round {i} ({p.name}) is round {d.get('first_round')} of its session: the rounds are given in "
                           "the session's order")
    first = docs[0]
    boxes = [d.get("box") for d in docs]
    if None not in boxes and len(set(boxes)) > 1:
        raise MixedBoxes("the rounds are not one box's (every round of a session runs on one box, its actions' affinity): "
                         + ", ".join(f"round {i} on {b}" for i, b in enumerate(boxes)), samples[0]["label"])
    if None in boxes:
        raise Disagree("the rounds are not one box's (every round of a session runs on one box, its actions' affinity): "
                       + ", ".join(f"round {i} on {b or 'no named box'}" for i, b in enumerate(boxes)))
    for i, (s, d) in enumerate(zip(samples, docs, strict=True)):
        if _identity(s) != _identity(samples[0]):
            raise Disagree(f"round {i} is not of the session round 0 is: its label, semantics or checkouts differ")
        if [m["id"] for m in d["members"]] != [m["id"] for m in first["members"]] or \
                [(m["owner"], m["cell"]) for m in d["members"]] != [(m["owner"], m["cell"]) for m in first["members"]]:
            raise Disagree(f"round {i}'s members are not round 0's")
    n, processes = len(parts), first["processes_per_bundle"]
    all_samples = [s for d in docs for s in d["samples"]]
    members = []
    for k, base in enumerate(first["members"]):
        mine = [d["members"][k] for d in docs]
        failed = [(i, m) for i, m in enumerate(mine) if m.get("status") != "ok"]
        member = {key: base[key] for key in ("id", "owner", "cell", "executor")}
        if failed:
            i, m = failed[0]
            member.update(status="failed", error=f"round {i}: {m.get('error')}")
        else:
            member.update(status="ok", built=base["built"], instrument=base["instrument"])
            if "loaded" in base:
                member["loaded"] = base["loaded"]
        member["cell_s"] = sum(m.get("cell_s", 0.0) for m in mine)
        member["reset_s"] = sum(m.get("reset_s", 0.0) for m in mine)
        if not failed:
            ms = [s for s in all_samples if s["member"] == member["id"]]
            member["pooled"] = pooled(ms, processes)
            member["by_round"] = [pooled([s for s in ms if s["round"] == i], processes) for i in range(n)]
        members.append(member)
    run = run or run_id()
    hosts = [s["provenance"].get("host") for s in samples]
    per_round = [{"round": i, "run": d["run"], "host": hosts[i], "box": d["box"], "machine": d["machine"], "seed": d["seed"],
                  "clock": d["clock"], "split": d["split"]} for i, d in enumerate(docs)]
    shares = first["split"].keys()
    session = {key: first[key] for key in ("session", "claim", "instrument", "reps", "warmup", "processes_per_bundle",
                                           "bundles")}
    session.update(run=run, rounds=n, box=boxes[0],
                   clock={**first["clock"], "before": first["clock"]["before"], "after": docs[-1]["clock"]["after"]},
                   split={share: sum(d["split"].get(share, 0.0) for d in docs) for share in shares},
                   machine=first["machine"], members=members, samples=all_samples, per_round=per_round)
    out.mkdir(parents=True, exist_ok=True)
    (out / OUTPUT).write_text(json.dumps(session, sort_keys=True))
    semantics = {**samples[0]["semantics"], "rounds": n}
    provenance = {"host": "+".join(dict.fromkeys(h for h in hosts if h)), "hosts": hosts, "box": boxes[0], "run": run,
                  "checkouts": samples[0]["provenance"]["checkouts"]}
    statuses = [{k: m.get(k) for k in ("id", "owner", "cell", "status", "error")} for m in members]
    write_sample(out, label=samples[0]["label"], semantics=semantics, output=OUTPUT, run=run, timing=True,
                 provenance=provenance,
                 extra={"summary": {"members": statuses, "samples": len(all_samples), "split": session["split"],
                                    "rounds": [{"round": r["round"], "run": r["run"], "host": r["host"]}
                                               for r in per_round]}})
    return session


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="python -m fsla_devtools.timing.rounds")
    ap.add_argument("--action", metavar="DIR", required=True, type=Path,
                    help="the action's output: the session and its sample directory are written into DIR")
    ap.add_argument("rounds", nargs="+", type=Path, help="the rounds' sample directories, in round order")
    a = ap.parse_args(argv)
    try:
        session = assemble(a.rounds, a.action)
    except Disagree as ex:
        print(f"SESSION NOT ASSEMBLED: {ex}", file=sys.stderr)
        if isinstance(ex, MixedBoxes):
            print(f"{MARKER} {ex.key}", file=sys.stderr)
        return 1
    for i, r in enumerate(session["per_round"]):
        print(f"round {i}: run {r['run']} on {r['host']}, clock {r['clock']['before']} -> {r['clock']['after']} GHz")
    print(f"assembled {len(session['samples'])} samples of {session['rounds']} rounds: {session['session']}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))


__all__ = ["Disagree", "MixedBoxes", "OUTPUT", "assemble"]
