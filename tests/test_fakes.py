"""Exercise every in-memory fake, the echo role and the built-in sample."""

from __future__ import annotations

from typing import Final

import pytest

from greenhouses.core import (
    ConcurrentRunError,
    DeniedError,
    ExecutorStatus,
    Finalization,
    Outcome,
    ResultArtifact,
    RunState,
    WorkItem,
    WorkItemRef,
    parse_artifact,
    revision_of,
    scan_trigger,
)
from greenhouses.fakes import (
    SAMPLE_SUMMARY,
    EchoRole,
    FakeClock,
    InMemoryArtifactStore,
    InMemoryExecutor,
    InMemoryPublisher,
    InMemoryRunStateStore,
    InMemoryWorkItemSource,
    sample_artifact_text,
    sample_ports,
    sample_work_item,
)
from greenhouses.runtime import run

_REFERENCE: Final = WorkItemRef("reference")
_CONTENT: Final = {"a": "b"}
_ITEM: Final = WorkItem(reference=_REFERENCE, revision=revision_of(_CONTENT), content=_CONTENT)


def test_fake_clock_advances_on_every_call() -> None:
    clock = FakeClock(start=1.0, step=0.5)
    assert clock.now() == pytest.approx(1.0)
    assert clock.now() == pytest.approx(1.5)


def test_in_memory_source_returns_its_item() -> None:
    source = InMemoryWorkItemSource(_ITEM)
    assert source.read(_REFERENCE) == _ITEM


def test_in_memory_source_rejects_another_reference() -> None:
    source = InMemoryWorkItemSource(_ITEM)
    with pytest.raises(LookupError):
        source.read(WorkItemRef("other"))


def test_in_memory_publisher_records_publications() -> None:
    publisher = InMemoryPublisher()
    artifact = ResultArtifact(version="1", summary="s", content=_CONTENT)
    publisher.publish("run", _ITEM, artifact)
    assert publisher.published == [(_ITEM, artifact)]


def test_in_memory_publisher_publishes_once_per_run_id() -> None:
    publisher = InMemoryPublisher()
    artifact = ResultArtifact(version="1", summary="s", content=_CONTENT)
    publisher.publish("run", _ITEM, artifact)
    publisher.publish("run", _ITEM, artifact)
    assert publisher.published == [(_ITEM, artifact)]


def test_in_memory_executor_reports_success() -> None:
    executor = InMemoryExecutor("text")
    handle = executor.start({"a": "b"})
    assert executor.poll(handle) is ExecutorStatus.SUCCEEDED
    assert executor.result(handle) == "text"
    executor.stop(handle)


def test_in_memory_artifact_store_round_trip() -> None:
    store = InMemoryArtifactStore()
    artifact = ResultArtifact(version="1", summary="s", content=_CONTENT)
    assert store.get("run") is None
    store.put("run", artifact)
    assert store.get("run") == artifact


def test_in_memory_run_state_store_round_trip() -> None:
    store = InMemoryRunStateStore()
    finalization = run(scan_trigger(_ITEM), sample_ports())
    assert store.get("run") is None
    store.put("run", finalization)
    assert store.get("run") == finalization


def test_in_memory_run_state_store_claims_atomically() -> None:
    store = InMemoryRunStateStore()
    assert store.claim("run") is None
    with pytest.raises(ConcurrentRunError):
        store.claim("run")
    store.release("run")
    assert store.claim("run") is None
    finalization = Finalization(Outcome.PUBLISHED, (RunState.FINALIZED,))
    store.put("run", finalization)
    assert store.claim("run") == finalization


def test_echo_role_builds_the_request_and_validates_a_match() -> None:
    role = EchoRole()
    request = role.build_request(_ITEM)
    assert request == {"a": "b"}
    role.validate(_ITEM, ResultArtifact(version="1", summary=SAMPLE_SUMMARY, content=_CONTENT))


def test_echo_role_denies_a_mismatch() -> None:
    role = EchoRole()
    artifact = ResultArtifact(version="1", summary=SAMPLE_SUMMARY, content={"a": "other"})
    with pytest.raises(DeniedError):
        role.validate(_ITEM, artifact)


def test_sample_work_item_is_fixed_and_its_text_parses() -> None:
    item = sample_work_item()
    assert item.revision == revision_of(item.content)
    artifact = parse_artifact(sample_artifact_text())
    assert artifact.summary == SAMPLE_SUMMARY
    assert artifact.content == item.content


def test_sample_ports_run_offline_to_published() -> None:
    finalization = run(scan_trigger(sample_work_item()), sample_ports())
    assert finalization.outcome is Outcome.PUBLISHED
    assert finalization.states == tuple(RunState)
