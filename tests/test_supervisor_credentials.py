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
from runtime_support import run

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
    RunState,
    SecretValue,
    SupervisorCredential,
    WorkItem,
    WorkItemRef,
    revision_of,
    scan_trigger,
)
from greenhouses.fakes import (
    FakeClock,
    InMemoryArtifactStore,
    InMemoryExecutor,
    InMemoryLeaseStore,
    InMemoryLog,
    InMemoryPublisher,
    InMemoryRunStateStore,
    InMemorySecretStore,
    InMemoryWorkItemSource,
    sample_artifact_text,
    sample_work_item,
)

_ROLE: Final = "supervisor-role"
_IDENTITY: Final = "supervisor-bot"
_PATH: Final = "/run/secrets/supervisor"
_VALUE: Final = "test-supervisor-value"


class _Role:
    """A role that requests no grants and accepts any artifact."""

    def __init__(self, request: ExecutionRequest | None = None) -> None:
        self._request = request if request is not None else ExecutionRequest({}, "", {}, ())

    def role(self) -> str:
        return _ROLE

    def requested_grants(self) -> frozenset[str]:
        return frozenset()

    def build_request(self, item: WorkItem) -> ExecutionRequest:
        return replace(self._request, snapshot=dict(item.content))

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
        leases=InMemoryLeaseStore(),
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


@pytest.mark.parametrize("needle", [_VALUE, _PATH, "/x"], ids=["value", "path", "short-path"])
@pytest.mark.parametrize("count", [1, 2], ids=["single", "repeated"])
@pytest.mark.parametrize(
    "field",
    [
        "snapshot-key",
        "snapshot-value",
        "instructions",
        "environment-key",
        "environment-value",
        "argument",
    ],
)
def test_supervisor_material_in_request_denies_before_execution(
    needle: str, count: int, field: str
) -> None:
    text = f"prefix:{needle * count}:suffix"
    content = dict(sample_work_item().content)
    if field == "snapshot-key":
        content[text] = "safe"
    if field == "snapshot-value":
        content["payload"] = text
    item = replace(sample_work_item(), content=content, revision=revision_of(content))
    trigger = scan_trigger(item)
    request = ExecutionRequest(
        snapshot={},
        instructions=text if field == "instructions" else "do the work",
        environment={
            text if field == "environment-key" else "INPUT": text
            if field == "environment-value"
            else "safe"
        },
        arguments=("--flag", text) if field == "argument" else ("--flag",),
    )
    executor = InMemoryExecutor(sample_artifact_text())
    publisher = InMemoryPublisher()
    runs = InMemoryRunStateStore()
    log = InMemoryLog()
    ports = replace(
        _ports(),
        source=InMemoryWorkItemSource(item),
        role=_Role(request),
        executor=executor,
        publisher=publisher,
        runs=runs,
        log=log,
    )
    supervisor = replace(_supervisor(_VALUE), path=_PATH if needle == _VALUE else needle)

    finalization = run(trigger, ports, config=RunConfig(supervisor=supervisor))

    assert finalization.outcome is Outcome.DENIED
    assert finalization.detail == "DeniedError"
    assert RunState.EXECUTING not in finalization.states
    assert executor.requests == []
    assert publisher.published == []
    assert runs.get(trigger.key) == finalization
    assert needle not in repr((finalization, log.lines))


@pytest.mark.parametrize("path", ["", _PATH], ids=["empty-path", "absent-from-request"])
def test_safe_request_with_supervisor_still_executes(path: str) -> None:
    executor = InMemoryExecutor(sample_artifact_text())
    ports = replace(_ports(), executor=executor)
    supervisor = replace(_supervisor(_VALUE), path=path)

    finalization = run(
        scan_trigger(sample_work_item()), ports, config=RunConfig(supervisor=supervisor)
    )

    assert finalization.outcome is Outcome.PUBLISHED
    assert executor.requests == [ExecutionRequest(dict(sample_work_item().content), "", {}, ())]


@pytest.mark.parametrize("field", ["grant-name", "grant-run-id", "grant-value"])
def test_supervisor_material_in_resolved_grant_denies_before_execution(field: str) -> None:
    trigger = scan_trigger(sample_work_item())
    name = _PATH if field == "grant-name" else "execution-token"
    value = _VALUE if field == "grant-value" else "safe-execution-value"
    supervisor = _supervisor(trigger.key if field == "grant-run-id" else _VALUE)
    executor = InMemoryExecutor(sample_artifact_text())
    publisher = InMemoryPublisher()
    ports = replace(
        _ports(),
        executor=executor,
        publisher=publisher,
        secrets=InMemorySecretStore({(name, trigger.key): value}),
    )

    finalization = run(
        trigger, ports, config=RunConfig(grants=frozenset({name}), supervisor=supervisor)
    )

    assert finalization.outcome is Outcome.DENIED
    assert executor.requests == []
    assert publisher.published == []


@pytest.mark.parametrize("field", ["snapshot", "environment"])
def test_mutable_request_mappings_are_copied_before_isolation_check(field: str) -> None:
    trigger = scan_trigger(sample_work_item())
    backing = {"key": "safe"}

    class _MutatingRole:
        def role(self) -> str:
            return _ROLE

        def requested_grants(self) -> frozenset[str]:
            return frozenset()

        def build_request(self, item: WorkItem) -> ExecutionRequest:
            return ExecutionRequest(
                snapshot=backing if field == "snapshot" else {},
                instructions="",
                environment=backing if field == "environment" else {},
                arguments=(),
            )

        def validate(self, item: WorkItem, artifact: ResultArtifact) -> None:
            return None

    class _MutatingSecretStore:
        def resolve(self, name: str, run_id: str) -> SecretValue:
            backing["key"] = _VALUE
            return SecretValue("safe-execution-value")

    executor = InMemoryExecutor(sample_artifact_text())
    ports = replace(
        _ports(), role=_MutatingRole(), executor=executor, secrets=_MutatingSecretStore()
    )

    finalization = run(
        trigger,
        ports,
        config=RunConfig(grants=frozenset({"token"}), supervisor=_supervisor(_VALUE)),
    )

    assert finalization.outcome is Outcome.DENIED
    assert executor.requests == []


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
    finalization = run(scan_trigger(sample_work_item()), ports, config=config)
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
    finalization = run(scan_trigger(sample_work_item()), ports, config=config, redactor=redactor)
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
    first = run(trigger, ports, config=RunConfig(grants=frozenset({"secret"})))
    assert first.outcome is Outcome.PUBLISHED
    assert first.grants == ("secret",)
    original_lines = tuple(log.lines)

    config = RunConfig(supervisor=_supervisor(value))
    for _ in range(2):
        denied = run(trigger, ports, config=config)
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
    first = run(trigger, ports, config=RunConfig(grants=frozenset({value})))

    redactor = Redactor()
    second = run(
        trigger,
        ports,
        config=RunConfig(supervisor=_supervisor(value)),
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
        config=RunConfig(supervisor=_supervisor(trigger.key)),
        redactor=redactor,
    )

    assert second == first
    assert summarize(second, trigger.key, redactor)["run_id"] == "***"
    assert trigger.key not in repr(summarize(second, trigger.key, redactor))
    assert len(executor.requests) == 1
    assert len(publisher.published) == 1
