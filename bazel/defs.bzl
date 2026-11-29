"""THE MODULE'S BUILD RULES, every FSLA repository's, re-exported: the one file a workspace loads them from. Each family
is a file of its own under `bazel/private/build/` (the interpreter's under `bazel/private/python/`); this file defines
nothing. The environment extension is `bazel/extensions.bzl`, its repository rules `bazel/private/repo/`.

- the interpreter an action runs and its inputs (`interpreter`, `python_inputs`): `private/python/interpreter.bzl`
- the composed environment's provider and the wheels' version transition (`PyEnvironmentInfo`, `at_version`):
  `private/python/environment.bzl`
- the environment by label (`VENV_ATTR`, `environment`, `venv_line`): `private/build/common.bzl`
- a check over the tree (`tree_test`) and a package's part of it (`tree_part`): `private/build/tree.bzl`
- the checks of the commit (`checkout_test`, `docrefs_test`, `declarations_test`): `private/build/checkout.bzl`
- a tree tool as a test or a run target (`tool_test`, `tool_run`): `private/build/tool.bzl`
- the pytest tiers and device lanes (`pytest_tier`, `device_lane`, `GPU`): `private/build/tier.bzl`
- a device action, a build action routed by its needs (`NEEDS`, `DEVICE`, `DEVICE_EXEC_GROUPS`, `device_routing`,
  `device_backend`): `private/build/device.bzl`
- the store step, the one action that writes into the store (`STORE`, `STORE_EXEC_GROUPS`, `STORE_ATTRS`, `RECORDS`,
  `store_action`, `store_routing`, `store_samples`): `private/build/store.bzl`
- a workspace's Bazel release (`bazel_version_test`): `private/build/bazel_version.bzl`
- a workspace's front door stub (`stub_test`): `private/build/stub.bzl`
- the hermetic check (`hermetic_test`): `private/build/hermetic.bzl`
- the Starlark layout lint (`starlark_layout_test`): `private/build/layout.bzl`
- the measurement rules: a cell (`cell.bzl`), bundles and entries (`timing.bzl`), sessions and device sessions
  (`session.bzl`), instruments (`instrument.bzl`), the diff (`diff.bzl`) and the results store (`results.bzl`), each under
  `private/build/`

    load("@fsla_devtools//bazel:defs.bzl", "tree_test", "timing_entry")
"""

load("//bazel/private/build:bazel_version.bzl", _bazel_version_test = "bazel_version_test")
load("//bazel/private/build:cell.bzl", _CellInfo = "CellInfo", _cell = "cell")
load(
    "//bazel/private/build:checkout.bzl",
    _checkout_test = "checkout_test",
    _declarations_test = "declarations_test",
    _docrefs_test = "docrefs_test",
)
load("//bazel/private/build:common.bzl", _VENV_ATTR = "VENV_ATTR", _environment = "environment", _venv_line = "venv_line")
load("//bazel/private/build:diff.bzl", _diff_test = "diff_test", _diff_verdict = "diff_verdict")
load(
    "//bazel/private/build:hermetic.bzl",
    _HermeticInfo = "HermeticInfo",
    _hermetic_actions = "hermetic_actions",
    _hermetic_test = "hermetic_test",
)
load("//bazel/private/build:instrument.bzl", _InstrumentInfo = "InstrumentInfo", _instrument = "instrument")
load("//bazel/private/build:layout.bzl", _starlark_layout_test = "starlark_layout_test")
load(
    "//bazel/private/build:results.bzl",
    _results_index = "results_index",
    _results_store = "results_store",
    _workspace_stamp = "workspace_stamp",
)
load(
    "//bazel/private/build:device.bzl",
    _DEVICE = "DEVICE",
    _DEVICE_EXEC_GROUPS = "DEVICE_EXEC_GROUPS",
    _device_backend = "device_backend",
    _device_routing = "device_routing",
)
load("//bazel/private/build:gpu.bzl", _NEEDS = "NEEDS")
load(
    "//bazel/private/build:session.bzl",
    _device_session = "device_session",
    _interleaved_timing = "interleaved_timing",
    _measure_memory = "measure_memory",
)
load(
    "//bazel/private/build:store.bzl",
    _RECORDS = "RECORDS",
    _STORE = "STORE",
    _STORE_ATTRS = "STORE_ATTRS",
    _STORE_EXEC_GROUPS = "STORE_EXEC_GROUPS",
    _store_action = "store_action",
    _store_routing = "store_routing",
    _store_samples = "store_samples",
)
load("//bazel/private/build:stub.bzl", _stub_test = "stub_test")
load("//bazel/private/build:tier.bzl", _GPU = "GPU", _device_lane = "device_lane", _pytest_tier = "pytest_tier")
load(
    "//bazel/private/build:timing.bzl",
    _TimingBundleInfo = "TimingBundleInfo",
    _TimingEntryInfo = "TimingEntryInfo",
    _diff_side = "diff_side",
    _exported_entry = "exported_entry",
    _timing_bundle = "timing_bundle",
    _timing_entry = "timing_entry",
)
load("//bazel/private/build:tool.bzl", _tool_run = "tool_run", _tool_test = "tool_test")
load("//bazel/private/build:tree.bzl", _tree_part = "tree_part", _tree_test = "tree_test")
load("//bazel/private/python:environment.bzl", _PyEnvironmentInfo = "PyEnvironmentInfo", _at_version = "at_version")
load(
    "//bazel/private/python:interpreter.bzl",
    _PythonStdlibInfo = "PythonStdlibInfo",
    _interpreter = "interpreter",
    _python_inputs = "python_inputs",
)

PyEnvironmentInfo = _PyEnvironmentInfo
PythonStdlibInfo = _PythonStdlibInfo
at_version = _at_version
interpreter = _interpreter
python_inputs = _python_inputs

VENV_ATTR = _VENV_ATTR
environment = _environment
venv_line = _venv_line

tree_test = _tree_test
tree_part = _tree_part
checkout_test = _checkout_test
docrefs_test = _docrefs_test
declarations_test = _declarations_test
tool_test = _tool_test
tool_run = _tool_run
GPU = _GPU
pytest_tier = _pytest_tier
device_lane = _device_lane

NEEDS = _NEEDS
DEVICE = _DEVICE
DEVICE_EXEC_GROUPS = _DEVICE_EXEC_GROUPS
device_routing = _device_routing
device_backend = _device_backend

STORE = _STORE
STORE_EXEC_GROUPS = _STORE_EXEC_GROUPS
STORE_ATTRS = _STORE_ATTRS
RECORDS = _RECORDS
store_action = _store_action
store_routing = _store_routing
store_samples = _store_samples

bazel_version_test = _bazel_version_test
stub_test = _stub_test

HermeticInfo = _HermeticInfo
hermetic_actions = _hermetic_actions
hermetic_test = _hermetic_test
starlark_layout_test = _starlark_layout_test

CellInfo = _CellInfo
cell = _cell
TimingBundleInfo = _TimingBundleInfo
TimingEntryInfo = _TimingEntryInfo
timing_bundle = _timing_bundle
timing_entry = _timing_entry
diff_side = _diff_side
exported_entry = _exported_entry
interleaved_timing = _interleaved_timing
device_session = _device_session
measure_memory = _measure_memory
InstrumentInfo = _InstrumentInfo
instrument = _instrument
diff_verdict = _diff_verdict
diff_test = _diff_test
workspace_stamp = _workspace_stamp
results_store = _results_store
results_index = _results_index
