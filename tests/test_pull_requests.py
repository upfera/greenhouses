"""The shared pull-request title, patch form and protected-prefix checks."""

from __future__ import annotations

import pytest

from greenhouses.core import is_format_patch, patch_paths, touches_prefix, valid_title
from greenhouses.core.pull_requests import _decode_quoted, _diff_paths, _line_path


@pytest.mark.parametrize(
    "title",
    [
        "feat: add a thing",
        "fix(parser): handle spaces",
        "docs!: breaking docs",
        "chore(deps)!: update deps",
        "revert: undo",
    ],
)
def test_valid_title_accepts_conventional_commits(title: str) -> None:
    assert valid_title(title)


@pytest.mark.parametrize(
    "title",
    [
        "",
        "update thing",
        "Feat: wrong case",
        "feat add without colon",
        "feat: ",
        "feat(()): x",
        "feat: line\nbreak",
        "other: type",
    ],
)
def test_valid_title_rejects_non_conforming_titles(title: str) -> None:
    assert not valid_title(title)


def test_format_patch_requires_mail_header_and_diff() -> None:
    assert is_format_patch("From abc\n\ndiff --git a/x b/x\n")
    assert not is_format_patch("diff --git a/x b/x\n")
    assert not is_format_patch("From abc\n\nno diff here\n")


def test_patch_paths_reads_diff_file_and_rename_headers() -> None:
    patch = (
        "From abc\n\n"
        "diff --git a/one.py b/two.py\n"
        "rename from old.py\n"
        "copy to new.py\n"
        "--- a/third.py\n"
        "+++ b/fourth.py\n"
    )
    assert patch_paths(patch) == (
        "fourth.py",
        "new.py",
        "old.py",
        "one.py",
        "third.py",
        "two.py",
    )


def test_touches_prefix_matches_exact_and_children_only() -> None:
    exact = "From abc\n\ndiff --git a/.github b/.github\n"
    child = "From abc\n\ndiff --git a/.github/workflows/x.yml b/.github/workflows/x.yml\n"
    sibling = "From abc\n\ndiff --git a/.githubx/a b/.githubx/a\n"
    assert touches_prefix(exact, ".github")
    assert touches_prefix(child, ".github")
    assert not touches_prefix(sibling, ".github")
    assert not touches_prefix("From abc\n\nno diff\n", ".github")


def test_quoted_paths_are_decoded_and_checked() -> None:
    patch = (
        "From abc\n\n"
        'diff --git "a/.github/workflows/\\303\\274.yml" '
        '"b/.github/workflows/\\303\\274.yml"\n'
        "--- /dev/null\n"
        '+++ "b/.github/workflows/\\303\\274.yml"\n'
        "@@ -0,0 +1 @@\n"
        "+x\n"
    )
    assert touches_prefix(patch, ".github")
    assert ".github/workflows/ü.yml" in patch_paths(patch)


def test_escaped_characters_are_decoded_in_quoted_paths() -> None:
    decoded = _decode_quoted(r'"a/\303\251\t\"x\\\n"', 0)
    assert decoded is not None
    assert decoded[0] == 'a/é\t"x\\\n'
    assert _decode_quoted('"unterminated', 0) is None
    assert _decode_quoted(r'"bad\z"', 0) is None
    assert _decode_quoted(r'"short\77"', 0) is None
    assert _decode_quoted(r'"too\777"', 0) is None
    assert _line_path("plain path.txt") == "plain path.txt"
    assert _line_path("") is None
    assert _line_path('"quoted" trailing') is None
    assert _line_path('"a/x"') == "a/x"


def test_unquoted_paths_with_spaces_are_checked() -> None:
    patch = (
        "From abc\n\n"
        "diff --git a/.github/my file.yml b/.github/my file.yml\n"
        "--- a/.github/my file.yml\n"
        "+++ b/.github/my file.yml\n"
        "@@ -1 +1 @@\n"
        "-old\n"
        "+new\n"
    )
    assert touches_prefix(patch, ".github")
    assert ".github/my file.yml" in patch_paths(patch)
    quoted_tail = 'From abc\n\ndiff --git a/plain "b/.github/x"\n'
    assert touches_prefix(quoted_tail, ".github")
    assert _diff_paths('a/one "c/other"') is None
    assert _diff_paths('a/one "b/unterminated') is None
    assert _diff_paths("a/ b/x") is None


