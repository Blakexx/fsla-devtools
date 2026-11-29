"""THE DIFF of two sides under one rule (`diff_verdict`, an instrument) and its gate (`diff_test`).
"""

load("@bazel_skylib//lib:shell.bzl", "shell")
load(":common.bzl", "VENV_ATTR", "environment", "label_owner", "rlocation")
load(":instrument.bzl", "InstrumentInfo", "run_instrument", "tree_path")
load(":timing.bzl", "TimingEntryInfo")

#: THE VERDICT'S TOOL, written for each verdict (an instrument runs a tool file in its tree): the comparison program
_VERDICT_TOOL = """\
import sys
from fsla_devtools.diff.verdict import main
sys.exit(main(sys.argv[1:]))
"""

def _runfiles_placed(ctx, runfiles):
    """Every file of `runfiles` at its path in a runfiles tree, its laid-out files and its root symlinks (a composed
    environment's files) included."""
    placed = [(rlocation(ctx, f), f) for f in runfiles.files.to_list()]
    placed += [(ctx.workspace_name + "/" + s.path, s.target_file) for s in runfiles.symlinks.to_list()]
    placed += [(s.path, s.target_file) for s in runfiles.root_symlinks.to_list()]
    return placed

def _diff_verdict_impl(ctx):
    left, right = ctx.attr.left[TimingEntryInfo], ctx.attr.right[TimingEntryInfo]
    for side, info in (("left", left), ("right", right)):
        if info.kind != "side":
            fail("%s: its %s, %s, is a %s, not a diff side" % (ctx.label, side, info.owner, info.kind))
    if ctx.attr.minimum < 1:
        fail("%s: a comparison that may compare nothing is not a comparison; minimum = %d" % (ctx.label, ctx.attr.minimum))
    tool = ctx.actions.declare_file(ctx.label.name + ".verdict.py")
    ctx.actions.write(tool, _VERDICT_TOOL)
    args = [
        "--left",
        rlocation(ctx, left.description),
        "--right",
        rlocation(ctx, right.description),
        "--strategy",
        ctx.attr.strategy,
        "--params",
        json.encode(json.decode(ctx.attr.params)),
        "--expect",
        ctx.attr.expect,
        "--minimum",
        str(ctx.attr.minimum),
        "--threads",
        str(ctx.attr.threads),
    ]
    placed = {}
    for path, f in _runfiles_placed(ctx, left.runfiles) + _runfiles_placed(ctx, right.runfiles):
        placed[path] = f
    devices = ctx.attr.devices if (left.device or right.device) else None
    if (left.device or right.device) and not devices:
        fail("%s: a side on the device needs the devices' identity (`devices`)" % ctx.label)
    return run_instrument(ctx, tool, args, depset([tool]), placed.items(), [
        (left.owner, left.runfiles.files),
        (right.owner, right.runfiles.files),
    ], devices)

_diff_verdict = rule(
    implementation = _diff_verdict_impl,
    attrs = {
        "left": attr.label(mandatory = True, providers = [TimingEntryInfo], doc = "a diff side"),
        "right": attr.label(mandatory = True, providers = [TimingEntryInfo], doc = "a diff side over the same cells"),
        "strategy": attr.string(mandatory = True, values = ["bit-identical", "per-slot", "support-equal"]),
        "params": attr.string(default = "{}", doc = "the strategy's parameters, as JSON"),
        "expect": attr.string(default = "same", values = ["same", "different"], doc = "the claim: an invariant kept, " +
                                                                                       "or a planted difference seen"),
        "minimum": attr.int(default = 1, doc = "the quantities it must compare for its verdict to mean anything"),
        "threads": attr.int(default = 4, doc = "the torch threads each side runs on: a job's share of the host"),
        "devices": attr.label(allow_single_file = True, doc = "the devices' identity, for a side on the device"),
        "venv": VENV_ATTR,
    },
    doc = "THE DIFF of two sides under one rule (fsla_devtools.diff.verdict): each side produced on its bundle's " +
          "interpreter, the two compared cell by cell, the verdict JSON whether the claim held. An instrument: an " +
          "action over host sides, the run phase of its store or test target over a side on the device.",
)

def diff_verdict(name, params = {}, **kwargs):
    """A diff verdict; `params` a dict, written as JSON."""
    _diff_verdict(name = name, params = json.encode(params), **kwargs)

_DIFF_TEST = """\
#!/bin/bash
# a diff's gate (fsla_devtools' diff_test): its verdict read, or, over a side on the device, run now
set -euo pipefail
runfiles="${{RUNFILES_DIR:-$(realpath -s "$0").runfiles}}"
venv="$(dirname "$runfiles/{venv}")"
exec "$venv/bin/python3" -I -m fsla_devtools.diff.verdict --check --runfiles "$runfiles" --spec {spec}
"""

def _diff_test_impl(ctx):
    instrument = ctx.attr.verdict[InstrumentInfo]
    files = instrument.files.to_list()
    spec = ctx.actions.declare_file(ctx.label.name + ".check.json")
    ctx.actions.write(spec, json.encode_indent({
        "verdict": label_owner(ctx.attr.verdict.label),
        "on_difference": ctx.attr.on_difference,
        "output": rlocation(ctx, instrument.output) if instrument.output else None,
        "tool": instrument.tool,
        "args": instrument.args,
        "files": [[tree_path(f), rlocation(ctx, f)] for f in files] +
                 [[path, rlocation(ctx, f)] for path, f in instrument.placed],
    }) + "\n")
    launcher = ctx.actions.declare_file(ctx.label.name + ".sh")
    env = environment(ctx)
    ctx.actions.write(launcher, _DIFF_TEST.format(venv = env.mark,
                                                  spec = shell.quote(rlocation(ctx, spec))), is_executable = True)
    carried = [instrument.output] if instrument.output else files + [f for _path, f in instrument.placed]
    return [DefaultInfo(executable = launcher, runfiles = ctx.runfiles(files = [spec] + carried).merge(env.runfiles))]

diff_test = rule(
    implementation = _diff_test_impl,
    test = True,
    attrs = {
        "verdict": attr.label(mandatory = True, providers = [InstrumentInfo], doc = "a `diff_verdict`"),
        "on_difference": attr.string(default = "fail", values = ["fail", "record"], doc = "a claim not kept fails the " +
                                                                                         "test, or is printed and passes"),
        "venv": VENV_ATTR,
    },
    doc = "A diff's gate: passes where the verdict's claim held (`on_difference = \"record\"`: always, the verdict " +
          "printed); over a side on the device it runs the verdict itself, in the test phase.",
)
