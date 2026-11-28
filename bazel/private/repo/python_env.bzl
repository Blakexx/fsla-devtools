"""THE `python` TAG'S REPOSITORY: a Python environment built from a lock into the machine's shared store
(`fsla_devtools.graph.make_env`), its repository links into the store, `flags.bzl` naming the environment by label.
"""

load("//bazel/private/repo:common.bzl", "build_text", "store_root")

def _interpreter(rctx):
    """The pin's CPython in the store (`uv python install`, then `uv python find`), as the environment's builder installs
    it: uv's interpreters and cache are the store's, never the user's."""
    store = store_root(rctx)
    version = json.decode(rctx.read(rctx.attr.uv_pin))["python"]
    uv = str(rctx.path(rctx.attr.uv))
    env = {"UV_PYTHON_INSTALL_DIR": store + "/python", "UV_CACHE_DIR": store + "/uv-cache",
           "UV_PYTHON_PREFERENCE": "only-managed", "UV_NO_CONFIG": "1"}
    installed = rctx.execute([uv, "python", "install", "--no-bin", version], environment = env, timeout = 1800)
    found = rctx.execute([uv, "python", "find", version], environment = env)
    if installed.return_code or found.return_code:
        fail("the pinned CPython %s: %s" % (version, installed.stderr + found.stderr))
    return found.stdout.strip()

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

#: THE ENVIRONMENT BY LABEL, every environment repository's whatever its BUILD file (`VENV` in its `flags.bzl` names it):
#: the store venv's completion mark through the repository's link to the venv -- an action, a test or a run resolves the
#: venv from it where it runs, so no command or script names the store's machine path -- and the environment's key, the
#: file that keys what runs on it
_VENV_BUILD = """
filegroup(name = "venv", srcs = ["venv/.complete", "environment.key"], visibility = ["//visibility:public"])
"""

def _python_impl(rctx):
    pin = json.decode(rctx.read(rctx.attr.uv_pin))
    index = rctx.attr.index
    if rctx.attr.index_from:
        index = json.decode(rctx.read(rctx.attr.index_from))[rctx.attr.index_field]
    #: the environment's inputs: a change to any of them is a new environment
    facts_inputs = ([rctx.attr.post] if rctx.attr.post else []) + rctx.attr.post_args
    for source in [rctx.attr.lock, rctx.attr.make_env] + rctx.attr.watch + facts_inputs + ([rctx.attr.index_from] if rctx.attr.index_from else []):
        rctx.watch(rctx.path(source))
    for source in rctx.attr.watch_trees:
        rctx.watch_tree(rctx.path(source).dirname)
    packages = []
    if rctx.attr.devtools:
        #: fsla_devtools from this module's own source -- the pinned commit's, or the machine's checkout overriding it --
        #: staged as what its install reads, so the environment's key is the package's and not the repository's tests
        devtools = rctx.path(rctx.attr._devtools).dirname
        rctx.watch_tree(devtools.get_child("fsla_devtools"))
        staged = rctx.path("devtools_package")
        rctx.delete(staged)
        rctx.execute(["mkdir", "-p", str(staged)])
        for name in _DEVTOOLS_INSTALLS:
            source = devtools.get_child(name)
            if source.exists:
                rctx.watch_tree(source) if source.is_dir else rctx.watch(source)
                copied = rctx.execute(["cp", "-rL", str(source), str(staged.get_child(name))])
                if copied.return_code != 0:
                    fail("staging %s: %s" % (source, copied.stderr))
        packages.append(str(staged))
    packages += rctx.attr.packages
    args = [
        _interpreter(rctx),
        rctx.path(rctx.attr.make_env),
        "--store",
        store_root(rctx),
        "--uv",
        str(rctx.path(rctx.attr.uv)),
        "--python",
        pin["python"],
        "--lock",
        str(rctx.path(rctx.attr.lock)),
        "--index",
        index,
    ]
    for package in packages:
        args += ["--package", package]
    if not rctx.attr.isolated_builds:
        args.append("--no-build-isolation")
    #: the store's bound, from the repository environment without recording it: a changed bound is not a new environment
    for flag, name in (("--max-bytes", "FSLA_GRAPH_STORE_MAX_BYTES"), ("--max-age-days", "FSLA_GRAPH_STORE_MAX_AGE_DAYS")):
        if rctx.os.environ.get(name):
            args += [flag, rctx.os.environ[name]]
    built = rctx.execute(args, timeout = 7200, quiet = False)
    if built.return_code != 0:
        fail("the environment's store build failed (fsla_devtools.graph.make_env):\n" + built.stderr)
    paths = json.decode(built.stdout.strip().splitlines()[-1])
    rctx.symlink(paths["site"], "site-packages")
    rctx.symlink(paths["include"], "python_include")
    rctx.symlink(paths["base"] + "/bin/python3", "bin/python3")
    #: the repository is links into the store: a venv swept from the store (fsla_devtools.graph.make_env) invalidates it
    rctx.watch(paths["venv"] + "/.complete")
    rctx.symlink(paths["venv"], "venv")
    rctx.file("environment.key", paths["venv"].rstrip("/").rsplit("/", 1)[1] + "\n")
    facts = ""
    if rctx.attr.post:
        environment = {}
        for name in rctx.attr.post_env:
            value = rctx.getenv(name)
            if not value:
                fail("%s is unset: run Bazel through its front door, `bazel` (fsla_devtools.graph.front_door)" % name)
            environment[name] = value
        post = rctx.execute([paths["python"], rctx.path(rctx.attr.post)] + [str(rctx.path(f)) for f in rctx.attr.post_args],
                            timeout = 600, environment = environment)
        if post.return_code != 0:
            fail("the environment's facts (%s) failed:\n%s" % (rctx.attr.post, post.stderr))
        facts = post.stdout
    #: the environment by label (`_VENV_BUILD`): a rule's `venv` attribute takes it
    rctx.file("flags.bzl", facts + "VENV = %s\n" % json.encode("@@%s//:venv" % rctx.name))
    rctx.file("BUILD.bazel", "load(%s, \"interpreter\")\n" % json.encode(str(Label("//bazel/private/python:interpreter.bzl"))) +
                             build_text(rctx, _PYTHON_BUILD) + _INTERPRETER_BUILD.format(runtime = rctx.attr.interpreter.repo_name) +
                             _VENV_BUILD)
    return rctx.repo_metadata(reproducible = True)

