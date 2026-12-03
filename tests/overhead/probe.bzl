"""THE OVERHEAD PROBE (T404): a device action that does no kernel work, over synthetic bundles of a real session's size
and file count (`make_bundle.py`), whose record (`probe.py`) splits its wall time on the box; with Bazel's execution
log and the router's placements it gives every phase of a GPU step's overhead (`phases.py`).

    bazel build //tests/overhead:probe --define=overhead_run=R --define=overhead_bundle=B --gpu_idle_hold=0 \
        --execution_log_json_file=LOG

`overhead_run` keys the probe's action alone (a new one runs; the same one is a cache hit), `overhead_bundle` seeds the
bundles' bytes (a new seed is a bundle the box's store lacks, as a new candidate is; the same seed one it holds).
"""

load("//bazel:defs.bzl", "DEVICE", "DEVICE_EXEC_GROUPS", "VENV_ATTR", "device_backend", "device_routing", "environment")

_RUN = """\
t0=$(date +%s.%N)
birth=$(stat -c %W . .. ../.. 2>/dev/null | tr '\\n' ' ' || true)
exec {python} -I {probe} --t0 "$t0" --birth "$birth" --bundle {bundle} --out {out} --workers {workers}
"""

def _bundle_impl(ctx):
    out = ctx.actions.declare_directory(ctx.label.name)
    env = environment(ctx)
    ctx.actions.run(
        executable = env.tool,
        arguments = ["-I", ctx.file.make.path, "--out", out.path, "--seed", ctx.var.get("overhead_bundle", "0"),
                     "--bundles", str(ctx.attr.bundles), "--files", str(ctx.attr.files), "--mb", ctx.attr.mb],
        inputs = [ctx.file.make],
        outputs = [out],
        mnemonic = "OverheadBundle",
        progress_message = "Drawing the overhead probe's bundles %{label}",
    )
    return [DefaultInfo(files = depset([out]))]

overhead_bundle = rule(
    implementation = _bundle_impl,
    attrs = {
        "make": attr.label(allow_single_file = True, mandatory = True),
        "bundles": attr.int(default = 2),
        "files": attr.int(default = 652),
        "mb": attr.string(default = "11.7"),
        "venv": VENV_ATTR,
    },
)

def _probe_impl(ctx):
    out = ctx.actions.declare_directory(ctx.label.name + ".measured")
    own = device_backend(ctx)
    env = environment(ctx)
    bundle = ctx.file.bundle
    ctx.actions.run_shell(
        command = _RUN.format(python = env.tool.executable.path, probe = ctx.file.probe.path, bundle = bundle.path,
                              out = out.path, workers = ctx.attr.workers),
        tools = [env.tool],
        inputs = own.inputs + [ctx.file.probe, bundle],
        outputs = [out],
        exec_group = DEVICE,
        env = own.env | {"FSLA_OVERHEAD_RUN": ctx.var.get("overhead_run", "0")},
        mnemonic = "OverheadProbe",
        progress_message = "Probing a GPU step's overhead %{label}",
    )
    return [DefaultInfo(files = depset([out]))]

_probe = rule(
    implementation = _probe_impl,
    exec_groups = DEVICE_EXEC_GROUPS,
    attrs = {
        "probe": attr.label(allow_single_file = True, mandatory = True),
        "bundle": attr.label(allow_single_file = True, mandatory = True),
        "workers": attr.int(default = 4, doc = "worker processes, each Python, torch, CUDA and one bundle: a session's 2 x 2"),
        "venv": VENV_ATTR,
    },
)

def overhead_probe(name, needs, timeout_s = 600, **kwargs):
    """The probe as a device action on the platform its `needs` route it to (`manual`: only a build naming it runs it)."""
    _probe(name = name, tags = ["manual"], **(device_routing(name, needs, timeout_s) | kwargs))
