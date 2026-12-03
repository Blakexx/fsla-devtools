"""A DEVICE ACTION: a build action routed by its needs, as a device test is (docs/specs/router/gpu-routing.md#gpu-routing). A rule that runs work
on a GPU declares the `device` exec group (`DEVICE_EXEC_GROUPS`) and runs that work there (`ctx.actions.run(...,
exec_group = DEVICE)`) with its platform's backend's environment and dev config (`device_backend`); the macro that
declares the target hands it its needs as that group's constraints and its compatibility (`device_routing`), so a
machine none of whose platforms serves them refuses the target by name and a suite skips it. Each device target
states its timeout (`timeout_s`), which `device_routing` writes as the exec property `TIMEOUT` of its `device` group, so
the Command carries it to the router: placement is the router's, by the needs and the expected length (Blake,
2026-11-29), and a long chunk states its real one. (Bazel 9.3.1 drops a `timeout` key of a build action's
`execution_requirements` -- it is no tag Bazel keeps -- and sets REAPI's `Action.timeout` for a test alone.) The
action's output is an ordinary build output: cached and keyed on the platform it ran on (its Command carries the
platform's exec properties), read by an action after it, stored by a run target on this machine.

    load("@fsla_devtools//bazel:defs.bzl", "DEVICE", "DEVICE_EXEC_GROUPS", "device_backend", "device_routing")
    my_rule = rule(..., exec_groups = DEVICE_EXEC_GROUPS)
    def my_target(name, needs, timeout_s, **kwargs):
        my_rule(name = name, **(device_routing(name, needs, timeout_s) | kwargs))
"""

load("@rules_cc//cc:find_cc_toolchain.bzl", "find_cc_toolchain")
load("@rules_cc//cc/common:cc_info.bzl", "CcInfo")
load(":gpu.bzl", "BACKEND", "needs_compatibility", "needs_constraints")

#: the exec group a device action runs in
DEVICE = "device"

#: a rule's `exec_groups` for its device actions: the backend toolchain resolved on the group's platform
DEVICE_EXEC_GROUPS = {DEVICE: exec_group(toolchains = [BACKEND])}

#: THE STATED TIMEOUT, seconds: a device action's exec property, which the router reads and no platform carries
#: (`fsla_devtools.graph.router.TIMEOUT`, which its schedulers take as an ignored property)
TIMEOUT = "action_timeout_s"

#: THE STATED CLOCK LEVEL, MHz, of a device action that locks the clock (`gpu_clock_lock`): its `device` group's exec
#: property, which its worker's entrypoint locks the card's clock at (fsla_devtools.graph.router.CLOCK_MHZ); none, the
#: card's default level
CLOCK_MHZ = "gpu_clock_mhz"

#: A DEVICE ACTION'S AFFINITY KEY (Blake, 2026-12-03: actions may declare a box affinity): its `device` group's exec property,
#: which the router's placer reads (`fsla_devtools.graph.router.AFFINITY`): every action stating the same key runs on one
#: box, and a box lost invalidates the whole group. It is part of the action's cache key, so an unchanged group on
#: the same box still hits its cache
AFFINITY = "box_affinity"

#: A STEP'S MEMORY NEED (Blake, 2026-12-02: actions declare a memory need that the router places on and the worker
#: enforces): BuildBuddy's own exec property, `<n>MB` (fsla_devtools.needs.MEMORY), which the router's placer counts
#: against a desk worker's part of the machine's memory budget and the worker's entrypoint holds; a step stating none
#: holds its worker's slot's share
MEMORY = "EstimatedMemory"

def memory_property(name, memory_gb):
    """The value of a step's `MEMORY` from its `memory_gb` (GiB, a number above 0): whole MB; refused otherwise."""
    if type(memory_gb) not in ("int", "float") or memory_gb <= 0:
        fail("%s: `memory_gb` is the step's memory need, GiB above 0, got %r" % (name, memory_gb))
    return "%dMB" % int(memory_gb * 1024)

#: A DEVICE ACTION'S HOME: a build action is given none (a test has its own, its `TEST_TMPDIR`), and a program on the
#: device that reads the machine config expands `~` in its defaults; so every device action gets this one, inside the
#: action's private /tmp (the hermetic sandbox's, an executor's container's), the same on every machine
DEVICE_HOME = "/tmp/fsla-home"

