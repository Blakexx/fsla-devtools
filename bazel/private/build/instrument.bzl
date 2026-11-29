"""AN INSTRUMENT: a tool's JSON over the files it reads (`instrument`, `fsla_devtools.instrument`) -- an action, a device
action (`run_instrument`'s `device`: routed by needs, as a device test is), or, over the devices' identity, what its
store or test target runs.
"""

load(":common.bzl", "VENV_ATTR", "environment", "label_owner", "repository_name")
load(":device.bzl", "DEVICE")

InstrumentInfo = provider(
    doc = "An instrument: the tool, its arguments and the files it reads, and its output where a build makes it.",
    fields = {
        "tool": "the tool's path in the instrument's tree",
        "args": "its arguments, before `--json OUT`",
        "files": "every file it reads, laid out in its tree at its own path (`tree_path`)",
        "placed": "(path in the tree, file) of every file it reads at another path: a verdict's sides' runfiles",
        "inputs": "what its output depends on: (label, its files) for the tool, each of `data` and the devices' identity",
        "output": "the JSON a build makes; None for an instrument on the device, which its store target runs",
        "name": "the output's name",
    },
)

def tree_path(f):
    """A file's path in an instrument's tree and in a record: the main repository's at its path, another repository's
    under `external/<its own name>/` (`repository_name`)."""
    if not f.short_path.startswith("../"):
        return f.short_path
    repo, _, path = f.short_path[3:].partition("/")
    return "external/%s/%s" % (repository_name(repo), path)

def tree_entry(f):
    return [tree_path(f), f.path]

def run_instrument(ctx, tool, args, files, placed, inputs, devices, device = None):
    """An instrument's providers: on the device (`devices`, its identity), what its store target or test runs; else the
    action that runs it -- a DEVICE ACTION where `device` is the platform's backend (`device_backend`): in the `device`
    exec group, with its environment and config, the tool seeing the device."""
    name = ctx.label.name + ".json"
    #: the environment it runs on: its key is an input of the output
    env = environment(ctx)
    inputs = inputs + [(label_owner(ctx.attr.venv.label), depset([env.key]))]
    if devices:
        inputs = inputs + [(label_owner(devices.label), devices.files)]

        #: named as the action's output would be, by its path in the tree
        repo = repository_name(ctx.label.workspace_name)
        where = (["external", repo] if repo else []) + [ctx.label.package, name]
        return [DefaultInfo(), InstrumentInfo(tool = tree_path(tool), args = args, files = files, placed = placed,
                                              inputs = inputs, output = None, name = "/".join([w for w in where if w]))]

    #: an instrument without a device is an action: its tree laid out, the tool run in it, its JSON the output
    listing = ctx.actions.args()
    listing.set_param_file_format("multiline")
    listing.add_all(files, map_each = tree_entry)
    for path, f in placed:
        listing.add_all([path, f])
    files_list = ctx.actions.declare_file(ctx.label.name + ".files")
    ctx.actions.write(files_list, listing)
    output = ctx.actions.declare_file(name)
    run = ctx.actions.args()
    run.add_all(["-I", "-m", "fsla_devtools.instrument", "--files", files_list, "--tool", tree_path(tool)])
    run.add("--out", output)
    if device:
        run.add("--device")
    run.add("--")
    run.add_all(args)
    ctx.actions.run(
        #: the environment's interpreter, its launcher with its runfiles
        executable = env.tool,
        arguments = [run],
        inputs = depset([files_list, env.key] + [f for _path, f in placed] + (device.inputs if device else []),
                        transitive = [files]),
        outputs = [output],
        env = device.env if device else None,
        exec_group = DEVICE if device else None,
        mnemonic = "DeviceInstrument" if device else "Instrument",
        progress_message = "Running %{label}'s tool",
    )
    return [DefaultInfo(files = depset([output])), InstrumentInfo(tool = tree_path(tool), args = args, files = files,
                                                                  placed = placed, inputs = inputs, output = output,
                                                                  name = tree_path(output))]

def _instrument_impl(ctx):
    targets = [ctx.attr.tool] + ctx.attr.data
    args = [ctx.expand_location(a, targets) for a in ctx.attr.arguments]
    return run_instrument(ctx, ctx.file.tool, args, depset([ctx.file.tool] + ctx.files.data), [],
                       [(label_owner(t.label), t.files) for t in targets], ctx.attr.devices)

instrument = rule(
    implementation = _instrument_impl,
    attrs = {
        "tool": attr.label(mandatory = True, allow_single_file = [".py"], doc = "the tool, run as `TOOL ARGS... --json " +
                                                                               "OUT` on the environment's interpreter"),
        "arguments": attr.string_list(doc = "its arguments, `$(rootpath ...)` of `tool` and `data` expanded to the tree's " +
                                            "paths"),
        "data": attr.label_list(allow_files = True, doc = "the files it reads, laid out at their paths in its tree"),
        "devices": attr.label(allow_single_file = True, doc = "an instrument on the device: the devices' identity, an " +
                                                              "input of its record; its store target runs it"),
        "venv": VENV_ATTR,
    },
    doc = "A tool's JSON over the files it reads: a build output, or, on the device, what its store target runs. A tool " +
          "that cannot run writes `{\"refused\": WHY}` and exits 0; one that fails fails.",
)
