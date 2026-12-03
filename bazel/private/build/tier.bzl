"""THE PYTEST TIERS AND DEVICE LANES (`pytest_tier`, `device_lane`): a tier's inputs copied into a real tree, the machine's
locks taken by the tests themselves. A device tier or lane is one that declares its `needs` (gpu.bzl's `NEEDS`), routed
by execution platform: the needs constrain its `test` exec group, the backend of the platform that resolves says how it
runs (in the hermetic sandbox here, or as an executor's action) with what environment and dev config, both inputs, and
that platform's exec properties (its architecture, grants and pool, or this machine's devices) are its pass's key; a
machine none of whose platforms serves the needs skips it (docs/specs/router/gpu-routing.md#gpu-routing). A device test reads no path of the
checkout.
"""

load("@bazel_skylib//lib:shell.bzl", "shell")
load("@rules_cc//cc:find_cc_toolchain.bzl", "use_cc_toolchain")
load("@rules_cc//cc/common:cc_info.bzl", "CcInfo")
load(":common.bzl", "REPOS_DOC", "VENV_ATTR", "environment", "repo_exports", "venv_line")
load(":device.bzl", "MEMORY", "device_jit", "memory_property")
load(":gpu.bzl", "BACKEND", "backend", "config_line", "device_environment", "needs_compatibility", "needs_constraints")

_TIER = """\
#!/bin/bash
# a test tier or device lane (fsla_devtools' pytest_tier, device_lane): its inputs copied into a real tree, the tree's
# packages importable from it; its dev config an input, never a path of the checkout: a device test's its platform's
# backend's, a CPU tier's the machine's (`//platforms:dev_config`)
set -euo pipefail
{venv}{config}tree="$TEST_TMPDIR/tree"
cp -rL "$TEST_SRCDIR/_main" "$tree"
rm -f "$tree/$TEST_BINARY"
cd "$tree"
{machine}export PATH="$venv/bin:/usr/bin:/bin" PYTHONPATH="$tree{pythonpath}" PYTHONDONTWRITEBYTECODE=1
{toolkit}{repos}{run}"""

#: the graph's copy of a pinned CUDA toolkit, the tree its nvcc runs in, handed to the tests (`FSLA_CUDA_HOME`)
_TOOLKIT = 'export FSLA_CUDA_HOME="$(dirname "$(dirname "$(readlink -f "$TEST_SRCDIR/_main/{nvcc}")")")"\n'

#: a pytest tier's run: Bazel's filter (`--test_filter`, pytest's `-k`), its shards (fsla_devtools.graph.pytest_shards),
#: its arguments (`--test_arg`) and its test report
_PYTEST_RUN = """\
only=()
if [ -n "${{TESTBRIDGE_TEST_ONLY:-}}" ]; then only=(-k "$TESTBRIDGE_TEST_ONLY"); fi
#: Bazel's sharding protocol: this shard's index and count, and the file that says the test honours them; under a
#: filter the first shard runs the whole selection and the rest none, so a filter that matches nothing still fails
shard=()
if [ -n "${{TEST_TOTAL_SHARDS:-}}" ]; then
  touch "$TEST_SHARD_STATUS_FILE"
  if [ "${{#only[@]}}" -eq 0 ]; then
    shard=(--bazel-shard "$TEST_SHARD_INDEX/$TEST_TOTAL_SHARDS")
  elif [ "$TEST_SHARD_INDEX" != 0 ]; then
    exit 0
  fi
fi
exec "$venv/bin/python" -m pytest -p no:cacheprovider -p fsla_devtools.graph.pytest_shards -q -rfE \\
  --junitxml="$XML_OUTPUT_FILE" {args} "${{only[@]}}" "${{shard[@]}}" "$@"
"""

#: a tier with no device sees none; every tier reads the machine's dev config (its locks)
_NO_DEVICE = 'export CUDA_VISIBLE_DEVICES=""\n'

#: A DEVICE TEST'S JIT COMPILER, where the tier names the interpreter's headers (Triton compiles its driver's C with the
#: compiler it finds, against the interpreter's headers and the driver's libcuda): the graph's own C toolchain (`CC`, its
#: files inputs), the pinned interpreter's headers
#: (`CPATH`: the environment's venv carries none) and a cache of its own in the test's temporary directory -- never a
#: compiler on the machine's `PATH`, a header of the machine's Python or the home directory. The driver's directory
#: (`TRITON_LIBCUDA_PATH`) is its backend's, beside `LD_LIBRARY_PATH`
_JIT_CACHE = 'export TRITON_CACHE_DIR="$TEST_TMPDIR/triton-cache"\n'

def _runfiles_path(f):
    """A file's path in the test's runfiles, under `$TEST_SRCDIR`."""
    return f.short_path[len("../"):] if f.short_path.startswith("../") else "_main/" + f.short_path

