"""A TREE TOOL as a test (`tool_test`, on the environment's interpreter, standard library only) or as a run target
(`tool_run`).
"""

load("//bazel/private/python:interpreter.bzl", "PythonStdlibInfo")
load("@bazel_skylib//lib:shell.bzl", "shell")
load(":common.bzl", "VENV_ATTR", "environment", "venv_line")

_TOOL_TEST = """\
#!/bin/bash
# a tree tool as a test (fsla_devtools' tool_test): run on the environment's base interpreter, standard library only,
# with its arguments' paths in the runfiles
set -euo pipefail
exec {python} {tool} {args}
"""

def _tool_test_impl(ctx):
    script = ctx.actions.declare_file(ctx.label.name + ".sh")
    args = [ctx.expand_location(a, ctx.attr.data) for a in ctx.attr.args_]
    ctx.actions.write(script, _TOOL_TEST.format(
        python = shell.quote(ctx.file.python.short_path),
        tool = shell.quote(ctx.file.tool.short_path),
        args = " ".join(args),
    ), is_executable = True)
    #: the interpreter's files beside its binary (`interpreter`'s), so the test has them wherever it runs
    runfiles = ctx.runfiles(files = ctx.files.data + [ctx.file.tool, ctx.file.python],
                            transitive_files = ctx.attr.python[PythonStdlibInfo].files)
    return [DefaultInfo(executable = script, runfiles = runfiles)]

tool_test = rule(
    implementation = _tool_test_impl,
    test = True,
    attrs = {
        "tool": attr.label(mandatory = True, allow_single_file = [".py"], doc = "the tree's tool, standard library only"),
        "args_": attr.string_list(doc = "its arguments, `$(rootpath ...)` and `$(rootpaths ...)` of `data` expanded"),
        "data": attr.label_list(allow_files = True, doc = "what its arguments name"),
        "python": attr.label(mandatory = True, allow_single_file = True, cfg = "exec", providers = [PythonStdlibInfo],
                             doc = "the environment's interpreter (its `:python`, an `interpreter`)"),
    },
    doc = "A check that is one run of a tree tool over files the graph names.",
)

_TOOL_RUN = """\
#!/bin/bash
# a tree tool as a run target (fsla_devtools' tool_run): in the checkout, on the checkout's own venv (`fsla.venv`, the
# git config key its venv writer records), so it imports the checkout, its siblings and the environment -- or, for a
# tool that needs only the environment, on the environment's own interpreter
set -euo pipefail
checkout="${{BUILD_WORKSPACE_DIRECTORY:?run through bazel run}}"
{venv}cd "$checkout"
exec "$venv/bin/python" {what} "$@"
"""

_CHECKOUT_VENV = """venv="$(git -C "$checkout" config --get fsla.venv || true)"
if [ ! -x "$venv/bin/python" ]; then
  echo "$checkout has no venv of its own (git config fsla.venv)" >&2
  exit 1
fi
"""

def _tool_run_impl(ctx):
    if bool(ctx.attr.tool) == bool(ctx.attr.module):
        fail("%s: a tool run names its script (`tool`) or its module (`module`): exactly one" % ctx.label)
    what = shell.quote(ctx.attr.tool) if ctx.attr.tool else "-m " + shell.quote(ctx.attr.module)
    script = ctx.actions.declare_file(ctx.label.name + ".sh")
    mark, env = environment(ctx)
    venv = venv_line(mark) if ctx.attr.environment else _CHECKOUT_VENV
    ctx.actions.write(script, _TOOL_RUN.format(venv = venv, what = what), is_executable = True)
    return [DefaultInfo(executable = script, runfiles = ctx.runfiles(files = env if ctx.attr.environment else []))]

tool_run = rule(
    implementation = _tool_run_impl,
    executable = True,
    attrs = {
        "tool": attr.string(doc = "the tool's script, from the checkout's root (`tools/lab.py`)"),
        "module": attr.string(doc = "or the module it runs (`fsla_devtools.results`)"),
        "environment": attr.bool(doc = "run on the environment's interpreter, for a tool that imports nothing of the " +
                                       "checkout's siblings (CI has no venv)"),
        "venv": VENV_ATTR,
    },
    doc = "A tree tool run by `bazel run` in the checkout, on its own venv or the environment's interpreter: its " +
          "arguments follow `--`.",
)
