"""THE SESSIONS OVER ENTRIES, each a DEVICE ACTION (`device_session`; Blake, 2026-11-29: no session runs by hand): an
interleaved timing session (each entry's calls spread over `processes_per_bundle` processes of its bundle and pooled)
or the entries' memory pass, built on the platform its needs route it to, its worker holding what the needs name, and
stored by the store step (store.bzl).
"""

load("@bazel_skylib//lib:shell.bzl", "shell")
load(":common.bzl", "VENV_ATTR", "WORKSPACE_ATTR", "environment", "label_owner", "rlocation")
load(":device.bzl", "DEVICE", "DEVICE_EXEC_GROUPS", "device_backend", "device_routing")
load(":store.bzl", "STORE_ATTRS", "STORE_EXEC_GROUPS", "store_action", "store_routing")
load(":timing.bzl", "TimingEntryInfo")

_SESSION = """\
#!/bin/bash
# a timing session's program (fsla_devtools' {rule}), on the environment's store venv, which writes the sample; each
# entry's worker runs on its bundle's interpreter, its bundle its whole import path
set -euo pipefail
runfiles="${{RUNFILES_DIR:-$(realpath -s "$0").runfiles}}"
venv="$(dirname "$runfiles/{venv}")"
exec "$venv/bin/python3" -P -m fsla_devtools.timing.session --runfiles "$runfiles" --manifest {manifest} "$@"
"""

def _session_target(ctx, manifest_fields, members, rule_name):
    manifest = ctx.actions.declare_file(ctx.label.name + ".session.json")
    ctx.actions.write(manifest, json.encode_indent(manifest_fields) + "\n")
    launcher = ctx.actions.declare_file(ctx.label.name + ".sh")
    env = environment(ctx)
    ctx.actions.write(launcher, _SESSION.format(rule = rule_name, venv = env.mark,
                                                manifest = shell.quote(rlocation(ctx, manifest))), is_executable = True)
    runfiles = ctx.runfiles(files = [manifest]).merge_all([env.runfiles] + [m[TimingEntryInfo].runfiles for m in members])
    return [DefaultInfo(executable = launcher, files = depset([manifest]), runfiles = runfiles)]

def _timed_only(ctx, entries):
    for entry in entries:
        if entry[TimingEntryInfo].kind != "timed":
            fail("%s: %s is a %s, not a timed entry" % (ctx.label, entry.label, entry[TimingEntryInfo].kind))
    seen = {}
    for entry in entries:
        owner = entry[TimingEntryInfo].owner
        if owner in seen:
            fail("%s: %s is named twice" % (ctx.label, owner))
        seen[owner] = True

def _session_program_impl(ctx):
    _timed_only(ctx, ctx.attr.entries)
    owner = label_owner(ctx.label)
    session = owner[:owner.rfind(":") + 1] + ctx.attr.stored_as
    label = "@%s//%s:%s" % (ctx.attr.workspace, ctx.label.package, ctx.attr.stored_as)
    if ctx.attr.memory:
        fields = {"session": session, "mode": "memory", "calls": ctx.attr.calls, "label": label,
                  "entries": [rlocation(ctx, e[TimingEntryInfo].description) for e in ctx.attr.entries]}
        return _session_target(ctx, fields, ctx.attr.entries, "device_session")
    if ctx.attr.processes_per_bundle < 1:
        fail("%s: processes_per_bundle is at least 1, got %d" % (session, ctx.attr.processes_per_bundle))
    if ctx.attr.clock and ctx.attr.clock[TimingEntryInfo].kind != "clock":
        fail("%s: %s is not a clock reader" % (session, ctx.attr.clock.label))
    return _session_target(ctx, {
        "session": session,
        "mode": "session",
        "claim": ctx.attr.claim,
        "rounds": ctx.attr.rounds,
        "first_round": ctx.attr.first_round,
        "reps": ctx.attr.reps,
        "warmup": ctx.attr.warmup,
        "processes_per_bundle": ctx.attr.processes_per_bundle,
        "trace": ctx.attr.trace,
        "label": label,
        "entries": [rlocation(ctx, e[TimingEntryInfo].description) for e in ctx.attr.entries],
        "clock": rlocation(ctx, ctx.attr.clock[TimingEntryInfo].description) if ctx.attr.clock else None,
    }, ctx.attr.entries + ([ctx.attr.clock] if ctx.attr.clock else []), "device_session")