def _jit_env(ctx, carried):
    """The lines that give a device test that names the interpreter's headers (`python_headers`: a tier that JITs) the
    graph's compiler (`CC`) and the headers (`CPATH`), their files joining `carried` (device.bzl's `device_jit`); a tier
    that names none sees no compiler (nothing of it compiles), and every tier keeps its own JIT cache."""
    jit = device_jit(ctx)
    if not jit:
        return _JIT_CACHE
    carried.extend(jit.files)
    lines = 'export CC="$TEST_SRCDIR/%s"\n' % _runfiles_path(jit.cc)
    lines += 'export CPATH="$(dirname "$TEST_SRCDIR/%s")"\n' % _runfiles_path(jit.include)
    return lines + _JIT_CACHE

def _tier_impl(ctx):
    script = ctx.actions.declare_file(ctx.label.name + ".sh")
    env = environment(ctx)
    if bool(ctx.attr.cmd) == bool(ctx.attr.tests) or (ctx.attr.cmd and ctx.attr.marks):
        fail("%s: a pytest tier names its paths (`tests`, with `marks`), a lane its command (`cmd`): exactly one" % ctx.label)
    #: a lane reaches a tool by its path alone: a `cmd` word naming it in braces (`{compute-sanitizer}`) is that path
    paths = {}
    for target, binary in ctx.attr.tools.items():
        found = [f for f in target.files.to_list() if f.basename == binary]
        if len(found) != 1:
            fail("%s carries %d files named %s" % (target.label, len(found), binary))
        paths[binary] = found[0]
    if ctx.attr.cmd:
        braced = [w[1:-1] for w in ctx.attr.cmd if len(w) > 2 and w[0] + w[-1] == "{}"]
        unknown = [name for name in braced if name not in paths]
        unused = [name for name in paths if name not in braced]
        if unknown or unused:
            fail("%s: the command's braced words %s and its tools %s must name each other" % (ctx.label, braced, sorted(paths)))
        words = [('"$TEST_SRCDIR/_main/%s"' % paths[w[1:-1]].short_path) if len(w) > 2 and w[0] + w[-1] == "{}" else shell.quote(w) for w in ctx.attr.cmd]
        run = "exec %s \"$@\"\n" % " ".join(words)
    else:
        words = list(ctx.attr.tests) + (["-m", ctx.attr.marks] if ctx.attr.marks else [])
        run = _PYTEST_RUN.format(args = " ".join([shell.quote(w) for w in words]))
    repos, repo_files = repo_exports(ctx)
    carried = [target.files for target in ctx.attr.tools] + repo_files + [target.files for target in ctx.attr.pythonpath]
    #: another repository's tree on the import path, after the copy: the repository's runfiles directory and the path in it
    pythonpath = "".join([":$TEST_SRCDIR/%s/%s" % (target.label.repo_name, path) for target, path in sorted(
        ctx.attr.pythonpath.items(), key = lambda item: str(item[0].label))])
    toolkit = _TOOLKIT.format(nvcc = ctx.file.nvcc.short_path) if ctx.attr.nvcc else ""
    device = hasattr(ctx.attr, "needs")
    own = []
    if device:
        config = device_environment(ctx, own) + _jit_env(ctx, carried)
    else:
        #: a CPU tier: the machine's own, the flag the front door sets (`//platforms:dev_config`), an input of its pass
        config = config_line((ctx.files._dev_config or [None])[0], own)
    body = _TIER.format(venv = venv_line(env), config = config, machine = "" if device else _NO_DEVICE, toolkit = toolkit,
                        repos = repos, run = run, pythonpath = pythonpath)
    ctx.actions.write(script, body, is_executable = True)
    files = depset(ctx.files.data + ctx.files.toolkit + own, transitive = carried)
    out = [DefaultInfo(executable = script, runfiles = ctx.runfiles(transitive_files = files).merge(env.runfiles))]
    if device:
        #: a device test: its action runs in its `test` exec group, as its platform's backend says (in the hermetic
        #: sandbox here, or as an executor's action), keyed on the platform's exec properties, which its Command carries
        out.append(testing.ExecutionInfo(backend(ctx).requirements, exec_group = "test"))
    return out

