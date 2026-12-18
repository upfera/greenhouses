"""The log port is best-effort: a failing sink never escapes the runtime.

The runtime emits one line on the success path, after the side effect, and one from
inside the ``except`` handler that maps an error to an outcome. A sink that raises
on either path must not interrupt the step or the finalization: the ``emit`` helper
swallows the failure, so it cannot change a run's outcome, cannot leave a published
side effect without its record, and cannot escape before the run is recorded.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Final

from runtime_support import run

from greenhouses.core import (
    ExecutionRequest,
    ExecutorStatus,
    Outcome,
    Ports,
    RunState,
    scan_trigger,
)
from greenhouses.fakes import (
    EchoRole,
    FakeClock,
    InMemoryArtifactStore,
    InMemoryExecutor,
    InMemoryLeaseStore,
    InMemoryLog,
    InMemoryPublisher,
    InMemoryRunStateStore,
    InMemoryWorkItemSource,
    sample_artifact_text,
    sample_work_item,
)

_MARKER: Final = "SECRET-MARKER-123"


class _RaisingLog:
    """A log sink whose every emit raises, counting the attempts."""

    def __init__(self, error: BaseException) -> None:
        self._error = error
        self.calls = 0

    def emit(self, line: str) -> None:
        self.calls += 1
        raise self._error


class _FailingExecutor:
    """Fails on start, so the run reaches the failure line in the handler."""

    def capabilities(self) -> frozenset[str]:
        return frozenset()

    def start(self, request: ExecutionRequest) -> str:
        raise RuntimeError(_MARKER)

    def poll(self, handle: str) -> ExecutorStatus:
        raise AssertionError("the executor never started")

    def result(self, handle: str) -> str:
        raise AssertionError("the executor never started")

    def stop(self, handle: str) -> None:
        raise AssertionError("the executor never started")


class _UnstringableError(Exception):
    """An error whose ``__str__`` raises, as a hostile port might produce."""

    def __str__(self) -> str:
        raise RuntimeError("no string form")


class _UnstringableExecutor(_FailingExecutor):
    """Fails on start with an error that cannot be formatted."""

    def start(self, request: ExecutionRequest) -> str:
        raise _UnstringableError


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


def test_a_run_without_a_log_wired_still_publishes() -> None:
    # The missing sink is the discarding default; it must not change the outcome.
    finalization = run(scan_trigger(sample_work_item()), _ports())
    assert finalization.outcome is Outcome.PUBLISHED
    assert finalization.states == tuple(RunState)


def test_a_throwing_log_sink_does_not_escape_the_success_path() -> None:
    # The success line is emitted after the side effect; a sink failing there must
    # not turn a published run into a failed one or leave it unrecorded.
    publisher = InMemoryPublisher()
    runs = InMemoryRunStateStore()
    log = _RaisingLog(RuntimeError("the sink failed"))
    ports = replace(_ports(), publisher=publisher, runs=runs, log=log)
    trigger = scan_trigger(sample_work_item())
    finalization = run(trigger, ports)
    assert finalization.outcome is Outcome.PUBLISHED
    assert finalization.detail is None
    assert finalization.states == tuple(RunState)
    assert runs.get(trigger.key) == finalization
    assert len(publisher.published) == 1
    assert log.calls == 1


def test_a_throwing_log_sink_does_not_escape_the_failure_path() -> None:
    # The failure line is emitted from inside the ``except`` handler; a sink failing
    # again there must not escape before the run is recorded.
    runs = InMemoryRunStateStore()
    log = _RaisingLog(RuntimeError("the sink failed"))
    ports = replace(_ports(), executor=_FailingExecutor(), runs=runs, log=log)
    trigger = scan_trigger(sample_work_item())
    finalization = run(trigger, ports)
    assert finalization.outcome is Outcome.FAILED
    assert finalization.detail == "RuntimeError"
    assert finalization.states[-1] is RunState.FINALIZED
    assert runs.get(trigger.key) == finalization
    assert log.calls == 1
    assert _MARKER not in repr(finalization)


def test_a_throwing_log_sink_is_not_asked_again_for_an_already_published_run() -> None:
    # The record stored despite the sink failure is the idempotency guard; a retry
    # returns it without emitting again, so the sink is not called a second time.
    runs = InMemoryRunStateStore()
    log = _RaisingLog(RuntimeError("the sink failed"))
    ports = replace(_ports(), runs=runs, log=log)
    trigger = scan_trigger(sample_work_item())
    first = run(trigger, ports)
    second = run(trigger, ports)
    assert first.outcome is Outcome.PUBLISHED
    assert second == first
    assert log.calls == 1


def test_an_error_whose_str_raises_does_not_escape_the_runtime() -> None:
    # The failure line is built from the error inside the ``except`` handler, before
    # ``emit`` is called and outside any ``try``. Formatting an error whose ``__str__``
    # raises there would escape ``run`` before the run is recorded, so it is guarded
    # and only the type name reaches the log.
    runs = InMemoryRunStateStore()
    log = InMemoryLog()
    ports = replace(_ports(), executor=_UnstringableExecutor(), runs=runs, log=log)
    trigger = scan_trigger(sample_work_item())
    finalization = run(trigger, ports)
    assert finalization.outcome is Outcome.FAILED
    assert finalization.detail == "_UnstringableError"
    assert finalization.states[-1] is RunState.FINALIZED
    assert runs.get(trigger.key) == finalization
    assert log.lines == ["_UnstringableError"]
