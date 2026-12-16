"""The supervisor credential shares the redactor, so it shares its minimum length.

The supervisor value arms the same redactor as every execution grant. A value too
short to redact safely would match inside unrelated output, so the runtime validates
it before arming and ends the run ``denied`` before the executor starts. A published
replay requires successful arming before returning cached data and never publishes again.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Final

import pytest

from greenhouses.cli import summarize
from greenhouses.core import (
    MIN_SECRET_LENGTH,
    ExecutionRequest,
    Finalization,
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


@pytest.mark.parametrize("value", ["", "secret"])
def test_replay_denies_an_unarmable_supervisor_without_touching_the_published_run(
    value: str,
) -> None:
    publisher = InMemoryPublisher()
    executor = InMemoryExecutor(sample_artifact_text())
    runs = InMemoryRunStateStore()
    log = InMemoryLog()
    trigger = scan_trigger(sample_work_item())
    secrets = InMemorySecretStore({("secret", trigger.key): "unrelated-grant-value"})
    ports = replace(
        _ports(), publisher=publisher, executor=executor, runs=runs, secrets=secrets, log=log
    )
    first = run(trigger, ports, RunConfig(grants=frozenset({"secret"})))
    assert first.outcome is Outcome.PUBLISHED
    assert first.grants == ("secret",)
    original_lines = tuple(log.lines)

    config = RunConfig(supervisor=_supervisor(value))
    for _ in range(2):
        denied = run(trigger, ports, config)
        assert denied == Finalization(Outcome.DENIED, ())
        assert runs.get(trigger.key) is first

    assert run(trigger, ports) == first
    assert len(executor.requests) == 1
    assert len(publisher.published) == 1
    assert tuple(log.lines) == original_lines


def test_replay_redacts_a_supervisor_value_matching_a_stored_grant_name() -> None:
    publisher = InMemoryPublisher()
    executor = InMemoryExecutor(sample_artifact_text())
    runs = InMemoryRunStateStore()
    trigger = scan_trigger(sample_work_item())
    value = "supervisor-grant-name"
    secrets = InMemorySecretStore({(value, trigger.key): "unrelated-grant-value"})
    ports = replace(_ports(), publisher=publisher, executor=executor, runs=runs, secrets=secrets)
    first = run(trigger, ports, RunConfig(grants=frozenset({value})))

    redactor = Redactor()
    second = run(
        trigger,
        ports,
        RunConfig(supervisor=_supervisor(value)),
        redactor=redactor,
    )

    assert second.outcome is Outcome.PUBLISHED
    assert second.grants == ("***",)
    assert value not in repr(second)
    assert runs.get(trigger.key) == first
    assert len(executor.requests) == 1
    assert len(publisher.published) == 1


def test_replay_arms_the_summary_redactor_for_the_current_supervisor_value() -> None:
    publisher = InMemoryPublisher()
    executor = InMemoryExecutor(sample_artifact_text())
    trigger = scan_trigger(sample_work_item())
    ports = replace(_ports(), publisher=publisher, executor=executor)
    first = run(trigger, ports)
    redactor = Redactor()
    second = run(
        trigger,
        ports,
        RunConfig(supervisor=_supervisor(trigger.key)),
        redactor=redactor,
    )

    assert second == first
    assert summarize(second, trigger.key, redactor)["run_id"] == "***"
    assert trigger.key not in repr(summarize(second, trigger.key, redactor))
    assert len(executor.requests) == 1
    assert len(publisher.published) == 1
