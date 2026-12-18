"""Publication idempotency, uncertain outcomes and crash recovery."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

import pytest
from runtime_support import run

from greenhouses.adapters.sqlite import SQLiteStore
from greenhouses.core import (
    Finalization,
    LeaseStore,
    Outcome,
    Publication,
    PublicationResult,
    RunRecord,
    RunState,
    RunStateStore,
    TransitionError,
    WorkItemRef,
    event_trigger,
    parse_artifact,
    publication_key,
)
from greenhouses.fakes import (
    EchoRole,
    InMemoryArtifactStore,
    InMemoryExecutor,
    InMemoryLeaseStore,
    InMemoryLog,
    InMemoryPublisher,
    InMemoryRunStateStore,
    InMemoryWorkItemSource,
    sample_artifact_text,
    sample_ports,
    sample_work_item,
)


class ManualClock:
    now_at = 100.0

    def now(self) -> float:
        return self.now_at


class _RecordingPublisher(InMemoryPublisher):
    def __init__(self) -> None:
        super().__init__()
        self.publications: list[Publication] = []

    def publish(self, publication: Publication, *, timeout: float) -> PublicationResult:
        self.publications.append(publication)
        return super().publish(publication, timeout=timeout)


class _TimeoutPublisher(InMemoryPublisher):
    """Raises a client-side timeout, optionally after the provider accepted work."""

    def __init__(self, *, applied: bool) -> None:
        super().__init__()
        self._applied = applied
        self.trips = 1

    def publish(self, publication: Publication, *, timeout: float) -> PublicationResult:
        if not self._applied and self.trips:
            self.trips -= 1
            raise TimeoutError("the client timed out before acceptance")
        result = super().publish(publication, timeout=timeout)
        if self._applied and self.trips:
            self.trips -= 1
            raise TimeoutError("the client timed out after provider acceptance")
        return result


class _RejectingReleaseRun(InMemoryLeaseStore):
    def release_run(self, item: WorkItemRef, run_id: str) -> None:
        raise RuntimeError("release failed")


class _LostFinalizationRaceStore(InMemoryRunStateStore):
    """Models another delivery finalizing the old record just before this one."""

    def __init__(self, lost_key: str) -> None:
        super().__init__()
        self._lost_key = lost_key

    def finalize(self, run_id: str, finalization: Finalization) -> None:
        if run_id == self._lost_key:
            super().finalize(run_id, finalization)
            raise TransitionError("the run does not exist or is already finalized")
        super().finalize(run_id, finalization)


class _UnrecordedFinalizationErrorStore(InMemoryRunStateStore):
    def __init__(self, failing_key: str) -> None:
        super().__init__()
        self._failing_key = failing_key

    def finalize(self, run_id: str, finalization: Finalization) -> None:
        if run_id == self._failing_key:
            raise TransitionError("the run does not exist or is already finalized")
        super().finalize(run_id, finalization)


def test_runtime_publication_carries_stable_key_and_lease_fence() -> None:
    publisher = _RecordingPublisher()
    ports = replace(sample_ports(), publisher=publisher)
    item = sample_work_item()
    first = run(event_trigger(item.reference, 1), ports)
    second = run(event_trigger(item.reference, 2), ports)
    assert first.outcome is second.outcome is Outcome.PUBLISHED
    assert len(publisher.publications) == 2
    one, two = publisher.publications
    expected = publication_key("echo", item.reference, item.revision)
    assert one.key == two.key == expected
    assert one.operation == two.operation == "echo"
    assert one.artifact == two.artifact
    assert one.fence == 1
    assert two.fence == 2
    assert len(publisher.published) == 1


@pytest.mark.parametrize("applied", [True, False], ids=["accepted", "not-accepted"])
def test_timeout_is_failed_and_retry_uses_the_same_key(tmp_path: Path, applied: bool) -> None:
    store = SQLiteStore(tmp_path / "runs.sqlite")
    clock = ManualClock()
    publisher = _TimeoutPublisher(applied=applied)
    ports = replace(sample_ports(), runs=store, leases=store, clock=clock, publisher=publisher)
    item = sample_work_item()
    first = run(event_trigger(item.reference, 1), ports)
    assert first.outcome is Outcome.FAILED
    assert first.detail == "TimeoutError"
    assert RunState.FINALIZED in first.states
    assert store.get(event_trigger(item.reference, 1).key) == first
    assert store.last_finalized_sequence(item.reference) == 1
    assert len(publisher.published) == int(applied)
    assert len(publisher.records) == int(applied)
    retry = run(event_trigger(item.reference, 2), ports)
    assert retry.outcome is Outcome.PUBLISHED
    assert len(publisher.published) == 1
    assert len(publisher.records) == 1
    assert store.last_finalized_sequence(item.reference) == 2


def test_concurrent_retries_after_provider_accepted_timeout_create_one_effect() -> None:
    item = sample_work_item()
    artifact = parse_artifact(sample_artifact_text())
    publisher = _TimeoutPublisher(applied=True)
    publication = Publication.for_item("echo", item, "echo", artifact, 1)
    with pytest.raises(TimeoutError):
        publisher.publish(publication, timeout=5)
    assert len(publisher.published) == 1
    replay = Publication.for_item("echo", item, "echo", artifact, 2)
    with ThreadPoolExecutor(8) as pool:
        results = list(pool.map(lambda _: publisher.publish(replay, timeout=5), range(16)))
    assert all(result == results[0] for result in results)
    assert len(publisher.published) == 1
    assert len(publisher.records) == 1


@pytest.mark.parametrize("published_first", [True, False], ids=["published", "unpublished"])
@pytest.mark.parametrize("durable", [True, False], ids=["sqlite", "memory"])
def test_crash_recovery_recovers_expired_record_without_second_effect(
    tmp_path: Path, published_first: bool, durable: bool
) -> None:
    item = sample_work_item()
    artifact_text = sample_artifact_text()
    artifact = parse_artifact(artifact_text)
    old = event_trigger(item.reference, 1)
    clock = ManualClock()
    if durable:
        sqlite = SQLiteStore(tmp_path / "runs.sqlite")
        runs: RunStateStore = sqlite
        leases: LeaseStore = sqlite
    else:
        runs = InMemoryRunStateStore()
        leases = InMemoryLeaseStore()
    publisher = InMemoryPublisher()
    runs.begin(old)
    held = leases.acquire(old, 10, clock)
    assert held is not None
    key = publication_key("echo", item.reference, item.revision)
    if published_first:
        publisher.publish(
            Publication.for_item("echo", item, "echo", artifact, held.fence), timeout=5
        )
    # Simulate a crash: the claim is unfinished, the lease is held, no finalization.
    assert runs.get(old.key) is None
    clock.now_at = held.expires_at
    assert leases.is_expired(item.reference, old.key, clock)
    ports = replace(
        sample_ports(),
        source=InMemoryWorkItemSource(item),
        role=EchoRole(),
        executor=InMemoryExecutor(artifact_text),
        artifacts=InMemoryArtifactStore(),
        runs=runs,
        leases=leases,
        clock=clock,
        publisher=publisher,
    )
    result = run(event_trigger(item.reference, 2), ports)
    assert result.outcome is Outcome.PUBLISHED
    recovered = runs.get(old.key)
    assert recovered == Finalization(Outcome.FAILED, (RunState.FINALIZED,))
    assert runs.last_finalized_sequence(item.reference) == 2
    assert len(publisher.published) == 1
    assert len(publisher.records) == 1
    assert key in publisher.records
    assert not leases.is_expired(item.reference, old.key, clock)


def test_recovery_leaves_live_and_non_higher_unfinished_records(tmp_path: Path) -> None:
    item = sample_work_item()
    store = SQLiteStore(tmp_path / "runs.sqlite")
    clock = ManualClock()
    old = event_trigger(item.reference, 5)
    store.begin(old)
    held = store.acquire(old, 10, clock)
    assert held is not None
    ports = replace(sample_ports(), runs=store, leases=store, clock=clock)
    # A live lease is not expired, so the record is not recovered.
    live = run(event_trigger(item.reference, 6), ports)
    assert live.outcome is Outcome.PUBLISHED
    assert store.get(old.key) is None

    store2 = SQLiteStore(tmp_path / "other.sqlite")
    clock2 = ManualClock()
    high = event_trigger(item.reference, 5)
    store2.begin(high)
    held2 = store2.acquire(high, 10, clock2)
    assert held2 is not None
    clock2.now_at = held2.expires_at
    ports2 = replace(sample_ports(), runs=store2, leases=store2, clock=clock2)
    low = run(event_trigger(item.reference, 1), ports2)
    assert low.outcome is Outcome.PUBLISHED
    assert store2.get(high.key) is None


def test_recovery_lost_finalization_race_lets_delivery_proceed() -> None:
    item = sample_work_item()
    clock = ManualClock()
    old = event_trigger(item.reference, 1)
    runs = _LostFinalizationRaceStore(old.key)
    leases = InMemoryLeaseStore()
    runs.begin(old)
    held = leases.acquire(old, 10, clock)
    assert held is not None
    clock.now_at = held.expires_at
    publisher = InMemoryPublisher()
    ports = replace(sample_ports(), runs=runs, leases=leases, clock=clock, publisher=publisher)
    result = run(event_trigger(item.reference, 2), ports)
    assert result.outcome is Outcome.PUBLISHED
    assert runs.get(old.key) == Finalization(Outcome.FAILED, (RunState.FINALIZED,))
    assert runs.last_finalized_sequence(item.reference) == 2
    assert len(publisher.published) == 1
    assert not leases.is_expired(item.reference, old.key, clock)


def test_recovery_transition_error_without_a_record_fails_delivery() -> None:
    item = sample_work_item()
    clock = ManualClock()
    old = event_trigger(item.reference, 1)
    runs = _UnrecordedFinalizationErrorStore(old.key)
    leases = InMemoryLeaseStore()
    runs.begin(old)
    held = leases.acquire(old, 10, clock)
    assert held is not None
    clock.now_at = held.expires_at
    publisher = InMemoryPublisher()
    ports = replace(sample_ports(), runs=runs, leases=leases, clock=clock, publisher=publisher)
    result = run(event_trigger(item.reference, 2), ports)
    assert result.outcome is Outcome.FAILED
    assert result.detail == "TransitionError"
    assert runs.get(old.key) is None
    assert publisher.published == []


def test_recovery_release_failure_is_best_effort() -> None:
    item = sample_work_item()
    clock = ManualClock()
    runs = InMemoryRunStateStore()
    leases = _RejectingReleaseRun()
    log = InMemoryLog()
    publisher = InMemoryPublisher()
    old = event_trigger(item.reference, 1)
    runs.begin(old)
    held = leases.acquire(old, 10, clock)
    assert held is not None
    clock.now_at = held.expires_at
    ports = replace(
        sample_ports(),
        runs=runs,
        leases=leases,
        clock=clock,
        publisher=publisher,
        log=log,
    )
    result = run(event_trigger(item.reference, 2), ports)
    assert result.outcome is Outcome.PUBLISHED
    assert runs.get(old.key) == Finalization(Outcome.FAILED, (RunState.FINALIZED,))
    assert any("lease release failed" in line for line in log.lines)
    assert len(publisher.published) == 1


def test_finalized_failed_record_requires_a_still_higher_trigger(tmp_path: Path) -> None:
    item = sample_work_item()
    store = SQLiteStore(tmp_path / "runs.sqlite")
    clock = ManualClock()
    trigger = event_trigger(item.reference, 3)
    store.begin(trigger)
    store.finalize(
        trigger.key,
        Finalization(Outcome.FAILED, (RunState.FINALIZED,), "TimeoutError"),
    )
    ports = replace(sample_ports(), runs=store, leases=store, clock=clock)
    assert run(trigger, ports).outcome is Outcome.FAILED
    assert run(replace(trigger, key="distinct"), ports).outcome is Outcome.SUPERSEDED
    assert run(event_trigger(item.reference, 2), ports).outcome is Outcome.SUPERSEDED
    assert run(event_trigger(item.reference, 4), ports).outcome is Outcome.PUBLISHED


def test_sqlite_unfinished_and_expired_lease_helpers(tmp_path: Path) -> None:
    store = SQLiteStore(tmp_path / "runs.sqlite")
    clock = ManualClock()
    item = sample_work_item().reference
    other = WorkItemRef("other")
    trigger = event_trigger(item, 1)
    assert store.unfinished(item) == ()
    store.begin(trigger)
    assert store.unfinished(other) == ()
    assert store.unfinished(item) == (RunRecord(trigger),)
    assert not store.is_expired(item, trigger.key, clock)
    held = store.acquire(trigger, 10, clock)
    assert held is not None
    assert not store.is_expired(item, trigger.key, clock)
    assert store.is_expired(item, trigger.key, clock) is False
    clock.now_at = held.expires_at
    assert store.is_expired(item, trigger.key, clock)
    store.release_run(item, trigger.key)
    assert not store.is_expired(item, trigger.key, clock)
    store.release_run(item, trigger.key)
    store.release_run(item, WorkItemRef("wrong").id)
    store.finalize(trigger.key, Finalization(Outcome.FAILED, (RunState.FINALIZED,)))
    assert store.unfinished(item) == ()


def test_in_memory_expired_and_release_run_branches() -> None:
    store = InMemoryLeaseStore()
    clock = ManualClock()
    item = sample_work_item().reference
    trigger = event_trigger(item, 1)
    assert not store.is_expired(item, trigger.key, clock)
    held = store.acquire(trigger, 10, clock)
    assert held is not None
    assert not store.is_expired(item, trigger.key, clock)
    assert not store.is_expired(item, "wrong", clock)
    clock.now_at = held.expires_at
    assert store.is_expired(item, trigger.key, clock)
    store.release_run(item, "wrong")
    assert store.is_expired(item, trigger.key, clock)
    store.release_run(item, trigger.key)
    assert not store.is_expired(item, trigger.key, clock)
    store.release_run(item, trigger.key)