def device_routing(name, needs, timeout_s, clock_mhz = None, memory_gb = None, affinity = None):
    """A device target's routing attributes: its needs as the `device` group's constraints, its compatibility (a
    machine that serves none of its need set refuses it), its stated timeout, seconds, as the group's exec property
    `TIMEOUT`, under `gpu_clock_lock` its stated clock level (`clock_mhz`, `CLOCK_MHZ`; none: the card's
    default), its memory need (`memory_gb`, `MEMORY`; none: its worker's slot's share) and its affinity key (`affinity`,
    `AFFINITY`: a non-empty string; every device action with the same key runs on one box). A word that is no need is
    refused, and a level without the clock lock."""
    if not needs:
        fail("%s: a device action declares its needs (`needs = [\"sm_90a\"]`, gpu.bzl's `NEEDS`)" % name)
    if type(timeout_s) != "int" or timeout_s < 1:
        fail("%s: a device action states its timeout, seconds (`timeout_s`), got %r" % (name, timeout_s))
    properties = {"%s.%s" % (DEVICE, TIMEOUT): str(timeout_s)}
    if clock_mhz != None:
        if "gpu_clock_lock" not in needs:
            fail("%s: a clock level (`clock_mhz`) is the clock lock's: add `gpu_clock_lock` to its needs" % name)
        if type(clock_mhz) != "int" or clock_mhz < 100 or clock_mhz > 5000:
            fail("%s: `clock_mhz` is a whole MHz in [100, 5000], got %r" % (name, clock_mhz))
        properties["%s.%s" % (DEVICE, CLOCK_MHZ)] = str(clock_mhz)
    if memory_gb != None:
        properties["%s.%s" % (DEVICE, MEMORY)] = memory_property(name, memory_gb)
    if affinity != None:
        if type(affinity) != "string" or not affinity:
            fail("%s: `affinity` is a non-empty string (the key of the actions that share a box), got %r" % (name, affinity))
        properties["%s.%s" % (DEVICE, AFFINITY)] = affinity
    return {
        "exec_group_compatible_with": {DEVICE: needs_constraints(name, needs)},
        "target_compatible_with": needs_compatibility(needs),
        "exec_properties": properties,
    }

def device_backend(ctx):
    """How the device action runs on the platform its group resolved (its backend toolchain's, as a device test's):
    `env` (the backend's environment, `HOME` a private one, `DEVICE_HOME`, and `FSLA_DEV_CONFIG` the directory of the
    dev config the backend hands it),
    and `inputs` (that config); its worker holds what its needs name (fsla_devtools.graph.worker). A backend gives no
    execution requirement (no device work opts out of the sandbox or the executor), so an action names none; one that
    gives some is refused here."""
    info = ctx.exec_groups[DEVICE].toolchains[BACKEND]
    if info.requirements:
        fail("%s: its platform's backend gives the execution requirements %s, and a device action runs with none" % (
            ctx.label, sorted(info.requirements)))
    env = {"HOME": DEVICE_HOME} | dict(info.env)
    inputs = []
    if info.config:
        env["FSLA_DEV_CONFIG"] = info.config.dirname
        inputs.append(info.config)
    return struct(env = env, inputs = inputs)

def device_jit(ctx):
    """A DEVICE PROGRAM'S JIT COMPILER, for a target that names the interpreter's headers (`python_headers`: Triton
    compiles its driver's C when a kernel first runs, with the compiler it finds, against the interpreter's headers and
    the driver's libcuda): the graph's own C toolchain's compiler (`cc`, the `CC` it is handed), the directory of the
    pinned interpreter's `Python.h` (`include`, its `CPATH`: the environment's venv carries none) and every file of both
    (`files`, the target's inputs) -- never a compiler on the machine's `PATH` or a header of the machine's Python. One
    body for a device test (tier.bzl, by its runfiles path) and a device instrument (instrument.bzl, by its path in the
    action); None where the target names no headers. The rule declares `python_headers` and the C toolchain
    (`_cc_toolchain`, `use_cc_toolchain()`)."""
    if not ctx.attr.python_headers:
        return None
    cc = find_cc_toolchain(ctx)
    found = [f for f in cc.all_files.to_list() if f.path == cc.compiler_executable]
    if len(found) != 1:
        fail("%s: the C toolchain's compiler %s is not one of its files" % (ctx.label, cc.compiler_executable))
    headers = ctx.attr.python_headers[CcInfo].compilation_context.headers
    roots = {f.dirname: f for f in headers.to_list() if f.basename == "Python.h"}
    if len(roots) != 1:
        fail("%s: `python_headers` holds %d Python.h, not one" % (ctx.label, len(roots)))
    return struct(cc = found[0], include = roots.values()[0], files = [cc.all_files, headers])