def test_unparseable_headers_are_treated_as_protected() -> None:
    bad_diff = 'From abc\n\ndiff --git "b/x" "b/y"\n'
    assert touches_prefix(bad_diff, ".github")
    assert patch_paths(bad_diff) == ()
    assert touches_prefix('From abc\n\ndiff --git "a/x" "b/y\n', ".github")
    assert touches_prefix('From abc\n\ndiff --git "a/x"b/y\n', ".github")
    assert touches_prefix("From abc\n\ndiff --git b/x b/y\n", ".github")
    assert touches_prefix('From abc\n\ndiff --git "a/x" c/y\n', ".github")
    assert touches_prefix('From abc\n\ndiff --git "a/.github/x" "b/.github/x"\n', ".github")
    assert not touches_prefix('From abc\n\ndiff --git "a/x" "b/y"\n', ".github")
    assert touches_prefix("From abc\n\n--- \n+++ \nrename from \n", ".github")
    assert not touches_prefix("From abc\n\n--- a/x\n+++ b/y\nrename from z\n", ".github")
    assert touches_prefix('From abc\n\ndiff --git a/x b/y\n--- "bad\n', ".github")
    assert touches_prefix('From abc\n\ndiff --git a/x b/y\nrename from "bad\n', ".github")
    assert touches_prefix('From abc\n\ndiff --git a/x b/y\n+++ "bad\n', ".github")


def test_hunk_lines_are_not_read_as_file_headers() -> None:
    patch = (
        "From abc\n\n"
        "diff --git a/x b/x\n"
        "--- a/x\n"
        "+++ b/x\n"
        "@@ -1 +1 @@\n"
        "--- a/.github/workflows/ci.yml\n"
        "+++ b/.github/workflows/ci.yml\n"
        "diff --git a/y b/y\n"
    )
    assert patch_paths(patch) == ("x", "y")
    assert not touches_prefix(patch, ".github")


def test_traditional_diff_section_after_hunk_is_checked() -> None:
    patch = (
        "From abc\n\n"
        "diff --git a/a.txt b/a.txt\n"
        "new file mode 100644\n"
        "--- /dev/null\n"
        "+++ b/a.txt\n"
        "@@ -0,0 +1 @@\n"
        "+hello\n"
        "--- a/.github/workflows/ci.yml\n"
        "+++ b/.github/workflows/ci.yml\n"
        "@@ -0,0 +1 @@\n"
        "+x\n"
    )
    assert touches_prefix(patch, ".github")
    assert ".github/workflows/ci.yml" in patch_paths(patch)


def test_truncated_or_malformed_hunks_are_treated_as_protected() -> None:
    truncated = (
        "From abc\n\n"
        "diff --git a/a.txt b/a.txt\n"
        "--- a/a.txt\n"
        "+++ b/a.txt\n"
        "@@ -1,3 +1,3 @@\n"
        "-only one line\n"
        "--- a/.github/workflows/ci.yml\n"
        "+++ b/.github/workflows/ci.yml\n"
    )
    assert touches_prefix(truncated, ".github")
    malformed = "From abc\n\ndiff --git a/a.txt b/a.txt\n@@ not a hunk\n"
    assert touches_prefix(malformed, ".github")
    broken_diff = (
        "From abc\n\ndiff --git a/a.txt b/a.txt\n@@ -1 +1 @@\n-old\n+new\n"
        "diff --git a/b.txt b/b.txt\n"
    )
    assert not touches_prefix(broken_diff, ".github")


def test_hunk_body_counts_cover_context_no_newline_and_trailing_headers() -> None:
    context_patch = (
        "From abc\n\n"
        "diff --git a/a.txt b/a.txt\n"
        "--- a/a.txt\n"
        "+++ b/a.txt\n"
        "@@ -1,3 +1,3 @@\n"
        " context\n"
        "-removed\n"
        "+added\n"
        "\\ No newline at end of file\n"
        " \n"
        "--- a/.github/workflows/ci.yml\n"
        "+++ b/.github/workflows/ci.yml\n"
        "@@ -0,0 +1 @@\n"
        "+x\n"
    )
    assert touches_prefix(context_patch, ".github")
    empty_context = "From abc\n\ndiff --git a/a.txt b/a.txt\n@@ -1,2 +1,2 @@\n first\n\n"
    assert patch_paths(empty_context) == ("a.txt",)
    assert not touches_prefix(empty_context, ".github")


def test_truncated_hunks_and_unrecognised_hunk_lines_are_protected() -> None:
    hunk_before_diff = (
        "From abc\n\n"
        "diff --git a/a.txt b/a.txt\n"
        "@@ -1,2 +1,2 @@\n"
        "-old\n"
        "diff --git a/b.txt b/b.txt\n"
    )
    assert touches_prefix(hunk_before_diff, ".github")
    hunk_before_header = (
        "From abc\n\ndiff --git a/a.txt b/a.txt\n@@ -1,2 +1,2 @@\n@@ -5 +5 @@\n-old\n+new\n"
    )
    assert touches_prefix(hunk_before_header, ".github")
    bad_hunk_line = "From abc\n\ndiff --git a/a.txt b/a.txt\n@@ -1,2 +1,2 @@\n?not a hunk line\n"
    assert touches_prefix(bad_hunk_line, ".github")
