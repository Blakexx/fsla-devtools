"""THE STORE STEP: the one action that writes a result into the store (docs/specs/measurement/instruments.md#the-store-step). A measuring action --
a device session, a build output's record, a lab's run -- writes its result as a SAMPLE DIRECTORY, an ordinary output
(`fsla_devtools.results.store_step`'s `sample.json` beside the files it names); the store step reads those directories
and puts each at its label in the store's records, which the machine's sandbox mounts at `RECORDS` (the results mount,
`fsla_devtools.graph.platforms.results_mount`) and nothing else of the host. It runs in the `store` exec group
(`STORE_EXEC_GROUPS`), which needs the constraint only this machine's own platform carries while its records are mounted
(`//platforms:results_mounted`), so it resolves to this machine's sandbox and nowhere else -- never the remote executor,
never outside the sandbox (that platform's strategies are linux-sandbox's alone). It is kept from the disk and remote
caches (`no-cache`, `bazel/hermetic.json`'s `opt_outs`), and keyed on the store's identity (`STORE_ATTRS`: the records
mounted and their checkout's HEAD), so Bazel's local action cache, which `no-cache` does not reach, reruns it where the
machine points at another store or the store moved; the store itself says what it already holds. The macro declaring a store target passes `store_routing()`: its compatibility (a machine with no
store refuses it by `no_results_mount_here`, a suite skips it) and `manual`, so a pattern never writes into the store.

    load("@fsla_devtools//bazel:defs.bzl", "STORE_ATTRS", "STORE_EXEC_GROUPS", "store_action", "store_routing")
    my_rule = rule(..., attrs = STORE_ATTRS | {...}, exec_groups = STORE_EXEC_GROUPS)   # store_action(ctx, [sample_dir])
    def my_target(name, **kwargs):
        my_rule(name = name, **(store_routing(kwargs)))

`store_samples` is that rule over any targets' sample directories (a lab's run, once its measuring is a device action).
"""

load(":common.bzl", "VENV_ATTR", "environment")

#: the exec group the store step runs in
STORE = "store"

#: a rule's `exec_groups` for its store step: the platform whose sandbox mounts the store's records
STORE_EXEC_GROUPS = {STORE: exec_group(exec_compatible_with = [str(Label("//platforms:results_mounted"))])}

#: THE RESULTS MOUNT'S PATH in the sandbox, the same on every machine (fsla_devtools.graph.platforms.RESULTS_RECORDS)
RECORDS = "/var/tmp/fsla-results/records"

#: a rule's attributes for its store step: THE STORE'S IDENTITY (`//platforms:results_store`, the records mounted and
#: their checkout's HEAD, which the front door writes), an input of the step, so it runs again where the machine points at
#: another store or the store's checkout moved -- `no-cache` keeps it from the disk and remote caches, never from Bazel's
#: local action cache
STORE_ATTRS = {"_results_store": attr.label(default = Label("//platforms:results_store"), allow_files = True)}

def store_routing(kwargs = {}):
    """A store target's attributes: compatible while this machine's sandbox mounts the store (`//platforms:serves_results`,
    which the front door sets), else incompatible with `no_results_mount_here`; and `manual` beside `kwargs`' tags, so
    only a target named writes into the store. `kwargs`' other attributes are kept."""
    tags = kwargs.get("tags", [])
    return kwargs | {
        "target_compatible_with": select({
            Label("//platforms:serves_results"): [],
            "//conditions:default": [Label("//platforms:no_results_mount_here")],
        }),
        "tags": tags + ([] if "manual" in tags else ["manual"]),
    }

def store_action(ctx, samples, venv = None):
    """THE STORE STEP over `samples` (sample directories, or directories of them): `<name>.stored.json`, the receipt of
    what it stored, returned. Run on the environment (`venv`'s, else the rule's), in the `store` exec group, the store's
    identity an input (the rule's `STORE_ATTRS`)."""
    receipt = ctx.actions.declare_file(ctx.label.name + ".stored.json")
    env = environment(ctx, venv)
    args = ctx.actions.args()
    args.add_all(["-I", "-m", "fsla_devtools.results.store_step", "--records", RECORDS, "--receipt", receipt])
    args.add_all(samples, expand_directories = False)
    ctx.actions.run(
        #: the environment's interpreter, its launcher with its runfiles
        executable = env.tool,
        arguments = [args],
        inputs = depset(samples + [env.key] + ctx.files._results_store),
        outputs = [receipt],
        exec_group = STORE,
        execution_requirements = {"no-cache": "1"},
        mnemonic = "ResultsStore",
        progress_message = "Storing %{label}'s samples",
    )
    return receipt

def _store_samples_impl(ctx):
    samples = [f for t in ctx.attr.samples for f in t[DefaultInfo].files.to_list()]
    if not samples:
        fail("%s: `samples` builds no sample directory" % ctx.label)
    return [DefaultInfo(files = depset([store_action(ctx, samples)]))]

_store_samples = rule(
    implementation = _store_samples_impl,
    exec_groups = STORE_EXEC_GROUPS,
    attrs = STORE_ATTRS | {
        "samples": attr.label_list(mandatory = True, doc = "the targets whose files are sample directories (or " +
                                                           "directories of them): a measuring action's outputs"),
        "venv": VENV_ATTR,
    },
)

def store_samples(name, samples, venv, **kwargs):
    """THE STORE STEP over `samples`' sample directories: `bazel build` stores each at its own label, once (a sample
    the store holds stores nothing). Routed to this machine's sandbox, whose results mount it alone writes."""
    _store_samples(name = name, samples = samples, venv = venv, **store_routing(kwargs))
