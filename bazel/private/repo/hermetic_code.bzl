"""THE `hermetic` TAG'S REPOSITORY: the hermetic check's and the layout lint's code, copied as the package it is, for a
workspace with no environment of this module's.
"""

#: THE HERMETIC CHECK'S CODE (`fsla_devtools.hermetic`, the machine-path pattern it reads, `results/store.py`, and the
#: shell layer's mount paths, `shell_layer.py`) and THE LAYOUT LINT'S (`fsla_devtools.starlark_layout`), copied as the
#: package they are: standard library only, so a workspace with no environment of this module's runs them on its own
#: interpreter (`hermetic_test`'s and `starlark_layout_test`'s `python`, `check`)
def _hermetic_impl(rctx):
    rctx.file("fsla_devtools/__init__.py", "")
    rctx.file("fsla_devtools/hermetic.py", rctx.read(rctx.attr._check))
    rctx.file("fsla_devtools/shell_layer.py", rctx.read(rctx.attr._shell_layer))
    rctx.file("fsla_devtools/starlark_layout.py", rctx.read(rctx.attr._layout))
    rctx.file("fsla_devtools/results/__init__.py", "")
    rctx.file("fsla_devtools/results/store.py", rctx.read(rctx.attr._store))
    rctx.file("BUILD.bazel", 'filegroup(name = "check", srcs = glob(["fsla_devtools/**/*.py"]), ' +
                             'visibility = ["//visibility:public"])\n')

hermetic_repo = repository_rule(
    implementation = _hermetic_impl,
    attrs = {
        "_check": attr.label(default = "//:fsla_devtools/hermetic.py"),
        "_store": attr.label(default = "//:fsla_devtools/results/store.py"),
        "_shell_layer": attr.label(default = "//:fsla_devtools/shell_layer.py"),
        "_layout": attr.label(default = "//:fsla_devtools/starlark_layout.py"),
    },
    doc = "The hermetic check's and the layout lint's code (`@<name>//:check`, `fsla_devtools.hermetic`, " +
          "`fsla_devtools.starlark_layout`), which a `hermetic_test` or a `starlark_layout_test` on a workspace's own " +
          "interpreter runs.",
)
