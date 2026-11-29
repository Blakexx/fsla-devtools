"""A CHECK OVER THE TREE'S TRACKED FILES (`tree_test`) and a package's part of the tree (`tree_part`).
"""

load("@bazel_skylib//lib:shell.bzl", "shell")
load(":common.bzl", "REPOS_DOC", "VENV_ATTR", "environment", "repo_exports", "venv_line")
load(":gpu.bzl", "BACKEND", "backend", "device_environment", "needs_compatibility", "needs_constraints")
load(":tier.bzl", "GPU")

_TREE_TEST = """\
#!/bin/bash
# a check over the tree's tracked files (fsla_devtools' tree_test): the runfiles copied into a real tree first, so a
# tool that resolves a path -- the runfiles are links into the checkout -- reads the check's inputs and nothing else
set -euo pipefail
{venv}tree="$TEST_TMPDIR/tree"
cp -rL "$TEST_SRCDIR/_main" "$tree"
rm -f "$tree/$TEST_BINARY"
cd "$tree"
#: no machine reaches a check over files: no test is handed a dev config, so its reads are the defaults; a device check's
#: is its platform's backend's (a file of the runfiles) and its environment
export PATH="$venv/bin:/usr/bin:/bin" RUFF_NO_CACHE=true
{device}{repos}{git}exec {cmd}
"""

#: the copy as a git index of exactly its files: a check that asks git for the tracked files gets the check's inputs
_TREE_GIT = "git init -q && git add -A\n"

def _tree_test_impl(ctx):
    script = ctx.actions.declare_file(ctx.label.name + ".sh")
    repos, files = repo_exports(ctx)
    env = environment(ctx)
    device = hasattr(ctx.attr, "needs")
    own = []
    body = _TREE_TEST.format(venv = venv_line(env), git = _TREE_GIT if ctx.attr.git else "", repos = repos,
                             device = device_environment(ctx, own) if device else "",
                             cmd = " ".join([shell.quote(w) for w in ctx.attr.cmd]))
    ctx.actions.write(script, body, is_executable = True)
    out = [DefaultInfo(executable = script, runfiles = ctx.runfiles(transitive_files = depset(ctx.files.data + own, transitive = files)).merge(env.runfiles))]
    if device:
        out.append(testing.ExecutionInfo(backend(ctx).requirements, exec_group = "test"))
    return out

_TREE_ATTRS = {
    "cmd": attr.string_list(mandatory = True, doc = "the check's command, run from the copy's root"),
    "data": attr.label_list(allow_files = True, doc = "the files it reads: the tree, or the part of it the check reads"),
    "git": attr.bool(default = False, doc = "the copy a git index of its files, for a check that asks git what is tracked"),
    "repos": attr.label_keyed_string_dict(allow_files = True, doc = REPOS_DOC),
    "venv": VENV_ATTR,
}

_tree_test = rule(
    implementation = _tree_test_impl,
    test = True,
    attrs = _TREE_ATTRS,
    doc = "A check over the tree's tracked files, the environment's tools on PATH: one test, cached on what it reads.",
)

#: A CHECK ON A DEVICE: routed by its needs as a device tier is, its action run in its `test` exec group as its platform's
#: backend says, reading that backend's dev config and environment (an input, the driver's libraries here)
_device_tree_test = rule(
    implementation = _tree_test_impl,
    test = True,
    attrs = _TREE_ATTRS | {"needs": attr.string_list(doc = "what the check needs of its platform (gpu.bzl's `NEEDS`)")},
    exec_groups = {"test": exec_group(toolchains = [BACKEND])},
    doc = "A check over the tree's tracked files that runs on a device: routed by its needs, in the sandbox on this " +
          "machine's platform or on an executor's.",
)

def tree_test(name, needs = [], tags = [], **kwargs):
    """A check over the tree's tracked files. With `needs` (gpu.bzl's `NEEDS`; `["gpu_device"]` for a device of any
    architecture) it runs on a device, routed to the first execution platform that has them -- in the hermetic sandbox
    here, with the driver mounted, or on an executor -- and takes the GPU resource (`GPU`); a machine that serves none
    skips it."""
    if not needs:
        _tree_test(name = name, tags = tags, **kwargs)
        return
    _device_tree_test(name = name, needs = needs, tags = tags + [GPU],
                      exec_group_compatible_with = {"test": needs_constraints(name, needs)},
                      target_compatible_with = needs_compatibility(needs), **kwargs)

def tree_part(tracked, parts = {}):
    """This package's part of the tree (`tracked`, the tree repository's TRACKED): `tracked`, every tracked file it
    holds; `tracked_python`, its Python files; and each of `parts` (name -> a directory prefix), the tracked files under
    it -- so a check's data names the files it reads."""
    files = tracked[native.package_name()]
    native.filegroup(name = "tracked", srcs = files, visibility = ["//visibility:public"])
    native.filegroup(name = "tracked_python", srcs = [f for f in files if f.endswith(".py")], visibility = ["//visibility:public"])
    for name, prefix in parts.items():
        native.filegroup(name = name, srcs = [f for f in files if f.startswith(prefix)], visibility = ["//visibility:public"])
