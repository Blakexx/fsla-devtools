"""THE MEASUREMENT RULES, every FSLA repository's: a cell's description (`cell`, which the environment extension's `cells`
tag declares one of a central cell), the code a tree's entries run in (`timing_bundle`), a timed callable, the clock
reader or a diff side on cells in a bundle (`timing_entry`, `diff_side`), one of those built in ANOTHER workspace by its
own commit's pins (`exported_entry`, which the extension's `bundle` tag generates), an interleaved session over entries,
each entry's calls spread over the processes of its bundle, or the entries' memory pass, each a device action stored by
its store step (`device_session`), a tool's JSON over the files it reads (`instrument`), the comparison of two diff sides
(`diff_verdict`) and its gate (`diff_test`), the record of a build output that `bazel run` stores (`results_store`),
and the workspace's stamp alone (`workspace_stamp`), for a program that stores what it measured itself. Every target
that stores keys its samples by its own label, `@<workspace>//<package>:<name>` (`workspace`, the repository's module
name). Docs: docs/specs/measurement/timing.md#timing, docs/specs/measurement/bundles.md#bundles, docs/specs/measurement/diff.md#the-diff, docs/specs/measurement/instruments.md#instruments.

    timing_bundle(name = "bundle", data = [...], layout = {...}, binds = ["fsla_cu13._C"], venv = VENV, python = ...)
    timing_entry(name = "entmax_solve_<cell>", bundle = ":bundle", executor = "measure.provider:timed",
                 params = {"arm": "entmax_solve"}, cells = ["@fsla_cells//:<cell>"])
    device_session(name = "session_entmax", entries = [":entmax_solve_<cell>"], needs = ["sm_90a", "gpu_exclusive"],
                   clock = ":clock", venv = VENV)
    device_session(name = "pooled_entmax", entries = [...], needs = [...], processes_per_bundle = 2, venv = VENV)
    device_session(name = "memory", entries = [...], needs = [...], memory = True, venv = VENV)
    diff_side(name = "side_oracle", bundle = ":side_bundle", executor = "tests.oracle.sides:oracle", cells = [...])
    diff_verdict(name = "diff_oracle", left = "@candidate//:side_oracle", right = "@reference//:side_oracle",
                 strategy = "bit-identical", venv = VENV)
    diff_test(name = "diff_oracle_test", verdict = ":diff_oracle", venv = VENV)
    instrument(name = "oracle_tier", tool = "oracle_tier.py", data = [...], needs = ["sm_90a"], venv = VENV)
    results_store(name = "store_oracle_tier", src = ":oracle_tier", workspace = "fsla", venv = VENV, python = ...)

An instrument is a tool run over the files it reads, laid out as a tree (`fsla_devtools.instrument`): its JSON, or
`{"refused": WHY}` when it cannot run, which stops nothing else. It is an action, its JSON a build
output; on the device a device action, routed by its `needs` as a device test is (device.bzl), its output keyed on the
platform it ran on; a store target records either through the store step (store.bzl). A diff verdict is
an instrument whose tool produces both sides, each on its own bundle's interpreter, and compares them: the sides'
tensors never leave that run; over a side on the device it is a device action (`needs`), routed as a device test is. A store target's record keys each output file by its source, its name and the content digest of every
input it depends on, stamps the workspace's commit into its provenance (`fsla_devtools.record` writes each output as a
sample directory), and its store step asks the store whether it already holds the outcome before it writes anything.

Everything a session needs is a build output: each cell's description (its record and the digest of the code that draws
it, never its tensors), each entry's description (written here, nothing imported) and its BUNDLE -- the runfiles (the
code it imports, its library, the files laid out where that code reads them) and `<bundle>.bundle.json` (the
workspace's stamped commit, the bundle's content digest, its environment) -- and the session's manifest. An entry of
another commit is the same description over a bundle that commit's own workspace built, which the `bundle` tag reads
from the bundle cache into a repository (`exported_entry`, on an environment composed here from the bundle's lock), so
two commits are entries of ONE session. The interleaving itself, the locks and the
store are the session program's (`fsla_devtools.timing.session`), which the run target's launcher starts on the
environment's interpreter; nothing is timed by an action and nothing outlives the run.

An entry is an executor (`module:function`) that, called with a cell's data and the entry's `params` in a worker running
on the bundle's interpreter with the bundle's runfiles as its whole import path, returns a `fsla_devtools.timing.Timed`:
set up, call, reset. A second form of an entry -- the same call captured once and replayed -- is another executor over
the same bundle and cells, declared as its own target, so its label (the member's owner in the record) is never its eager
twin's.
"""

load("//bazel/private/python:interpreter.bzl", "python_inputs")
load(":cell.bzl", "CellInfo")
load(":common.bzl", "STAMP", "VENV_ATTR", "environment", "label_owner", "rlocation")

