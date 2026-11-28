"""WHAT THE BUILD RULES SHARE (bazel/private/build/): the environment a script or an action runs on, by label
(`VENV_ATTR`, `environment`, `venv_line`), another repository a check reads (`repos`), and the store's naming -- the
label a stored sample is keyed by, a file's runfiles path, a repository by its own name and the stamp's program.
"""

load("@bazel_skylib//lib:shell.bzl", "shell")
load("//bazel/private/python:environment.bzl", "PyEnvironmentInfo")

#: THE ENVIRONMENT A SCRIPT OR AN ACTION RUNS ON, by label: the `venv` attribute of every rule that runs on one (an
#: environment repository's `:venv`, `VENV` in its `flags.bzl`) -- the environment composed in the graph
#: (`py_environment`): a test or a run takes its runfiles, an action runs its launcher as a tool, and its key is an input
#: of what runs on it, so no command or script names a machine path
VENV_ATTR = attr.label(mandatory = True, providers = [PyEnvironmentInfo], doc = "the environment, by label (its `flags.bzl`'s `VENV`)")

def environment(ctx, venv = None):
    """The environment (`venv`'s, a target, else the rule's `venv` attribute's): its `PyEnvironmentInfo` fields and
    `tool`, its launcher with its runfiles, for an action that runs it."""
    venv = venv or ctx.attr.venv
    info = venv[PyEnvironmentInfo]
    return struct(root = info.root, mark = info.mark, launcher = info.launcher, key = info.key, runfiles = info.runfiles,
                  tool = venv[DefaultInfo].files_to_run)

def venv_line(env):
    """The script's first line: `$venv`, the environment's directory in the runfiles -- beside the runfiles' workspace
    directory a test or a `bazel run` starts in, so it runs before the script moves."""
    return 'venv="$(cd ../%s && pwd)"\n' % shell.quote(env.root)

#: ANOTHER REPOSITORY A CHECK READS (the pinned data, a module's files): its files in the runfiles, and its root -- the
#: runfiles' directory of that repository -- exported as the variable the check reads it by
REPOS_DOC = ("other repositories the check reads: each label's files, and the root of its repository exported as the " +
              "variable it names (the pinned data: `FSLA_DATA`)")

def repo_exports(ctx):
    """The `repos` exports, and their files."""
    lines = ['export %s="$TEST_SRCDIR/%s"\n' % (name, target.label.repo_name) for target, name in ctx.attr.repos.items()]
    return "".join(lines), [target.files for target in ctx.attr.repos]

#: THE WORKSPACE'S STAMP AND A CONTENT DIGEST, the start of each action below that writes one (run on the environment's
#: base interpreter, standard library only): the STAMP is the commit, branch, checkout name and the digest of its
#: uncommitted tracked diff, which the status command writes as the `STABLE_` keys below (`--workspace_status_command`;
#: Bazel fails the build when it fails), and a workspace that stamps no commit is refused: a number names the code it
#: measured. A CONTENT DIGEST is sha256 over files, each by its name and its bytes' digest.
STAMP = """\
import argparse, hashlib, json, pathlib
KEYS = {"STABLE_GIT_COMMIT": "git_sha", "STABLE_GIT_BRANCH": "branch", "STABLE_GIT_DIFF_SHA256": "diff_sha256",
        "STABLE_CHECKOUT": "checkout"}
def stamp(status):
    keys = dict((line + " ").split(" ", 1) for line in status.read_text().splitlines() if line)
    keys = {k: v.strip() for k, v in keys.items()}
    missing = sorted(set(KEYS) - set(keys))
    if missing or not keys["STABLE_GIT_COMMIT"]:
        raise SystemExit("the workspace stamps no commit (%s): its .bazelrc names no --workspace_status_command writing %s"
                         % (missing or "STABLE_GIT_COMMIT is empty", sorted(KEYS)))
    return {field: keys[key] or None for key, field in KEYS.items()}
def digest(files):
    h = hashlib.sha256()
    for name, path in sorted(files):
        h.update(name.encode() + b"\\0" + hashlib.sha256(pathlib.Path(path).read_bytes()).hexdigest().encode() + b"\\0")
    return h.hexdigest()
"""

def store_label(ctx):
    """The label the store keys what this target produces by: `@<workspace>//<package>:<name>`, the workspace the
    repository's module name (`workspace`, `native.module_name()` where the target is declared)."""
    return "@%s//%s:%s" % (ctx.attr.workspace, ctx.label.package, ctx.label.name)

#: the attribute every target that stores takes: its repository's module name
WORKSPACE_ATTR = attr.string(mandatory = True, doc = "the repository's module name (`native.module_name()`): the first part " +
                                                 "of the label the store keys this target's samples by")

def rlocation(ctx, f):
    """A file's path in a run target's runfiles."""
    return f.short_path[3:] if f.short_path.startswith("../") else ctx.workspace_name + "/" + f.short_path

def repository_name(canonical):
    """A repository by its own name, never the canonical name Bazel derives for it (`warpline+`,
    `fsla_devtools++environment+host_gpu`), which moves with Bazel's release and the module graph."""
    return canonical.replace("~", "+").rstrip("+").split("+")[-1]

def label_owner(label):
    """A label as a record names it, its repository by `repository_name`."""
    repo = repository_name(label.workspace_name)
    return ("@%s" % repo if repo else "") + "//%s:%s" % (label.package, label.name)
