"""Offline tests for the review-only source-diff guard.

The parser is the only place where model-provided text can influence a write, so
these tests cover the paths, the hunk arithmetic and the context checks that must
reject a bad diff before any file is touched.

Run from the repository root:

    .venv/bin/python -m unittest discover -s backend/tests -t backend -v
"""
import unittest

from app.agent import core


ORIGINAL = """line one
line two
line three
line four
"""


def diff(hunk: str, path: str = "frontend/app.js") -> str:
    return f"--- a/{path}\n+++ b/{path}\n{hunk}"


class DiffParserTests(unittest.TestCase):
    def test_single_hunk_replaces_one_line(self):
        patch = diff("@@ -2,2 +2,2 @@\n line two\n-line three\n+line three changed\n")
        self.assertEqual(core._parse_code_diff(patch, ORIGINAL, "frontend/app.js"),
                         "line one\nline two\nline three changed\nline four\n")

    def test_added_line_that_starts_with_plus_plus_is_content(self):
        # "+++ ..." would look like a file header; inside a hunk with counts it is
        # an added line whose text begins with "++".
        patch = diff("@@ -1,1 +1,2 @@\n line one\n+++ not a header\n")
        self.assertEqual(core._parse_code_diff(patch, ORIGINAL, "frontend/app.js"),
                         "line one\n++ not a header\nline two\nline three\nline four\n")

    def test_wrong_context_is_rejected(self):
        patch = diff("@@ -2,1 +2,1 @@\n-this line does not exist\n+replacement\n")
        with self.assertRaises(ValueError):
            core._parse_code_diff(patch, ORIGINAL, "frontend/app.js")

    def test_mismatched_hunk_count_is_rejected(self):
        patch = diff("@@ -2,3 +2,1 @@\n line two\n-line three\n")
        with self.assertRaises(ValueError):
            core._parse_code_diff(patch, ORIGINAL, "frontend/app.js")

    def test_header_path_must_match_the_requested_file(self):
        patch = diff("@@ -1,1 +1,1 @@\n-line one\n+line one!\n", path="frontend/other.js")
        with self.assertRaises(ValueError):
            core._parse_code_diff(patch, ORIGINAL, "frontend/app.js")

    def test_new_and_deleted_files_are_rejected(self):
        patch = "--- /dev/null\n+++ b/frontend/app.js\n@@ -0,0 +1,1 @@\n+new file\n"
        with self.assertRaises(ValueError):
            core._parse_code_diff(patch, ORIGINAL, "frontend/app.js")

    def test_emptying_a_file_is_rejected(self):
        patch = diff("@@ -1,4 +1,0 @@\n-line one\n-line two\n-line three\n-line four\n")
        with self.assertRaises(ValueError):
            core._parse_code_diff(patch, ORIGINAL, "frontend/app.js")

    def test_crlf_files_keep_their_line_endings(self):
        original = "first\r\nsecond\r\n"
        patch = diff("@@ -1,2 +1,2 @@\n first\n-second\n+changed\n", path="frontend/sw.js")
        self.assertEqual(core._parse_code_diff(patch, original, "frontend/sw.js"),
                         "first\r\nchanged\r\n")


class CodePathGuardTests(unittest.TestCase):
    def test_path_traversal_is_rejected(self):
        for candidate in ("../etc/passwd", "frontend/../backend/app/main.py", "/etc/passwd",
                          "frontend\\app.js", "./frontend/app.js", ""):
            with self.subTest(candidate=candidate), self.assertRaises(ValueError):
                core._code_target(candidate)

    def test_files_outside_the_allowlist_are_rejected(self):
        for candidate in ("README.md", "backend/requirements.txt", "render.yaml"):
            with self.subTest(candidate=candidate), self.assertRaises(ValueError):
                core._code_target(candidate)

    def test_allowlisted_existing_file_resolves_inside_the_project(self):
        target, relative = core._code_target("frontend/app.js")
        self.assertEqual(relative, "frontend/app.js")
        self.assertTrue(str(target).endswith("frontend/app.js"))


if __name__ == "__main__":
    unittest.main()
