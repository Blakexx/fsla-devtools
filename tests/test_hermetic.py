"""The hermetic check (`fsla_devtools.hermetic`) fires on each thing it refuses and passes what the allowlist names:
a machine path, a machine tool, the machine's detected repository, a machine file or variable a module extension
recorded, a repository rule's machine tool, and a detectable C++ toolchain. `python -m unittest tests.test_hermetic`"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from fsla_devtools import hermetic

#: a home directory, spelled so this file carries none (the tripwire reads it)
HOME = "/" + "home" + "/someone"
ALLOW = {"machine": {"/bin/bash": "the shell", "/usr/bin": "the path"}, "repositories": {}, "environment": {"FSLA_OK": "ok"},
         "tools": {"git": "the index"}}


def row(**fields) -> dict:
    return {"owner": "//:t", "mnemonic": "Action", "argv": [], "env": {}, **fields}


class Sandbox(unittest.TestCase):
    """`--sandbox`: the workspace's rc runs every action on the router's workers and keeps none of the plain sandbox's
    flags, the allowlist's `mounts` name host inputs alone, its opt-outs are named."""

    RC = "".join(f"build {flag}\n" for flag in hermetic.SANDBOX_FLAGS)
    ALLOW = {"mounts": {"host:/dev/nvidia0": "the card"},
             "opt_outs": {"kind:_tier_test": "the locks", "//:docs": "the history"}}

    def test_an_rc_on_the_router_s_workers_passes(self):
        self.assertEqual(hermetic.sandbox(self.RC, [], self.ALLOW), [])

    def test_a_missing_flag_is_refused_naming_it(self):
        found = hermetic.sandbox("build --spawn_strategy=linux-sandbox,local\n", [], self.ALLOW)
        self.assertEqual(len(found), 1, found)
        self.assertIn("could run outside the router's workers: add `build --spawn_strategy=remote,local`", found[0])

    def test_the_plain_sandbox_s_lines_are_refused(self):
        for line in ("build --experimental_use_hermetic_linux_sandbox", "build --sandbox_add_mount_pair=/bin"):
            with self.subTest(line):
                found = hermetic.sandbox(self.RC + line + "\n", [], self.ALLOW)
                self.assertEqual(len(found), 1, found)
                self.assertIn("is the plain local sandbox's, which is gone", found[0])

    def test_a_shell_layer_program_entry_is_refused(self):
        found = hermetic.sandbox(self.RC, [], {**self.ALLOW, "mounts": {"/bin/bash": "the shell"}})
        self.assertEqual(len(found), 1, found)
        self.assertIn("a program of the shell layer, which is gone", found[0])

    def test_an_opt_out_is_refused_unless_its_label_or_kind_is_named(self):
        rows = [row(owner="//:tier", kind="_tier_test", tags=["no-sandbox"]),
                row(owner="//:docs", kind="_docrefs_test", tags=["external", "local"]),
                row(owner="//:gen", kind="genrule", tags=["no-sandbox", "manual"])]
        found = hermetic.sandbox(self.RC, rows, self.ALLOW)
        self.assertEqual(len(found), 1, found)
        self.assertIn("//:gen (genrule): `no-sandbox`", found[0])


