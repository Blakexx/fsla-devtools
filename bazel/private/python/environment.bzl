"""THE ENVIRONMENT COMPOSED IN THE GRAPH (`py_environment`): a Python environment as runfiles -- the interpreter's binary
and standard library, every locked wheel's files (rules_python's wheel repositories, `pip.parse`) and the source packages,
each file one link in a tree of real directories -- so torch's `$ORIGIN/../../nvidia/...` resolves inside the tree, as
in one installed site-packages, and nothing of it is stored twice or lives outside Bazel. A test or a run takes its
runfiles; an action runs its launcher as a tool, whose runfiles Bazel stages beside it.
"""

load(":interpreter.bzl", "PythonStdlibInfo")

PyEnvironmentInfo = provider(
    doc = "A composed environment: where it sits in a runfiles tree, what runs it, what keys it.",
    fields = {
        "root": "its directory in a runfiles tree (`<name>.venv`): `bin/python3`, `pyvenv.cfg`, `lib/python3.X/site-packages`",
        "mark": "its `pyvenv.cfg` by its runfiles path, the file a description names it by (its directory is the environment)",
        "launcher": "the executable that runs its interpreter from the launcher's own runfiles: an action's tool",
        "key": "the file that keys what runs on it: the lock's digest, the wheel repositories, the packages' contents",
        "runfiles": "its runfiles: the composed tree",
    },
)

def _in_repository(f):
    """A file's path in its own repository."""
    return f.short_path[3:].partition("/")[2] if f.short_path.startswith("../") else f.short_path

def _repository(f):
    """A file's repository by its own name (`fsla_pypi_311_torch_cp311_..._07686af6`), never Bazel's canonical prefix."""
    return f.owner.repo_name.replace("~", "+").rstrip("+").split("+")[-1]

def _place(links, path, f, shared = False):
    """`f` at `path` in the tree; two different files at one path is a composition no installer would make -- but a
    `shared` one, a top-level namespace's `__init__.py` several wheels each ship (CUDA 12's `nvidia/` wheels, an empty one
    each), which an installer writes over and leaves once: the first wheel's by the lock's order is kept."""
    held = links.get(path)
    if held and held != f:
        if shared:
            return
        fail("the environment places two files at %s: %s and %s" % (path, held.short_path, f.short_path))
    links[path] = f

#: the environment's interpreter configuration: a venv (its prefix the tree, so site-packages is the tree's) that never
#: reads the interpreter's own site-packages; no `home`, so the base is found from the binary wherever it is staged
_PYVENV = "include-system-site-packages = false\n"

#: an action's tool: the environment's interpreter in the launcher's runfiles (`$0.runfiles`, staged beside it)
_LAUNCHER = """#!/bin/bash
exec "$0.runfiles/{root}/bin/python3" "$@"
"""

#: the key: the lock's digest, the wheel repositories by name (each named by its wheel's digest), every package file's
#: digest -- what the store venv's key was, read by the interpreter, standard library only
_KEY = """\
import hashlib, pathlib, sys
out, lock, wheels, *packages = sys.argv[1:]
lines = ["lock " + hashlib.sha256(pathlib.Path(lock).read_bytes()).hexdigest(), "wheels " + wheels]
lines += ["%s %s" % (p, hashlib.sha256(pathlib.Path(p).read_bytes()).hexdigest()) for p in packages]
pathlib.Path(out).write_text("\\n".join(lines) + "\\n")
"""

#: THE WHEELS AT THE ENVIRONMENT'S VERSION: a hub's library selects its wheel by rules_python's version setting, whose
#: default is the workspace's default toolchain; the environment's wheels are its interpreter's version's
_VERSION = str(Label("@rules_python//python/config_settings:python_version"))

def _at_version_impl(_settings, attr):
    return {_VERSION: attr.python_version}

at_version = transition(implementation = _at_version_impl, inputs = [], outputs = [_VERSION])

