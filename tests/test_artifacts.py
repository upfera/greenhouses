"""The result-artifact parser, the content revision and the trigger keys."""

from __future__ import annotations

import sys
from typing import Final

import pytest

from greenhouses.core import (
    MAX_ARTIFACT_BYTES,
    ArtifactError,
    ResultArtifact,
    TriggerSource,
    WorkItem,
    WorkItemRef,
    event_trigger,
    parse_artifact,
    revision_of,
    scan_trigger,
)

_VALID: Final = '{"version":"1","summary":"s","content":{"a":"b"}}'

# The canonical JSON of {"a": "1"} is exactly {"a":"1"}; its SHA-256 is fixed here
# so the test pins the digest rather than comparing an expression to itself.
_REVISION_OF_A_ONE: Final = "9afeb0f2b203f254312ec8ded441d0318b7c34c57f8695ede42d2215a30c0960"


def test_parse_artifact_accepts_version_one() -> None:
    assert parse_artifact(_VALID) == ResultArtifact(version="1", summary="s", content={"a": "b"})


def test_parse_artifact_accepts_empty_content() -> None:
    artifact = parse_artifact('{"version":"1","summary":"s","content":{}}')
    assert artifact.content == {}


def test_parse_artifact_does_not_truncate() -> None:
    summary = "a" * 100_000
    text = '{"version":"1","summary":"' + summary + '","content":{}}'
    assert parse_artifact(text).summary == summary


_DEFECTS: Final = {
    "not an object": "[]",
    "unknown version": '{"version":"2","summary":"s","content":{}}',
    "unknown key": '{"version":"1","summary":"s","content":{},"extra":1}',
    "missing key": '{"version":"1","summary":"s"}',
    "duplicate top-level key": '{"version":"1","version":"1","summary":"s","content":{}}',
    "duplicate content key": '{"version":"1","summary":"s","content":{"a":"b","a":"c"}}',
    "nan": '{"version":"1","summary":"s","content":{"a":NaN}}',
    "infinity": '{"version":"1","summary":"s","content":{"a":Infinity}}',
    "negative infinity": '{"version":"1","summary":"s","content":{"a":-Infinity}}',
    "summary is not a string": '{"version":"1","summary":1,"content":{}}',
    "content is not an object": '{"version":"1","summary":"s","content":[]}',
    "content value is not a string": '{"version":"1","summary":"s","content":{"a":1}}',
    "not JSON": "{",
}


@pytest.mark.parametrize("text", list(_DEFECTS.values()), ids=list(_DEFECTS))
def test_parse_artifact_rejects_each_defect(text: str) -> None:
    with pytest.raises(ArtifactError):
        parse_artifact(text)


def test_parse_artifact_names_the_size_limit() -> None:
    with pytest.raises(ArtifactError) as info:
        parse_artifact("x" * (MAX_ARTIFACT_BYTES + 1))
    assert str(MAX_ARTIFACT_BYTES) in str(info.value)


def test_parse_artifact_rejects_oversized_text_before_encoding() -> None:
    # Regression: the executor supplies the text, so an oversized body must be
    # rejected from its character count without encoding a full-size copy first.
    encoded = False

    class _Oversized(str):
        def encode(self, encoding: str = "utf-8", errors: str = "strict") -> bytes:
            nonlocal encoded
            encoded = True
            return super().encode(encoding, errors)

    oversized = _Oversized("x" * (MAX_ARTIFACT_BYTES + 1))
    with pytest.raises(ArtifactError) as info:
        parse_artifact(oversized)
    assert str(MAX_ARTIFACT_BYTES) in str(info.value)
    assert not encoded


