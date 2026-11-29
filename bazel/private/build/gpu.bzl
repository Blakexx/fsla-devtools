"""THE GPU ROUTING VOCABULARY (`//platforms`): what a device test may need, the backend that turns the execution platform it
resolves into how its action runs, and the needs as the test exec group's constraints. A test declares what it needs
(`needs = ["sm_90a"]`), never where: the machine's execution platforms (the front door's `@host_platforms`,
`fsla_devtools.graph.platforms`) say what each offers, and Bazel resolves the first that satisfies. Docs:
README.md#gpu-routing.
"""

#: THE BACKEND TOOLCHAIN TYPE, resolved in a device test's `test` exec group: the toolchain of the platform's
#: `gpu_backend` value gives the test action its execution requirements
BACKEND = Label("//platforms:backend")

#: EVERY NEED a test may declare, each a constraint value of `//platforms`: an architecture, or a capability granted
NEEDS = {
    "sm_86": Label("//platforms:sm_86"),
    "sm_90a": Label("//platforms:sm_90a"),
    "sm_100a": Label("//platforms:sm_100a"),
    "gpu_counters": Label("//platforms:gpu_counters"),
    "gpu_clock_lock": Label("//platforms:gpu_clock_lock"),
    "gpu_exclusive": Label("//platforms:gpu_exclusive"),
}

def needs_constraints(name, needs):
    """The test exec group's constraints for `needs` (`exec_group_compatible_with`'s `test` entry); a word that is no need
    is refused."""
    unknown = [n for n in needs if n not in NEEDS]
    if unknown:
        fail("%s: %s is no need; a need is one of %s (@fsla_devtools//platforms)" % (name, unknown, sorted(NEEDS)))
    archs = [n for n in needs if n.startswith("sm_")]
    if len(archs) > 1:
        fail("%s needs %s: one architecture a target (a tier wanted on two is two targets)" % (name, archs))
    return [NEEDS[n] for n in needs]

def backend_requirements(ctx):
    """The device test's execution requirements, its resolved platform's backend's; a platform that only reports that
    nothing matched (the front door's last `unmatched` ones) fails the analysis naming the needs."""
    backend = ctx.exec_groups["test"].toolchains[BACKEND]
    if backend.unmatched:
        label = "//%s:%s" % (ctx.label.package, ctx.label.name) if not ctx.label.repo_name else str(ctx.label)
        fail("%s needs %s: no execution platform of this machine provides %s. %s" % (
            label, ", ".join(ctx.attr.needs), "them" if len(ctx.attr.needs) > 1 else "it", backend.unmatched))
    return backend.requirements

def _gpu_backend_impl(ctx):
    return [platform_common.ToolchainInfo(requirements = ctx.attr.requirements, unmatched = ctx.attr.unmatched)]

gpu_backend = rule(
    implementation = _gpu_backend_impl,
    doc = "A backend kind's toolchain: the execution requirements a device test resolved onto its platform runs with.",
    attrs = {
        "requirements": attr.string_dict(doc = "the test action's execution requirements (`testing.ExecutionInfo`)"),
        "unmatched": attr.string(doc = "set on the platform that only reports a miss: the machine's platforms, for the " +
                                       "failure; a test resolved onto it fails"),
    },
)
