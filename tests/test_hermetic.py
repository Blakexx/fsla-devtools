"""The hermetic check (`fsla_devtools.hermetic`) fires on each thing it refuses and passes what the allowlist names:
a machine path, a machine tool, the machine's detected repository, a machine file or variable a module extension
recorded, a repository rule's machine tool, and a detectable C++ toolchain. `python -m unittest tests.test_hermetic`"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from fsla_devtools import hermetic, shell_layer

#: a home directory, spelled so this file carries none (the tripwire reads it)
HOME = "/" + "home" + "/someone"
ALLOW = {"machine": {"/bin/bash": "the shell", "/usr/bin": "the path"}, "repositories": {}, "environment": {"FSLA_OK": "ok"},
         "tools": {"git": "the index"}}


def row(**fields) -> dict:
    return {"owner": "//:t", "mnemonic": "Action", "argv": [], "env": {}, **fields}


class Sandbox(unittest.TestCase):
    """`--sandbox`: the workspace's rc holds the hermetic sandbox, its mounts are named, its opt-outs are named."""

    RC = "".join(f"build {flag}\n" for flag in hermetic.SANDBOX_FLAGS)
    ALLOW = {"mounts": {"/bin/bash": "the shell", "host:/dev/nvidia0": "the card"},
             "opt_outs": {"kind:_tier_test": "the locks", "//:docs": "the history"}}
    SET, OTHER = "ab" * 32, "cd" * 32

    def mount(self, pair: str) -> list[str]:
        return hermetic.sandbox(self.RC + f"build --sandbox_add_mount_pair={pair}\n", [], self.ALLOW, self.SET)

    def test_an_rc_with_the_sandbox_and_named_mounts_passes(self):
        rc = self.RC + "".join(f"build {line}\n" for line in shell_layer.lines(self.SET))
        self.assertEqual(hermetic.sandbox(rc, [], self.ALLOW, self.SET), [])
        self.assertEqual(self.mount("/dev/nvidia0"), [])

    def test_a_missing_flag_is_refused_naming_it(self):
        found = hermetic.sandbox("build --spawn_strategy=linux-sandbox,local\n", [], self.ALLOW)
        self.assertEqual(len(found), 2)
        self.assertTrue(all("the hermetic sandbox is off" in f for f in found))

    def test_the_machine_s_shell_is_refused_naming_the_set_s_line(self):
        self.assertEqual(self.mount("/bin"), [
            ".bazelrc: mounts the machine's /bin into every sandbox, which no `mounts` entry names (`host:/bin`) with "
            f"why: the shell layer's is `--sandbox_add_mount_pair={shell_layer.ROOT}/{self.SET}/bin:/bin`"])

    def test_a_set_s_line_of_another_set_or_off_its_directories_is_refused(self):
        self.assertIn("from the shell layer's set cdcdcdcdcdcd, not abababababab",
                      self.mount(f"{shell_layer.ROOT}/{self.OTHER}/bin:/bin")[0])
        for pair in (f"{shell_layer.ROOT}/{self.SET}/etc:/etc", f"{shell_layer.ROOT}/{self.SET}/usr/bin:/bin"):
            with self.subTest(pair):
                self.assertIn("a line mounts one of the set's directories", self.mount(pair)[0])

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


if __name__ == "__main__":
    unittest.main()