#: THE SESSION PROGRAM a device session's action runs, over its entries: never a target of its own to `bazel run` (the
#: front door refuses it: no allowlist's `runs` names it), its manifest stored at the device session's label
_session_program = rule(
    implementation = _session_program_impl,
    executable = True,
    attrs = {
        "entries": attr.label_list(mandatory = True, providers = [TimingEntryInfo], doc = "the timed entries"),
        "clock": attr.label(providers = [TimingEntryInfo], doc = "the clock reader that proves a locked clock"),
        "rounds": attr.int(default = 8),
        "first_round": attr.int(doc = "the index in its session of the first round this action times (`actions` above one)"),
        "reps": attr.int(default = 11, doc = "odd, so a round's median is a sample"),
        "warmup": attr.int(default = 10, doc = "calls of each member discarded first; at least the program's floor"),
        "processes_per_bundle": attr.int(default = 1, doc = "the processes of each bundle an entry's calls are spread over"),
        "trace": attr.string_list(
            default = ["cuda"],
            doc = "what a timed call traces: nothing, the kernels, or the kernels and the host",
        ),
        "memory": attr.bool(),
        "calls": attr.int(default = 5),
        "claim": attr.string(),
        "stored_as": attr.string(mandatory = True, doc = "the device session's name: the label it is stored at"),
        "workspace": WORKSPACE_ATTR,
        "venv": VENV_ATTR,
    },
)

#: THE SESSION'S EPOCH (T394; `fsla_devtools.graph.epochs`): the front door gives a build the epochs of the sessions a lost
#: box refused as `--action_env` (this name), and an action of a split session reads its own session's epoch from the build's
#: configuration -- from 1 on, into its environment (`_ROUND_ENV`) -- so exactly that session's rounds get a new action key
#: and no cache serves the lost box's results. An epoch 0 session adds nothing: its keys are unchanged.
_EPOCHS_ENV = "FSLA_ROUND_EPOCHS"
_ROUND_ENV = "FSLA_ROUND_EPOCH"

def _epoch(ctx):
    """The epoch of the session `ctx.attr.affinity` names (0 where it has none)."""
    return json.decode(ctx.configuration.default_shell_env.get(_EPOCHS_ENV, "{}")).get(ctx.attr.affinity, 0)

def _run_session(ctx, measured, epoch = 0):
    """The session program on the device, writing `measured`: one device action."""
    own = device_backend(ctx)
    ctx.actions.run(
        executable = ctx.attr.session[DefaultInfo].files_to_run,
        arguments = ["--action", measured.path],
        inputs = own.inputs,
        outputs = [measured],
        exec_group = DEVICE,
        env = own.env | ({_ROUND_ENV: str(epoch)} if epoch else {}),
        mnemonic = "DeviceSession",
        progress_message = "Measuring %{label} on its platform",
    )

def _device_session_impl(ctx):
    measured = ctx.actions.declare_directory(ctx.label.name + ".measured")
    _run_session(ctx, measured)
    return [DefaultInfo(files = depset([store_action(ctx, [measured])]), runfiles = ctx.runfiles(files = [measured]))]

_device_session = rule(
    implementation = _device_session_impl,
    exec_groups = DEVICE_EXEC_GROUPS | STORE_EXEC_GROUPS,
    attrs = STORE_ATTRS | {
        "session": attr.label(mandatory = True, executable = True, cfg = config.exec(DEVICE),
                              doc = "the session program the action runs (`_session_program`)"),
        "venv": VENV_ATTR,
    },
)

def _device_action_impl(ctx):
    measured = ctx.actions.declare_directory(ctx.label.name + ".measured")
    _run_session(ctx, measured, _epoch(ctx))
    return [DefaultInfo(files = depset([measured]))]

#: ONE ACTION OF A SPLIT SESSION, a device action of its own (the session program on a manifest of `rounds / actions` rounds
#: from `first_round`): its output is the action's sample directory, cached on its own and declaring the session's affinity
#: key (one box for the session's actions)
_device_action = rule(
    implementation = _device_action_impl,
    exec_groups = DEVICE_EXEC_GROUPS,
    attrs = {
        "session": attr.label(mandatory = True, executable = True, cfg = config.exec(DEVICE),
                              doc = "the action's program (`_session_program` of its rounds)"),
        "affinity": attr.string(mandatory = True, doc = "the session's affinity key, whose epoch keys the round"),
        "venv": VENV_ATTR,
    },
)

