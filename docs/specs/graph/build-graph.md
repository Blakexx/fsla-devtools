---
id: graph/build-graph
spec: Every repository builds and checks itself with Bazel through one module's machinery: its front door, its environment extension, its generic and measurement rules and the hermetic check.
applies-to:
  - "bazel/**"
  - "fsla_devtools/graph/front_door.py"
  - "fsla_devtools/hermetic.py"
  - "fsla_devtools/starlark_layout.py"
---
## What

### The build graph

Every FSLA repository builds and checks itself with Bazel, through the same machinery: this repository's Bazel module.
A repository depends on it at a public commit (`bazel_dep` plus a `git_override` in its `MODULE.bazel`, the one pin of
fsla-devtools it has).

**The front door.** bazelisk runs a repository's `bazel/bazel` (the wrapper its `.bazeliskrc` names) in place of the
Bazel it downloaded; that stub runs `fsla_devtools.graph.front_door` FROM THE COMMIT THE REPOSITORY PINS
([the stub](#the-stub)), so every Bazel command in a checkout goes through one implementation, the one its lock was
written against. It hands Bazel the machine's settings from the
dev config (the shared caches and the bundle cache, build without the bytes and the remote executor,
[below](remote.md#remote)), stamps the build with this checkout's `bazel/status.sh` (the one stamp script of every repository, `--workspace_status_command`) and overrides the repository's pin of this module with the
checkout it runs from (an rc file of the workspace's own) -- the pinned commit's, or the dev config's
`workspace.devtools`, so a change made there is the one the graph runs -- takes no lock of the machine's for a command
(every action's worker takes its own: [the machine's locks](../machine/config-and-locks.md#the-dev-config-and-the-machines-locks)) and holds the
build's limit ([below](../../guides/build-limit.md#the-builds-limit)). Every action runs on the router's workers
([the one worker](../router/worker.md#the-one-worker)); there is no plain local sandbox and no shell layer.

<a id="bazel-run"></a>**`bazel run` gets the opt-outs' treatment** (Blake, 2026-11-29): a program it starts escapes the
worker, the sandbox and the router, so everything that computes a result is an action instead. An allowlist's `runs`
names each target `bazel run` may start, by its label or its rule's kind, with why -- the module's default
(`bazel/hermetic.json`: the doc references' commands) and the workspace's own (`//:dev_env` writes the checkout's venv
and git config, a formatter edits the source tree, a page reads stored records) -- and the gate's hermetic check holds
the list (`fsla_devtools.hermetic.runs`): an entry with no why, one naming no target (a run target is one of the check's
`targets`, so its needs are read), and one whose target declares a need the terminal does not meet (its constraints of
`@fsla_devtools//platforms` matched against the terminal's capabilities, none: `fsla_devtools.needs.unmet`, the
router's own capability match) are refused. Refusing a run at the command is the machine scheduler's (T168).

<a id="the-stub"></a>**The stub.** Every repository's `bazel/bazel` is a copy of this repository's (`bazel/bazel`,
standard library only, since it runs before any environment exists). It reads the checkout's pin -- its `MODULE.bazel`'s
`git_override` of `fsla_devtools`, the commit in full and its remote -- and runs the front door from that commit's
checkout under the machine's build cache (`machine.build_cache`'s `devtools/<commit>`): a shallow fetch of the pin's
remote, made once under a lock beside it, its files read-only, and marked complete only when whole, so a fetch that died
is made again. A move of this repository's master changes no other repository's graph: a repository runs a new commit
when its pin moves. THE OVERRIDE is the dev config's `workspace.devtools`, for developing fsla-devtools itself: the
checkout it names (a worktree of this repository) runs instead, and the front door hands it to the graph as the module.
In this repository the checkout runs its own front door, whatever the override. A repository's copy is this file byte for
byte, and `stub_test(name, stub = "bazel/bazel")` in its gate fails a copy that differs from the pinned commit's
(`@fsla_devtools//bazel:bazel`); a stub change is made here, then each repository takes it with its pin.
`bazel/bazel --tripwire ARGS` is a mode of the front door the stub runs, not of the stub: it runs the hooks' content checks
(`fsla_devtools.tripwire`) from the pinned commit, in the repository the command is run in.
It holds the machine's disk ([below](../machine/disk.md#the-machines-disk)): a
build, test or run is refused under the free-space floor, `bazel --worktree ...` is the worktree tool, and every command
first trims the repository cache's unused downloads when a trim is due. `bazel --bundle NAME [PATH|SHA]` builds a bundle,
and every command that reads repositories builds the bundles it needs first ([above](../measurement/bundles.md#bundles)). On a machine with a
device it starts the host agent where none answers and holds a connection to it for the command
([the host agent](../machine/host-agent.md#the-host-agent)); `bazel --agent status|start|stop|rule` is the agent's tool. `python3 bazel/bazel
--bootstrap` is the bootstrap ([below](../../guides/bootstrap.md#the-bootstrap)).

**The environment extension** (`bazel/extensions.bzl`). Its tags make the repositories a graph runs on:

| Tag | Repository |
|---|---|
| `python` | a Python environment by label, built in the graph: `:venv` is `py_environment` (`bazel/private/python/environment.bzl`), the interpreter's binary and standard library, every wheel of the lock (`requirements`: the workspace's `pip.parse` hub's `requirements.bzl`, rules_python's wheel repositories, one a wheel, fetched by Bazel's downloader against the lock's hashes and held once in the shared repository cache; omitted for a lock that holds no package, an environment of the standard library and `fsla_devtools` alone), the source packages pinned by commit (`packages`: an `http_archive`'s filegroup) and this module's `fsla_devtools` (`devtools`, linked file by file into the environment's repository), composed as RUNFILES: one link a file in a tree of real directories (`<name>.venv/`: `bin/python3`, `pyvenv.cfg`, `lib/python3.X/site-packages/`, the wheels' scripts in `bin/`), so a wheel's `$ORIGIN/../../nvidia/...` resolves inside the tree as in one installed site-packages (a tree of directory links would climb out of it, item 3's probe) and nothing is copied or lives outside Bazel. A test or a run takes the environment's runfiles; an action runs its launcher (the target's executable, `$0.runfiles/<root>/bin/python3`) as a tool, whose runfiles Bazel stages beside it in a sandbox and on an executor; its key (`<name>.key`: the lock's digest, the wheel repositories by name, the packages' files' digests) is an input of every record made on it. THE SHARED HUB: a workspace's own lock's hub is named `fsla_pypi` (`pip.parse(hub_name = "fsla_pypi")`; `python_env.bzl`'s `SHARED_HUB`, the tag refuses another name): rules_python keys a wheel's repository on a definition that names its hub and otherwise only the wheel, so a wheel that fsla's, fsla-devtools' and the bench's locks each hold is one extracted repository in the machine's repo contents cache; a hub of another lock (a bundle's, another stack's) is `own_hub = True`, its wheels extracted under its own name. uv compiles the lock (`lock_update`) and builds nothing. THE GRAPH'S ACTIONS' INTERPRETER is the repository's `:python`, rules_python's hermetic CPython at the environment's version (`interpreter`: its runtime repository, `@python_3_11_x86_64-unknown-linux-gnu//:python`, a download by digest): an `interpreter` (`bazel/private/python/interpreter.bzl`) whose one file is the binary a rule runs and whose every other file -- the standard library it reads at its start -- an action declares through `python_inputs`, a genrule through `:python_stdlib` in its tools. Every rule that runs on an environment takes it as `venv` (`bazel/defs.bzl`'s `VENV_ATTR`, `PyEnvironmentInfo`): a script finds it beside its runfiles' workspace directory (`venv_line`), an action runs its launcher, a description carries its mark's runfiles path (`<root>/pyvenv.cfg`, `fsla_devtools.timing.interpreter`) -- so no command, script or output names a machine path |
| `pinned` | a release pinned by URL and digest (uv, mold, clang-tidy, Nsight Compute, Nsight Systems), an archive a .tar.gz or a .tar.xz |
| `cuda_toolkit` | a CUDA toolkit from NVIDIA's redistributables, pinned by their manifest's digest (which carries each component's) |
| `host_gpu` | the machine's devices' identity (a device test, a device session, a device instrument and a device diff are keyed on their platform instead: [GPU routing](../router/gpu-routing.md#gpu-routing)), written from the dev config's `machine.devices` (`fsla_devtools.graph.devices`; the front door's `--repo_env=FSLA_HOST_DEVICES`), never detected -- the machine check holds the config to what nvidia-smi names |
| `tree` | the checkout's tracked files (`git ls-files`; the commit's index under a commit hook) |
| `data` | the data repository at one commit (`remote`, `commit`, the `sha256` of the commit's archive): its `records/`, as `:records`, each file by its path, and `:root` (its BUILD file, which names the root) (`bazel/data.BUILD`), nothing of its own graph -- what a workspace's citations and readers take, fixed content at the pin |
| `cells` | every central cell's description as a target (`@<name>//:<cell>`, a `cell`) and every cell's fields (`@<name>//:cells.bzl`'s `CELLS`), generated from this module's registry on `python`, a standard-library interpreter (rules_python's `@python_3_14_host//:python`) |
| `bundle` | another workspace's timing entries, clock readers and diff sides, built there by its own pins through the front door (`bazel --bundle`) and read from the bundle cache by the workspace's pointer (`@<name>//:<target>`, `exported_entry`; `@<name>//:exports.bzl`'s `ENTRIES`; `:packages` and `requirements.lock`, which `environment` composes): a commit (`commit`, `remote`) or a local checkout (`worktree_env`), read on `python`, a standard-library interpreter (rules_python's `@python_3_14_host//:python`), [above](../measurement/bundles.md#bundles) |
| `docrefs` | the doc references' tool as `@<name>//:docrefs.py`, a copy of `fsla_devtools/docrefs.py` a workspace's `docrefs_test` runs ([below](../docs/doc-references.md#the-doc-references)) |
| `declarations` | the declarations check as `@<name>//:mirror.py`, a copy of `fsla_devtools/mirror.py` (standard library only) a workspace's `declarations_test` runs on its own interpreter ([above](../process/declarations-and-tripwire.md#the-declarations-and-the-tripwire)) |
| `hermetic` | the hermetic check's and the layout lint's code as `@<name>//:check`, a copy of `fsla_devtools.hermetic` and `fsla_devtools.starlark_layout` (standard library only) a workspace with no environment of this module's runs its `hermetic_test` and `starlark_layout_test` with ([below](#the-hermetic-check)) |
| `host_toolchain` | the host C++ toolchain a workspace that compiles C++ registers (`register_toolchains("@<name>//:toolchain")`, and nvcc's `-ccbin`): PyTorch's own -- its manylinux_2_28 builder's gcc-toolset (GCC 13) on that builder's AlmaLinux 8 sysroot (glibc 2.28) -- from `pin`'s RPMs by digest, unpacked (`fsla_devtools/graph/rpm_root.py`) on `python`, a standard-library interpreter (rules_python's `@python_<version>_host//:python`); every library the toolset's programs load is the root's, linked into its `libs/` (`fsla_devtools/graph/elf_needs.py`), the C library alone the machine's, and a library the root lacks fails the fetch |

`python`, `pinned`, `cuda_toolkit` and `data` are REPRODUCIBLE repositories (`repo_metadata(reproducible = True)`: their result
is fixed by their pins and the files they read), so Bazel unpacks each once into the repo contents cache
(`machine.build_cache`'s `repository/contents`) and every checkout's output base links it; `host_gpu` reads the dev config's
`machine.devices` and `tree` the workspace, `cells`, `docrefs` and `declarations` are made from this module's source, `bundle` is another
workspace's build read from the bundle cache, and each is made per checkout.

<a id="the-hermetic-check"></a>**The hermetic check** (`hermetic_test`, `fsla_devtools.hermetic`):
every tool an action runs is pinned, and the machine gives only what an allowlist names with its reason. A workspace's
gate holds one over its gate's targets, `hermetic_test(name = "hermetic", targets = [...], venv = VENV)` (`allowlist`, a
file of its own that extends this module's default, `bazel/hermetic.json`; `cc = True` for a workspace that compiles C++). A workspace with no environment of this module's -- a public module
that takes this one only as a dev dependency -- runs it on its own standard-library interpreter instead, `python =
"@rules_python//python/bin:python", check = "@<hermetic>//:check"` (the `hermetic` tag's repository).
THE CHECK NEVER INHERITS ITS TARGETS' DEVICE NEEDS (Blake, 2026-11-30): it only reads their definitions, so its
`targets` edge serves every need set for analysis (a transition: `platforms:served` every set, and the analysis-only
platforms `//platforms:analysis_<arch>` -- each architecture with every grant, a backend that runs nothing -- appended
after the machine's), so a device target among them is compatible and read on a CPU worker too; without it Bazel would
make the check incompatible with that target wherever no device is served (every run of the gate) and skip it.
An aspect reads every action under the targets -- its command line, environment, a written file's text and the
repositories its inputs come from -- and the test refuses a machine path in any of them (`fsla_devtools.results.store`'s
pattern), a machine tool (an absolute path under `/bin`, `/usr`, `/opt`, `/etc`, `/lib`) the allowlist's `machine`
section does not name, and an input from a repository Bazel detected on the machine (`local_config_*`) its
`repositories` section does not; an action whose command line Starlark does not expose and that is not one of the
symlink and manifest actions is a finding of its own. It reads the repository rules through what Bazel records of them,
`MODULE.bazel.lock`'s `FILE:` and `ENV:` inputs of every module extension (a module's file, or a variable `environment`
names); the lockfile records no tool a repository rule runs, so it also reads the Starlark of the workspace's tree and of
this module for `rctx.which("<tool>")` and `rctx.execute(["<tool>", ...])`, each tool one `tools` names. With `cc`, the
`.bazelrc` keeps rules_cc from detecting the machine's compiler (`BAZEL_DO_NOT_DETECT_CPP_TOOLCHAIN=1`). With `sandbox = True`
the workspace's actions all run ON THE ROUTER'S WORKERS (Blake, 2026-11-29: one development path): its own
`.bazelrc` holds `fsla_devtools.hermetic.SANDBOX_FLAGS` -- `--spawn_strategy=remote,local`, every action on a worker and
here only an opt-out -- and none of the plain local sandbox's flags (`PLAIN_FLAGS`: the hermetic linux-sandbox and its
mount pairs, gone with the shell layer: what an action sees is its worker's image, [the one worker](../router/worker.md#the-one-worker));
every opt-out tag (`no-sandbox`, `local`, `requires-network`, `no-remote-exec`, `external`, read from each target's
`tags` by the aspect) is an `opt_outs` entry, by label or by `kind:<rule>`; an action's own `execution_requirements`
opt-out (`no-sandbox`, `no-remote-exec`, `no-cache`, ...), which the aspect cannot read, is read from the `.bzl` sources
and is an `opt_outs` entry `file:<the file's path>` (another repository's file by its own name,
`file:@<repository>//<path>`, so this module's allowlist names its own files alike in every workspace: the store step's
`no-cache`, `file:@fsla_devtools//bazel/private/build/store.bzl`). An allowlist's `mounts` names a HOST INPUT of this
machine's own platform's sandbox (`host:<source>[:<target>]`, a target ending `/` a directory of names: [the local
sandbox](../router/gpu-routing.md#the-local-sandbox), the results store's step's) with why; a program entry, the shell layer's, is refused. A
target tagged out of the router (an `opt_outs` entry) and a `bazel run` run on the machine's own `/bin` and `/usr`, their
one host dependency.

<a id="the-starlark-layout"></a>**The Starlark layout** (`starlark_layout_test`, `fsla_devtools.starlark_layout`). Bazel keys a fetched
repository on the file that defines its rule and on everything that file loads, so a repository rule shares its file
with nothing else: an edit to a build rule, or to another repository rule, never re-fetches it (the CUDA toolkit, the
host toolchain's RPMs, every environment). This module's Starlark is laid out so:

| File | Holds |
|---|---|
| `bazel/defs.bzl` | every build rule, macro and provider, re-exported: the one file a workspace loads them from; it defines nothing |
| `bazel/extensions.bzl` | the environment extension and its tags, loading each tag's repository rule |
| `bazel/private/repo/<rule>.bzl` | one repository rule a file (`python_env`, `pinned`, `host_gpu`, `cuda_toolkit`, `tree`, `data`, `cells`, `docrefs`, `hermetic_code`, `host_toolchain`, `bundle`), each loading only `common.bzl` beside it (a BUILD file's text, a tag's name, the interpreter attribute) |
| `bazel/private/build/<family>.bzl` | one build-rule family a file: `common.bzl` (the environment by label, the store's naming), `tree`, `checkout`, `tool`, `tier`, `bazel_version`, `hermetic`, `layout`, `cell`, `timing`, `session`, `instrument`, `diff`, `results`, `store` (the store step), `device` (a device action), `gpu` (the routing vocabulary), `stub` |
| `bazel/private/python/interpreter.bzl` | the interpreter an action runs and `python_inputs` |

Every workspace's gate holds the layout lint over its tree, `starlark_layout_test(name = "starlark_layout", venv = VENV)`
(or `python` and `check`, as the hermetic check takes them). It reads each `.bzl` with Python's `ast` and refuses a file
that defines both build rules (`rule`, `aspect`) and repository rules (`repository_rule`, `module_extension`), a file
defining a repository rule that loads anything but `@fsla_devtools//bazel/private/repo:common.bzl` and
`@bazel_tools//tools/build_defs/repo:{http,utils}.bzl`, and a public `defs.bzl` that defines a rule rather than
re-exporting it; each refusal names the file and the fix.

**The shared pins** (`pins/`, each a workspace's `@fsla_devtools//pins:<name>_pin.json`): one pin for each tool every FSLA workspace shares.

| Pin | Names |
|---|---|
| `uv_pin.json` | the uv every workspace's environment is built by, and the Python it installs |
| `cuda_toolkit_pin.json` | the CUDA toolkit (CUDA 13.5): NVIDIA's redistributable components at the release manifest's digest, what a workspace's `cuda_toolkit` tag unpacks; its CUDA major and the torch index that serves torch's wheels for it (`cuda_major`, `torch_index`), and the whole `--version` text of ptxas, cuobjdump, nvdisasm and compute-sanitizer (`version_texts`), which a workspace's build gate holds the unpacked tools to byte for byte (fsla's closed-world rule 1) |
| `nsight_compute_pin.json` | Nsight Compute, the profiler (`ncu`): the toolkit's manifest release of the component, by its archive's digest, what a workspace's `pinned` tag fetches and a developer's box installs |
| `nsight_systems_pin.json` | Nsight Systems, the timeline profiler (`nsys`): the toolkit's manifest release of the component, by its archive's digest, what a developer's box installs |
| `bazelisk_pin.json` | Bazel's launcher, the one tool a workspace bootstraps outside its graph ([the bootstrap](../../guides/bootstrap.md#the-bootstrap)) |
| `mold_pin.json` | the linker a workspace's graph links with (`@mold`, a `pinned` tag) |
| `host_toolchain_pin.json` | the host C++ toolchain (`host_toolchain`): the AlmaLinux 8.10 RPMs of the gcc-toolset PyTorch's CUDA 13 manylinux_2_28 builder carries and of its glibc 2.28 sysroot, each by its repository's digest |
| `clang_tidy_pin.json` | the analyzer of a workspace's unit lints (`@clang_tidy`, a `pinned` tag): LLVM's clang-tidy as a wheel, by the wheel's digest |
| `bazel_version` | the Bazel release the pins are tested with |

Each workspace keeps its own `.bazelversion`; `bazel_version_test(name, version = ".bazelversion")` fails
a workspace whose file differs from `pins/bazel_version`, the Bazel release the pins are tested with (this repository's own `.bazelversion` is held to it by the same test). A workspace puts it
in its gate. A `pinned` tag fetches a `.tar.gz`, a `.tar.xz`, a wheel or a bare binary by its pin.

**The generic rules** (`bazel/defs.bzl`): a check over the tracked tree (`tree_test`), a check of the commit
(`checkout_test`), the doc references ([`docrefs_test`](../docs/doc-references.md#the-doc-references)), a tree tool as a test (`tool_test`) or a
run target (`tool_run`), a package's part of the tree (`tree_part`), the pytest tiers (`pytest_tier`, `device_lane`),
the Bazel release check (`bazel_version_test`) and the front door stub check (`stub_test`). Each takes the workspace's environment as an
argument; a workspace wraps them once with its own. A check over the tree or a tier that reads another repository's
files names it in `repos` (a label of it -> a variable): its files join the runfiles and its root is exported as that
variable (`{"@fsla_data//:records": "FSLA_DATA"}`, the pinned data). **The results store's rules**: the records'
index as a build output (`results_index`), a data repository's.

**The measurement rules** (`bazel/defs.bzl`): a cell's description (`cell`), a bundle (`timing_bundle`), a timing
entry in it (`timing_entry`), an interleaved session over entries (its calls spread over the processes of each
bundle) or a memory pass, a device action
stored by its store step (`device_session`), [above](../measurement/timing.md#timing); another workspace's entry
(`exported_entry`, the `bundle` tag's), [above](../measurement/bundles.md#bundles); a diff side, verdict and gate (`diff_side`, `diff_verdict`,
`diff_test`), [above](../measurement/diff.md#the-diff); an instrument (`instrument`) and a build output's record that `bazel build` stores
(`results_store`), [above](../measurement/instruments.md#instruments); the store step over any targets' sample directories (`store_samples`, and
`store_action` for a rule of a workspace's own), [above](../measurement/instruments.md#the-store-step); and the workspace's stamp alone (`workspace_stamp`, `<name>.stamp.json`,
refusing a workspace that stamps no commit), the provenance of what a program run by `bazel run` measures and stores
itself (fsla's lab).

## Why

No why is stated beyond the what.
