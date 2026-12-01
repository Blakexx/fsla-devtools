---
id: documentation/fresh-with-every-change
rule: A change that makes a doc's statement untrue updates that doc in the same change.
applies-to:
  - "**"
enforced-by: docrefs_test, for every citation a doc makes of the tree; review: a sentence that cites nothing goes stale unseen by any check
---
Docs are kept true by the changes that would falsify them, never by a later pass. Before a change lands, its author
reads the rules, specs, guides and README lines that describe what it touches and rewrites the ones it made wrong; a
citation the change moved is re-read and re-pinned. A spec whose why the change contradicts is not rewritten by the
change's author: the change stops and the owner decides.

## Good

```
A change renames a launch function and, in the same commit, the spec that names it and the guide's example.
```

## Bad

```
A change renames a launch function; the spec still names the old one, left for a docs pass after the next landing.
```