def _session_rounds_impl(ctx):
    measured = ctx.actions.declare_directory(ctx.label.name + ".measured")
    env = environment(ctx)
    rounds = [d for r in ctx.attr.rounds for d in r[DefaultInfo].files.to_list()]
    args = ctx.actions.args()
    args.add_all(["-I", "-m", "fsla_devtools.timing.rounds", "--action", measured.path])
    args.add_all(rounds, expand_directories = False)
    ctx.actions.run(
        executable = env.tool,
        arguments = [args],
        inputs = depset(rounds + [env.key]),
        outputs = [measured],
        mnemonic = "SessionRounds",
        progress_message = "Assembling %{label}'s rounds",
    )
    return [DefaultInfo(files = depset([store_action(ctx, [measured])]), runfiles = ctx.runfiles(files = [measured]))]

#: THE SESSION OF ITS ACTIONS: their sample directories assembled into the session's one sample (`fsla_devtools.timing
#: .rounds`), which the store step stores at the session's label, once
_session_rounds = rule(
    implementation = _session_rounds_impl,
    exec_groups = STORE_EXEC_GROUPS,
    attrs = STORE_ATTRS | {
        "rounds": attr.label_list(mandatory = True, doc = "the session's actions (`_device_action`), in round order"),
        "venv": VENV_ATTR,
    },
)

def _session_show_impl(ctx):
    measured = ctx.file.measured
    shown = ctx.actions.declare_file(ctx.label.name + ".txt")
    env = environment(ctx)
    ctx.actions.run_shell(
        command = '"$1" -I -m fsla_devtools.timing.show "$2" | tee "$3"',
        arguments = [env.tool.executable.path, measured.path, shown.path],
        tools = [env.tool],
        inputs = [measured, env.key],
        outputs = [shown],
        mnemonic = "SessionShow",
        progress_message = "%{label}'s times",
    )
    return [DefaultInfo(files = depset([shown]))]

#: THE ITERATIVE RUN'S TIMES (`split_store`): the session action's sample directory printed by the build
#: (`fsla_devtools.timing.show`: each member's median, its rounds' spread, the clock and the box) and kept as `<name>.txt`;
#: nothing stored, so a tree with uncommitted changes is measured
_session_show = rule(
    implementation = _session_show_impl,
    attrs = {
        "measured": attr.label(mandatory = True, allow_single_file = True, doc = "the session action (`_device_action`)"),
        "venv": VENV_ATTR,
    },
)

def _session_store_impl(ctx):
    return [DefaultInfo(files = depset([store_action(ctx, [ctx.file.measured])]))]

#: THE ITERATIVE RUN STORED (`split_store`'s `<name>.store`): the same action's sample directory stored at the session's label
#: by the store step, which refuses a tree with uncommitted changes
_session_store = rule(
    implementation = _session_store_impl,
    exec_groups = STORE_EXEC_GROUPS,
    attrs = STORE_ATTRS | {
        "measured": attr.label(mandatory = True, allow_single_file = True, doc = "the session action (`_device_action`)"),
        "venv": VENV_ATTR,
    },
)

