"""A WORKSPACE'S BAZEL RELEASE is the one the shared pins are tested with (`bazel_version_test`).
"""

load("@bazel_skylib//lib:shell.bzl", "shell")

_BAZEL_VERSION_TEST = """\
#!/bin/bash
# a workspace's .bazelversion is the Bazel release the shared pins are tested with (fsla_devtools' bazel_version_test)
set -euo pipefail
own="$(cat {own})"
tested="$(cat {tested})"
if [ "$own" != "$tested" ]; then
    echo "{label}: .bazelversion names Bazel $own; the shared pins (fsla-devtools' pins/) are tested with Bazel $tested -- set .bazelversion to $tested (and .bazeliskrc's digest to its release's), or move the pins' tested release first" >&2
    exit 1
fi
"""

def _bazel_version_test_impl(ctx):
    script = ctx.actions.declare_file(ctx.label.name + ".sh")
    ctx.actions.write(script, _BAZEL_VERSION_TEST.format(
        own = shell.quote(ctx.file.version.short_path),
        tested = shell.quote(ctx.file.tested.short_path),
        label = ctx.label,
    ), is_executable = True)
    return [DefaultInfo(executable = script, runfiles = ctx.runfiles(files = [ctx.file.version, ctx.file.tested]))]

bazel_version_test = rule(
    implementation = _bazel_version_test_impl,
    test = True,
    attrs = {
        "version": attr.label(mandatory = True, allow_single_file = True, doc = "the workspace's own .bazelversion"),
        "tested": attr.label(default = Label("//pins:bazel_version"), allow_single_file = True,
                             doc = "the Bazel release the shared pins are tested with: fsla-devtools' `pins/bazel_version`"),
    },
    doc = "A workspace's .bazelversion equals the Bazel release the shared pins are tested with. Each repository keeps its own file.",
)
