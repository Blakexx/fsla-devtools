"""THE RESULTS STORE'S RULES: the record of a build output, which `bazel build` stores through the store step
(`results_store`, store.bzl), the workspace's stamp alone, for a program that stores what it measured itself
(`workspace_stamp`), and the records' index a data repository builds of its records (`results_index`).

    load("@fsla_devtools//bazel:results.bzl", "results_index")
    results_index(name = "index", records = [":tracked"], directory = "records", venv = VENV)

A generated artifact is never written into a source tree: the index of the records is a build output, never a file
beside them; the store's records are written by the store step alone.
"""

load("//bazel/private/python:interpreter.bzl", "python_inputs")
load(":common.bzl", "STAMP", "VENV_ATTR", "WORKSPACE_ATTR", "environment", "label_owner", "store_label")
load(":instrument.bzl", "InstrumentInfo", "tree_entry", "tree_path")
load(":store.bzl", "STORE_ATTRS", "STORE_EXEC_GROUPS", "store_action", "store_routing")

#: THE STAMP ALONE: the workspace's stamp as a file, for a program that stores what it measured itself (a lab's run)
_STAMP_FILE = STAMP + """\
ap = argparse.ArgumentParser()
ap.add_argument("--status", type=pathlib.Path)
ap.add_argument("--out", type=pathlib.Path)
a = ap.parse_args()
a.out.write_text(json.dumps(stamp(a.status), indent=1, sort_keys=True) + "\\n")
"""

def _workspace_stamp_impl(ctx):
    out = ctx.actions.declare_file(ctx.label.name + ".stamp.json")
    args = ctx.actions.args()
    args.add_all(["-I", "-c", _STAMP_FILE])
    args.add("--status", ctx.info_file)
    args.add("--out", out)
    ctx.actions.run(
        executable = ctx.file.python,
        arguments = [args],
        inputs = python_inputs(ctx.attr.python, [ctx.info_file]),
        outputs = [out],
        mnemonic = "WorkspaceStamp",
        progress_message = "Stamping %{label}",
    )
    return [DefaultInfo(files = depset([out]), runfiles = ctx.runfiles(files = [out]))]

workspace_stamp = rule(
    implementation = _workspace_stamp_impl,
    attrs = {
        "python": attr.label(mandatory = True, allow_single_file = True, cfg = "exec", doc = "the environment's base " +
                                                                                             "interpreter"),
    },
    doc = "The workspace's stamp as `<name>.stamp.json` (commit, branch, checkout, the digest of its uncommitted diff), " +
          "refusing a workspace that stamps no commit: the provenance of what a program stores itself.",
)

#: THE RECORD'S ACTION: the skeleton Starlark wrote (the source, the label, each output file, an instrument's run),
#: with the workspace's stamp and each input's CONTENT DIGEST (every file of it by its path in the tree)
_RECORD = STAMP + """\
ap = argparse.ArgumentParser(fromfile_prefix_chars="@")
ap.add_argument("--skeleton", type=pathlib.Path)
ap.add_argument("--status", type=pathlib.Path)
ap.add_argument("--out", type=pathlib.Path)
ap.add_argument("--inputs", type=pathlib.Path)
a = ap.parse_args()
inputs, label = {}, None
lines = iter(a.inputs.read_text().splitlines())
for line in lines:
    if line == "--label":
        label = next(lines)
        inputs[label] = []
    else:
        inputs[label].append((line, next(lines)))
record = json.loads(a.skeleton.read_text())
record.update(stamp=stamp(a.status), inputs={label: digest(files) for label, files in inputs.items()})
a.out.write_text(json.dumps(record, indent=1, sort_keys=True) + "\\n")
"""

#: THE SAMPLES' ACTION: each output file of the source a sample directory (fsla_devtools.record), which the store step
#: stores
def _named(f):
    return "%s=%s" % (tree_path(f), f.path)

