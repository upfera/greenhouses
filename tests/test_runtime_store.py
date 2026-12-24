"""Run-state failures fail closed and never masquerade as durable results."""

from __future__ import annotations

from dataclasses import replace
from typing import Final

import pytest
from runtime_support import run

from greenhouses.core import (
    DomainError,
    Finalization,
    LeaseLostError,
    Outcome,
    Ports,
    RunConfig,
    RunRecord,
    RunState,
    SecretValue,
    SupervisorCredential,
    Trigger,
    WorkItem,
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
from greenhouses.runtime import retryable_scan_trigger

_MARKER: Final = "SECRET-MARKER-123"


class _RejectingRunStateStore(InMemoryRunStateStore):
    def __init__(self, error: BaseException) -> None:
        super().__init__()
        self.error = error
        self.puts = 0

    def finalize(self, run_id: str, finalization: Finalization) -> None:
        self.puts += 1
        raise self.error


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


def test_rejected_finalization_is_not_reported_as_published() -> None:
    # The side effect already happened before the store was asked to record it.
    # Reporting the original ``published`` would invite a retry that repeats it.
    publisher = InMemoryPublisher()
    store = _RejectingRunStateStore(RuntimeError(_MARKER))
    trigger = scan_trigger(sample_work_item())
    ports = replace(_ports(), runs=store, publisher=publisher)
    finalization = run(trigger, ports)
    assert len(publisher.published) == 1
    assert store.puts == 1
    assert store.get(trigger.key) is None
    assert finalization.outcome is Outcome.FAILED
    assert finalization.detail == "RuntimeError"
    assert RunState.FINALIZED not in finalization.states
    assert _MARKER not in repr(finalization)


@pytest.mark.parametrize(
    ("error", "outcome"),
    [
        (RuntimeError("x"), Outcome.FAILED),
        (DomainError("x"), Outcome.FAILED),
        (LeaseLostError("x"), Outcome.LEASE_LOST),
    ],
)
def test_rejected_finalization_maps_the_store_error(error: BaseException, outcome: Outcome) -> None:
    ports = replace(_ports(), runs=_RejectingRunStateStore(error))
    finalization = run(scan_trigger(sample_work_item()), ports)
    assert finalization.outcome is outcome
    assert finalization.detail == type(error).__name__
    assert RunState.FINALIZED not in finalization.states


def test_rejected_finalization_redacts_a_detail_equal_to_a_credential_value() -> None:
    # The store-failure path builds a fresh finalization from the store error's type
    # name, which is run-visible output like any other: a credential value that equals
    # it (a supervisor value of ``RuntimeError``) must be redacted before the record
    # is returned, exactly as on the walk path.
    store = _RejectingRunStateStore(RuntimeError(_MARKER))
    config = RunConfig(
        supervisor=SupervisorCredential(
            name="supervisor",
            value=SecretValue("RuntimeError"),
            path="/run/secrets/supervisor",
            identities={"echo": "supervisor-bot"},
        )
    )
    ports = replace(_ports(), runs=store)
    finalization = run(scan_trigger(sample_work_item()), ports, config=config)
    assert finalization.outcome is Outcome.FAILED
    assert finalization.detail == "***"
    assert "RuntimeError" not in repr(finalization)
    assert RunState.FINALIZED not in finalization.states


class _UnreadableRunStateStore(InMemoryRunStateStore):
    def __init__(self, error: BaseException) -> None:
        super().__init__()
        self._error = error

    def begin(self, trigger: Trigger) -> tuple[RunRecord, bool]:
        raise self._error


def test_a_published_run_is_returned_without_publishing_again() -> None:
    publisher = InMemoryPublisher()
    store = InMemoryRunStateStore()
    trigger = scan_trigger(sample_work_item())
    ports = replace(_ports(), runs=store, publisher=publisher)
    first = run(trigger, ports)
    assert first.outcome is Outcome.PUBLISHED
    assert len(publisher.published) == 1
    second = run(trigger, ports)
    assert second == first
    assert store.get(trigger.key) == first
    assert len(publisher.published) == 1


def test_a_published_key_does_not_short_circuit_another_key() -> None:
    publisher = InMemoryPublisher()
    store = InMemoryRunStateStore()
    ports = replace(_ports(), runs=store, publisher=publisher)
    published = scan_trigger(sample_work_item())
    other = event_trigger(sample_work_item().reference, 1)
    first = run(published, ports)
    second = run(other, ports)
    assert first.outcome is Outcome.PUBLISHED
    assert second.outcome is Outcome.PUBLISHED
    # Both triggers address the same operation, item and revision, so they share
    # the publisher key and the second run replays the recorded effect.
    assert len(publisher.published) == 1
    assert store.get(other.key) == second


def test_a_store_read_failure_fails_closed_without_publishing() -> None:
    publisher = InMemoryPublisher()
    store = _UnreadableRunStateStore(RuntimeError(_MARKER))
    trigger = scan_trigger(sample_work_item())
    ports = replace(_ports(), runs=store, publisher=publisher)
    finalization = run(trigger, ports)
    assert publisher.published == []
    assert finalization.outcome is Outcome.FAILED
    assert finalization.detail == "RuntimeError"
    assert finalization.states == ()
    assert store.get(trigger.key) is None
    assert _MARKER not in repr(finalization)


def _supervisor(value: str) -> SupervisorCredential:
    return SupervisorCredential(
        name="supervisor",
        value=SecretValue(value),
        path="/run/secrets/supervisor",
        identities={"echo": "supervisor-bot"},
    )


def test_a_store_read_failure_redacts_a_detail_equal_to_the_supervisor_value() -> None:
    # The fast path is read before the ordinary arming point, but the failed read's
    # type name is run-visible output: the value must arm the redactor before that
    # detail is built, or a store error of the same name discloses it in the record.
    store = _UnreadableRunStateStore(RuntimeError(_MARKER))
    trigger = scan_trigger(sample_work_item())
    config = RunConfig(supervisor=_supervisor("RuntimeError"))
    ports = replace(_ports(), runs=store)
    finalization = run(trigger, ports, config=config)
    assert finalization.outcome is Outcome.FAILED
    assert finalization.detail == "***"
    assert "RuntimeError" not in repr(finalization)
    assert store.get(trigger.key) is None


def test_a_store_read_failure_with_an_unarmable_supervisor_value_denies() -> None:
    # A value too short to arm cannot be redacted from the store error's type name, so
    # the run denies instead of returning a detail the redactor cannot clean.
    store = _UnreadableRunStateStore(RuntimeError(_MARKER))
    trigger = scan_trigger(sample_work_item())
    config = RunConfig(supervisor=_supervisor("short"))
    ports = replace(_ports(), runs=store)
    finalization = run(trigger, ports, config=config)
    assert finalization.outcome is Outcome.DENIED
    assert finalization.detail == "DeniedError"
    assert store.get(trigger.key) is None


def test_retry_counts_only_failures_of_the_same_revision() -> None:
    item = sample_work_item()
    store = InMemoryRunStateStore()
    base = scan_trigger(item)
    store.begin(base)
    store.finalize(base.key, Finalization(Outcome.DENIED, (RunState.FINALIZED,)))
    event = event_trigger(item.reference, 1)
    store.begin(event)
    store.finalize(event.key, Finalization(Outcome.FAILED, (RunState.FINALIZED,), "Ignored"))
    other_content = {"other": "content"}
    other = WorkItem(item.reference, revision_of(other_content), other_content)
    older = scan_trigger(other, occurrence="approval")
    store.begin(older)
    store.finalize(older.key, Finalization(Outcome.FAILED, (RunState.FINALIZED,), "Older"))
    store.begin(scan_trigger(item, occurrence="pending"))
    retry = retryable_scan_trigger(item, store, lambda _: "approval")
    assert retry.trigger == scan_trigger(item, occurrence="approval")