TimingBundleInfo = provider(
    doc = "A bundle: the runfiles a tree's entries run in and its manifest.",
    fields = {
        "root": "the bundle's root, the runfiles directory of the workspace that built it",
        "manifest": "its `bundle.json`",
        "venv": "the environment its workers run on: its mark's runfiles path (`<root>/pyvenv.cfg`), whose directory is the environment",
        "binds": "the modules a worker must load from inside it",
        "runfiles": "its files, its manifest among them",
    },
)

TimingEntryInfo = provider(
    doc = "A timing entry, a clock reader or a diff side: its description and the runfiles of its bundle.",
    fields = {
        "owner": "the entry's label, the owner of its members in a session's record",
        "kind": "`timed`; `clock`, the in-kernel clock read that proves a session's lock; `side`, a diff side",
        "device": "a side on the device",
        "description": "the entry's JSON description",
        "runfiles": "everything a worker for the entry reads: its bundle, its bundle manifest, its cells' descriptions",
    },
)

#: THE BUNDLE MANIFEST'S ACTION: the workspace's stamp, the bundle's CONTENT DIGEST (every file by its path in the bundle)
#: and its ENVIRONMENT (the environment's key, its `environment.key`)
_BUNDLE = STAMP + """\
ap = argparse.ArgumentParser(fromfile_prefix_chars="@")
ap.add_argument("--status", type=pathlib.Path)
ap.add_argument("--environment", type=pathlib.Path)
ap.add_argument("--out", type=pathlib.Path)
ap.add_argument("--file", nargs=2, action="append", default=[])
a = ap.parse_args()
a.out.write_text(json.dumps({"stamp": stamp(a.status), "digest": digest(a.file), "files": len(a.file),
                             "environment": a.environment.read_text().strip()}, indent=1, sort_keys=True) + "\\n")
"""

def _timing_bundle_impl(ctx):
    laid_out = {}
    for target, path in ctx.attr.layout.items():
        found = target[DefaultInfo].files.to_list()
        if len(found) != 1:
            fail("%s: %s names %d files, not one" % (ctx.label, target.label, len(found)))
        laid_out[path] = found[0]
    runfiles = ctx.runfiles(files = ctx.files.data, symlinks = laid_out).merge_all(
        [d[DefaultInfo].default_runfiles for d in ctx.attr.data],
    )
    root = ctx.label.workspace_name or ctx.workspace_name
    env = environment(ctx)
    keys = [env.key]

    #: THE BUNDLE'S MANIFEST: the workspace's stamp (a failed status command fails the build) and the content digest
    manifest = ctx.actions.declare_file(ctx.label.name + ".bundle.json")
    files = ctx.actions.args()
    files.use_param_file("@%s", use_always = True)
    files.set_param_file_format("multiline")
    for f in runfiles.files.to_list():
        files.add_all(["--file", rlocation(ctx, f).removeprefix(root + "/"), f])
    for path, f in laid_out.items():
        files.add_all(["--file", path, f])
    args = ctx.actions.args()
    args.add_all(["-I", "-c", _BUNDLE])
    args.add("--status", ctx.info_file)
    args.add("--environment", keys[0])
    args.add("--out", manifest)
    ctx.actions.run(
        executable = ctx.file.python,
        arguments = [args, files],
        inputs = python_inputs(ctx.attr.python, [ctx.info_file] + keys + laid_out.values(), transitive = [runfiles.files]),
        outputs = [manifest],
        mnemonic = "TimingBundle",
        progress_message = "Stamping and digesting %{label}'s bundle",
    )
    return [
        DefaultInfo(files = depset([manifest])),
        TimingBundleInfo(root = root, manifest = manifest, venv = env.mark, binds = ctx.attr.binds,
                         runfiles = runfiles.merge_all([ctx.runfiles(files = [manifest]), env.runfiles])),
    ]

timing_bundle = rule(
    implementation = _timing_bundle_impl,
    attrs = {
        "data": attr.label_list(allow_files = True, doc = "the code the executors import and what they read"),
        "layout": attr.label_keyed_string_dict(allow_files = True, doc = "a file laid out at a path of the bundle, where " +
                                                                         "its code reads it"),
        "binds": attr.string_list(doc = "modules a worker must load from inside the bundle, each checked after set-up"),
        "venv": VENV_ATTR,
        "python": attr.label(mandatory = True, allow_single_file = True, cfg = "exec", doc = "the environment's base " +
                                                                                             "interpreter, for the manifest"),
    },
    doc = "A BUNDLE: the code a tree's entries and sides run, laid out as runfiles, with its manifest (`bundle.json`: " +
          "the stamped commit, the content digest, the environment), digested once for every entry over it.",
)

def _description(owner, kind, device, executor, params, binds, cells, root, manifest, venv, source = None):
    blob = {
        "owner": owner,
        "kind": kind,
        "executor": executor,
        "params": params,
        "binds": binds,
        "cells": cells,
        "bundle": {"root": root, "manifest": manifest, "venv": venv},
    }
    if kind == "side":
        blob["device"] = device
    if source != None:
        blob["source"] = source
    return json.encode_indent(blob) + "\n"

