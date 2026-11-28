"""THE `cells` TAG'S REPOSITORY: every central cell's description as a target and every cell's fields as Starlark,
generated from this module's registry on a pinned standard-library interpreter.
"""

load("//bazel/private/repo:common.bzl", "INTERPRETER_ATTR")

_CELLS_BUILD = """\
\"\"\"GENERATED from fsla_devtools' central cell registry (`fsla_devtools.cells.descriptions`): one target a cell, its
description.\"\"\"

load("{rules}", "cell")

package(default_visibility = ["//visibility:public"])
"""

_CELLS_BZL = """\
\"\"\"GENERATED from fsla-devtools' central cell registry (`fsla_devtools.cells.facts`): every cell's fields in the one form,
by name, so a workspace's macros select cells by their facts and never by a name's spelling.\"\"\"

"""

def _cells_impl(rctx):
    root = rctx.path(rctx.attr._devtools).dirname
    #: re-read when the registry or its drawing code moves: the draw digest is over the whole package
    rctx.watch_tree(root.get_child("fsla_devtools").get_child("cells"))
    found = rctx.execute([str(rctx.path(rctx.attr.python)), "-B", "-S", "-c", "import json, sys\nsys.path.insert(0, sys.argv[1])\n" +
                          "from fsla_devtools.cells import descriptions, facts\n" +
                          "print(json.dumps({'descriptions': descriptions(), 'facts': repr(facts())}))", str(root)])
    if found.return_code != 0:
        fail("the central cell registry did not load:\n" + found.stderr)
    registry = json.decode(found.stdout)
    build = [_CELLS_BUILD.format(rules = str(Label("//bazel:defs.bzl")))]
    for name, description in registry["descriptions"].items():
        rctx.file(name + ".json", json.encode_indent(description) + "\n")
        build.append('cell(name = "%s", src = "%s.json")\n' % (name, name))
    rctx.file("BUILD.bazel", "\n".join(build))
    #: the fields as Python writes them, which Starlark reads: dicts, tuples, strings, numbers, None and booleans
    rctx.file("cells.bzl", _CELLS_BZL + "CELLS = " + registry["facts"] + "\n")

CELLS_ATTRS = {"python": INTERPRETER_ATTR}

cells_repo = repository_rule(
    implementation = _cells_impl,
    attrs = CELLS_ATTRS | {"_devtools": attr.label(default = "//:pyproject.toml")},
    doc = "Every central cell as a target (`@<name>//:<cell>`): its description, never its tensors; and every cell's " +
          "fields as Starlark (`@<name>//:cells.bzl`'s `CELLS`).",
)