class Execution(unittest.TestCase):
    """`--sandbox`: an action's `execution_requirements`, written in Starlark, is an opt-out the check reads."""

    def found(self, text: str, opt_outs: dict | None = None) -> list[str]:
        with tempfile.TemporaryDirectory() as tmp:
            bzl = Path(tmp) / "r.bzl"
            bzl.write_text(text)
            allow = {"opt_outs": {f"file:{bzl}": "why"} if opt_outs is not None else {}}
            return [line.replace(str(bzl), "r.bzl") for line in hermetic.execution([bzl], allow)]

    def test_an_opt_out_key_in_a_literal_is_refused_naming_the_file_entry(self):
        for key in ("no-sandbox", "no-remote-exec", "local", "no-cache"):
            with self.subTest(key):
                found = self.found("def f(ctx):\n    ctx.actions.run_shell(\n"
                                   f'        execution_requirements = {{"{key}": "1", "x": "{{}}"}},\n    )\n')
                self.assertEqual(len(found), 1, found)
                self.assertIn(f"r.bzl:3: an action's `execution_requirements` opts out of the hermetic sandbox ({key})",
                              found[0])
                self.assertIn("`file:r.bzl`", found[0])

    def test_a_module_s_file_is_named_by_its_repository_in_every_workspace(self):
        names = hermetic.file_names(Path("../fsla_devtools+/bazel/private/build/store.bzl"), module_is_main=False)
        self.assertEqual(names, {"file:../fsla_devtools+/bazel/private/build/store.bzl",
                                 "file:@fsla_devtools//bazel/private/build/store.bzl"})
        #: in this module's own workspace its files are the main repository's
        self.assertIn("file:@fsla_devtools//bazel/private/build/store.bzl",
                      hermetic.file_names(Path("bazel/private/build/store.bzl"), module_is_main=True))
        self.assertEqual(hermetic.file_names(Path("bazel/lab.bzl"), module_is_main=False), {"file:bazel/lab.bzl"})
        #: the default allowlist's entry is the store step's, by that name
        allow = json.loads((Path(__file__).resolve().parents[1] / "bazel" / "hermetic.json").read_text())
        self.assertIn("file:@fsla_devtools//bazel/private/build/store.bzl", allow["opt_outs"])

    def test_a_file_the_allowlist_names_passes(self):
        self.assertEqual(self.found('x = dict(execution_requirements = {"no-sandbox": "1"})\n', opt_outs={}), [])

    def test_a_requirement_that_is_no_opt_out_or_only_a_comment_passes(self):
        self.assertEqual(self.found('a = f(execution_requirements = {"supports-workers": "1", "cpu:4": ""})\n'), [])
        self.assertEqual(self.found('# execution_requirements = {"no-sandbox": "1"}\nx = 1  # execution_requirements=y\n'), [])
        self.assertEqual(self.found('s = "no-sandbox"\nt = ("local",)\n'), [])

    def test_a_requirement_that_is_no_literal_is_refused_as_unreadable(self):
        found = self.found("a = f(execution_requirements = REQS)\n")
        self.assertEqual(len(found), 1, found)
        self.assertIn("is no dict literal", found[0])

    def test_a_brace_inside_a_string_does_not_end_the_literal(self):
        found = self.found('a = f(execution_requirements = {"x": "}", "no-sandbox": "1"})\n')
        self.assertEqual(len(found), 1, found)


class Hermetic(unittest.TestCase):
    def test_a_machine_path_anywhere_in_an_action_is_refused(self):
        for found in (hermetic.actions([row(argv=[f"{HOME}/.cache/store/venvs/k/bin/python3", "x.py"])], ALLOW),
                      hermetic.actions([row(env={"PATH": f"{HOME}/bin"})], ALLOW),
                      hermetic.actions([row(mnemonic="FileWrite", content=f"export PATH={HOME}/venv/bin\n")], ALLOW)):
            self.assertEqual(len(found), 1, found)
            self.assertIn("a machine path", found[0])

    def test_a_machine_tool_is_refused_unless_the_allowlist_names_it(self):
        self.assertEqual(hermetic.actions([row(argv=["/bin/bash", "-c", "x"], env={"PATH": "/usr/bin"})], ALLOW), [])
        found = hermetic.actions([row(argv=["/usr/local/bin/gcc", "-c", "a.c"])], ALLOW)
        self.assertEqual(found, ["Action of //:t: a machine tool in the command line, not in the allowlist: "
                                 "/usr/local/bin/gcc"])

    def test_an_input_from_the_machine_s_detected_toolchain_is_refused(self):
        found = hermetic.actions([row(repositories=["rules_cc++cc_configure_extension+local_config_cc", "warpline+"])], ALLOW)
        self.assertEqual(found, ["Action of //:t: an input from the machine's repository local_config_cc, "
                                 "not in the allowlist"])

    def test_the_lockfile_s_machine_file_and_unnamed_variable_are_refused(self):
        lock = {"moduleExtensions": {"@@x+//:e.bzl%e": {"general": {"recordedInputs": [
            "FILE:@@x+//MODULE.bazel abc", "ENV:FSLA_OK 1", "ENV:HOME /x", "FILE:/etc/os-release def",
            "REPO_MAPPING:x+,y y+"]}}}}
        found = hermetic.lockfile(lock, ALLOW)
        self.assertEqual(len(found), 2, found)
        self.assertTrue(any("variable HOME" in f for f in found) and any("file /etc/os-release" in f for f in found))

    def test_a_repository_rule_s_machine_tool_is_refused_unless_named(self):
        with tempfile.TemporaryDirectory() as tmp:
            bzl = Path(tmp) / "r.bzl"
            bzl.write_text('def _impl(rctx):\n    git = rctx.which("git")\n    rctx.execute(["sha256sum", "f"])\n'
                           '    cc = rctx.which("gcc")\n    rctx.execute([rctx.path(rctx.attr.uv), "x"])\n')
            found = hermetic.sources([bzl], ALLOW)
        self.assertEqual(len(found), 2, found)
        self.assertTrue(any("`sha256sum`" in f for f in found) and any("`gcc`" in f for f in found))

    def test_an_allowlist_entry_states_its_reason_and_the_two_merge_in_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            first, second = Path(tmp) / "a.json", Path(tmp) / "b.json"
            first.write_text(json.dumps({"machine": {"/bin/bash": "the shell"}}))
            second.write_text(json.dumps({"tools": {"git": "the index"}}))
            allow = hermetic.merged([first, second])
            self.assertEqual((allow["machine"], allow["tools"]), ({"/bin/bash": "the shell"}, {"git": "the index"}))
            second.write_text(json.dumps({"tools": {"git": " "}}))
            with self.assertRaisesRegex(SystemExit, "states no reason"):
                hermetic.merged([first, second])


