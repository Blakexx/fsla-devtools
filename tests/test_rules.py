"""The rules and specs (`fsla_devtools.rules`): the gate's check refusing each planted bad file, the edit hook showing a
doc once a session and agent and again after a compaction, the brief's one-liners, and this repository passing."""
from __future__ import annotations

import io
import json
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from fsla_devtools.rules import FormError, glob_match, parse
from fsla_devtools.rules.__main__ import statements
from fsla_devtools.rules.check import check
from fsla_devtools.rules.hook import main as hook_main

ROOT = Path(__file__).resolve().parents[1]

RULE = """---
id: kernels/uniform-switch
rule: Every CTA-uniform branch on structure is a uniform switch.
applies-to:
  - "src/**/*.cuh"
enforced-by: //tools:drift_guards
---
## Good
uniform_switch(arm, ...)
## Bad
if (arm == 2) { ... }
"""
SPEC = """---
id: carry/launch
spec: The carry launches one CTA an SM.
applies-to: src/carry/*.cuh
---
## What
One CTA an SM.
## Why
The owner's ruling: latency hiding is the kernel's job.
"""


def repo(files: dict[str, str]) -> Path:
    """A git repository in a fresh folder holding `files`, all tracked."""
    root = Path(tempfile.mkdtemp())
    for path, text in files.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(text)
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    subprocess.run(["git", "-C", str(root), "add", "-A"], check=True)
    return root


TREE = {"src/carry/carry.cuh": "", "src/intra/intra.cuh": "", "README.md": "", "docs/guides/switch.md": ""}


class Form(unittest.TestCase):
    def test_a_rule_and_a_spec_parse(self):
        rule = parse(RULE, "docs/rules/kernels/uniform-switch.md")
        self.assertEqual((rule.kind, rule.id, rule.applies_to), ("rule", "kernels/uniform-switch", ("src/**/*.cuh",)))
        spec = parse(SPEC, "docs/specs/carry/launch.md")
        self.assertEqual((spec.kind, spec.applies_to, spec.enforced_by), ("spec", ("src/carry/*.cuh",), ""))

    def test_globs(self):
        self.assertTrue(glob_match("src/**/*.cuh", "src/carry/a.cuh"))
        self.assertTrue(glob_match("src/**/*.cuh", "src/a.cuh"))
        self.assertTrue(glob_match("**", "a/b/c"))
        self.assertTrue(glob_match("docs/**", "docs/a/b.md"))
        self.assertFalse(glob_match("src/*.cuh", "src/carry/a.cuh"))
        self.assertFalse(glob_match("README.md", "docs/README.md"))
        self.assertTrue(glob_match("**/*.md", "docs/README.md"))
        self.assertTrue(glob_match("src/?.h", "src/a.h"))


