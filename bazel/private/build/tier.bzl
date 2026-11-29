"""THE PYTEST TIERS AND DEVICE LANES (`pytest_tier`, `device_lane`): a tier's inputs copied into a real tree, the machine's
locks taken by the tests themselves. A device tier or lane that declares its `needs` (gpu.bzl's `NEEDS`) is routed by
execution platform: the needs constrain its `test` exec group, and the backend of the platform that resolves gives its
action's requirements (README.md#gpu-routing).
"""

load("@bazel_skylib//lib:shell.bzl", "shell")
load(":common.bzl", "REPOS_DOC", "VENV_ATTR", "environment", "repo_exports", "venv_line")
load(":gpu.bzl", "BACKEND", "backend_requirements", "needs_constraints")

_TIER = """\
#!/bin/bash
# a test tier or device lane (fsla_devtools' pytest_tier, device_lane): its inputs copied into a real tree, the tree's
# packages importable from it; the machine's dev config the one the front door linked into the checkout the anchor
# resolves to (its `.bazel/dev-config`), never a path in the test's environment
set -euo pipefail
{venv}export FSLA_DEV_CONFIG="$(dirname "$(readlink -f {anchor})")/.bazel/dev-config"
tree="$TEST_TMPDIR/tree"
cp -rL "$TEST_SRCDIR/_main" "$tree"
rm -f "$tree/$TEST_BINARY"
cd "$tree"
{machine}export PATH="$venv/bin:/usr/bin:/bin" PYTHONPATH="$tree" PYTHONDONTWRITEBYTECODE=1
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
    carried = [target.files for target in ctx.attr.tools] + repo_files
    toolkit = _TOOLKIT.format(nvcc = ctx.file.nvcc.short_path) if ctx.attr.nvcc else ""
    body = _TIER.format(venv = venv_line(env), anchor = shell.quote(ctx.file.anchor.short_path), machine = "" if ctx.attr.devices else _NO_DEVICE, toolkit = toolkit, repos = repos,
                        run = run)
    ctx.actions.write(script, body, is_executable = True)
    #: a device tier's pass is its devices': their identity is one of its inputs
    identity = [ctx.file.devices] if ctx.attr.devices else []
    files = depset(ctx.files.data + ctx.files.toolkit + identity + [ctx.file.anchor], transitive = carried)
    out = [DefaultInfo(executable = script, runfiles = ctx.runfiles(transitive_files = files).merge(env.runfiles))]
    if hasattr(ctx.attr, "needs"):
        #: a routed device test: its action runs as its platform's backend says (on this machine, or on an executor)
        out.append(testing.ExecutionInfo(backend_requirements(ctx), exec_group = "test"))
    return out

_TIER_ATTRS = {
    "tests": attr.string_list(doc = "a pytest tier's paths, as pytest takes them"),
    "marks": attr.string(doc = "its marker expression (`-m`); none keeps the project's default selection"),
    "cmd": attr.string_list(doc = "a lane's command, in place of pytest, run from the copy's root; a word `{name}` " +
                                  "is the path of the tool binary of that name"),
    "tools": attr.label_keyed_string_dict(allow_files = True, doc = "the command's tools: each label's binary, by its name"),
    "data": attr.label_list(allow_files = True, doc = "what it reads: the tree and what the graph builds for it"),
    "repos": attr.label_keyed_string_dict(allow_files = True, doc = REPOS_DOC),
    "venv": VENV_ATTR,
    "anchor": attr.label(mandatory = True, allow_single_file = True, doc = "the workspace's MODULE.bazel, which " +
                                                                           "resolves to the checkout"),
    "toolkit": attr.label(doc = "a pinned CUDA toolkit the tests compile, assemble and disassemble with: an input, " +
                                "so a new one reruns them"),
    "nvcc": attr.label(allow_single_file = True, doc = "the toolkit's nvcc, by which the tests find it"),
    "devices": attr.label(allow_single_file = True, doc = "a device tier's: the devices' identity (`host_gpu`), " +
                                                          "an input of its pass; the tier sees the device"),
}

_tier_test = rule(
    implementation = _tier_impl,
    test = True,
    attrs = _TIER_ATTRS,
)

#: A ROUTED DEVICE TEST: the backend toolchain resolved in its `test` exec group, which runs the test action; its needs,
#: the constraints that group's platform satisfies (`exec_group_compatible_with`)
_device_tier_test = rule(
    implementation = _tier_impl,
    test = True,
    attrs = _TIER_ATTRS | {"needs": attr.string_list(doc = "what the test needs of its platform (gpu.bzl's `NEEDS`)")},
    exec_groups = {"test": exec_group(toolchains = [BACKEND])},
)

#: a device's test takes the server's GPU resource (the front door's `--local_resources=gpu`, the GPU lock's shared
#: slots): a server runs no more device tests at once than the machine's GPU lock admits, and its other tests and
#: builds run beside them; the GPU lock holds the machine
GPU = "resources:gpu:1"

#: ON THIS MACHINE: a tier runs outside the sandbox and never on a remote executor (the front door's
#: `host.remote_executor`), whose machine holds neither these locks nor the device; its pass is still cached
MACHINE = ["no-sandbox", "no-remote-exec"]

def _device_test(name, devices, needs, tags, **kwargs):
    """A device test routed by its needs: the GPU resource for this machine's scheduling (an executor's own resource is
    its platform's exec property), the sandbox and the executor its backend's."""
    if not devices:
        fail("%s needs %s: a test with needs is a device test, keyed on the devices (`devices`)" % (name, needs))
    _device_tier_test(name = name, devices = devices, needs = needs, tags = tags + [GPU],
                      exec_group_compatible_with = {"test": needs_constraints(name, needs)}, **kwargs)

def pytest_tier(name, devices = None, needs = [], tags = [], **kwargs):
    """A test tier as one target, on this machine outside the sandbox (`MACHINE`): it takes the machine's locks itself
    -- a device tier the GPU lock (`host.gpu_lock`), a CPU tier's shard the quiet lock (`host.lock_dir`) -- and both live
    in `/tmp` by default, which a sandboxed test sees as its own. A device tier (`devices`, the devices' identity) takes
    the GPU (`GPU`); one that declares its `needs` (`["sm_90a"]`, gpu.bzl's `NEEDS`) runs on the first of the machine's
    execution platforms that satisfies them, this machine's own first, and its backend says how."""
    if needs:
        _device_test(name, devices, needs, tags, **kwargs)
        return
    _tier_test(name = name, devices = devices, tags = tags + MACHINE + ([GPU] if devices else []), **kwargs)

def device_lane(name, cmd, devices, needs = [], tags = [], **kwargs):
    """A device lane: a command over the tree on the machine's device, as a device tier runs (the GPU, on this machine
    outside the sandbox, keyed on the devices; routed by its `needs` as a tier is), never part of a suite a commit runs
    (`manual`)."""
    if needs:
        _device_test(name, devices, needs, tags + ["manual"], cmd = cmd, **kwargs)
        return
    _tier_test(name = name, cmd = cmd, devices = devices, tags = tags + MACHINE + [GPU, "manual"], **kwargs)
