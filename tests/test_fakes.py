"""Exercise every in-memory fake, the echo role and the built-in sample."""

from __future__ import annotations

from typing import Final

import pytest
from runtime_support import run

from greenhouses.core import (
    MIN_SECRET_LENGTH,
    DeniedError,
    ExecutionRequest,
    ExecutorStatus,
    Finalization,
    Outcome,
    Publication,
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
    InMemoryLog,
    InMemoryPublisher,
    InMemoryRunStateStore,
    InMemorySecretStore,
    InMemoryWorkItemSource,
    sample_artifact_text,
    sample_ports,
    sample_work_item,
)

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
    other = WorkItemRef("other")
    with pytest.raises(LookupError):
        source.read(other)


def test_in_memory_publisher_records_publications() -> None:
    publisher = InMemoryPublisher()
    artifact = ResultArtifact(version="1", summary="s", content=_CONTENT)
    publication = Publication.for_item("echo", _ITEM, "echo", artifact, 1)
    result = publisher.publish(publication, timeout=10)
    assert publisher.published == [(_ITEM, artifact)]
    assert publisher.identities == ["echo"]
    assert publisher.timeouts == [10]
    assert publisher.records[publication.key] == result
    assert result.key == publication.key
    assert result.revision == _ITEM.revision
    assert result.fence == 1


def test_in_memory_publisher_deduplicates_same_key_before_fence_checks() -> None:
    publisher = InMemoryPublisher()
    artifact = ResultArtifact(version="1", summary="s", content=_CONTENT)
    first = Publication.for_item("echo", _ITEM, "echo", artifact, 2)
    recorded = publisher.publish(first, timeout=10)
    replay = Publication.for_item("echo", _ITEM, "echo", artifact, 1)
    assert publisher.publish(replay, timeout=10) == recorded
    assert publisher.published == [(_ITEM, artifact)]
    assert publisher.identities == ["echo"]
    publisher.publish(Publication.for_item("echo", _ITEM, "echo", artifact, 3), timeout=10)
    assert len(publisher.published) == 1


def test_in_memory_executor_reports_success_and_records_the_request() -> None:
    executor = InMemoryExecutor("text", capabilities=frozenset({"shell"}))
    request = ExecutionRequest(snapshot={"a": "b"}, instructions="go", environment={}, arguments=())
    handle = executor.start(request)
    assert executor.capabilities() == frozenset({"shell"})
    assert executor.requests == [request]
    assert executor.poll(handle) is ExecutorStatus.SUCCEEDED
    assert executor.result(handle) == "text"
    executor.stop(handle)


def test_in_memory_secret_store_resolves_for_the_run() -> None:
    store = InMemorySecretStore({("token", "run"): "a-long-enough-value"})
    assert store.resolve("token", "run").reveal() == "a-long-enough-value"


def test_in_memory_secret_store_refuses_a_missing_grant() -> None:
    store = InMemorySecretStore()
    with pytest.raises(LookupError):
        store.resolve("token", "run")


def test_in_memory_secret_store_refuses_a_value_too_short_to_redact() -> None:
    store = InMemorySecretStore({("token", "run"): "x" * (MIN_SECRET_LENGTH - 1)})
    with pytest.raises(ValueError):
        store.resolve("token", "run")


def test_in_memory_log_records_every_line() -> None:
    log = InMemoryLog()
    log.emit("one")
    log.emit("two")
    assert log.lines == ["one", "two"]


def test_in_memory_artifact_store_round_trip() -> None:
    store = InMemoryArtifactStore()
    artifact = ResultArtifact(version="1", summary="s", content=_CONTENT)
    assert store.get("run") is None
    store.put("run", artifact)
    assert store.get("run") == artifact


def test_in_memory_run_state_store_round_trip() -> None:
    store = InMemoryRunStateStore()
    finalization = Finalization(Outcome.PUBLISHED, (RunState.FINALIZED,))
    assert store.get("run") is None
    trigger = scan_trigger(_ITEM)
    store.begin(trigger)
    store.finalize(trigger.key, finalization)
    assert store.get(trigger.key) == finalization
    records = store.records(_ITEM.reference)
    assert len(records) == 1
    assert records[0].trigger == trigger
    assert records[0].finalization == finalization


def test_echo_role_builds_the_request_and_validates_a_match() -> None:
    role = EchoRole()
    request = role.build_request(_ITEM)
    assert request.snapshot == {"a": "b"}
    assert request.grants == {}
    assert role.role() == SAMPLE_SUMMARY
    assert role.requested_grants() == frozenset()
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
