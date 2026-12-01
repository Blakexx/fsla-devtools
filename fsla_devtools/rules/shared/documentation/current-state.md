---
id: documentation/current-state
rule: A doc states the repository's current state only -- no history, no status, no plans.
applies-to:
  - "**/*.md"
enforced-by: review: whether a sentence narrates a past or a plan is a reading, not a pattern
---
A doc describes what the tree is and does now, in the present tense. What changed and why lives in the commit
message; what is planned lives outside the repository. No part is marked built, owed, pending or temporary: a part the
tree does not have is not described, and a removed part leaves no note behind.

## Good

```
The planner reads the descriptor and picks one arm.
```

## Bad

```
The planner now reads the descriptor (it used to take a plan object, removed in the refactor; the arm table is
still owed).
```