def test_parse_artifact_still_bounds_the_utf8_bytes_of_smaller_text() -> None:
    # A multibyte string can fit the character-count check yet exceed the byte
    # limit, so the bounded remainder still needs the UTF-8 byte measurement.
    text = "\u00e9" * (MAX_ARTIFACT_BYTES // 2 + 1)
    assert len(text) <= MAX_ARTIFACT_BYTES
    with pytest.raises(ArtifactError) as info:
        parse_artifact(text)
    assert str(MAX_ARTIFACT_BYTES) in str(info.value)


def test_parse_artifact_wraps_a_lone_surrogate_as_an_artifact_error() -> None:
    # A lone surrogate cannot be UTF-8 encoded, so the parser must not leak the
    # UnicodeEncodeError the size check would otherwise raise.
    text = '{"version":"1","summary":"\ud800","content":{}}'
    with pytest.raises(ArtifactError):
        parse_artifact(text)


def test_parse_artifact_wraps_deep_nesting_as_an_artifact_error() -> None:
    # 500k opening brackets fit under the byte limit but exhaust the decoder's
    # recursion, which must surface as the parser's own error.
    with pytest.raises(ArtifactError):
        parse_artifact("[" * 500_000)


def test_parse_artifact_wraps_an_oversized_integer_as_an_artifact_error() -> None:
    # json.loads converts integers itself, and CPython caps that conversion at a
    # configurable number of digits. A value above the cap raises a bare ValueError
    # rather than a JSONDecodeError, yet it fits well within the byte limit, so the
    # parser must still surface its own error. The cap is pinned so the test does not
    # depend on the interpreter's configuration.
    previous = sys.get_int_max_str_digits()
    sys.set_int_max_str_digits(4300)
    try:
        text = '{"version":"1","summary":"s","content":{"a":' + "9" * 4301 + "}}"
        assert len(text.encode("utf-8")) <= MAX_ARTIFACT_BYTES
        with pytest.raises(ArtifactError):
            parse_artifact(text)
    finally:
        sys.set_int_max_str_digits(previous)


def test_revision_is_the_sha256_of_canonical_json() -> None:
    assert revision_of({"a": "1"}) == _REVISION_OF_A_ONE
    assert revision_of({"a": "1", "b": "2"}) == revision_of({"b": "2", "a": "1"})
    assert revision_of({"a": "1"}) != revision_of({"a": "2"})


def test_unchanged_item_keeps_the_trigger_key_and_a_changed_one_does_not() -> None:
    reference = WorkItemRef("work")
    first = WorkItem(reference=reference, revision=revision_of({"a": "1"}), content={"a": "1"})
    again = WorkItem(reference=reference, revision=revision_of({"a": "1"}), content={"a": "1"})
    changed = WorkItem(reference=reference, revision=revision_of({"a": "2"}), content={"a": "2"})
    assert scan_trigger(first).key == scan_trigger(again).key
    assert scan_trigger(first).key != scan_trigger(changed).key


def test_scan_trigger_shape() -> None:
    reference = WorkItemRef("work")
    item = WorkItem(reference=reference, revision=revision_of({"a": "1"}), content={"a": "1"})
    trigger = scan_trigger(item)
    assert trigger.source is TriggerSource.SCAN
    assert trigger.sequence == 0
    assert trigger.reference == reference
    assert trigger.occurrence == ""


def test_scan_occurrence_gives_the_same_revision_a_distinct_run_identity() -> None:
    reference = WorkItemRef("work")
    item = WorkItem(reference=reference, revision=revision_of({"a": "1"}), content={"a": "1"})
    base = scan_trigger(item)
    occurrence = scan_trigger(item, occurrence="fence-2")
    assert occurrence.key != base.key
    assert occurrence.occurrence == "fence-2"
    assert occurrence.source is TriggerSource.SCAN
    assert occurrence.sequence == 0
    assert occurrence.reference == reference
    assert scan_trigger(item, occurrence="fence-2") == occurrence
    assert scan_trigger(item, occurrence="fence-3").key != occurrence.key


def test_event_trigger_is_deterministic_per_sequence() -> None:
    reference = WorkItemRef("work")
    trigger = event_trigger(reference, 3)
    assert trigger.source is TriggerSource.EVENT
    assert trigger.sequence == 3
    assert trigger.reference == reference
    assert event_trigger(reference, 3).key == trigger.key
    assert event_trigger(reference, 4).key != trigger.key