class Check(unittest.TestCase):
    def refusals(self, files: dict[str, str]) -> list[str]:
        return check(repo({**TREE, **files}))[1]

    def test_a_clean_tree_passes_with_the_shared_rules(self):
        docs, refusals = check(repo({**TREE, "docs/rules/kernels/uniform-switch.md": RULE,
                                     "docs/specs/carry/launch.md": SPEC}))
        self.assertEqual(refusals, [])
        self.assertEqual(sorted(d.id for d in docs if not d.shared), ["carry/launch", "kernels/uniform-switch"])
        self.assertTrue(any(d.shared for d in docs))

    def assert_refused(self, files: dict[str, str], *words: str):
        found = self.refusals(files)
        self.assertEqual(len(found), 1, found)
        for word in words:
            self.assertIn(word, found[0])

    def test_no_front_matter(self):
        self.assert_refused({"docs/rules/a.md": "# A rule\n"}, "docs/rules/a.md:1", "no front matter")

    def test_an_unclosed_front_matter(self):
        self.assert_refused({"docs/rules/a.md": "---\nid: a\n"}, "never closed")

    def test_an_unknown_key(self):
        self.assert_refused({"docs/rules/a.md": RULE.replace("enforced-by:", "owner: me\nenforced-by:")},
                            "`owner` is no key")

    def test_a_rule_naming_no_enforcement(self):
        self.assert_refused({"docs/rules/a.md": RULE.replace("enforced-by: //tools:drift_guards\n", "")},
                            "names `enforced-by`")

    def test_a_review_with_no_reason(self):
        self.assert_refused({"docs/rules/a.md": RULE.replace("//tools:drift_guards", "review:")}, "why the rule")

    def test_a_rule_with_no_bad_example(self):
        self.assert_refused({"docs/rules/a.md": RULE.replace("## Bad", "## Also")}, "missing Bad")

    def test_a_spec_with_no_why(self):
        self.assert_refused({"docs/specs/a.md": SPEC.replace("## Why", "## Because")}, "missing Why")

    def test_both_kinds_or_neither(self):
        self.assert_refused({"docs/rules/a.md": RULE.replace("rule: ", "spec: x\nrule: ")}, "exactly one")

    def test_a_bad_id(self):
        self.assert_refused({"docs/rules/a.md": RULE.replace("id: kernels/uniform-switch", "id: Uniform Switch")},
                            "lowercase words")

    def test_a_spec_under_rules(self):
        self.assert_refused({"docs/rules/a.md": SPEC}, "a spec sits under docs/specs/")

    def test_a_stale_path(self):
        self.assert_refused({"docs/rules/a.md": RULE.replace("src/**/*.cuh", "csrc/old/**")},
                            "`csrc/old/**` matches no tracked file")

    def test_one_stale_glob_among_live_ones(self):
        stale = RULE.replace('  - "src/**/*.cuh"\n', '  - "src/**/*.cuh"\n  - "gone.py"\n')
        self.assert_refused({"docs/rules/a.md": stale}, "`gone.py`")

    def test_a_duplicate_id(self):
        self.assert_refused({"docs/rules/a.md": RULE, "docs/rules/b.md": RULE}, "id `kernels/uniform-switch`")

    def test_an_id_a_shared_rule_holds(self):
        self.assert_refused({"docs/rules/a.md": RULE.replace("kernels/uniform-switch", "documentation/current-state")},
                            "is also shared/documentation/current-state.md's")

    def test_a_guide_the_tree_does_not_hold(self):
        self.assertEqual(self.refusals({"docs/rules/a.md": RULE.replace("---\n##", "guide: docs/guides/switch.md\n---\n##")}),
                         [])
        self.assert_refused({"docs/rules/a.md": RULE.replace("---\n##", "guide: docs/guides/gone.md\n---\n##")},
                            "guide `docs/guides/gone.md`")

    def test_an_untracked_rule_is_not_the_gates(self):
        root = repo({**TREE, "docs/rules/a.md": RULE})
        (root / "docs/rules/b.md").write_text("not a rule")
        self.assertEqual(check(root)[1], [])

    def test_the_shared_rules_parse(self):
        self.assertEqual(check(repo(TREE))[1], [])