#: what fsla_devtools' install reads of its repository: the project file, the files it names, the package
_DEVTOOLS_INSTALLS = ("pyproject.toml", "LICENSE", "README.md", "fsla_devtools")

PYTHON_ATTRS = {
    "lock": attr.label(mandatory = True, doc = "the hash-pinned lock (`uv pip compile --generate-hashes`)"),
    "uv": attr.label(mandatory = True, allow_single_file = True, doc = "the pinned uv the store is built with"),
    "uv_pin": attr.label(mandatory = True, doc = "uv's pin, whose `python` names the interpreter uv installs"),
    "interpreter": attr.label(mandatory = True, doc = "the graph's actions' interpreter: rules_python's runtime repository " +
                                                      "at the environment's version, by any of its files " +
                                                      "(`@python_3_11_x86_64-unknown-linux-gnu//:python`)"),
    "index": attr.string(default = "", doc = "an extra index the lock's packages come from (a torch index)"),
    "index_from": attr.label(allow_single_file = True, doc = "or a JSON file whose `index_field` names that index"),
    "index_field": attr.string(default = "torch_index", doc = "the field of `index_from` that names the index"),
    "devtools": attr.bool(default = True, doc = "fsla_devtools from this module's source, after the lock"),
    "packages": attr.string_list(doc = "requirements pinned by commit (`name @ git+URL@COMMIT`), after the lock"),
    "isolated_builds": attr.bool(default = True, doc = "build each package apart from the environment; False builds " +
                                                         "against it, for a package whose build imports a locked one " +
                                                         "(the lock then carries the build backend)"),
    "post": attr.label(doc = "a script the environment's interpreter runs, its output the facts flags.bzl opens with"),
    "post_args": attr.label_list(allow_files = True, doc = "the script's arguments, each a file's path"),
    "post_env": attr.string_list(doc = "the repository environment variables the script reads"),
    "watch": attr.label_list(allow_files = True, doc = "the further files whose change is a new environment"),
    "watch_trees": attr.label_list(allow_files = True, doc = "files whose whole directory's change is a new environment"),
    "build": attr.string(doc = "the repository's BUILD file (the environment's interpreter alone by default)"),
    "build_file": attr.label(allow_single_file = True, doc = "or a file holding it"),
}

python_repo = repository_rule(
    implementation = _python_impl,
    attrs = PYTHON_ATTRS | {
        "make_env": attr.label(default = "//fsla_devtools/graph:make_env.py"),
        "_devtools": attr.label(default = "//:pyproject.toml"),
    },
    doc = "A Python environment: a lock built once a key into the shared store, and `flags.bzl` with its venv by label.",
)
