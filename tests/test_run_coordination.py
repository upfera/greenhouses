"""Lease fencing, retry ordering and publication budgets with injected time."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from contextlib import closing
from dataclasses import replace
from pathlib import Path

import pytest
from runtime_support import run

from greenhouses.adapters.sqlite import SQLiteStore
from greenhouses.core import (
    ExecutionRequest,
    Finalization,
    Lease,
    LeaseStore,
    Outcome,
    ResultArtifact,
    RunConfig,
    RunState,
    TransitionError,
    WorkItem,
    event_trigger,
    revision_of,
    scan_trigger,
)
from greenhouses.fakes import (
    EchoRole,
    InMemoryExecutor,
    InMemoryLeaseStore,
    InMemoryPublisher,
    InMemoryRunStateStore,
    InMemoryWorkItemSource,
    sample_artifact_text,
    sample_ports,
    sample_work_item,
)
from greenhouses.runtime import run as run_trigger


class ManualClock:
    now_at = 100.0

    def now(self) -> float:
        return self.now_at


@pytest.mark.parametrize("durable", [True, False])
def test_lease_expiry_fence_and_late_release(tmp_path: Path, durable: bool) -> None:
    path = tmp_path / "runs.sqlite"
    store: LeaseStore = SQLiteStore(path) if durable else InMemoryLeaseStore()
    other = SQLiteStore(path) if durable else store
    item = sample_work_item().reference
    clock = ManualClock()
    low, high = event_trigger(item, 1), event_trigger(item, 2)
    first = store.acquire(low, 10, clock)
    assert first is not None
    assert other.is_current(first, clock)
    assert not other.is_current(replace(first, run_id="wrong"), clock)
    assert not other.is_current(replace(first, fence=first.fence + 1), clock)
    assert other.acquire(replace(low, key="same"), 10, clock) is None
    assert other.acquire(event_trigger(item, 0), 10, clock) is None
    second = other.acquire(high, 10, clock)
    assert second is not None and second.fence > first.fence
    store.release(first)
    assert not store.is_current(first, clock)
    clock.now_at = second.expires_at - 1
    assert store.is_current(second, clock)
    clock.now_at = second.expires_at
    assert not store.is_current(second, clock)
    third = store.acquire(low, 10, clock)
    assert third is not None and third.fence > second.fence
    other.release(third)
    assert not store.is_current(third, clock)
    fourth = other.acquire(low, 10, clock)
    assert fourth is not None and fourth.fence > third.fence


def test_in_memory_finalization_cannot_replace_a_record() -> None:
    store = InMemoryRunStateStore()
    trigger = event_trigger(sample_work_item().reference, 1)
    outcome = Finalization(Outcome.FAILED, (RunState.FINALIZED,))
    with pytest.raises(TransitionError):
        store.finalize(trigger.key, outcome)
    store.begin(trigger)
    store.finalize(trigger.key, outcome)
    with pytest.raises(TransitionError):
        store.finalize(trigger.key, outcome)
    assert store.get(trigger.key) == outcome


def test_failed_event_requires_a_strictly_higher_distinct_trigger(tmp_path: Path) -> None:
    store = SQLiteStore(tmp_path / "runs.sqlite")
    publisher = InMemoryPublisher()
    item = sample_work_item()
    ports = replace(sample_ports(), runs=store, leases=store, publisher=publisher)
    first = event_trigger(item.reference, 3)
    failed = run(first, replace(ports, executor=InMemoryExecutor("invalid")))
    assert failed.outcome is Outcome.FAILED
    assert run(first, ports) == failed
    assert run(replace(first, key="distinct"), ports).outcome is Outcome.SUPERSEDED
    assert run(event_trigger(item.reference, 2), ports).outcome is Outcome.SUPERSEDED
    assert store.last_finalized_sequence(item.reference) == 3
    assert not publisher.published
    assert run(event_trigger(item.reference, 4), ports).outcome is Outcome.PUBLISHED
    assert store.last_finalized_sequence(item.reference) == 4


@pytest.mark.parametrize("first_outcome", [Outcome.PUBLISHED, Outcome.FAILED])
def test_scan_replays_same_revision_but_runs_new_revision(
    tmp_path: Path, first_outcome: Outcome
) -> None:
    store = SQLiteStore(tmp_path / "runs.sqlite")
    item = sample_work_item()
    event = event_trigger(item.reference, 9)
    store.begin(event)
    store.finalize(event.key, Finalization(Outcome.FAILED, (RunState.FINALIZED,)))
    ports = replace(sample_ports(), runs=store, leases=store)
    trigger = scan_trigger(item)
    executor = InMemoryExecutor(
        sample_artifact_text() if first_outcome is Outcome.PUBLISHED else ""
    )
    first = run(trigger, replace(ports, executor=executor))
    assert first.outcome is first_outcome
    assert run(trigger, replace(ports, executor=executor)) == first
    assert len(executor.requests) == 1
    content = {"message": "changed"}
    changed = replace(item, content=content, revision=revision_of(content))
    new_trigger = scan_trigger(changed)
    assert new_trigger.sequence == trigger.sequence == 0 and new_trigger.key != trigger.key
    new_ports = replace(
        ports,
        source=InMemoryWorkItemSource(changed),
        executor=InMemoryExecutor(
            '{"version":"1","summary":"echo","content":{"message":"changed"}}'
        ),
    )
    assert run(new_trigger, new_ports).outcome is Outcome.PUBLISHED
    assert store.last_finalized_sequence(item.reference) == 9


class HookRole(EchoRole):
    def __init__(self, *, configure: Callable[[], None], validate: Callable[[], None]) -> None:
        self.on_configure = configure
        self.on_validate = validate

    def build_request(self, item: WorkItem) -> ExecutionRequest:
        self.on_configure()
        return super().build_request(item)

    def validate(self, item: WorkItem, artifact: ResultArtifact) -> None:
        super().validate(item, artifact)
        self.on_validate()


@pytest.mark.parametrize("before_lease", [False, True])
def test_newer_run_can_finish_while_old_run_is_in_flight(
    tmp_path: Path, before_lease: bool
) -> None:
    path = tmp_path / "runs.sqlite"
    store = SQLiteStore(path)
    other = SQLiteStore(path)
    publisher = InMemoryPublisher()
    ports = replace(sample_ports(), runs=store, leases=store, publisher=publisher)
    item = sample_work_item().reference
    low, high = event_trigger(item, 1), event_trigger(item, 2)

    def run_newer() -> None:
        assert run_trigger(low, ports) is None
        if not before_lease:
            blocked = run(replace(low, key="same"), ports)
            assert blocked.outcome is Outcome.LEASE_LOST
        second = run(high, replace(ports, runs=other, leases=other))
        assert second.outcome is Outcome.PUBLISHED

    role = HookRole(
        configure=run_newer if before_lease else lambda: None,
        validate=(lambda: None) if before_lease else run_newer,
    )
    first = run(low, replace(ports, role=role))
    assert first.outcome is (Outcome.SUPERSEDED if before_lease else Outcome.LEASE_LOST)
    assert store.last_finalized_sequence(item) == 2
    assert len(publisher.published) == 1


@pytest.mark.parametrize("instant", [1004.0, 1005.0, float("-inf")])
def test_publication_timeout_is_the_unspent_budget(tmp_path: Path, instant: float) -> None:
    store = SQLiteStore(tmp_path / "runs.sqlite")
    clock = ManualClock()
    publisher = InMemoryPublisher()
    role = HookRole(
        configure=lambda: setattr(clock, "now_at", 1000.0),
        validate=lambda: setattr(clock, "now_at", instant),
    )
    ports = replace(
        sample_ports(), role=role, runs=store, leases=store, clock=clock, publisher=publisher
    )
    trigger = scan_trigger(sample_work_item())
    result = run(trigger, ports, budget=5, config=RunConfig(lease_duration=10))
    if instant == 1004:
        assert result.outcome is Outcome.PUBLISHED
        assert publisher.timeouts == [1.0]
    else:
        assert result.outcome is Outcome.FAILED
        assert publisher.timeouts == []


@pytest.mark.parametrize("duration", [4.0, 5.0, float("inf")])
def test_invalid_budget_does_not_take_a_lease(tmp_path: Path, duration: float) -> None:
    path = tmp_path / "runs.sqlite"
    store = SQLiteStore(path)
    ports = replace(sample_ports(), runs=store, leases=store)
    result = run(
        scan_trigger(sample_work_item()), ports, 5, config=RunConfig(lease_duration=duration)
    )
    assert result.outcome is Outcome.DENIED
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT count(*) FROM leases").fetchone() == (0,)


def test_release_failure_preserves_finalization_and_lease_expires(tmp_path: Path) -> None:
    path = tmp_path / "runs.sqlite"
    store = SQLiteStore(path)
    clock = ManualClock()
    item = sample_work_item().reference
    trigger = event_trigger(item, 10)
    with closing(sqlite3.connect(path)) as db:
        db.execute("""
            CREATE TRIGGER reject_release BEFORE UPDATE OF run_id ON leases
            WHEN NEW.run_id IS NULL BEGIN SELECT RAISE(ABORT, 'release rejected'); END
        """)
    ports = replace(sample_ports(), runs=store, leases=store, clock=clock)
    result = run(trigger, ports, 5, config=RunConfig(lease_duration=10))
    assert result.outcome is Outcome.PUBLISHED
    assert store.get(trigger.key) == result
    assert store.last_finalized_sequence(item) == 10
    held = Lease(item, trigger.key, 1, 100, 110)
    assert store.is_current(held, clock)
    clock.now_at = 110
    assert not store.is_current(held, clock)


def test_rejected_state_write_leaves_claim_unfinished(tmp_path: Path) -> None:
    path = tmp_path / "runs.sqlite"
    store = SQLiteStore(path)
    clock = ManualClock()
    publisher = InMemoryPublisher()
    item = sample_work_item().reference
    trigger = event_trigger(item, 10)
    with closing(sqlite3.connect(path)) as db:
        db.execute("""
            CREATE TRIGGER reject_finalization BEFORE UPDATE ON runs
            BEGIN SELECT RAISE(ABORT, 'finalization rejected'); END
        """)
    ports = replace(sample_ports(), runs=store, leases=store, clock=clock, publisher=publisher)
    result = run(trigger, ports, 5, config=RunConfig(lease_duration=10))
    assert result.outcome is Outcome.FAILED
    assert result.detail == "IntegrityError"
    assert RunState.FINALIZED not in result.states
    assert store.last_finalized_sequence(item) is None
    assert run_trigger(trigger, ports) is None
    assert publisher.timeouts == [5.0]
