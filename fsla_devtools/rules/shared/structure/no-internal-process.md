---
id: structure/no-internal-process
rule: A repository's code, docs, tests and workflows never read, name or encode the owner's own process: its task ids, its ledger ids or its rules.
applies-to:
  - "**"
enforced-by: fsla_devtools.tripwire (ledger event ids and the private scratch repository's name, at each repository's commit and push hooks); review: any other mention of the process
---
A repository's tool takes plain inputs (a review tier, a summary); the owner's wrappers outside the repository supply them.
A commit subject states in words what the commit makes true, never a work code.

## Good

```
The router polls its providers and keeps its box log accurate
```

## Bad

```
T241: router polling (see ledger event 2026-11-30-...)
```
