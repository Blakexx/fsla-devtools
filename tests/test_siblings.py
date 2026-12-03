"""The pinned siblings (fsla_devtools.siblings): a module's pins of fsla-org repositories are read from its git_override,
environment.bundle and archive forms, under either owner name, a comment's pin and a foreign repository's are not pins, and
a repository pinned at two commits has both."""
from __future__ import annotations

import unittest

from fsla_devtools import siblings

A, B, C = "a" * 40, "b" * 40, "c" * 40

MODULE = f'''
# git_override(module_name = "x", remote = "https://github.com/fsla-org/ghost.git", commit = "{C}")
git_override(
    module_name = "fsla_devtools",
    commit = "{A}",
    remote = "https://github.com/fsla-org/fsla-devtools.git",
)
environment.bundle(
    name = "reference",
    commit = "{B}",
    remote = "https://github.com/fsla-org/fsla.git",
)
environment.bundle(name = "again", remote = "https://github.com/fsla-org/fsla.git", commit = "{A}")
git_override(module_name = "other", commit = "{C}", remote = "https://github.com/someone/else.git")
http_archive(
    name = "fla",
    urls = ["https://github.com/Blakexx/flash-linear-attention/archive/{C}.tar.gz"],
)
http_archive(name = "foreign", urls = ["https://github.com/someone/else/archive/{C}.tar.gz"])
'''


class Pins(unittest.TestCase):
    def test_every_form_under_either_owner(self):
        self.assertEqual(siblings.pins(MODULE), {"fsla-devtools": [A], "fsla": [B, A], "flash-linear-attention": [C]})

    def test_no_pins(self):
        self.assertEqual(siblings.pins('module(name = "x")\n'), {})


if __name__ == "__main__":
    unittest.main()
