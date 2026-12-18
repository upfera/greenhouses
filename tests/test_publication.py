"""The publication key, fence and effect-deduplication contract."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import Final

import pytest

from greenhouses.core import (
    DeniedError,
    Publication,
    ResultArtifact,
    WorkItem,
    WorkItemRef,
    publication_key,
    revision_of,
)
from greenhouses.fakes import InMemoryPublisher

_REFERENCE: Final = WorkItemRef("item")
_CONTENT: Final = {"a": "b"}
_ITEM: Final = WorkItem(reference=_REFERENCE, revision=revision_of(_CONTENT), content=_CONTENT)
_ARTIFACT: Final = ResultArtifact(version="1", summary="s", content=_CONTENT)


def _publication(
    *,
    operation: str = "echo",
    item: WorkItem = _ITEM,
    identity: str = "echo",
    artifact: ResultArtifact = _ARTIFACT,
    fence: int = 1,
) -> Publication:
    return Publication.for_item(operation, item, identity, artifact, fence)


def test_publication_key_is_derived_from_operation_reference_and_revision() -> None:
    key = publication_key("echo", _REFERENCE, _ITEM.revision)
    assert key == publication_key("echo", _REFERENCE, _ITEM.revision)
    assert key != publication_key("other", _REFERENCE, _ITEM.revision)
    assert key != publication_key("echo", WorkItemRef("other"), _ITEM.revision)
    assert key != publication_key("echo", _REFERENCE, "another-revision")
    assert _publication(fence=1).key == key
    assert _publication(fence=999).key == key


def test_in_memory_publisher_replays_a_recorded_key_without_a_second_effect() -> None:
    publisher = InMemoryPublisher()
    recorded = publisher.publish(_publication(fence=3), timeout=10)
    replay = publisher.publish(_publication(fence=1), timeout=20)
    assert replay == recorded
    assert replay.fence == 3
    assert publisher.published == [(_ITEM, _ARTIFACT)]
    assert publisher.identities == ["echo"]
    assert publisher.timeouts == [10]


def test_recorded_key_returns_before_fence_comparison_including_non_positive() -> None:
    publisher = InMemoryPublisher()
    recorded = publisher.publish(_publication(fence=4), timeout=10)
    assert publisher.publish(_publication(fence=0), timeout=10) == recorded
    assert publisher.publish(_publication(fence=-2), timeout=10) == recorded
    assert len(publisher.published) == 1


def test_same_key_with_a_different_payload_is_an_idempotency_conflict() -> None:
    publisher = InMemoryPublisher()
    publisher.publish(_publication(fence=1), timeout=10)
    changed = ResultArtifact(version="1", summary="s", content={"a": "changed"})
    with pytest.raises(DeniedError, match="different logical payload"):
        publisher.publish(_publication(artifact=changed, fence=2), timeout=10)
    with pytest.raises(DeniedError, match="different logical payload"):
        publisher.publish(_publication(identity="other", fence=2), timeout=10)
    assert publisher.published == [(_ITEM, _ARTIFACT)]


@pytest.mark.parametrize("mutate", ["item", "artifact"])
def test_mutating_a_payload_after_publication_is_still_a_conflict(mutate: str) -> None:
    content = {"a": "b"}
    item = WorkItem(
        reference=WorkItemRef("mutable"), revision=revision_of(content), content=content
    )
    artifact_content = {"a": "b"}
    artifact = ResultArtifact(version="1", summary="s", content=artifact_content)
    publisher = InMemoryPublisher()
    first = _publication(item=item, artifact=artifact, fence=1)
    pub_list = publisher.publish(first, timeout=10)
    if mutate == "item":
        content["a"] = "changed"
    else:
        artifact_content["a"] = "changed"
    changed = Publication(
        key=first.key,
        operation=first.operation,
        item=item,
        identity=first.identity,
        artifact=artifact,
        fence=2,
    )
    with pytest.raises(DeniedError, match="different logical payload"):
        publisher.publish(changed, timeout=10)
    assert pub_list == publisher.records[first.key]
    assert publisher.published[0][0].content == {"a": "b"}
    assert publisher.published[0][1].content == {"a": "b"}


def test_concurrent_same_key_retries_create_one_external_effect() -> None:
    publisher = InMemoryPublisher()
    publication = _publication(fence=1)

    def attempt() -> object:
        return publisher.publish(publication, timeout=10)

    with ThreadPoolExecutor(8) as pool:
        results = list(pool.map(lambda _: attempt(), range(16)))
    assert all(result == results[0] for result in results)
    assert len(publisher.published) == 1
    assert len(publisher.records) == 1


@pytest.mark.parametrize("fence", [0, -1])
def test_new_key_refuses_a_non_positive_fence(fence: int) -> None:
    publisher = InMemoryPublisher()
    with pytest.raises(DeniedError, match="fence must be positive"):
        publisher.publish(_publication(fence=fence), timeout=10)
    assert publisher.published == []


def test_new_key_refuses_a_fence_not_above_the_highest_accepted_for_the_item() -> None:
    publisher = InMemoryPublisher()
    publisher.publish(_publication(fence=5, operation="one"), timeout=10)
    for fence in (1, 5):
        with pytest.raises(DeniedError, match="not above the highest accepted fence"):
            publisher.publish(_publication(fence=fence, operation="two"), timeout=10)
    other_item = WorkItem(reference=WorkItemRef("other"), revision=_ITEM.revision, content=_CONTENT)
    assert (
        publisher.publish(_publication(item=other_item, fence=1, operation="two"), timeout=10).fence
        == 1
    )
    assert publisher.publish(_publication(fence=6, operation="two"), timeout=10).fence == 6
    assert len(publisher.published) == 3


def test_fence_is_compared_before_the_revision() -> None:
    publisher = InMemoryPublisher()
    inconsistent = WorkItem(reference=_REFERENCE, revision="bad", content=_CONTENT)
    bad = _publication(item=inconsistent, fence=0)
    with pytest.raises(DeniedError, match="fence must be positive"):
        publisher.publish(bad, timeout=10)
    with pytest.raises(DeniedError, match="revision does not describe its content"):
        publisher.publish(replace_fence(bad, 1), timeout=10)


def replace_fence(publication: Publication, fence: int) -> Publication:
    """Return ``publication`` with only its fence changed."""
    return Publication(
        key=publication.key,
        operation=publication.operation,
        item=publication.item,
        identity=publication.identity,
        artifact=publication.artifact,
        fence=fence,
    )


def test_publisher_refuses_a_key_that_does_not_match_the_item_revision() -> None:
    publisher = InMemoryPublisher()
    good = _publication(fence=1)
    wrong = Publication(
        key=publication_key("echo", _REFERENCE, "other-revision"),
        operation="echo",
        item=good.item,
        identity=good.identity,
        artifact=good.artifact,
        fence=1,
    )
    with pytest.raises(DeniedError, match="does not match the item revision"):
        publisher.publish(wrong, timeout=10)
    assert publisher.published == []


def test_publisher_deduplicates_by_key_not_by_converging_state() -> None:
    publisher = InMemoryPublisher()
    first = publisher.publish(_publication(operation="one", fence=1), timeout=10)
    second = publisher.publish(_publication(operation="two", fence=2), timeout=10)
    assert first.key != second.key
    assert len(publisher.published) == 2
    assert publisher.published == [(_ITEM, _ARTIFACT), (_ITEM, _ARTIFACT)]
