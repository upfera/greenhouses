"""The run lifecycle: failure mapping, port failures, the budget and no escaping."""

from __future__ import annotations

import math
import sys
from dataclasses import replace
from typing import Final

import pytest

from greenhouses.core import (
    ArtifactError,
    DeniedError,
    DomainError,
    ExecutionError,
    ExecutionRequest,
    ExecutorStatus,
    Finalization,
    LeaseLostError,
    Outcome,
    Ports,
    ResultArtifact,
    RunState,
    SourceError,
    StaleError,
    SupersededError,
    Trigger,
    WorkItem,
    WorkItemRef,
    event_trigger,
    parse_artifact,
    revision_of,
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
from greenhouses.runtime import EXECUTION_BUDGET, run

_MARKER: Final = "SECRET-MARKER-123"


def _trigger() -> Trigger:
    return scan_trigger(sample_work_item())


def _wired_ports() -> Ports:
    return Ports(
        source=InMemoryWorkItemSource(sample_work_item()),
        role=EchoRole(),
        executor=InMemoryExecutor(sample_artifact_text()),
        artifacts=InMemoryArtifactStore(),
        runs=InMemoryRunStateStore(),
        publisher=InMemoryPublisher(),
        clock=FakeClock(),
    )


class _RaisingSource:
    def __init__(self, error: BaseException) -> None:
        self._error = error

    def read(self, reference: WorkItemRef) -> WorkItem:
        raise self._error


class _RaisingRole:
    def __init__(self, error: BaseException) -> None:
        self._error = error

    def role(self) -> str:
        return "echo"

    def requested_grants(self) -> frozenset[str]:
        return frozenset()

    def build_request(self, item: WorkItem) -> ExecutionRequest:
        raise self._error

    def validate(self, item: WorkItem, artifact: ResultArtifact) -> None:
        raise self._error


class _DenyingRole(EchoRole):
    def validate(self, item: WorkItem, artifact: ResultArtifact) -> None:
        raise DeniedError("the role refused")


class _RaisingExecutor:
    def __init__(self, error: BaseException) -> None:
        self._error = error

    def capabilities(self) -> frozenset[str]:
        return frozenset()

    def start(self, request: ExecutionRequest) -> str:
        raise self._error

    def poll(self, handle: str) -> ExecutorStatus:
        raise self._error

    def result(self, handle: str) -> str:
        raise self._error

    def stop(self, handle: str) -> None:
        raise self._error


class _StatusExecutor:
    """Reports ``status`` on every poll."""

    def __init__(self, status: ExecutorStatus) -> None:
        self._status = status

    def capabilities(self) -> frozenset[str]:
        return frozenset()

    def start(self, request: ExecutionRequest) -> str:
        return "handle"

    def poll(self, handle: str) -> ExecutorStatus:
        return self._status

    def result(self, handle: str) -> str:
        return "unreachable"

    def stop(self, handle: str) -> None:
        return None


class _NeverFinishingExecutor:
    """Reports ``running`` forever and counts the stops."""

    def __init__(self) -> None:
        self.stops = 0

    def capabilities(self) -> frozenset[str]:
        return frozenset()

    def start(self, request: ExecutionRequest) -> str:
        return "handle"

    def poll(self, handle: str) -> ExecutorStatus:
        return ExecutorStatus.RUNNING

    def result(self, handle: str) -> str:
        return "unreachable"

    def stop(self, handle: str) -> None:
        self.stops += 1


class _SuccessOnFirstPollExecutor:
    """Reports success on the first poll and counts the stops."""

    def __init__(self) -> None:
        self.stops = 0

    def capabilities(self) -> frozenset[str]:
        return frozenset()

    def start(self, request: ExecutionRequest) -> str:
        return "handle"

    def poll(self, handle: str) -> ExecutorStatus:
        return ExecutorStatus.SUCCEEDED

    def result(self, handle: str) -> str:
        return sample_artifact_text()

    def stop(self, handle: str) -> None:
        self.stops += 1


class _RaisingArtifactStore:
    def __init__(self, error: BaseException) -> None:
        self._error = error

    def put(self, run_id: str, artifact: ResultArtifact) -> None:
        raise self._error

    def get(self, run_id: str) -> ResultArtifact | None:
        raise self._error


class _LyingArtifactStore(InMemoryArtifactStore):
    def get(self, run_id: str) -> ResultArtifact | None:
        return ResultArtifact(version="1", summary="other", content={})


class _RaisingRunStateStore:
    """Every run-state operation raises, so the runtime must absorb all of them."""

    def __init__(self, error: BaseException) -> None:
        self._error = error

    def get(self, run_id: str) -> Finalization | None:
        raise self._error

    def put(self, run_id: str, finalization: Finalization) -> None:
        raise self._error


class _RaisingPublisher:
    def __init__(self, error: BaseException) -> None:
        self._error = error

    def publish(self, run_id: str, identity: str, item: WorkItem, artifact: ResultArtifact) -> None:
        raise self._error


class _RaisingClock:
    def __init__(self, error: BaseException) -> None:
        self._error = error

    def now(self) -> float:
        raise self._error


def test_run_walks_every_state_and_publishes() -> None:
    publisher = InMemoryPublisher()
    artifacts = InMemoryArtifactStore()
    runs = InMemoryRunStateStore()
    ports = replace(
        _wired_ports(),
        artifacts=artifacts,
        runs=runs,
        publisher=publisher,
    )
    trigger = _trigger()
    finalization = run(trigger, ports)
    assert finalization.outcome is Outcome.PUBLISHED
    assert finalization.states == tuple(RunState)
    assert finalization.detail is None
    assert runs.get(trigger.key) == finalization
    assert artifacts.get(trigger.key) == parse_artifact(sample_artifact_text())
    assert publisher.published == [(sample_work_item(), parse_artifact(sample_artifact_text()))]


def test_source_failure_leaves_no_record() -> None:
    runs = InMemoryRunStateStore()
    publisher = InMemoryPublisher()
    ports = replace(
        _wired_ports(),
        source=_RaisingSource(RuntimeError("no such item")),
        runs=runs,
        publisher=publisher,
    )
    trigger = _trigger()
    finalization = run(trigger, ports)
    assert finalization.outcome is Outcome.FAILED
    assert finalization.states == ()
    assert runs.get(trigger.key) is None
    assert publisher.published == []


def test_changed_item_between_scan_and_resolution_ends_stale() -> None:
    scanned = sample_work_item()
    changed = WorkItem(
        reference=scanned.reference,
        revision=revision_of({"message": "changed"}),
        content={"message": "changed"},
    )
    publisher = InMemoryPublisher()
    runs = InMemoryRunStateStore()
    ports = replace(
        _wired_ports(),
        source=InMemoryWorkItemSource(changed),
        publisher=publisher,
        runs=runs,
    )
    trigger = scan_trigger(scanned)
    finalization = run(trigger, ports)
    assert finalization.outcome is Outcome.STALE
    assert finalization.detail == "StaleError"
    assert finalization.states == (RunState.RECEIVED, RunState.RESOLVED, RunState.FINALIZED)
    assert publisher.published == []
    assert runs.get(trigger.key) == finalization


def test_content_change_under_the_scanned_revision_ends_stale() -> None:
    scanned = sample_work_item()
    # The content changed but the revision field still claims the scanned one, so
    # the scan key alone would match; the runtime must check the item's invariant.
    rewritten = WorkItem(
        reference=scanned.reference,
        revision=scanned.revision,
        content={"message": "rewritten"},
    )
    publisher = InMemoryPublisher()
    runs = InMemoryRunStateStore()
    ports = replace(
        _wired_ports(),
        source=InMemoryWorkItemSource(rewritten),
        publisher=publisher,
        runs=runs,
    )
    finalization = run(scan_trigger(scanned), ports)
    assert finalization.outcome is Outcome.STALE
    assert finalization.detail == "StaleError"
    assert publisher.published == []
    assert runs.get(scan_trigger(scanned).key) == finalization


def test_event_trigger_with_mismatched_revision_ends_stale() -> None:
    scanned = sample_work_item()
    inconsistent = WorkItem(
        reference=scanned.reference,
        revision="not-the-content-revision",
        content=scanned.content,
    )
    publisher = InMemoryPublisher()
    ports = replace(
        _wired_ports(),
        source=InMemoryWorkItemSource(inconsistent),
        publisher=publisher,
    )
    finalization = run(event_trigger(scanned.reference, 1), ports)
    assert finalization.outcome is Outcome.STALE
    assert finalization.detail == "StaleError"
    assert publisher.published == []


def test_unchanged_scan_still_publishes() -> None:
    publisher = InMemoryPublisher()
    ports = replace(_wired_ports(), publisher=publisher)
    finalization = run(_trigger(), ports)
    assert finalization.outcome is Outcome.PUBLISHED
    assert finalization.states == tuple(RunState)
    assert len(publisher.published) == 1


def test_event_trigger_has_no_scan_revision_to_verify() -> None:
    publisher = InMemoryPublisher()
    ports = replace(_wired_ports(), publisher=publisher)
    trigger = event_trigger(sample_work_item().reference, 1)
    finalization = run(trigger, ports)
    assert finalization.outcome is Outcome.PUBLISHED
    assert finalization.states == tuple(RunState)
    assert len(publisher.published) == 1


def test_non_domain_error_records_only_the_type_name() -> None:
    runs = InMemoryRunStateStore()
    ports = replace(
        _wired_ports(),
        executor=_RaisingExecutor(RuntimeError(_MARKER)),
        runs=runs,
    )
    trigger = _trigger()
    finalization = run(trigger, ports)
    record = runs.get(trigger.key)
    assert finalization.outcome is Outcome.FAILED
    assert finalization.detail == "RuntimeError"
    assert record is not None
    assert record.detail == "RuntimeError"
    assert _MARKER not in repr(record)


@pytest.mark.parametrize(
    ("error", "outcome"),
    [
        (StaleError("x"), Outcome.STALE),
        (SupersededError("x"), Outcome.SUPERSEDED),
        (DeniedError("x"), Outcome.DENIED),
        (LeaseLostError("x"), Outcome.LEASE_LOST),
        (DomainError("x"), Outcome.FAILED),
        (RuntimeError("x"), Outcome.FAILED),
    ],
)
def test_publish_failure_maps_to_the_error_outcome(error: BaseException, outcome: Outcome) -> None:
    runs = InMemoryRunStateStore()
    ports = replace(_wired_ports(), publisher=_RaisingPublisher(error), runs=runs)
    trigger = _trigger()
    finalization = run(trigger, ports)
    assert finalization.outcome is outcome
    assert finalization.states[-1] is RunState.FINALIZED
    assert finalization.detail == type(error).__name__
    assert runs.get(trigger.key) == finalization


def test_configure_failure_reaches_finalized() -> None:
    ports = replace(_wired_ports(), role=_RaisingRole(StaleError("x")))
    finalization = run(_trigger(), ports)
    assert finalization.outcome is Outcome.STALE
    assert finalization.states == (RunState.RECEIVED, RunState.RESOLVED, RunState.FINALIZED)


def test_prepare_failure_reaches_finalized() -> None:
    ports = replace(_wired_ports(), clock=_RaisingClock(SupersededError("x")))
    finalization = run(_trigger(), ports)
    assert finalization.outcome is Outcome.SUPERSEDED
    assert finalization.states[-2] is RunState.CONFIGURED


def test_execute_failure_reaches_finalized() -> None:
    ports = replace(_wired_ports(), executor=_RaisingExecutor(DeniedError("x")))
    finalization = run(_trigger(), ports)
    assert finalization.outcome is Outcome.DENIED
    assert finalization.states[-2] is RunState.GRANTED


def test_artifact_persist_failure_reaches_finalized() -> None:
    ports = replace(_wired_ports(), artifacts=_RaisingArtifactStore(LeaseLostError("x")))
    finalization = run(_trigger(), ports)
    assert finalization.outcome is Outcome.LEASE_LOST
    assert finalization.states[-2] is RunState.EXECUTING


def test_validate_failure_reaches_denied() -> None:
    publisher = InMemoryPublisher()
    ports = replace(_wired_ports(), role=_DenyingRole(), publisher=publisher)
    finalization = run(_trigger(), ports)
    assert finalization.outcome is Outcome.DENIED
    assert finalization.states[-2] is RunState.ARTIFACT_PERSISTED
    assert publisher.published == []


def test_persist_detects_an_artifact_store_that_lies() -> None:
    ports = replace(_wired_ports(), artifacts=_LyingArtifactStore())
    finalization = run(_trigger(), ports)
    assert finalization.outcome is Outcome.FAILED
    assert finalization.detail == "ArtifactError"


def test_each_port_failure_leaves_the_run_finalized() -> None:
    base = _wired_ports()
    error: Final = RuntimeError("port failed")
    for ports in (
        replace(base, role=_RaisingRole(error)),
        replace(base, executor=_RaisingExecutor(error)),
        replace(base, artifacts=_RaisingArtifactStore(error)),
        replace(base, runs=_RaisingRunStateStore(error)),
        replace(base, publisher=_RaisingPublisher(error)),
        replace(base, clock=_RaisingClock(error)),
    ):
        finalization = run(_trigger(), ports)
        assert finalization.states[-1] is RunState.FINALIZED
        assert finalization.outcome is Outcome.FAILED
        assert finalization.detail == "RuntimeError"


_ARTIFACT_DEFECTS: Final = {
    "unknown version": '{"version":"2","summary":"s","content":{}}',
    "unknown key": '{"version":"1","summary":"s","content":{},"extra":1}',
    "duplicate key": '{"version":"1","version":"1","summary":"s","content":{}}',
    "nan": '{"version":"1","summary":"s","content":{"a":NaN}}',
    "infinity": '{"version":"1","summary":"s","content":{"a":Infinity}}',
    "oversize": "x" * 1_048_577,
}


@pytest.mark.parametrize("text", list(_ARTIFACT_DEFECTS.values()), ids=list(_ARTIFACT_DEFECTS))
def test_artifact_defect_fails_without_publishing(text: str) -> None:
    publisher = InMemoryPublisher()
    ports = replace(
        _wired_ports(),
        executor=InMemoryExecutor(text),
        publisher=publisher,
    )
    finalization = run(_trigger(), ports)
    assert finalization.outcome is Outcome.FAILED
    assert finalization.states[-1] is RunState.FINALIZED
    assert RunState.PUBLISHED not in finalization.states
    assert publisher.published == []


def test_oversized_integer_artifact_fails_the_run_as_an_artifact_error() -> None:
    # A JSON integer above the interpreter's digit-conversion limit fits under the
    # byte limit but makes the decoder raise a bare ValueError. It must be recorded
    # as the parser's own error, not leaked as a ValueError, and publish nothing.
    previous = sys.get_int_max_str_digits()
    sys.set_int_max_str_digits(4300)
    try:
        text = '{"version":"1","summary":"s","content":{"a":' + "9" * 4301 + "}}"
        publisher = InMemoryPublisher()
        ports = replace(
            _wired_ports(),
            executor=InMemoryExecutor(text),
            publisher=publisher,
        )
        finalization = run(_trigger(), ports)
    finally:
        sys.set_int_max_str_digits(previous)
    assert finalization.outcome is Outcome.FAILED
    assert finalization.detail == "ArtifactError"
    assert finalization.states[-1] is RunState.FINALIZED
    assert RunState.PUBLISHED not in finalization.states
    assert publisher.published == []


@pytest.mark.parametrize("status", [ExecutorStatus.FAILED, ExecutorStatus.STOPPED])
def test_executor_failure_status_ends_failed(status: ExecutorStatus) -> None:
    ports = replace(_wired_ports(), executor=_StatusExecutor(status))
    finalization = run(_trigger(), ports)
    assert finalization.outcome is Outcome.FAILED
    assert finalization.detail == "ExecutionError"


def test_spent_budget_stops_the_executor_once_without_sleeping() -> None:
    executor = _NeverFinishingExecutor()
    clock = FakeClock(start=0.0, step=1.0)
    ports = replace(_wired_ports(), executor=executor, clock=clock)
    finalization = run(_trigger(), ports, budget=2.0)
    assert executor.stops == 1
    assert finalization.outcome is Outcome.FAILED
    assert finalization.detail == "ExecutionError"
    assert finalization.states[-2] is RunState.GRANTED


@pytest.mark.parametrize("budget", [0.0, 1.0, 2.0])
def test_positional_budget_applies_even_when_the_executor_reports_success(budget: float) -> None:
    executor = _SuccessOnFirstPollExecutor()
    publisher = InMemoryPublisher()
    clock = FakeClock(start=0.0, step=1.0)
    ports = replace(_wired_ports(), executor=executor, clock=clock, publisher=publisher)
    finalization = run(_trigger(), ports, budget)
    if budget > 1.0:
        assert finalization.outcome is Outcome.PUBLISHED
        assert executor.stops == 0
        assert len(publisher.published) == 1
    else:
        assert finalization.outcome is Outcome.FAILED
        assert finalization.detail == "ExecutionError"
        assert finalization.states[-2] is RunState.GRANTED
        assert RunState.PUBLISHED not in finalization.states
        assert executor.stops == 1
        assert publisher.published == []


def test_budget_is_one_named_constant() -> None:
    assert isinstance(EXECUTION_BUDGET, float)
    assert math.isfinite(EXECUTION_BUDGET)


@pytest.mark.parametrize("budget", [float("nan"), float("inf"), float("-inf")])
def test_non_finite_budget_is_rejected_before_the_executor_runs(budget: float) -> None:
    executor = _NeverFinishingExecutor()
    publisher = InMemoryPublisher()
    ports = replace(_wired_ports(), executor=executor, publisher=publisher)
    finalization = run(_trigger(), ports, budget=budget)
    assert finalization.outcome is Outcome.FAILED
    assert finalization.detail == "ExecutionError"
    assert finalization.states[-2] is RunState.CONFIGURED
    assert executor.stops == 0
    assert publisher.published == []


def test_overflowing_deadline_is_rejected_before_the_executor_runs() -> None:
    executor = _NeverFinishingExecutor()
    publisher = InMemoryPublisher()
    # Two finite floats near the top of the range sum to infinity, so the deadline
    # would never be reached and the executor would be polled forever.
    ports = replace(
        _wired_ports(),
        executor=executor,
        clock=FakeClock(start=1e308),
        publisher=publisher,
    )
    finalization = run(_trigger(), ports, budget=1e308)
    assert finalization.outcome is Outcome.FAILED
    assert finalization.detail == "ExecutionError"
    assert finalization.states[-2] is RunState.CONFIGURED
    assert executor.stops == 0
    assert publisher.published == []


@pytest.mark.parametrize("reading", [float("inf"), float("nan")])
def test_non_finite_clock_reading_is_rejected_before_the_executor_runs(reading: float) -> None:
    executor = _NeverFinishingExecutor()
    publisher = InMemoryPublisher()
    ports = replace(
        _wired_ports(),
        executor=executor,
        clock=FakeClock(start=reading),
        publisher=publisher,
    )
    finalization = run(_trigger(), ports)
    assert finalization.outcome is Outcome.FAILED
    assert finalization.detail == "ExecutionError"
    assert finalization.states[-2] is RunState.CONFIGURED
    assert executor.stops == 0
    assert publisher.published == []


def test_execution_error_is_not_a_domain_error() -> None:
    assert not issubclass(ExecutionError, DomainError)
    assert not issubclass(ArtifactError, DomainError)
    assert not issubclass(SourceError, DomainError)
