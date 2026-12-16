"""The run-state store's two jobs: rejecting a finalization and caching a publish.

The finalization is the run's record. When the store refuses it the run has not
been recorded, so the runtime must not return the outcome that could not be
stored — a ``published`` would invite a retry that repeats the side effect. The
store error is surfaced through the same outcome mapping and only its type name is
kept, and no store failure escapes the runtime.

The trigger key is also the idempotency key. A key that already published returns
its stored finalization without executing again, so a repeated invocation cannot
repeat the side effect; a key that ended any other way is not cached and may be
retried. A store that cannot be read leaves that question open, so the run fails
closed rather than risk publishing twice.

The stored record is the fast path, not the only guard: when the publish succeeds
but the finalization write is rejected, no record exists for a retry to find. The
publisher is therefore keyed by the run id and performs the side effect at most
once per key, so a retry after a rejected finalization write cannot repeat it.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Final

import pytest

from greenhouses.core import (
    DomainError,
    Finalization,
    LeaseLostError,
    Outcome,
    Ports,
    RunConfig,
    RunState,
    SecretValue,
    SupervisorCredential,
    event_trigger,
    scan_trigger,
)
from greenhouses.fakes import (
    EchoRole,
    FakeClock,
    InMemoryArtifactStore,
    InMemoryExecutor,
    InMemoryPublisher,
    InMemoryRunStateStore,
    InMemoryWorkItemSource,
    sample_artifact_text,
    sample_work_item,
)
from greenhouses.runtime import run

_MARKER: Final = "SECRET-MARKER-123"


class _RejectingRunStateStore:
    """Rejects every finalization write, as a failing durable store would.

    Reads still work, so a test can prove the rejected write left no record.
    """

    def __init__(self, error: BaseException) -> None:
        self.error = error
        self.puts = 0
        self.records: dict[str, Finalization] = {}

    def get(self, run_id: str) -> Finalization | None:
        return self.records.get(run_id)

    def put(self, run_id: str, finalization: Finalization) -> None:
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
    assert finalization.states[-1] is RunState.FINALIZED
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
    assert finalization.states[-1] is RunState.FINALIZED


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
    assert finalization.states[-1] is RunState.FINALIZED


def test_a_retry_after_a_rejected_finalization_does_not_repeat_the_side_effect() -> None:
    # The publish succeeded but the store rejected the finalization, so no record
    # exists for a retry to find. The retry walks the lifecycle again and calls the
    # same keyed publisher, which must perform the side effect at most once.
    publisher = InMemoryPublisher()
    trigger = scan_trigger(sample_work_item())
    rejected = replace(
        _ports(), runs=_RejectingRunStateStore(RuntimeError(_MARKER)), publisher=publisher
    )
    first = run(trigger, rejected)
    assert first.outcome is Outcome.FAILED
    assert len(publisher.published) == 1

    retried = replace(_ports(), publisher=publisher)
    second = run(trigger, retried)
    assert second.outcome is Outcome.PUBLISHED
    assert len(publisher.published) == 1


class _UnreadableRunStateStore:
    """Reads raise; writes are accepted, so a failed read can still be recorded."""

    def __init__(self, error: BaseException) -> None:
        self._error = error
        self.records: dict[str, Finalization] = {}

    def get(self, run_id: str) -> Finalization | None:
        raise self._error

    def put(self, run_id: str, finalization: Finalization) -> None:
        self.records[run_id] = finalization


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
    assert len(publisher.published) == 2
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
    assert finalization.states == (RunState.FINALIZED,)
    assert store.records[trigger.key] == finalization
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
    record = store.records[trigger.key]
    assert record == finalization
    assert record.detail == "***"
    assert _MARKER not in repr(record)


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
    assert store.records[trigger.key] == finalization
