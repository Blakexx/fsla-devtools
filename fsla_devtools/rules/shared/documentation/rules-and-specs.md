---
id: documentation/rules-and-specs
rule: Docs are guides, rules and specs; a rule or a spec is one file with its front matter, and every why a spec states is the owner's.
applies-to:
  - "docs/**"
enforced-by: the gate's rules check (the form, the folders, the ids, the paths); review: whose why a spec states is not in its text
---
A guide (docs/guides/) is a plain page: how to do a thing properly. A rule (docs/rules/<area>/) states what every change
in its paths must do; a spec (docs/specs/<topic>/) states what something is and why it is so. Each rule or spec file
opens with a front matter: id; the one-line statement as rule: or spec:; applies-to, the globs of the paths it governs,
each matching a tracked file; for a rule enforced-by, the target that enforces it or review: and why it cannot be
mechanical; optionally guide, the guide holding the how. A rule's body holds a Good and a Bad example, a spec's a What
and a Why. A spec's why comes from the owner or is approved by the owner, never supplied by its author's guess. The
statement is shown to an agent on its first edit in the paths, so it stands alone.

## Good

```
---
id: kernels/uniform-switch
rule: Every CTA-uniform branch on structure is a uniform switch over a generated set.
applies-to:
  - "csrc/src/**"
enforced-by: //tools/lint:drift_guards
---
```

## Bad

```
---
id: Kernels Uniform Switch
rule: See the kernel standards, section 14, for when a switch must be uniform.
applies-to:
  - "csrc/old_kernels/**"
---
```
