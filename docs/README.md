# The documents

Docs are three kinds, and a fact is stated once, by the doc that owns it:

- Rules -- what every change in a rule's paths must do. The rules every repository inherits live once, in
  `fsla_devtools/rules/shared/`: [the documentation rules](specs/docs/rules-and-specs.md) and the agent rules.
- [`specs/`](specs/) -- what something is, by topic, and the owner's why: process ([process](specs/process/)), the docs
  machinery ([docs](specs/docs/)), measurement ([measurement](specs/measurement/)), the results store
  ([results](specs/results/)), the cells ([cells](specs/cells/)), the machine ([machine](specs/machine/)), the build graph
  ([graph](specs/graph/)) and the router ([router](specs/router/)).
- [`guides/`](guides/) -- how to do a thing properly: [the bootstrap](guides/bootstrap.md), [the build's
  limit](guides/build-limit.md) and [the tests and the gate](guides/gate.md).

The edit hook shows an agent every rule and spec whose paths an edit touches; `python -m fsla_devtools.rules for PATH`
lists them. Each repository's docs hold its current state only: what was removed, and why, is in commit messages, and what
is planned is outside the repository.