_TIER_ATTRS = {
    "tests": attr.string_list(doc = "a pytest tier's paths, as pytest takes them"),
    "marks": attr.string(doc = "its marker expression (`-m`); none keeps the project's default selection"),
    "cmd": attr.string_list(doc = "a lane's command, in place of pytest, run from the copy's root; a word `{name}` " +
                                  "is the path of the tool binary of that name"),
    "tools": attr.label_keyed_string_dict(allow_files = True, doc = "the command's tools: each label's binary, by its name"),
    "data": attr.label_list(allow_files = True, doc = "what it reads: the tree and what the graph builds for it"),
    "repos": attr.label_keyed_string_dict(allow_files = True, doc = REPOS_DOC),
    "pythonpath": attr.label_keyed_string_dict(allow_files = True, doc = "other repositories' trees the tests import " +
                                                                         "from: each label's files, and its repository's " +
                                                                         "directory joined with the path it names, on " +
                                                                         "`PYTHONPATH` after the copy of the tree"),
    "venv": VENV_ATTR,
    "_dev_config": attr.label(default = Label("//platforms:dev_config"), allow_files = [".json"],
                              doc = "a CPU tier's dev config, the machine's: the locks' keys of the dev config, which " +
                                    "the front door sets as the flag's value (a device test reads its backend's)"),
    "toolkit": attr.label(doc = "a pinned CUDA toolkit the tests compile, assemble and disassemble with: an input, " +
                                "so a new one reruns them"),
    "nvcc": attr.label(allow_single_file = True, doc = "the toolkit's nvcc, by which the tests find it"),
    "python_headers": attr.label(providers = [CcInfo], doc = "a device test's: the pinned interpreter's headers (a " +
                                                              "`cc_library`), which its JIT compiles against (`CPATH`)"),
    "_cc_toolchain": attr.label(default = "@rules_cc//cc:current_cc_toolchain"),
}

_tier_test = rule(
    implementation = _tier_impl,
    test = True,
    attrs = _TIER_ATTRS,
    toolchains = use_cc_toolchain(),
)

#: A DEVICE TEST: the backend toolchain resolved in its `test` exec group, which runs the test action; its needs, the
#: constraints that group's platform satisfies (`exec_group_compatible_with`); it sees the device
_device_tier_test = rule(
    implementation = _tier_impl,
    test = True,
    attrs = _TIER_ATTRS | {"needs": attr.string_list(doc = "what the test needs of its platform (gpu.bzl's `NEEDS`)")},
    exec_groups = {"test": exec_group(toolchains = [BACKEND])},
    toolchains = use_cc_toolchain(),
)

#: a device's test takes the server's GPU resource (the front door's `--local_resources=gpu`, the GPU lock's shared
#: slots): a server runs no more device tests at once than the machine's GPU lock admits, and its other tests and
#: builds run beside them; the GPU lock holds the machine
GPU = "resources:gpu:1"

def _memory(name, memory_gb, kwargs):
    """`kwargs` with the test's memory need (`memory_gb`) as its exec property `MEMORY` (device.bzl), beside any it
    states; none: unchanged (its worker's slot's share)."""
    if memory_gb == None:
        return kwargs
    return kwargs | {"exec_properties": kwargs.get("exec_properties", {}) | {MEMORY: memory_property(name, memory_gb)}}

def _device_test(name, needs, tags, memory_gb = None, **kwargs):
    """A device test routed by its needs: the GPU resource for this machine's scheduling (an executor's own resource is
    its platform's exec property), how and where it runs its platform's (no tag opts it out of the sandbox or the
    executor), its memory need (`memory_gb`), and compatible only where the machine serves its needs."""
    if not needs:
        fail("%s: a device test declares its needs (`needs = [\"sm_90a\"]`, gpu.bzl's `NEEDS`)" % name)
    _device_tier_test(name = name, needs = needs, tags = tags + [GPU],
                      exec_group_compatible_with = {"test": needs_constraints(name, needs)},
                      target_compatible_with = needs_compatibility(needs), **_memory(name, memory_gb, kwargs))

def pytest_tier(name, needs = [], tags = [], memory_gb = None, **kwargs):
    """A test tier as one target. A CPU tier runs in the hermetic sandbox, here or on a remote executor (it opts out of
    neither), and sees no device: it takes the quiet lock itself from the host agent (its directory, `agent.agent_dir`,
    this machine's sandbox mounts; an executor has none, where it holds nothing) and reads the machine's dev config, an
    input (`//platforms:dev_config`). A device tier declares its `needs`
    (`["sm_90a"]`, gpu.bzl's `NEEDS`): it takes the GPU (`GPU`), and runs on the first of the machine's execution platforms that satisfies its needs, this machine's own first, its
    backend saying how -- here in the hermetic sandbox, taking the GPU lock itself from the host agent (its directory,
    `agent.agent_dir`, the sandbox mounts); on an executor's platform, whose resources hold the device, none; a machine
    that serves none skips it. A tier whose run takes more memory than its worker's slot's share states it
    (`memory_gb`, GiB: its exec property `EstimatedMemory`, which the router places on and its worker holds)."""
    if needs:
        _device_test(name, needs, tags, memory_gb, **kwargs)
        return
    _tier_test(name = name, tags = tags, **_memory(name, memory_gb, kwargs))

def device_lane(name, cmd, needs, tags = [], memory_gb = None, **kwargs):
    """A device lane: a command over the tree on a device, as a device tier runs (routed by its `needs`, the GPU, keyed on
    its platform, its memory need `memory_gb` as a tier's), never part of a suite a commit runs (`manual`)."""
    _device_test(name, needs, tags + ["manual"], memory_gb, cmd = cmd, **kwargs)
