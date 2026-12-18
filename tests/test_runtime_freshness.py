"""Freshness and source-contract checks around the side effect.

The resolved item must carry the reference the trigger named: a source that returns
another item is a contract violation and ends the run ``failed``. The runtime also
re-reads the item just before publishing, so content that changed during the
execution ends the run ``stale`` instead of being published. The re-read applies
the same content-integrity check as resolution, so changed content returned under
an unchanged revision field cannot slip through.
"""

from __future__ import annotations

from dataclasses import replace

from runtime_support import run

from greenhouses.core import (
    ExecutionRequest,
    ExecutorStatus,
    Outcome,
    Ports,
    RunState,
    WorkItem,
    WorkItemRef,
    event_trigger,
    revision_of,
    scan_trigger,
)
from greenhouses.fakes import (
    EchoRole,
    FakeClock,
    InMemoryArtifactStore,
    InMemoryExecutor,
    InMemoryLeaseStore,
    InMemoryPublisher,
    InMemoryRunStateStore,
    InMemoryWorkItemSource,
    sample_artifact_text,
    sample_work_item,
)


def _ports() -> Ports:
    return Ports(
        source=InMemoryWorkItemSource(sample_work_item()),
        role=EchoRole(),
        executor=InMemoryExecutor(sample_artifact_text()),
        artifacts=InMemoryArtifactStore(),
        runs=InMemoryRunStateStore(),
        publisher=InMemoryPublisher(),
        clock=FakeClock(),
        leases=InMemoryLeaseStore(),
    )


class _WrongItemSource:
    """Returns one fixed item whatever reference it is asked for."""

    def __init__(self, item: WorkItem) -> None:
        self._item = item

    def read(self, reference: WorkItemRef) -> WorkItem:
        return self._item


class _ChangingSource:
    """Returns a first item once, then a second one on every later read."""

    def __init__(self, first: WorkItem, then: WorkItem) -> None:
        self._first = first
        self._then = then
        self._reads = 0

    def read(self, reference: WorkItemRef) -> WorkItem:
        self._reads += 1
        return self._first if self._reads == 1 else self._then


class _FailedExecutor:
    """Reports a failed execution on its first poll."""

    def capabilities(self) -> frozenset[str]:
        return frozenset()

    def start(self, request: ExecutionRequest) -> str:
        return "handle"

    def poll(self, handle: str) -> ExecutorStatus:
        return ExecutorStatus.FAILED

    def result(self, handle: str) -> str:
        return "unreachable"

    def stop(self, handle: str) -> None:
        return None


def _other_item() -> WorkItem:
    content = {"message": "another item"}
    return WorkItem(WorkItemRef("another"), revision_of(content), content)


def _changed_item() -> WorkItem:
    content = {"message": "changed"}
    return WorkItem(sample_work_item().reference, revision_of(content), content)


def _rewritten_item() -> WorkItem:
    """Changed content that still claims the scanned revision field."""
    scanned = sample_work_item()
    return WorkItem(scanned.reference, scanned.revision, {"message": "rewritten"})


def test_event_source_returning_another_item_ends_failed() -> None:
    publisher = InMemoryPublisher()
    runs = InMemoryRunStateStore()
    ports = replace(
        _ports(),
        source=_WrongItemSource(_other_item()),
        publisher=publisher,
        runs=runs,
    )
    trigger = event_trigger(sample_work_item().reference, 1)
    finalization = run(trigger, ports)
    assert finalization.outcome is Outcome.FAILED
    assert finalization.detail == "SourceError"
    assert finalization.states == (RunState.RECEIVED, RunState.RESOLVED, RunState.FINALIZED)
    assert publisher.published == []
    assert runs.get(trigger.key) == finalization


def test_scan_source_returning_another_item_ends_failed_not_stale() -> None:
    publisher = InMemoryPublisher()
    ports = replace(_ports(), source=_WrongItemSource(_other_item()), publisher=publisher)
    finalization = run(scan_trigger(sample_work_item()), ports)
    assert finalization.outcome is Outcome.FAILED
    assert finalization.detail == "SourceError"
    assert publisher.published == []


def test_scan_item_changed_during_the_execution_ends_stale() -> None:
    scanned = sample_work_item()
    publisher = InMemoryPublisher()
    ports = replace(
        _ports(),
        source=_ChangingSource(scanned, _changed_item()),
        publisher=publisher,
    )
    finalization = run(scan_trigger(scanned), ports)
    assert finalization.outcome is Outcome.STALE
    assert finalization.detail == "StaleError"
    assert finalization.states[-2] is RunState.ARTIFACT_PERSISTED
    assert publisher.published == []


def test_event_item_changed_during_the_execution_ends_stale() -> None:
    scanned = sample_work_item()
    publisher = InMemoryPublisher()
    ports = replace(
        _ports(),
        source=_ChangingSource(scanned, _changed_item()),
        publisher=publisher,
    )
    finalization = run(event_trigger(scanned.reference, 1), ports)
    assert finalization.outcome is Outcome.STALE
    assert finalization.detail == "StaleError"
    assert publisher.published == []


def test_scan_item_rewritten_under_the_same_revision_ends_stale() -> None:
    scanned = sample_work_item()
    publisher = InMemoryPublisher()
    ports = replace(
        _ports(),
        source=_ChangingSource(scanned, _rewritten_item()),
        publisher=publisher,
    )
    finalization = run(scan_trigger(scanned), ports)
    assert finalization.outcome is Outcome.STALE
    assert finalization.detail == "StaleError"
    assert finalization.states[-2] is RunState.ARTIFACT_PERSISTED
    assert publisher.published == []


def test_event_item_rewritten_under_the_same_revision_ends_stale() -> None:
    scanned = sample_work_item()
    publisher = InMemoryPublisher()
    ports = replace(
        _ports(),
        source=_ChangingSource(scanned, _rewritten_item()),
        publisher=publisher,
    )
    finalization = run(event_trigger(scanned.reference, 1), ports)
    assert finalization.outcome is Outcome.STALE
    assert finalization.detail == "StaleError"
    assert publisher.published == []


def test_scan_occurrence_trigger_verifies_its_revision_and_publishes() -> None:
    publisher = InMemoryPublisher()
    runs = InMemoryRunStateStore()
    ports = replace(_ports(), publisher=publisher, runs=runs)
    trigger = scan_trigger(sample_work_item(), occurrence="fence-2")
    finalization = run(trigger, ports)
    assert finalization.outcome is Outcome.PUBLISHED
    assert runs.get(trigger.key) == finalization
    assert len(publisher.published) == 1


def test_changed_item_still_ends_an_occurrence_trigger_stale() -> None:
    scanned = sample_work_item()
    publisher = InMemoryPublisher()
    ports = replace(
        _ports(),
        source=_ChangingSource(scanned, _changed_item()),
        publisher=publisher,
    )
    finalization = run(scan_trigger(scanned, occurrence="fence-2"), ports)
    assert finalization.outcome is Outcome.STALE
    assert finalization.detail == "StaleError"
    assert publisher.published == []


def test_a_failed_scan_is_cached_and_does_not_retry() -> None:
    runs = InMemoryRunStateStore()
    publisher = InMemoryPublisher()
    trigger = scan_trigger(sample_work_item())
    failing = replace(_ports(), executor=_FailedExecutor(), runs=runs, publisher=publisher)
    first = run(trigger, failing)
    assert first.outcome is Outcome.FAILED
    assert runs.get(trigger.key) == first
    retried = replace(_ports(), runs=runs, publisher=publisher)
    second = run(trigger, retried)
    assert second == first
    assert runs.get(trigger.key) == first
    assert publisher.published == []