def _timing_entry_impl(ctx):
    kind = ctx.attr.kind
    if (kind == "clock") == bool(ctx.attr.cells):
        fail("%s: a timed entry or a side takes cells and a clock reader none" % ctx.label)
    if ctx.attr.device and kind != "side":
        fail("%s: only a diff side runs on the device as a side; a timed entry always does" % ctx.label)
    bundle = ctx.attr.bundle[TimingBundleInfo]
    cells = [c[CellInfo].description for c in ctx.attr.cells]
    description = ctx.actions.declare_file(ctx.label.name + ".entry.json")
    ctx.actions.write(description, _description(
        label_owner(ctx.label),
        kind,
        ctx.attr.device,
        ctx.attr.executor,
        json.decode(ctx.attr.params),
        bundle.binds,
        [rlocation(ctx, c) for c in cells],
        bundle.root,
        rlocation(ctx, bundle.manifest),
        bundle.venv,
    ))
    runfiles = bundle.runfiles.merge(ctx.runfiles(files = [description] + cells))
    return [
        DefaultInfo(files = depset([description, bundle.manifest]), runfiles = runfiles),
        TimingEntryInfo(owner = label_owner(ctx.label), kind = kind, device = ctx.attr.device, description = description,
                        runfiles = runfiles),
    ]

_timing_entry = rule(
    implementation = _timing_entry_impl,
    attrs = {
        "bundle": attr.label(mandatory = True, providers = [TimingBundleInfo], doc = "the bundle it runs in"),
        "executor": attr.string(mandatory = True, doc = "`module:function`: called with a cell's data and `params` in the " +
                                                        "entry's worker, it returns a `Timed` (a clock reader: the GHz; " +
                                                        "a side: its named tensors)"),
        "params": attr.string(default = "{}", doc = "the executor's parameters, as JSON"),
        "kind": attr.string(default = "timed", values = ["timed", "clock", "side"]),
        "device": attr.bool(doc = "a side that runs on the device, so its verdict runs in the run or test phase"),
        "cells": attr.label_list(providers = [CellInfo], doc = "the cells it runs on, a session member each"),
    },
    doc = "One callable on cells in a bundle: a timed entry, the clock reader, or a diff side; its description.",
)

def timing_entry(name, params = {}, **kwargs):
    """A timing entry (`kind = "clock"`: the clock reader); `params` a dict, written as JSON."""
    _timing_entry(name = name, params = json.encode(params), **kwargs)

def diff_side(name, params = {}, **kwargs):
    """A DIFF SIDE: an executor over cells in a bundle, returning `{name: tensor}` a cell; `device` for a side on the
    device. A `diff_verdict` compares two."""
    _timing_entry(name = name, params = json.encode(params), kind = "side", **kwargs)

def _exported_entry_impl(ctx):
    here = ctx.label.workspace_name + "/"
    env = environment(ctx)
    description = ctx.actions.declare_file(ctx.label.name + ".entry.json")
    ctx.actions.write(description, _description(
        label_owner(ctx.label),
        ctx.attr.kind,
        ctx.attr.device,
        ctx.attr.executor,
        json.decode(ctx.attr.params),
        ctx.attr.binds,
        [here + c for c in ctx.attr.cells],
        here + ctx.attr.root,
        here + ctx.attr.manifest,
        env.mark,
        source = ctx.attr.source,
    ))
    runfiles = ctx.runfiles(files = [description], transitive_files = depset(ctx.files.tree)).merge(env.runfiles)
    return [
        DefaultInfo(files = depset([description]), runfiles = runfiles),
        TimingEntryInfo(owner = label_owner(ctx.label), kind = ctx.attr.kind, device = ctx.attr.device,
                        description = description, runfiles = runfiles),
    ]

exported_entry = rule(
    implementation = _exported_entry_impl,
    attrs = {
        "source": attr.string(mandatory = True, doc = "the entry's label in the workspace that built it"),
        "kind": attr.string(mandatory = True, values = ["timed", "clock", "side"]),
        "device": attr.bool(),
        "executor": attr.string(mandatory = True),
        "params": attr.string(default = "{}", doc = "the executor's parameters, as JSON"),
        "binds": attr.string_list(),
        "cells": attr.string_list(doc = "its cells' descriptions, by their paths in this repository"),
        "root": attr.string(mandatory = True, doc = "the bundle's root, by its path in this repository"),
        "manifest": attr.string(mandatory = True, doc = "the bundle's manifest, by its path in this repository"),
        #: the bundle's environment: the one this workspace composes from the bundle's lock and source packages (the
        #: `bundle` tag's `environment`), its runfiles the entry's
        "venv": VENV_ATTR,
        "tree": attr.label(mandatory = True, allow_files = True, doc = "the bundle's files, as the workspace built them"),
    },
    doc = "A timing entry, clock reader or side BUILT IN ANOTHER WORKSPACE, by its own commit's pins (the environment " +
          "extension's `bundle` tag generates these): its description, its paths in this repository's runfiles, on the " +
          "environment composed here from the bundle's lock.",
)
