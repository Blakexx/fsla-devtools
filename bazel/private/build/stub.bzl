"""A WORKSPACE'S FRONT DOOR STUB is this module's, byte for byte (`stub_test`).
"""

load("@bazel_skylib//lib:shell.bzl", "shell")

_STUB_TEST = """\
#!/bin/bash
# a workspace's bazel/bazel is a copy of the stub of the fsla-devtools commit it pins (fsla_devtools' stub_test); the
# hermetic sandbox has no cmp or diff (the shell layer is coreutils), so both files are read whole by cat, a trailing
# newline kept by the `x`
set -euo pipefail
own="$(cat {own}; echo x)"
canonical="$(cat {canonical}; echo x)"
if [ "$own" != "$canonical" ]; then
    echo "{label}: the workspace's front door stub ({stub}, ${{#own}} characters) differs from the one in the fsla-devtools commit its MODULE.bazel pins (${{#canonical}}) -- copy it: cp <fsla-devtools checkout>/bazel/bazel {stub} (the stub is every repository's one file; change it in fsla-devtools, then move each pin)" >&2
    exit 1
fi
"""

def _stub_test_impl(ctx):
    script = ctx.actions.declare_file(ctx.label.name + ".sh")
    ctx.actions.write(script, _STUB_TEST.format(
        own = shell.quote(ctx.file.stub.short_path),
        canonical = shell.quote(ctx.file.canonical.short_path),
        stub = ctx.file.stub.short_path,
        label = ctx.label,
    ), is_executable = True)
    return [DefaultInfo(executable = script, runfiles = ctx.runfiles(files = [ctx.file.stub, ctx.file.canonical]))]

stub_test = rule(
    implementation = _stub_test_impl,
    test = True,
    attrs = {
        "stub": attr.label(mandatory = True, allow_single_file = True, doc = "the workspace's own `bazel/bazel`"),
        "canonical": attr.label(default = Label("//bazel:bazel"), allow_single_file = True,
                                doc = "the stub of the pinned fsla-devtools commit: its `bazel/bazel`"),
    },
    doc = "A workspace's front door stub is byte-identical to the pinned fsla-devtools' `bazel/bazel`. Each repository keeps its own copy.",
)
