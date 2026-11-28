"""The Starlark layout lint (`fsla_devtools.starlark_layout`): each refusal on a planted file, and this module's own
Starlark passing."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from fsla_devtools.starlark_layout import canonical, check, main

ROOT = Path(__file__).resolve().parents[1]

MIXED = 'r = rule(implementation = _i)\nx = repository_rule(implementation = _j)\n'
REPO_LOADING = 'load("//bazel:defs.bzl", "tree_test")\nx = repository_rule(implementation = _j)\n'
REPO_OK = ('load("@fsla_devtools//bazel/private/repo:common.bzl", "named")\n'
           'load("@bazel_tools//tools/build_defs/repo:http.bzl", "http_archive")\n'
           'x = repository_rule(implementation = _j)\n')
DEFS_DEFINES = 'r = rule(implementation = _i)\n'
DEFS_REEXPORTS = 'load("//bazel/private/build:tree.bzl", _tree_test = "tree_test")\ntree_test = _tree_test\n'


class StarlarkLayout(unittest.TestCase):
    def test_a_file_with_build_and_repository_rules_is_refused(self):
        found = check("bazel/mixed.bzl", MIXED, "fsla")
        self.assertEqual(len(found), 1)
        self.assertIn("bazel/mixed.bzl", found[0])
        self.assertIn("bazel/private/repo/", found[0])

    def test_a_repository_rule_loads_only_the_helper(self):
        found = check("bazel/private/repo/x.bzl", REPO_LOADING, "fsla")
        self.assertEqual(len(found), 1)
        self.assertIn("//bazel:defs.bzl", found[0])
        self.assertEqual(check("bazel/private/repo/x.bzl", REPO_OK, "fsla"), [])

    def test_the_helper_by_a_relative_label_inside_fsla_devtools(self):
        self.assertEqual(canonical(":common.bzl", "bazel/private/repo/pinned.bzl", "fsla_devtools"),
                         "@fsla_devtools//bazel/private/repo:common.bzl")
        #: the same spelling in another module is that module's own file, not the helper
        self.assertNotEqual(canonical(":common.bzl", "bazel/private/repo/pinned.bzl", "fsla"),
                            "@fsla_devtools//bazel/private/repo:common.bzl")

    def test_a_public_defs_bzl_only_reexports(self):
        self.assertEqual(len(check("bazel/defs.bzl", DEFS_DEFINES, "fsla")), 1)
        self.assertEqual(check("bazel/defs.bzl", DEFS_REEXPORTS, "fsla"), [])
        #: a file named defs.bzl under private/ is an implementation, not the public file
        self.assertEqual(check("bazel/private/defs.bzl", DEFS_DEFINES, "fsla"), [])

    def test_this_modules_starlark_keeps_the_layout(self):
        sources = sorted(str(p.relative_to(ROOT)) for p in (ROOT / "bazel").rglob("*.bzl"))
        with tempfile.TemporaryDirectory() as tmp:
            listing = Path(tmp) / "sources"
            listing.write_text("\n".join(sources) + "\n")
            cwd = os.getcwd()
            os.chdir(ROOT)
            try:
                self.assertEqual(main(["--sources", str(listing), "--module", "fsla_devtools"]), 0)
            finally:
                os.chdir(cwd)


if __name__ == "__main__":
    unittest.main()
