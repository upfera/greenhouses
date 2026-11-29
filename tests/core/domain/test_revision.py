"""Tests for the revision domain function."""

import hashlib
import json
from collections.abc import Iterator

import pytest

from greenhouses.core.domain.revision import compute_revision

GOLDEN_CANONICAL = '["Issue: café","open",["bug","urgent"],"Line 1\\nLine 2"]'
GOLDEN_DIGEST = "4bd694d122eaf5e7644d8a04d79c967b42590953ea2a0e310e459a735fd1aa48"


def test_identical_input_gives_identical_digest() -> None:
    first = compute_revision("Title", "open", ["bug", "urgent"], "Body")
    second = compute_revision("Title", "open", ["bug", "urgent"], "Body")
    assert first == second


def test_label_order_does_not_change_digest() -> None:
    assert compute_revision("Title", "open", ["urgent", "bug"], "Body") == compute_revision(
        "Title", "open", ["bug", "urgent"], "Body"
    )


def test_duplicate_labels_are_preserved() -> None:
    assert compute_revision("Title", "open", ["bug", "bug"], "Body") != compute_revision(
        "Title", "open", ["bug"], "Body"
    )


def test_changing_each_field_changes_digest() -> None:
    reference = compute_revision("Title", "open", ["bug"], "Body")
    assert compute_revision("Other", "open", ["bug"], "Body") != reference
    assert compute_revision("Title", "closed", ["bug"], "Body") != reference
    assert compute_revision("Title", "open", ["feature"], "Body") != reference
    assert compute_revision("Title", "open", ["bug"], "Other") != reference


@pytest.mark.parametrize(
    ("left", "right"),
    [
        # title / state
        (("ab", "c", [], ""), ("a", "bc", [], "")),
        # title / labels
        (("a", "", ["bc"], ""), ("ab", "", ["c"], "")),
        # state / labels
        (("", "a", ["bc"], ""), ("", "ab", ["c"], "")),
        # labels / body
        (("", "", ["a"], "bc"), ("", "", ["ab"], "c")),
        # title / body
        (("ab", "", [], "c"), ("a", "", [], "bc")),
        # state / body
        (("", "ab", [], "c"), ("", "a", [], "bc")),
    ],
)
def test_field_boundaries_are_unambiguous(
    left: tuple[str, str, list[str], str],
    right: tuple[str, str, list[str], str],
) -> None:
    assert compute_revision(*left) != compute_revision(*right)


def test_swapping_values_between_fields_changes_digest() -> None:
    assert compute_revision("Issue", "open", [], "") != compute_revision("open", "Issue", [], "")


def test_unicode_is_not_normalised() -> None:
    precomposed = "caf\u00e9"
    decomposed = "cafe\u0301"
    assert compute_revision(precomposed, "open", [], "") != compute_revision(
        decomposed, "open", [], ""
    )


def test_whitespace_and_line_endings_change_digest() -> None:
    assert compute_revision("a b", "open", [], "") != compute_revision("a  b", "open", [], "")
    assert compute_revision("Title", "open", [], "a\nb") != compute_revision(
        "Title", "open", [], "a\r\nb"
    )


def test_generator_is_accepted() -> None:
    def labels() -> Iterator[str]:
        yield "urgent"
        yield "bug"

    assert compute_revision("Title", "open", labels(), "Body") == compute_revision(
        "Title", "open", ["bug", "urgent"], "Body"
    )


def test_inputs_are_not_mutated() -> None:
    labels = ["urgent", "bug"]
    compute_revision("Title", "open", labels, "Body")
    assert labels == ["urgent", "bug"]


def test_golden_vector() -> None:
    result = compute_revision("Issue: café", "open", ["bug", "urgent"], "Line 1\nLine 2")
    assert result == GOLDEN_DIGEST

    # Independent recomputation from the canonical string literal, not the implementation.
    canonical = json.dumps(
        ["Issue: café", "open", ["bug", "urgent"], "Line 1\nLine 2"],
        ensure_ascii=False,
        separators=(",", ":"),
    )
    assert canonical == GOLDEN_CANONICAL
    assert hashlib.sha256(canonical.encode("utf-8")).hexdigest() == GOLDEN_DIGEST
