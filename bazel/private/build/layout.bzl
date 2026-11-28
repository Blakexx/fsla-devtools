"""THE STARLARK LAYOUT LINT of a workspace (`fsla_devtools.starlark_layout`): its `.bzl` files keep the standard layout
-- no file defines both build and repository rules, a repository rule's file loads only fsla-devtools'
`bazel/private/repo/common.bzl` (and Bazel's own repository helpers), and a public `defs.bzl` only re-exports.

    starlark_layout_test(name = "starlark_layout", venv = VENV)

Like the hermetic check, it runs on `venv` (an environment carrying this module's package), or on `python` with
`check` (the environment extension's `hermetic` repository's `:check`) in a workspace with no environment of this
module's.
"""

load("@bazel_skylib//lib:shell.bzl", "shell")
load(":common.bzl", "environment", "venv_line")

_LAYOUT_TEST = """\
#!/bin/bash
# the Starlark layout lint (fsla_devtools' starlark_layout_test): the workspace's .bzl files against the standard layout
set -euo pipefail
{interpreter} --sources {sources} --module {module}
"""

#: the lint on an environment's venv, which carries this module's package
_ON_VENV = """{venv}exec "$venv/bin/python3" -I -m fsla_devtools.starlark_layout"""

#: the lint on a workspace's own interpreter, the `hermetic` repository's copy of the package first on its path
_ON_PYTHON = ("exec \"$TEST_SRCDIR/_main/{python}\" -B -S -c 'import runpy, sys; sys.path.insert(0, sys.argv.pop(1)); " +
              "runpy.run_module(\"fsla_devtools.starlark_layout\", run_name=\"__main__\")' \\\n" +
              "  \"$(dirname \"$(dirname \"$(readlink -f \"$TEST_SRCDIR/_main/{check}\")\")\")\"")

def _starlark_layout_test_impl(ctx):
    starlark = [f for f in ctx.files.srcs if f.extension == "bzl"]
    if not starlark:
        fail("%s: `srcs` holds no .bzl file: the lint reads the tree's Starlark" % ctx.label)
    listing = ctx.actions.declare_file(ctx.label.name + ".sources")
    ctx.actions.write(listing, "".join([f.short_path + "\n" for f in starlark]))
    if bool(ctx.attr.venv) == bool(ctx.attr.python):
        fail("%s: the lint runs on an environment (`venv`) or on an interpreter (`python`, with `check`): exactly one" %
             ctx.label)
    runfiles = ctx.runfiles()
    if ctx.attr.venv:
        venv = environment(ctx)
        interpreter = _ON_VENV.format(venv = venv_line(venv))
        env, runfiles = [], venv.runfiles
    else:
        runtime = ctx.attr.python[DefaultInfo]
        python = runtime.files_to_run.executable
        code = [f for f in ctx.files.check if f.short_path.endswith("/fsla_devtools/starlark_layout.py")]
        if python == None or len(code) != 1:
            fail("%s: `python` is an interpreter and `check` the `hermetic` repository's `:check`" % ctx.label)
        interpreter = _ON_PYTHON.format(python = python.short_path, check = code[0].short_path)
        env = [python] + ctx.files.check
        runfiles = runtime.default_runfiles
    script = ctx.actions.declare_file(ctx.label.name + ".sh")
    ctx.actions.write(script, _LAYOUT_TEST.format(
        interpreter = interpreter,
        sources = shell.quote(listing.short_path),
        module = shell.quote(ctx.attr.module),
    ), is_executable = True)
    return [DefaultInfo(executable = script, runfiles = ctx.runfiles(files = starlark + env + [listing]).merge(runfiles))]

_starlark_layout_test = rule(
    implementation = _starlark_layout_test_impl,
    test = True,
    attrs = {
        "srcs": attr.label_list(mandatory = True, allow_files = True, doc = "the workspace's tree: its `.bzl` are read"),
        "module": attr.string(mandatory = True, doc = "the workspace's module name, which its own labels resolve to"),
        "venv": attr.label(allow_files = True, doc = "the environment, by label (its `flags.bzl`'s `VENV`), the lint's interpreter"),
        "python": attr.label(executable = True, cfg = "target", doc = "or a standard-library interpreter the lint " +
                                                                      "runs on (with `check`)"),
        "check": attr.label(allow_files = True, doc = "the lint's code for `python`: the environment extension's " +
                                                     "`hermetic` repository's `:check`"),
    },
)

def starlark_layout_test(name, srcs = ["//:tree"], venv = None, python = None, check = None, **kwargs):
    """THE STARLARK LAYOUT LINT of a workspace: the `.bzl` files of `srcs` (its tracked tree) against the standard
    layout. It runs on `venv`, or on `python` with `check` (a workspace with no environment of this module's)."""
    _starlark_layout_test(name = name, srcs = srcs, module = native.module_name(), venv = venv, python = python,
                          check = check, **kwargs)
