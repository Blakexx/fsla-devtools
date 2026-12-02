---
id: docs/doc-references
spec: Every citation a doc makes of the tree is pinned to the content it was read against, and a change that moves a cited target fails the gate until the sentence is read again.
applies-to:
  - "fsla_devtools/docrefs.py"
  - "bazel/private/build/checkout.bzl"
---
## What

### The doc references

A doc that cites the tree is a claim about it; `fsla_devtools.docrefs` pins each citation to the content it was last
read against, so a change to the cited code shows as the docs it makes stale. A REFERENCE is a citation in code font or
a link: `fsla_devtools/mirror.py`'s `scan`, a dotted name whose first component is one of the repository's package
roots (`fsla_devtools.docrefs.verdict`), a path (`fsla_devtools/tripwire.py`), a path into the pinned data (the path
prefixed "data:"), or a markdown link ([the gate](../../guides/gate.md#tests-and-the-gate)); a fenced block cites nothing. Its TARGET
is a Python function, method, class or constant (read by `ast`, following re-exports, those a module states under `if TYPE_CHECKING:` among them), a C++/CUDA function or
`//: @ref NAME` ... `//: @end` region, a markdown section (its heading to the next at its level or above), or a whole
file or directory, checked only to exist. A target is hashed normalized -- Python through `ast.unparse` with its
docstrings dropped, the rest with comments dropped and whitespace collapsed -- so a reformat or a comment edit moves
no pin.

Each doc's lock is the file beside it, `<doc>.refs` (the doc's name and `.refs`): a header line naming the interpreter, then
one pin per line, sorted, one per (doc, target): the digest, the commit it was pinned at, and whether a docs pass has read
it. The digest is of the target found by its anchor (a name or a heading), never by line numbers. A lock per doc and a pin
per line mean two branches that accept different docs merge without a conflict (two that re-pin neighbouring references of
one doc can still conflict, resolved by taking the base lock and running `accept` again); a
changed target still fails until its doc is re-accepted.
The gate fails on any reference not clean: one the lock does not hold, one whose target changed or vanished (PENDING),
one never read, one that resolves to nothing, and a pin no doc makes any more. Each line names the citing doc:line and
the target, and the run ends with the one command that re-pins once the sentence has been read against the target. The
lock records the interpreter's version, since `ast.unparse` moves between versions; a run under another is refused.

**The mirror's shape** is checked beside the pins, under the `mirrors` rules named `complete`: every C++ source under a rule's sources has
its page (a `.cu` and its `.cuh` share one, the page at their stem), and a page names in code font only identifiers its
sources or the tree carry; a name the tree carries nowhere is a finding, and `<!-- ABSENT: name -->` declares a name that
is gone (and fails once the tree carries it again).

```bash
bazel test //:docrefs                        # the gate
bazel run //:docrefs -- pending              # each pending target, its citing docs, and its change since the pin
bazel run //:docrefs -- accept DOC...        # pin DOC's new and changed references, after reading them
bazel run //:docrefs -- accept --whole DOC   # every reference in DOC was read
bazel run //:docrefs -- prune                # drop the pins no doc makes
bazel run //:docrefs -- init                 # pin today's references, unread; refused when a lock exists
bazel run //:docrefs -- move OLD NEW         # a path moved: citations and pins follow, refused unless the content is the same
```

A repository turns it on with a `docrefs_test` (`bazel/defs.bzl`), whose attributes are its configuration:

| Attribute | What it is |
|---|---|
| `packages` | the package roots a dotted name resolves under, each to the directory it imports from (`""` for the root) |
| `mirrors` | MIRROR RULES, in order: a doc under the key's prefix describes the source at the value's prefix and the doc's stem (`pages/` -> `src/`: `pages/a/b.md` mirrors `src/a/b.cu`), and on it a bare name in code font cites that source's primitive |
| `complete` | the mirror rules (their doc prefixes) that are exhaustive: every C++ source under their sources has a page, and their pages name only identifiers the tree carries |
| `exclude` | docs never read: a ledger whose rows describe the tree at their commit |
| `data` | the pinned data's `:root` (the environment extension's `data` tag): a citation of the pinned data resolves in it |
| `python` | the interpreter: an environment's `:python`, or an executable that runs one |
| `tool` | the tool: the environment extension's `docrefs` repository's `:docrefs.py` |
| `anchor` | the workspace's `MODULE.bazel` |

The test runs in the checkout, outside the sandbox and never cached: its input is the tracked tree and its history.
This repository's own (`//:docrefs`, in the gate) pins this README's citations in `README.md.refs`.

## Why

No why is stated beyond the what.
