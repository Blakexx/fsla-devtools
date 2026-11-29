"""THE `python` TAG'S REPOSITORY: a workspace's Python environment by label -- `:venv`, the environment composed in the
graph (`bazel/private/python/environment.bzl`'s `py_environment`) from the interpreter, the lock's wheel repositories (a
`pip.parse` hub, rules_python's) and the source packages; `:python`, the interpreter an action runs; and `flags.bzl`
naming the environment (`VENV`). It builds nothing and holds no link out of Bazel: the repository is a BUILD file.
"""

load("//bazel/private/repo:common.bzl", "build_text")

_PYTHON_BUILD = """\
package(default_visibility = ["//visibility:public"])
"""

#: THE INTERPRETER THE GRAPH'S ACTIONS RUN, every environment repository's whatever its BUILD file: rules_python's hermetic
#: CPython at the environment's version (the tag's `interpreter`, a download by digest), standard library only
#: (`bazel/private/python/interpreter.bzl`) -- its binary, and every file of it, declared, so an action that runs it has
#: them wherever it runs; an action takes them through `python_inputs`, a genrule through `:python_stdlib` in its tools
_INTERPRETER_BUILD = """
alias(name = "python_stdlib", actual = "@@{runtime}//:files", visibility = ["//visibility:public"])

interpreter(name = "python", binary = "@@{runtime}//:bin/python3", stdlib = ":python_stdlib", visibility = ["//visibility:public"])
"""

#: THE ENVIRONMENT BY LABEL (`VENV` in `flags.bzl` names it): the environment composed from the interpreter, every locked
#: wheel's library and the source packages, keyed by the lock
_VENV_BUILD = """
py_environment(
    name = "venv",
    python = ":python",
    lock = {lock},
    python_version = {version},
    deps = {deps},
    packages = {packages},
    root = {root},
    visibility = ["//visibility:public"],
)
"""

#: THE SHARED HUB: the name every FSLA workspace gives its own lock's `pip.parse` hub. rules_python keys a wheel's
#: repository on its definition, which names its hub (`dep_template`, `config_load`) and otherwise only the wheel (its
#: URL, digest, filename, requirement), and Bazel's repo contents cache shares a definition across every workspace on the
#: machine: so a wheel that fsla's, fsla-devtools' and the bench's locks each hold is extracted once under this name, and
#: once more for each hub of another name (a bundle's lock, another stack's: `own_hub`)
SHARED_HUB = "fsla_pypi"

def _hub(rctx):
    """The tag's hub by its own name, held to the shared name -- or, for an `own_hub`, apart from it."""
    named = rctx.attr.requirements.repo_name.split("+")[-1]
    if rctx.attr.own_hub and named == SHARED_HUB:
        fail("%s: an own_hub is named apart from the shared hub %s; name the pip.parse hub for its lock" % (rctx.original_name, SHARED_HUB))
    if not rctx.attr.own_hub and named != SHARED_HUB:
        fail(("%s: the workspace's own lock's hub is %s, not %s: name its pip.parse hub %s (hub_name), so its wheels are " +
              "the ones every FSLA workspace extracts; a hub of another lock (a bundle's, another stack's) is own_hub = True") %
             (rctx.original_name, named, SHARED_HUB, SHARED_HUB))
    return rctx.attr.requirements

def _requirements(rctx):
    """The hub's every locked library, by canonical label: `all_requirements` of its `requirements.bzl` names them by
    the hub's apparent name, which this repository does not see."""
    if rctx.attr.requirements == None:
        return []
    hub = _hub(rctx)
    text = rctx.read(hub)
    start = text.find("all_requirements = [")
    if start < 0:
        fail("%s names no all_requirements (a pip.parse hub's requirements.bzl)" % hub)
    listed = text[start:text.index("]", start)].split('"')[1::2]
    return ["@@%s//%s" % (hub.repo_name, label.partition("//")[2]) for label in listed]

