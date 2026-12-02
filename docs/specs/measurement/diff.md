---
id: measurement/diff
spec: Two sides over the same cells, each produced in its own bundle, are compared under one rule by a verdict with a claim a gate can fail on.
applies-to:
  - "fsla_devtools/diff/**"
  - "bazel/private/build/diff.bzl"
---
## What

### <a id="the-diff"></a>The diff

"The same function in two commits" and "the kernel against its fp64 reference" are the same question asked twice, so
`fsla_devtools.diff` asks it once. A `diff_side` (`bazel/defs.bzl`) is one side of a comparison: an executor
(`module:function`, given a cell's description, returning `{name: tensor}`) over cells in a bundle, `device` for one on
the device; another commit's side is an `exported_entry` of its bundle. `diff_verdict` takes two sides and one named
STRATEGY -- `bit-identical` (a change that claims to have moved no number), `per-slot` (the oracle's clause rule: a slot
of size `s` may be off by `max(r*s, a)` under each `(r, a)` clause of its output kind, and by `rtol * envelope` where
the output is multilinear, the smallest term binding), `support-equal` (which slots survive is the claim, then their
values) -- and states what it EXPECTS: `same` is a gate on an invariant, `different` is the non-vacuity half, where a
mutant that goes unseen is the failure. The verdict is an INSTRUMENT whose tool is `fsla_devtools.diff.verdict`: it
starts `fsla_devtools.diff.side` for each side on the side's bundle's interpreter, in the bundle, and compares what they
produced. Over host sides it is an action, cached on both bundles and the comparing environment, its sides at
`threads` torch threads; over a side on the device it is a DEVICE ACTION (`diff_verdict(needs = ["sm_90a"], timeout_s
= ...)`, [GPU routing](../router/gpu-routing.md#gpu-routing)): routed by its needs to a platform that holds the device, its verdict a build
output keyed on that platform and recording the devices it ran on, its worker holding what its needs name, refused by
name where no platform serves its needs.
`diff_test` is its gate: a claim not held fails it, or, with
`on_difference = "record"`, is printed and passes; `results_store` records the verdict.

Two lessons from the tool this replaces are built in rather than left to arrangement. A side NAMES the library it is
supposed to be running (`binds`, the bundle's) and proves it: a side that imported its library from outside its bundle
would compare another tree, so the side fails; and two sides with one bundle and one executor compared one tree with
itself, which is refused. A verdict states the COUNT it needs (`minimum`): a comparison that compared less than it
declared does not hold its claim, because a gate that cannot run says so instead of reporting a verdict over whatever
survived. The raw never leaves the run: each side's tensors go to the verdict's scratch, and what it outputs is the
DIFF -- per cell and quantity the worst slot, where it is, what bound it, and how many slots were compared. A cell
either side could not produce is not a comparison that passed: it is counted as unusable and the claim does not hold;
a cell both sides refused is listed, not counted.

```python
diff_verdict(name = "diff_oracle", left = "@candidate//:side_oracle", right = "@reference//:side_oracle",
             strategy = "bit-identical", minimum = N, venv = VENV)
diff_test(name = "diff_oracle_test", verdict = ":diff_oracle", venv = VENV)
```

## Why

No why is stated beyond the what.
