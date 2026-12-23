"""The shared pull-request title, patch form and protected-prefix checks."""

from __future__ import annotations

import pytest

from greenhouses.core import is_format_patch, patch_paths, touches_prefix, valid_title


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