#: fsla_devtools' source as a package of the repository: each file a link at its path, never a BUILD file (its directories
#: hold packages of this module's own graph, which a consumer does not load)
_DEVTOOLS_BUILD = """
filegroup(name = "devtools_package", srcs = glob(["fsla_devtools/**"]), visibility = ["//visibility:public"])
"""

def _link_devtools(rctx):
    """fsla_devtools from this module's own source -- the pinned commit's, or the machine's checkout overriding it --
    linked file by file into this repository and watched, so an edit there is the environment's."""
    source = rctx.path(Label("//:pyproject.toml")).dirname.get_child("fsla_devtools")
    rctx.watch_tree(source)
    pending = [(source, "fsla_devtools")]
    for _ in range(10000):
        if not pending:
            return
        directory, at = pending.pop()
        for entry in directory.readdir():
            if entry.basename in ("BUILD.bazel", "__pycache__"):
                continue
            if entry.is_dir:
                pending.append((entry, at + "/" + entry.basename))
            else:
                rctx.symlink(entry, at + "/" + entry.basename)
    fail("fsla_devtools' source is deeper than the walk")

def _python_impl(rctx):
    packages = [str(p) for p in rctx.attr.packages]
    devtools = ""
    if rctx.attr.devtools:
        _link_devtools(rctx)
        packages.insert(0, ":devtools_package")
        devtools = _DEVTOOLS_BUILD
    venv = _VENV_BUILD.format(
        lock = json.encode(str(rctx.attr.lock)),
        #: the interpreter's version, from its runtime repository's name (`python_3_11_x86_64-unknown-linux-gnu`)
        version = json.encode(".".join(rctx.attr.interpreter.repo_name.split("python_")[-1].split("_")[:2])),
        deps = json.encode(_requirements(rctx)),
        packages = json.encode(packages),
        root = json.encode(rctx.name.split("+")[-1] + ".venv"),
    )
    rctx.file("flags.bzl", "VENV = %s\n" % json.encode("@@%s//:venv" % rctx.name))
    rctx.file("BUILD.bazel", "load(%s, \"interpreter\")\n" % json.encode(str(Label("//bazel/private/python:interpreter.bzl"))) +
                             "load(%s, \"py_environment\")\n" % json.encode(str(Label("//bazel/private/python:environment.bzl"))) +
                             build_text(rctx, _PYTHON_BUILD) + _INTERPRETER_BUILD.format(runtime = rctx.attr.interpreter.repo_name) +
                             venv + devtools)
    return rctx.repo_metadata(reproducible = True)

PYTHON_ATTRS = {
    "lock": attr.label(mandatory = True, doc = "the hash-pinned lock (`uv pip compile --generate-hashes`) the hub reads"),
    "requirements": attr.label(doc = "the lock's `pip.parse` hub's `requirements.bzl` (`@<hub>//:requirements.bzl`): " +
                                     "every locked wheel's library; none for a lock that holds no package. The " +
                                     "workspace's own lock's hub is named `SHARED_HUB` (`@fsla_pypi`)"),
    "own_hub": attr.bool(doc = "the hub is another lock's, named apart from the shared hub (a bundle's lock, another " +
                               "stack's): its wheels are extracted under its own name"),
    "interpreter": attr.label(mandatory = True, doc = "the graph's actions' interpreter: rules_python's runtime repository " +
                                                      "at the environment's version, by any of its files " +
                                                      "(`@python_3_11_x86_64-unknown-linux-gnu//:python`)"),
    "devtools": attr.bool(default = True, doc = "fsla_devtools from this module's source"),
    "packages": attr.label_list(doc = "source packages pinned by commit (an `http_archive`'s filegroup of its package)"),
    "build": attr.string(doc = "the repository's BUILD file (the environment's interpreter alone by default)"),
    "build_file": attr.label(allow_single_file = True, doc = "or a file holding it"),
}

python_repo = repository_rule(
    implementation = _python_impl,
    attrs = PYTHON_ATTRS,
    doc = "A Python environment by label: the environment composed in the graph, its interpreter, `flags.bzl` naming it.",
)
