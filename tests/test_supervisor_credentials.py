"""The supervisor credential shares the redactor, so it shares its minimum length.

The supervisor value arms the same redactor as every execution grant. A value too
short to redact safely would match inside unrelated output, so the runtime validates
it before arming and ends the run ``denied`` before the executor starts. The stored
fast path is consulted first, so a retry of a published key keeps its record.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Final

import pytest

from greenhouses.cli import summarize
from greenhouses.core import (
    MIN_SECRET_LENGTH,
    ExecutionRequest,
    Outcome,
    Ports,
    Redactor,
    ResultArtifact,
    RunConfig,
    SecretValue,
    SupervisorCredential,
    WorkItem,
    WorkItemRef,
    scan_trigger,
)
from greenhouses.fakes import (
    FakeClock,
    InMemoryArtifactStore,
    InMemoryExecutor,
    InMemoryLog,
    InMemoryPublisher,
    InMemoryRunStateStore,
    InMemorySecretStore,
    InMemoryWorkItemSource,
    sample_artifact_text,
    sample_work_item,
)
from greenhouses.runtime import run

_ROLE: Final = "supervisor-role"
_IDENTITY: Final = "supervisor-bot"
_PATH: Final = "/run/secrets/supervisor"


class _Role:
    """A role that requests no grants and accepts any artifact."""

    def role(self) -> str:
        return _ROLE

    def requested_grants(self) -> frozenset[str]:
        return frozenset()

    def build_request(self, item: WorkItem) -> ExecutionRequest:
        return ExecutionRequest(
            snapshot=dict(item.content),
            instructions="",
            environment={},
            arguments=(),
        )

    def validate(self, item: WorkItem, artifact: ResultArtifact) -> None:
        return None


def _ports() -> Ports:
    return Ports(
        source=InMemoryWorkItemSource(sample_work_item()),
        role=_Role(),
        executor=InMemoryExecutor(sample_artifact_text()),
        artifacts=InMemoryArtifactStore(),
        runs=InMemoryRunStateStore(),
        publisher=InMemoryPublisher(),
        clock=FakeClock(),
        secrets=InMemorySecretStore(),
        log=InMemoryLog(),
    )


def _run_id() -> str:
    return scan_trigger(sample_work_item()).key


def _supervisor(value: str) -> SupervisorCredential:
    return SupervisorCredential(
        name="supervisor",
        value=SecretValue(value),
        path=_PATH,
        identities={_ROLE: _IDENTITY},
    )


class _RaisingSource:
    """Raises on the work-item read, after the supervisor value is armed."""

    def __init__(self, error: BaseException) -> None:
        self._error = error

    def read(self, reference: WorkItemRef) -> WorkItem:
        raise self._error


def test_source_failure_redacts_a_detail_equal_to_the_supervisor_value() -> None:
    # No record is stored for a source failure, but the returned finalization is
    # run-visible output: a supervisor value that equals the error type name must be
    # redacted from its detail once the value has armed the redactor.
    ports = replace(_ports(), source=_RaisingSource(RuntimeError("no such item")))
    config = RunConfig(supervisor=_supervisor("RuntimeError"))
    finalization = run(scan_trigger(sample_work_item()), ports, config)
    assert finalization.outcome is Outcome.FAILED
    assert finalization.detail == "***"
    assert "RuntimeError" not in repr(finalization)


@pytest.mark.parametrize("value", ["", _run_id()[:1], "x" * (MIN_SECRET_LENGTH - 1)])
def test_supervisor_value_too_short_to_redact_denies_without_arming_the_redactor(
    value: str,
) -> None:
    # A short value would match inside unrelated output and the empty value would
    # match at every text boundary, so the run is denied before the value is armed.
    executor = InMemoryExecutor(sample_artifact_text())
    publisher = InMemoryPublisher()
    runs = InMemoryRunStateStore()
    log = InMemoryLog()
    redactor = Redactor()
    ports = replace(_ports(), executor=executor, publisher=publisher, runs=runs, log=log)
    config = RunConfig(supervisor=_supervisor(value))
    finalization = run(scan_trigger(sample_work_item()), ports, config, redactor=redactor)
    assert finalization.outcome is Outcome.DENIED
    assert finalization.detail == "DeniedError"
    assert executor.requests == []
    assert publisher.published == []
    assert log.lines == []
    assert runs.get(_run_id()) == finalization
    assert summarize(finalization, _run_id(), redactor)["run_id"] == _run_id()


def test_a_short_supervisor_value_does_not_disturb_a_published_run() -> None:
    # The stored fast path is consulted before the credential is armed, so a retry of
    # a key that already published keeps its record instead of overwriting it.
    publisher = InMemoryPublisher()
    runs = InMemoryRunStateStore()
    trigger = scan_trigger(sample_work_item())
    ports = replace(_ports(), publisher=publisher, runs=runs)
    first = run(trigger, ports)
    assert first.outcome is Outcome.PUBLISHED
    second = run(trigger, ports, RunConfig(supervisor=_supervisor(_run_id()[:1])))
    assert second == first
    assert runs.get(trigger.key) == first
    assert len(publisher.published) == 1
