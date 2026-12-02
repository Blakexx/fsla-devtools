---
id: agent/briefs
rule: A brief to an agent states the goal, what is ruled out and the files worth reading, and lists the rules and specs of the paths the task touches.
applies-to:
  - "**"
enforced-by: review: whether a brief is whole is a reading; `python -m fsla_devtools.rules for PATH...` prints the list a brief carries
---
The agent knows only the brief. It names the scope narrowly, points at the docs instead of retyping them, and carries the
one-line statement of every rule and spec that applies to the paths the task touches, so the agent does not learn them
only at its first edit.

## Good

```
Goal: ... Ruled out: ... Read: docs/specs/record/format.md. Rules and specs for warpline/recorder/merge.py: <the output of `python -m fsla_devtools.rules for warpline/recorder/merge.py`>
```

## Bad

```
Fix the merge. (nothing else: no scope, no rules, no files)
```