class Hook(unittest.TestCase):
    def setUp(self):
        self.root = repo({**TREE, "docs/rules/kernels/uniform-switch.md": RULE, "docs/specs/carry/launch.md": SPEC})
        state = tempfile.mkdtemp()
        patch = mock.patch.dict(os.environ, {"FSLA_RULES_STATE": state})
        patch.start()
        self.addCleanup(patch.stop)

    def call(self, path: str, session="s1", agent=None, tool="Edit", event="PreToolUse", source=None) -> str:
        call = {"session_id": session, "hook_event_name": event, "tool_name": tool,
                "tool_input": {"file_path": str(self.root / path)}}
        if agent:
            call["agent_id"] = agent
        if source:
            call["source"] = source
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(hook_main(self.root, io.StringIO(json.dumps(call))), 0)
        text = out.getvalue()
        return json.loads(text)["hookSpecificOutput"]["additionalContext"] if text else ""

    def test_the_first_edit_shows_every_doc_in_full(self):
        shown = self.call("src/carry/carry.cuh")
        self.assertIn("== rule kernels/uniform-switch: Every CTA-uniform", shown)
        self.assertIn("uniform_switch(arm, ...)", shown)
        self.assertIn("(enforced by //tools:drift_guards)", shown)
        self.assertIn("== spec carry/launch: The carry launches", shown)
        self.assertIn("latency hiding is the kernel's job", shown)
        self.assertIn("documentation/fresh-with-every-change", shown)

    def test_once_a_session_never_again(self):
        self.assertTrue(self.call("src/carry/carry.cuh"))
        self.assertEqual(self.call("src/carry/carry.cuh"), "")
        #: another path in the same docs' scope shows nothing; one in a new doc's scope shows that doc alone
        self.assertEqual(self.call("src/intra/intra.cuh"), "")
        readme = self.call("README.md")
        self.assertIn("documentation/current-state", readme)
        self.assertNotIn("fresh-with-every-change", readme)

    def test_each_agent_and_session_its_own(self):
        self.assertTrue(self.call("src/carry/carry.cuh"))
        self.assertIn("kernels/uniform-switch", self.call("src/carry/carry.cuh", agent="a1"))
        self.assertEqual(self.call("src/carry/carry.cuh", agent="a1"), "")
        self.assertIn("kernels/uniform-switch", self.call("src/carry/carry.cuh", session="s2"))

    def test_a_compaction_shows_them_again(self):
        self.assertTrue(self.call("src/carry/carry.cuh"))
        self.assertTrue(self.call("src/carry/carry.cuh", agent="a1"))
        self.assertEqual(self.call("", event="SessionStart", tool=None, source="compact"), "")
        self.assertIn("kernels/uniform-switch", self.call("src/carry/carry.cuh"))
        #: the main thread's compaction leaves the subagent's context, and its shown set, alone
        self.assertEqual(self.call("src/carry/carry.cuh", agent="a1"), "")

    def test_a_resume_keeps_the_shown_set(self):
        self.assertTrue(self.call("src/carry/carry.cuh"))
        self.call("", event="SessionStart", tool=None, source="resume")
        self.assertEqual(self.call("src/carry/carry.cuh"), "")

    def test_an_edited_doc_is_shown_again(self):
        self.assertTrue(self.call("src/carry/carry.cuh"))
        doc = self.root / "docs/specs/carry/launch.md"
        doc.write_text(doc.read_text().replace("one CTA an SM", "one CTA an SM, persistent"))
        shown = self.call("src/carry/carry.cuh")
        self.assertIn("carry/launch", shown)
        self.assertNotIn("kernels/uniform-switch", shown)

    def test_nothing_for_other_tools_and_paths(self):
        self.assertEqual(self.call("src/carry/carry.cuh", tool="Read"), "")
        self.assertEqual(self.call("../elsewhere/x.cuh"), "")

    def test_a_broken_call_says_nothing(self):
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(hook_main(self.root, io.StringIO("not json")), 0)
        self.assertEqual(out.getvalue(), "")


class ForBriefs(unittest.TestCase):
    def test_one_line_a_doc_for_files_and_folders(self):
        root = repo({**TREE, "docs/rules/kernels/uniform-switch.md": RULE, "docs/specs/carry/launch.md": SPEC})
        lines = statements(root, [str(root / "src/carry")])
        self.assertIn("rule kernels/uniform-switch: Every CTA-uniform branch on structure is a uniform switch.", lines)
        self.assertIn("spec carry/launch: The carry launches one CTA an SM.", lines)
        self.assertLess(lines.index("rule documentation/fresh-with-every-change: A change that makes a doc's statement "
                                    "untrue updates that doc in the same change."),
                        lines.index("spec carry/launch: The carry launches one CTA an SM."))
        self.assertEqual([x for x in statements(root, [str(root / "src/intra/intra.cuh")]) if "carry/" in x], [])


class ThisRepository(unittest.TestCase):
    def test_the_shared_rules_are_in_form(self):
        for path in sorted((ROOT / "fsla_devtools" / "rules" / "shared").rglob("*.md")):
            try:
                parse(path.read_text(), str(path), shared=True)
            except FormError as ex:
                self.fail(str(ex))
