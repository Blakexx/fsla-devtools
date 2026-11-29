"""THE `declarations` TAG'S REPOSITORY: the declarations check (`fsla_devtools.mirror`), copied.
"""

def _declarations_impl(rctx):
    #: a copy, re-made when the tool changes (a label's read is watched): standard library only, so a workspace with no
    #: environment of this module's runs it on its own interpreter
    rctx.file("mirror.py", rctx.read(rctx.attr._tool))
    rctx.file("BUILD.bazel", 'exports_files(["mirror.py"], visibility = ["//visibility:public"])\n')

declarations_repo = repository_rule(
    implementation = _declarations_impl,
    attrs = {"_tool": attr.label(default = "//:fsla_devtools/mirror.py")},
    doc = "The declarations check (`@<name>//:mirror.py`, `fsla_devtools.mirror`), which a `declarations_test` runs.",
)