def _py_environment_impl(ctx):
    root = ctx.label.name + ".venv" if not ctx.attr.root else ctx.attr.root
    python = ctx.attr.python
    binary = python[DefaultInfo].files.to_list()[0]
    stdlib = python[PythonStdlibInfo].files.to_list()
    versions = [r.split("/")[1] for r in [_in_repository(f) for f in stdlib] if r.startswith("lib/python3.") and r.count("/") == 2 and r.endswith("/os.py")]
    if len(versions) != 1:
        fail("%s: the interpreter's files hold no one standard library (lib/python3.X/os.py): %s" % (ctx.label, versions))
    site = "lib/%s/site-packages/" % versions[0]

    links = {}

    #: the interpreter: its binary, and its standard library in the tree too, so the base is found where a sandbox
    #: stages the binary as a file (a hardlink) and not a link to its repository
    links[root + "/bin/python3"] = binary
    links[root + "/bin/python"] = binary
    for f in stdlib:
        path = _in_repository(f)
        if path.startswith("lib/") and not path.startswith(site):
            _place(links, root + "/" + path, f)

    #: the wheels: each wheel repository's installed files (`site-packages/`) and its scripts (`bin/`: the wheel's own and
    #: rules_python's entry points, which run `$(dirname "$0")/python3`)
    wheels = {}
    for dep in ctx.attr.deps:
        for f in dep[DefaultInfo].default_runfiles.files.to_list():
            if not f.short_path.startswith("../"):
                continue
            path = _in_repository(f)
            if path.startswith("site-packages/"):
                placed = path.removeprefix("site-packages/")
                _place(links, root + "/" + site + placed, f, shared = placed.count("/") == 1 and placed.endswith("/__init__.py"))
            elif path.startswith("bin/") and path.count("/") == 1:
                _place(links, root + "/bin/" + path.removeprefix("bin/"), f)
            else:
                continue
            wheels[_repository(f)] = True

    #: the source packages: each file at its path in its repository (fsla-devtools' `fsla_devtools/`, a sibling's package)
    for f in ctx.files.packages:
        _place(links, root + "/" + site + _in_repository(f), f)

    cfg = ctx.actions.declare_file(ctx.label.name + ".pyvenv.cfg")
    ctx.actions.write(cfg, _PYVENV)
    links[root + "/pyvenv.cfg"] = cfg

    key = ctx.actions.declare_file(ctx.label.name + ".key")
    args = ctx.actions.args()
    args.add("-I").add("-c").add(_KEY).add(key).add(ctx.file.lock).add(",".join(sorted(wheels)))
    args.add_all(ctx.files.packages)
    ctx.actions.run(
        executable = binary,
        arguments = [args],
        inputs = depset([ctx.file.lock] + ctx.files.packages, transitive = [python[PythonStdlibInfo].files]),
        outputs = [key],
        mnemonic = "EnvironmentKey",
        progress_message = "Keying %{label}",
    )

    launcher = ctx.actions.declare_file(ctx.label.name)
    ctx.actions.write(launcher, _LAUNCHER.format(root = root), is_executable = True)
    runfiles = ctx.runfiles(files = [key], root_symlinks = links)
    return [
        DefaultInfo(executable = launcher, files = depset([launcher, key]), runfiles = runfiles),
        PyEnvironmentInfo(root = root, mark = root + "/pyvenv.cfg", launcher = launcher, key = key, runfiles = runfiles),
    ]

py_environment = rule(
    implementation = _py_environment_impl,
    executable = True,
    attrs = {
        "python": attr.label(mandatory = True, providers = [PythonStdlibInfo], cfg = "target",
                             doc = "the interpreter (`interpreter`): its binary and its files"),
        "deps": attr.label_list(cfg = at_version, doc = "the locked wheels' libraries (a `pip.parse` hub's `all_requirements`)"),
        "python_version": attr.string(mandatory = True, doc = "the interpreter's version (`3.11`), the wheels' (`at_version`)"),
        "packages": attr.label_list(allow_files = True, doc = "source packages, each file at its path in its repository"),
        "lock": attr.label(mandatory = True, allow_single_file = True, doc = "the lock the wheels come from (it keys the environment)"),
        "root": attr.string(doc = "its directory in a runfiles tree (default `<name>.venv`)"),
    },
    doc = "A Python environment composed from wheel repositories and source packages: runfiles, one link a file.",
)
