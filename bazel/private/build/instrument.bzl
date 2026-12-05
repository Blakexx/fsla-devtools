"""AN INSTRUMENT: a tool's JSON over the files it reads (`instrument`, `fsla_devtools.instrument`) -- an action, or a
device action (`instrument(needs = ...)`, `run_instrument`'s `device`: routed by its needs, as a device test is); either
way its JSON is a build output, which a gate reads and a store target records.
"""

load(":common.bzl", "VENV_ATTR", "environment", "label_owner", "repository_name")
load("@rules_cc//cc:find_cc_toolchain.bzl", "use_cc_toolchain")
load("@rules_cc//cc/common:cc_info.bzl", "CcInfo")
load(":device.bzl", "DEVICE", "DEVICE_EXEC_GROUPS", "device_backend", "device_jit", "device_routing")

InstrumentInfo = provider(
    doc = "An instrument: the tool, its arguments and the files it reads, and its output where a build makes it.",
    fields = {
        "tool": "the tool's path in the instrument's tree",
        "args": "its arguments, before `--json OUT`",
        "files": "every file it reads, laid out in its tree at its own path (`tree_path`)",
        "placed": "(path in the tree, file) of every file it reads at another path: a verdict's sides' runfiles",
        "inputs": "what its output depends on: (label, its files) for the tool, each of `data` and the environment",
        "output": "the JSON the build makes",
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

def run_instrument(ctx, tool, args, files, placed, inputs, device = None, jit = None, keep = False):
    """An instrument's providers and the action that runs it -- a DEVICE ACTION where `device` is the platform's backend
    (`device_backend`): in the `device` exec group, with its environment and config, the tool seeing the device; `jit`
    (device.bzl's `device_jit`) the compiler and headers a device tool's JIT is handed, as a device test's is."""
    name = ctx.label.name + ".json"
    #: the environment it runs on: its key is an input of the output
    env = environment(ctx)
    inputs = inputs + [(label_owner(ctx.attr.venv.label), depset([env.key]))]

    #: its tree laid out, the tool run in it, its JSON the output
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
    #: THE KEPT DIRECTORY (`keep_dir`): what the tool keeps beside its JSON, a second output
    kept = ctx.actions.declare_directory(ctx.label.name + ".dir") if keep else None
    if kept:
        run.add("--dir", kept.path)
    if device:
        run.add("--device")
    if jit:
        run.add("--cc", jit.cc)
        run.add("--python-include", jit.include.dirname)
    run.add("--")
    run.add_all(args)
    ctx.actions.run(
        #: the environment's interpreter, its launcher with its runfiles
        executable = env.tool,
        arguments = [run],
        inputs = depset([files_list, env.key] + [f for _path, f in placed] + (device.inputs if device else []),
                        transitive = [files] + (jit.files if jit else [])),
        outputs = [output] + ([kept] if kept else []),
        env = device.env if device else None,
        exec_group = DEVICE if device else None,
        mnemonic = "DeviceInstrument" if device else "Instrument",
        progress_message = "Running %{label}'s tool",
    )
    return [DefaultInfo(files = depset([output] + ([kept] if kept else []))), InstrumentInfo(tool = tree_path(tool), args = args, files = files,
                                                                  placed = placed, inputs = inputs, output = output,
                                                                  name = tree_path(output))]

def _instrument_impl(ctx):
    targets = [ctx.attr.tool] + ctx.attr.data
    args = [ctx.expand_location(a, targets) for a in ctx.attr.arguments]
    device = hasattr(ctx.attr, "needs")
    return run_instrument(ctx, ctx.file.tool, args, depset([ctx.file.tool] + ctx.files.data), [],
                          [(label_owner(t.label), t.files) for t in targets],
                          device_backend(ctx) if device else None, device_jit(ctx) if device else None,
                          ctx.attr.keep_dir)

_ATTRS = {
    "tool": attr.label(mandatory = True, allow_single_file = [".py"], doc = "the tool, run as `TOOL ARGS... --json " +
                                                                           "OUT` on the environment's interpreter"),
    "arguments": attr.string_list(doc = "its arguments, `$(rootpath ...)` of `tool` and `data` expanded to the tree's " +
                                        "paths"),
    "data": attr.label_list(allow_files = True, doc = "the files it reads, laid out at their paths in its tree"),
    "keep_dir": attr.bool(doc = "the tool also keeps a directory, `<name>.dir`: handed to it as `--dir DIR` before " +
                                "`--json OUT`, a second output"),
    "venv": VENV_ATTR,
}

_DOC = ("A tool's JSON over the files it reads, a build output: an action, or on the device a device action. A tool " +
        "that cannot run writes `{\"refused\": WHY}` and exits 0; one that fails fails.")

_instrument = rule(implementation = _instrument_impl, attrs = _ATTRS, doc = _DOC)

#: AN INSTRUMENT ON THE DEVICE: the backend toolchain resolved in its `device` exec group, which runs its action; its
#: needs the constraints that group's platform satisfies; one whose tool JITs names the interpreter's headers
#: (`python_headers`) and is handed the graph's compiler and them as a device test is (device.bzl's `device_jit`)
_instrument_device = rule(
    implementation = _instrument_impl,
    attrs = _ATTRS | {
        "needs": attr.string_list(doc = "what the tool needs of its platform (gpu.bzl's `NEEDS`)"),
        "python_headers": attr.label(providers = [CcInfo], doc = "the pinned interpreter's headers (a `cc_library`), " +
                                                                  "which a tool's JIT compiles against (`CPATH`), with " +
                                                                  "the graph's C compiler (`CC`)"),
        "_cc_toolchain": attr.label(default = "@rules_cc//cc:current_cc_toolchain"),
    },
    exec_groups = DEVICE_EXEC_GROUPS,
    toolchains = use_cc_toolchain(),
    doc = _DOC,
)

def instrument(name, needs = [], timeout_s = 1800, clock_mhz = None, **kwargs):
    """AN INSTRUMENT: a tool's JSON over the files it reads. One on the device declares its `needs` (gpu.bzl's `NEEDS`)
    and states its `timeout_s`, and is routed as a device test is (device.bzl), its output keyed on the platform it ran
    on; a machine none of whose platforms serves them refuses it by name. Under `gpu_clock_lock`, `clock_mhz` is the clock
    level its worker locks (none: the card's default lock), as a device session's."""
    if needs:
        _instrument_device(name = name, needs = needs, **(device_routing(name, needs, timeout_s, clock_mhz) | kwargs))
    else:
        _instrument(name = name, **kwargs)
