"""THE GRAPH'S ENVIRONMENT, every FSLA repository's: a module extension whose tags make the repositories a workspace's
graph runs on -- a Python environment composed in the graph from a lock's wheel repositories (`python`), a release pinned
by digest (`pinned`), the machine's devices' identity (`host_gpu`), a pinned CUDA toolkit (`cuda_toolkit`), the
checkout's tracked files (`tree`), the data repository at one commit (`data`), every central cell's description as a
target (`cells`, a `cell` each), the doc references' tool (`docrefs`, which a `docrefs_test` runs), the declarations check (`declarations`, which a
`declarations_test` runs), the rules check and the shared rules (`rules`, which a `rules_test` runs), the hermetic check's and the layout lint's code for a workspace with no environment of this
module's (`hermetic`), and the timing entries and diff sides of another fsla commit or a local checkout, built in its own workspace by its own pins (`bundle`, an
`exported_entry` each). The root module names each repository and hands it the workspace's own pins and files; nothing
here names a workspace. This file holds the extension and its tags alone: each tag's repository rule is a file of its
own under `bazel/private/repo/`, loading only that folder's `common.bzl`, so an edit to one rule re-keys only its
repositories. Docs: docs/specs/graph/build-graph.md#the-build-graph.

    environment = use_extension("@fsla_devtools//bazel:extensions.bzl", "environment")
    environment.pinned(name = "uv", pin = "@fsla_devtools//pins:uv_pin.json", build = UV_BUILD)
    environment.python(name = "env", lock = "//:requirements.lock", requirements = "@fsla_pypi//:requirements.bzl",
                       interpreter = "@python_3_11_x86_64-unknown-linux-gnu//:python")
    environment.tree(name = "tree")
    use_repo(environment, "env", "tree", "uv")
"""

load("//bazel/private/repo:bundle.bzl", "BUNDLE_ATTRS", "bundle")
load("//bazel/private/repo:cells.bzl", "CELLS_ATTRS", "cells_repo")
load("//bazel/private/repo:common.bzl", "named")
load("//bazel/private/repo:cuda_toolkit.bzl", "CUDA_TOOLKIT_ATTRS", "cuda_toolkit_repo")
load("//bazel/private/repo:data.bzl", "DATA_ATTRS", "data_repo")
load("//bazel/private/repo:declarations.bzl", "declarations_repo")
load("//bazel/private/repo:docrefs.bzl", "docrefs_repo")
load("//bazel/private/repo:hermetic_code.bzl", "hermetic_repo")
load("//bazel/private/repo:host_gpu.bzl", "host_gpu_repo")
load("//bazel/private/repo:host_toolchain.bzl", "HOST_TOOLCHAIN_ATTRS", "host_toolchain_repo")
load("//bazel/private/repo:pinned.bzl", "PINNED_ATTRS", "pinned_repo")
load("//bazel/private/repo:python_env.bzl", "PYTHON_ATTRS", "python_repo")
load("//bazel/private/repo:rules_code.bzl", "rules_repo")
load("//bazel/private/repo:tree.bzl", "tree_repo")

#: each tag: the repository rule it calls (None: a function that picks one) and its attributes
_TAGS = {
    "python": (python_repo, named(PYTHON_ATTRS)),
    "pinned": (pinned_repo, named(PINNED_ATTRS)),
    "host_gpu": (host_gpu_repo, named({})),
    "cuda_toolkit": (cuda_toolkit_repo, named(CUDA_TOOLKIT_ATTRS)),
    "tree": (tree_repo, named({})),
    "data": (data_repo, named(DATA_ATTRS)),
    "cells": (cells_repo, named(CELLS_ATTRS)),
    "docrefs": (docrefs_repo, named({})),
    "declarations": (declarations_repo, named({})),
    "rules": (rules_repo, named({})),
    "hermetic": (hermetic_repo, named({})),
    "host_toolchain": (host_toolchain_repo, named(HOST_TOOLCHAIN_ATTRS)),
    "bundle": (None, named(BUNDLE_ATTRS)),
}

def _environment_impl(mctx):
    for mod in mctx.modules:
        if not mod.is_root:
            continue
        for kind, (repo, attrs) in _TAGS.items():
            for tag in getattr(mod.tags, kind):
                if kind == "bundle":
                    bundle(tag)
                else:
                    repo(**{name: getattr(tag, name) for name in attrs})

environment = module_extension(
    implementation = _environment_impl,
    tag_classes = {kind: tag_class(attrs = attrs) for kind, (_repo, attrs) in _TAGS.items()},
    doc = "The graph's environment, made from the root module's tags: its Python environments, pinned releases, the " +
          "devices' identity, a pinned CUDA toolkit, the checkout's tracked files, the data " +
          "repository at one commit, the central cells' descriptions, the doc references' tool, the declarations check, the rules check, " +
          "the hermetic check's code and other commits' bundles.",
)
