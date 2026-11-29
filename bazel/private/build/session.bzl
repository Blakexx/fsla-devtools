"""THE SESSIONS OVER ENTRIES that `bazel run` starts and stores: an interleaved timing session or its null gate
(`interleaved_timing`) and the entries' memory pass (`measure_memory`); and a session as a DEVICE ACTION
(`device_session`), built on the platform its needs route it to and stored by its run.
"""

load("@bazel_skylib//lib:shell.bzl", "shell")
load(":common.bzl", "VENV_ATTR", "WORKSPACE_ATTR", "environment", "label_owner", "rlocation", "store_label")
load(":device.bzl", "DEVICE", "DEVICE_EXEC_GROUPS", "device_backend", "device_routing")
load(":timing.bzl", "TimingEntryInfo")

_SESSION = """\
#!/bin/bash
# a timing session (fsla_devtools' {rule}): the session program on the environment's store venv, which carries the
# store; each entry's worker runs on its bundle's interpreter, its bundle its whole import path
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

def _interleaved_timing_impl(ctx):
    _timed_only(ctx, ctx.attr.entries)
    if ctx.attr.clock and ctx.attr.clock[TimingEntryInfo].kind != "clock":
        fail("%s: %s is not a clock reader" % (ctx.label, ctx.attr.clock.label))
    return _session_target(ctx, {
        "session": label_owner(ctx.label),
        "mode": "null" if ctx.attr.null_gate else "session",
        "claim": ctx.attr.claim,
        "rounds": ctx.attr.rounds,
        "reps": ctx.attr.reps,
        "warmup": ctx.attr.warmup,
        "label": store_label(ctx),
        "entries": [rlocation(ctx, e[TimingEntryInfo].description) for e in ctx.attr.entries],
        "clock": rlocation(ctx, ctx.attr.clock[TimingEntryInfo].description) if ctx.attr.clock else None,
    }, ctx.attr.entries + ([ctx.attr.clock] if ctx.attr.clock else []), "interleaved_timing")

interleaved_timing = rule(
    implementation = _interleaved_timing_impl,
    executable = True,
    attrs = {
        "entries": attr.label_list(mandatory = True, providers = [TimingEntryInfo], doc = "the timed entries"),
        "clock": attr.label(providers = [TimingEntryInfo], doc = "the clock reader that proves the host's lock"),
        "rounds": attr.int(default = 8),
        "reps": attr.int(default = 11, doc = "odd, so a round's median is a sample"),
        "warmup": attr.int(default = 10, doc = "calls of each member discarded first; at least the program's floor"),
        "null_gate": attr.bool(doc = "THE NULL GATE: each member set up twice, in two workers of its bundle, and the two " +
                                     "copies timed as one session, so a worker's bias is found where their per-rep " +
                                     "ratios put one outside their interquartile range"),
        "workspace": WORKSPACE_ATTR,
        "claim": attr.string(doc = "what the session claims of itself; `unlocked` admits a host with no clock lock"),
        "venv": VENV_ATTR,
    },
    doc = "An interleaved timing session over entries, or their null gate: `bazel run` measures and stores it " +
          "(`-- --no-store`, `--scratch DIR`, `--store-root DIR`).",
)

def _measure_memory_impl(ctx):
    _timed_only(ctx, ctx.attr.entries)
    return _session_target(ctx, {
        "session": label_owner(ctx.label),
        "mode": "memory",
        "calls": ctx.attr.calls,
        "label": store_label(ctx),
        "entries": [rlocation(ctx, e[TimingEntryInfo].description) for e in ctx.attr.entries],
    }, ctx.attr.entries, "measure_memory")

measure_memory = rule(
    implementation = _measure_memory_impl,
    executable = True,
    attrs = {
        "entries": attr.label_list(mandatory = True, providers = [TimingEntryInfo], doc = "the timed entries"),
        "calls": attr.int(default = 5, doc = "the calls each member's peak is read over"),
        "workspace": WORKSPACE_ATTR,
        "venv": VENV_ATTR,
    },
    doc = "A MEMORY PASS over entries: each member alone, the caching allocator's peak over its calls and what it holds " +
          "outside it; `bazel run` measures and stores it.",
)

_STORE_FROM = """\
#!/bin/bash
# a device session's store (fsla_devtools' device_session): the sample its action measured on its platform, stored here
set -euo pipefail
runfiles="${{RUNFILES_DIR:-$(realpath -s "$0").runfiles}}"
venv="$(dirname "$runfiles/{venv}")"
exec "$venv/bin/python3" -P -m fsla_devtools.timing.session --store-from "$runfiles/{measured}" "$@"
"""

def _device_session_impl(ctx):
    measured = ctx.actions.declare_directory(ctx.label.name + ".measured")
    own = device_backend(ctx)
    session = ctx.attr.session[DefaultInfo].files_to_run
    ctx.actions.run(
        executable = session,
        arguments = ["--action", measured.path],
        inputs = own.inputs,
        outputs = [measured],
        exec_group = DEVICE,
        env = own.env,
        mnemonic = "DeviceSession",
        progress_message = "Measuring %{label} on its platform",
    )
    launcher = ctx.actions.declare_file(ctx.label.name + ".sh")
    env = environment(ctx)
    ctx.actions.write(launcher, _STORE_FROM.format(venv = env.mark, measured = rlocation(ctx, measured)),
                      is_executable = True)
    return [DefaultInfo(executable = launcher, files = depset([measured]),
                        runfiles = ctx.runfiles(files = [measured]).merge(env.runfiles))]

_device_session = rule(
    implementation = _device_session_impl,
    executable = True,
    exec_groups = DEVICE_EXEC_GROUPS,
    attrs = {
        "session": attr.label(mandatory = True, executable = True, cfg = config.exec(DEVICE),
                              doc = "the session (`interleaved_timing`, `measure_memory`) the action runs"),
        "venv": VENV_ATTR,
    },
)

def device_session(name, session, needs, venv, timeout_s = 1800, **kwargs):
    """A SESSION AS A DEVICE ACTION: `bazel build` measures `session` on the first platform its `needs` route it to
    (gpu.bzl's `NEEDS`; the measurements' rule: timing `[arch, "gpu_exclusive"]`, counters add `gpu_counters`),
    only one that holds the device for it (an executor's); `bazel run` stores the sample at the session's own label,
    once; `timeout_s` its stated timeout (`device.bzl`'s `TIMEOUT`). A machine that serves no platform for the needs
    refuses it by name."""
    _device_session(name = name, session = session, venv = venv, **(device_routing(name, needs, timeout_s) | kwargs))
