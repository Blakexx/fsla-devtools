"""THE `docrefs` TAG'S REPOSITORY: the doc references' tool (`fsla_devtools.docrefs`), copied.
"""

def _docrefs_impl(rctx):
    #: a copy, re-made when the tool changes (a label's read is watched): a workspace's build cannot name a file of this
    #: module's own packages, whose BUILD files load the graph this module has only as the root
    rctx.file("docrefs.py", rctx.read(rctx.attr._tool))
    rctx.file("BUILD.bazel", 'exports_files(["docrefs.py"], visibility = ["//visibility:public"])\n')

docrefs_repo = repository_rule(
    implementation = _docrefs_impl,
    attrs = {"_tool": attr.label(default = "//:fsla_devtools/docrefs.py")},
    doc = "The doc references' tool (`@<name>//:docrefs.py`, `fsla_devtools.docrefs`), which a `docrefs_test` runs.",
)
