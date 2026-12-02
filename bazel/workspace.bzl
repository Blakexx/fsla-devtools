"""fsla-devtools' own graph (when it is the root workspace): the module's generic rules handed this workspace's
environment and tree. Never loaded by a workspace depending on the module, which wraps the rules with its own."""

load("@devtools_env//:flags.bzl", "VENV")
load("@devtools_tree//:tree.bzl", "TRACKED")
load(
    ":defs.bzl",
    _docrefs_test = "docrefs_test",
    _hermetic_test = "hermetic_test",
    _rules_test = "rules_test",
    _starlark_layout_test = "starlark_layout_test",
    _tool_run = "tool_run",
    _tree_part = "tree_part",
    _tree_test = "tree_test",
)

def tree_test(**kwargs):
    """A check over the tree's tracked files, the environment's tools on PATH."""
    _tree_test(venv = VENV, **kwargs)

def tool_run(**kwargs):
    """A tree tool as a run target, on the environment's interpreter or the checkout's venv."""
    _tool_run(venv = VENV, **kwargs)

def hermetic_test(**kwargs):
    """The hermetic rule's gate test over this workspace's actions, on the environment's interpreter."""
    _hermetic_test(venv = VENV, **kwargs)

def starlark_layout_test(**kwargs):
    """The Starlark layout lint over this workspace's tree and this module's own Starlark, on the environment's
    interpreter."""
    _starlark_layout_test(venv = VENV, **kwargs)

def docrefs_test(**kwargs):
    """The doc references, on the environment's interpreter, in this checkout."""
    _docrefs_test(python = Label("@devtools_env//:python"), tool = Label("//:fsla_devtools/docrefs.py"),
                  anchor = Label("//:MODULE.bazel"), **kwargs)

def rules_test(**kwargs):
    """The rules and specifications' check, in this checkout, on the environment's interpreter and the `rules` repository's code."""
    _rules_test(python = Label("@devtools_env//:python"), code = Label("@devtools_rules//:check"),
                init = Label("@devtools_rules//:fsla_devtools/__init__.py"), anchor = Label("//:MODULE.bazel"), **kwargs)

def tree_part(parts = {}):
    """This package's part of the tree: `tracked` and `tracked_python`."""
    _tree_part(TRACKED, parts)
