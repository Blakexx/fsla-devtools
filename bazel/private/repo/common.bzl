"""THE REPOSITORY RULES' ONE SHARED HELPER (bazel/private/repo/): the store's root, a repository's BUILD text and a tag's
name attribute. Every repository rule's file loads this and nothing else of this module, so an edit to one rule re-keys
that rule's repositories alone (Bazel keys a fetched repository on its rule's file and everything that file loads).
"""

#: REPRODUCIBLE REPOSITORIES (`repo_metadata(reproducible = True)`): a repository whose content is fixed by its attributes
#: and the files it reads -- a release by its digest (`pinned`, `cuda_toolkit`), a commit's archive by its digest
#: (`data`), an environment by its lock's key
#: (`python`: the store's venv is the lock's and pins', the repository only links it) -- is unpacked once into Bazel's
#: repo contents cache, which every workspace on the machine shares, and each output base links it. `host_gpu`
#: and `tree` are not: they read the machine's devices and the workspace's git index, so each workspace makes its own;
#: nor is `cells`, a few kilobytes generated from the registry, nor `docrefs`, one file copied, nor `hermetic`, two, nor `bundle`, another
#: workspace's build copied.

def store_root(rctx):
    store = rctx.getenv("FSLA_GRAPH_STORE")
    if not store:
        fail("FSLA_GRAPH_STORE is unset: run Bazel through its front door, `bazel` (fsla_devtools.graph.front_door)")
    return store

def build_text(rctx, default):
    """The repository's BUILD file: `build_file`'s text, else `build`'s, else `default`."""
    if rctx.attr.build_file:
        return rctx.read(rctx.attr.build_file)
    return rctx.attr.build or default

#: THE INTERPRETER A REPOSITORY RULE RUNS ITS SCRIPT ON (the cell registry, a bundle's export): a pinned CPython,
#: standard library only -- rules_python's host interpreter, a download by digest -- never the machine's `python3`
INTERPRETER_ATTR = attr.label(mandatory = True, allow_single_file = True, doc = "the interpreter the script runs on, " +
                                                                             "standard library only (rules_python's " +
                                                                             "`@python_<version>_host//:python`)")

def named(attrs):
    return attrs | {"name": attr.string(mandatory = True, doc = "the repository's name")}
