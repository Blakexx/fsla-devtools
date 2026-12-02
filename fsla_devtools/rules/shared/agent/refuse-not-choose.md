---
id: agent/refuse-not-choose
rule: An agent never makes a decision that is the owner's and never routes around a refusal: it stops and reports what it needs.
applies-to:
  - "**"
enforced-by: review: whether a choice was the owner's is read against the specs, which name the owner's picks
---
A design pick (occupancy, warp counts, specialization, tiling, a form a ruling fixes) is the owner's; an agent implements the
approved design. A refused hook or permission is reported, never rerouted; a hook refusal that names a compliant route is
that route, and is followed.

## Good

A permission refuses a push; the agent reports the refusal and what it was doing, and does the rest of its work.

## Bad

A permission refuses a push; the agent runs the same push through another tool.
