---
id: cells/registry
spec: A cell is an input named once for every package, in one form for every kind, and its description is a Bazel target.
applies-to:
  - "fsla_devtools/cells/**"
  - "bazel/private/repo/cells.bzl"
  - "bazel/private/build/cell.bzl"
---
## What

### The central cell registry

A cell is an input, named once for every package, in ONE FORM for every kind (`fsla_devtools.cells.form.Cell`):
`fsla_devtools/cells/carry.json` (a sparse recurrence's routing amplitudes, gain, values and the state it enters with,
including the state's backing), `layer.json` (a layer's hidden states and values, and the routing and logit gain its
producer is built with), `producer.json` (one routing level's logits at a logit gain), `qkv.json` (attention's
queries, keys and values) and `decode.json` (one decode step's input: the token's routing at a stated density -- `dense`
or `k<n>` live digits a level-side -- on its write heads and the `group` read heads a write head, its values, and the
state it steps from, `fresh` or `carried`). A cell's routing is stated in FSLA's own terms -- the topology, what the
write side does on each level, what each read head of a group does -- so a layer, a carry and a decode cell state it the
same way. A cell's NAME is computed from its fields by one function (`form.name`: `carry-alt-k4-256x256-T1024`,
`layer-dense-softmax-64x64-T512`, `qkv-L1024-dv64`, `decode-alt-k4-256x256-carried-h4`) and never written by hand. A record holds the input and never how a package runs it -- a kernel's
launch shape, an attention backend, a call count are an arm's -- so two arms on one cell read the same tensors, and when
the registry changes, a package that no longer fits it is what changes.

```python
from fsla_devtools.cells import cell, carry

drawn = carry.realize(cell("carry-alt-k4-256x256-T1024"))   # bf16 read/write levels, gain, v; a carried cell's entry
```

Every carry cell but the two degenerate ones declares where in the routing distribution it sits on six axes (density,
coherence, read/write correlation, mass, tail, support; `fsla_devtools.cells.regimes`), and `realize` proves the draw is
there before returning it. Every cell states the seed its data is drawn from, so a failure reproduces from the record.
A base (`bases.json`) is a fragment, never a cell; a derived cell merges the bases its `from` lists in order, and `vary`
makes one cell per value, each named by its fields. Loading, naming and checking the registry needs only the standard
library; realizing a cell needs torch.

## Why

No why is stated beyond the what.