class Runs(unittest.TestCase):
    """THE RUNS (Blake, 2026-11-29: `bazel run` gets the opt-outs' treatment): an entry names a target of the gate's by
    label or rule kind, with why; one naming no target, and one whose target declares a need the terminal does not meet
    (the one capability match, `fsla_devtools.needs`), are refused."""

    ROWS = [{"owner": "@@//:dev_env", "kind": "py_environment", "needs": []},
            {"owner": "@@//tools:lab", "kind": "_tool_run", "needs": []},
            {"owner": "@@//measure:session.program", "kind": "_session_program",
             "needs": ["@@fsla_devtools+//platforms:sm_90a", "@@fsla_devtools+//platforms:gpu_exclusive"]},
            {"owner": "@@//tools:quiet", "kind": "_tool_run", "needs": ["@@fsla_devtools+//platforms:host_quiet"]}]

    def test_an_entry_names_a_target_of_the_gate_s_that_needs_nothing(self):
        allow = {"runs": {"//:dev_env": "writes the venv", "//tools:lab": "a page", "kind:_tool_run": "tools"}}
        self.assertEqual(hermetic.runs(self.ROWS[:2], allow), [])
        found = hermetic.runs(self.ROWS, {"runs": {"//measure:session.program": "x", "//:missing": "y", "rm -rf": "z",
                                                   "//tools:quiet": "w"}})
        self.assertEqual(len(found), 4, found)
        self.assertIn("declares the needs ['sm_90a', 'gpu_exclusive']", " ".join(found))
        self.assertIn("declares the needs ['host_quiet']", " ".join(found))
        self.assertIn("//:missing, which no target under the gate's targets is", " ".join(found))
        self.assertIn("'rm -rf', no target", " ".join(found))
        #: a kind's entry is refused where a target of its kind needs anything
        self.assertIn("declares the needs ['host_quiet']", " ".join(hermetic.runs(self.ROWS, {"runs": {
            "kind:_tool_run": "tools"}})))

    def test_an_entry_with_no_why_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            bare = Path(tmp) / "a.json"
            bare.write_text(json.dumps({"runs": {"//:dev_env": " "}}))
            with self.assertRaisesRegex(SystemExit, "states no reason"):
                hermetic.merged([bare])


class Needs(unittest.TestCase):
    """The one capability match's vocabulary is gpu.bzl's `NEEDS` and the platforms' architectures and grants."""

    def test_the_vocabulary_is_the_rules_and_the_platforms(self):
        from fsla_devtools import needs
        from fsla_devtools.graph import platforms

        #: gpu.bzl's `NEEDS` order: the architectures, a device of any of them, the grants
        self.assertEqual(needs.VOCABULARY, (*platforms.ARCHS.values(), platforms.DEVICE_NEED, *platforms.GRANTS))
        self.assertEqual(needs.unmet(["sm_90a", "gpu_device", "gpu_exclusive"], ["sm_90a", "gpu_exclusive"]), [])
        self.assertEqual(needs.unmet(["gpu_device", "host_quiet"], needs.TERMINAL), ["gpu_device", "host_quiet"])
        self.assertEqual(needs.needs_of(["@@fsla_devtools+//platforms:sm_86", "//platforms:serves_sm_86", "//x:y"]),
                         ["sm_86"])


if __name__ == "__main__":
    unittest.main()