def _results_store_impl(ctx):
    src = ctx.attr.src
    instrument = src[InstrumentInfo] if InstrumentInfo in src else None
    if instrument == None and not ctx.attr.inputs:
        fail("%s: %s is no instrument, so `inputs` names what its output depends on" % (ctx.label, src.label))
    if instrument != None and instrument.output == None:
        fail("%s: %s runs on the device outside the build; an instrument on the device is a device action " % (
            ctx.label, src.label) + "(`instrument(needs = [...])`), whose output its record stores")
    inputs = [(label_owner(t.label), t.files) for t in ctx.attr.inputs] + (instrument.inputs if instrument else [])
    found = src[DefaultInfo].files.to_list()
    if not found:
        fail("%s: %s builds no file" % (ctx.label, src.label))
    skeleton = ctx.actions.declare_file(ctx.label.name + ".skeleton.json")
    ctx.actions.write(skeleton, json.encode_indent({
        "source": label_owner(src.label),
        "label": store_label(ctx),
        "outputs": [{"name": tree_path(f)} for f in found],
        "instrument": None if instrument == None else {"args": instrument.args},
    }) + "\n")
    listing = ctx.actions.args()
    listing.set_param_file_format("multiline")
    for label, files in inputs:
        listing.add("--label", label)
        listing.add_all(files, map_each = tree_entry)
    inputs_list = ctx.actions.declare_file(ctx.label.name + ".inputs")
    ctx.actions.write(inputs_list, listing)
    record = ctx.actions.declare_file(ctx.label.name + ".record.json")
    args = ctx.actions.args()
    args.add_all(["-I", "-c", _RECORD])
    args.add("--skeleton", skeleton)
    args.add("--status", ctx.info_file)
    args.add("--inputs", inputs_list)
    args.add("--out", record)
    ctx.actions.run(
        executable = ctx.file.python,
        arguments = [args],
        inputs = python_inputs(ctx.attr.python, [skeleton, inputs_list, ctx.info_file], transitive = [files for store_label, files in inputs]),
        outputs = [record],
        mnemonic = "ResultsRecord",
        progress_message = "Stamping and digesting %{label}'s record",
    )
    samples = ctx.actions.declare_directory(ctx.label.name + ".samples")
    env = environment(ctx)
    made = ctx.actions.args()
    made.add_all(["-I", "-m", "fsla_devtools.record", "--record", record, "--out", samples.path])
    made.add_all(found, map_each = _named)
    ctx.actions.run(
        executable = env.tool,
        arguments = [made],
        inputs = depset([record, env.key] + found),
        outputs = [samples],
        mnemonic = "ResultsSamples",
        progress_message = "Writing %{label}'s samples",
    )
    receipt = store_action(ctx, [samples])
    return [DefaultInfo(files = depset([receipt]), runfiles = ctx.runfiles(files = [record, samples]))]

_results_store = rule(
    implementation = _results_store_impl,
    exec_groups = STORE_EXEC_GROUPS,
    attrs = STORE_ATTRS | {
        "src": attr.label(mandatory = True, doc = "the build output stored: each of its files a record; an instrument"),
        "workspace": WORKSPACE_ATTR,
        "inputs": attr.label_list(allow_files = True, doc = "what the output depends on, beyond an instrument's own: " +
                                                            "their files' digests key the record"),
        "venv": VENV_ATTR,
        "python": attr.label(mandatory = True, allow_single_file = True, cfg = "exec", doc = "the environment's base " +
                                                                                             "interpreter, for the record"),
    },
    doc = "The record of a build output: `bazel build` stores each of its files through the store step, unless the " +
          "store already holds it.",
)

def results_store(name, **kwargs):
    """A BUILD OUTPUT'S RECORD: `bazel build` stores each file of `src` at this target's label through the store step
    (store.bzl), unless the store holds that outcome; routed to this machine's sandbox, whose results mount it alone
    writes, and `manual`, so only a build that names it stores."""
    _results_store(name = name, **store_routing(kwargs))

def _results_index_impl(ctx):
    db = ctx.actions.declare_file(ctx.label.name + ".sqlite")
    records = [f for f in ctx.files.records if f.short_path.startswith(ctx.attr.directory + "/")]
    if not records:
        fail("%s: no file of `records` is under %s/" % (ctx.label, ctx.attr.directory))
    env = environment(ctx)
    ctx.actions.run_shell(
        #: the environment as the action's tool: its launcher, its runfiles staged beside it, its key an input
        inputs = records + [env.key],
        tools = [env.tool],
        outputs = [db],
        command = 'PYTHONDONTWRITEBYTECODE=1 "$1" -m fsla_devtools.results --root "$2" index --db "$3" >/dev/null',
        arguments = [env.launcher.path, ctx.attr.directory, db.path],
        mnemonic = "ResultsIndex",
        progress_message = "indexing %d stored files of %s" % (len(records), ctx.attr.directory),
    )
    return [DefaultInfo(files = depset([db]))]

results_index = rule(
    implementation = _results_index_impl,
    attrs = {
        "records": attr.label_list(allow_files = True, mandatory = True, doc = "the files of the records directory"),
        "directory": attr.string(default = "records", doc = "the records directory, from the workspace's root"),
        "venv": VENV_ATTR,
    },
    doc = "The records' SQLite index (`fsla_devtools.results index`): the tables and the views, a build output.",
)