def device_session(name, entries, needs, venv, workspace = None, clock = None, claim = "", processes_per_bundle = 1,
                   memory = False, calls = 5, rounds = 8, reps = 11, warmup = 10, timeout_s = 1800, clock_mhz = None,
                   actions = 1, split_store = False, trace = ["cuda"], **kwargs):
    """A SESSION OR A MEMORY PASS over `entries`, always a DEVICE ACTION (Blake, 2026-11-29: no session
    runs by hand): `bazel build` measures it on the first platform its `needs` route it to (gpu.bzl's `NEEDS`; the
    measurements' rule: timing `[arch, "gpu_exclusive"]`, counters add `gpu_counters`, a locked clock `gpu_clock_lock`,
    at the card's default or `clock_mhz`), its worker holding what the needs name, and stores the sample at the
    session's own label through the store step (store.bzl), once; `timeout_s` its stated timeout (`device.bzl`'s
    `TIMEOUT`), each action's own.

    A session (`entries`, `clock` the reader that proves a locked clock, `rounds`, `reps`, `warmup`, `claim`: `locked`
    runs only on a locked clock, `processes_per_bundle` the processes of each bundle an entry's calls are spread over and
    pooled, its record holding each entry's pooled time and its spread across them -- the bench's 2 and more, its
    verdict refusing a difference under the spread). THE PRIMITIVE IS ONE ACTION OF `rounds` x `reps` (Blake, 2026-12-03:
    the number of setups is not tied to the statistics): one set of processes per bundle times every entry `rounds` times,
    interleaved, each rep a fresh seeded order, a ratio per round, on one box -- the setup (workers started, cells set up,
    warm-up) paid once. `actions = k` (default 1) SPLITS THE SESSION'S ROUNDS OVER k INDEPENDENT ACTIONS
    (`<name>.action<i>`, each `rounds / k` rounds, all the same `reps`; `k` divides `rounds`; a spot box lost under one
    long action loses all of it, Blake, 2026-12-02): each action's sample directory is cached on its own, every one declares the
    session's label as its affinity key (`device.bzl`'s `AFFINITY`: one box for the session's actions, a box lost
    restarts the session together, 2026-12-03), and the session's target assembles them
    (`fsla_devtools.timing.rounds`: what a record then means is that module's) into one session -- the pooled rounds'
    ratios the verdict's median and spread -- and stores it. k = 1 is the one action itself, its record the primitive's,
    with no assembly. Setups a session pays: k (k = 1, one; k = 2, two), whatever `rounds` is.
    Or a MEMORY PASS (`memory`: each member alone, the caching allocator's peak over `calls` and what
    it holds outside it), one action. `workspace` the repository's module name (`native.module_name()` by default): the
    first part of the stored label, `@<workspace>//<package>:<name>`. A machine that serves no platform for the needs,
    or mounts no store, refuses it by name; it is `manual`, so only a build naming it measures.

    `split_store` (one action, a timing session; Blake, 2026-12-05: the iterative run prints, the store is its own target):
    `bazel build :<name>` measures and PRINTS the times (`fsla_devtools.timing.show`), storing nothing, so a tree with
    uncommitted changes is measured; `bazel build :<name>.store` stores that same action's sample at the session's label,
    refusing uncommitted changes as every store does.

    `trace` (Blake, 2026-12-05): what each timed call traces (fsla_devtools/timing/stopwatch.py): `["cuda"]`, the
    kernels' windows, by default; `["cuda", "cpu"]` adds the host's operations' windows, at more host-time overhead;
    `[]` traces nothing, the end-to-end time alone with no tracing cost (no GPU time, no breakdown): what a comparison
    reports."""
    routing = device_routing(name, needs, timeout_s, clock_mhz)
    stored = store_routing(kwargs)
    compatible = routing["target_compatible_with"] + stored["target_compatible_with"]
    program = dict(clock = clock, claim = claim, processes_per_bundle = processes_per_bundle, memory = memory, trace = trace,
                   calls = calls, reps = reps, warmup = warmup, stored_as = name,
                   workspace = workspace or native.module_name(), venv = venv, tags = ["manual"])
    if actions < 1 or rounds < actions or rounds % actions:
        fail("%s: actions (%d) divides rounds (%d), each action at least one round" % (name, actions, rounds))
    if split_store:
        if memory or actions != 1:
            fail("%s: split_store is a timing session of one action" % name)
        key = "@%s//%s:%s" % (workspace or native.module_name(), native.package_name(), name)
        _session_program(name = name + ".program", entries = entries, rounds = rounds, **program)
        _device_action(name = name + ".measured", session = ":%s.program" % name, venv = venv, affinity = key,
                       tags = ["manual"], **device_routing(name, needs, timeout_s, clock_mhz, affinity = key))
        _session_show(name = name, measured = ":%s.measured" % name, venv = venv, tags = ["manual"],
                      target_compatible_with = routing["target_compatible_with"])
        _session_store(name = name + ".store", measured = ":%s.measured" % name, venv = venv, **(stored | {
            "target_compatible_with": compatible,
        }))
        return
    if memory or actions == 1:
        _session_program(name = name + ".program", entries = entries, rounds = rounds, **program)
        _device_session(name = name, session = ":%s.program" % name, venv = venv, **(routing | stored | {
            "target_compatible_with": compatible,
        }))
        return
    #: THE ACTIONS SHARE A BOX (Blake, 2026-12-03): every action declares the session's label as its affinity key, so the
    #: router places them on one box and, a box lost, restarts the session together on one new box
    key = "@%s//%s:%s" % (workspace or native.module_name(), native.package_name(), name)
    routing = device_routing(name, needs, timeout_s, clock_mhz, affinity = key)
    each = rounds // actions
    parts = []
    for i in range(actions):
        part = "%s.action%d" % (name, i)
        _session_program(name = part + ".program", entries = entries, rounds = each, first_round = i * each, **program)
        _device_action(name = part, session = ":%s.program" % part, venv = venv, affinity = key, tags = ["manual"], **routing)
        parts.append(":" + part)
    _session_rounds(name = name, rounds = parts, venv = venv, **stored)
