"""The execution-grant boundary: declaration, denial, redaction and one identity per role.

Every test here drives the real lifecycle with in-memory ports. The run's
configuration declares its grants and required capabilities; the granted step
resolves exactly those, denies the run before the executor is started when
anything is missing, and hands the execution one ``ExecutionRequest``. The
stored record names the grants and no value, and every log line is redacted.
"""

from __future__ import annotations

import json
import typing
from dataclasses import replace
from typing import Final

from runtime_support import run

from greenhouses.cli import summarize
from greenhouses.core import (
    IDENTITY_KEY,
    ExecutionRequest,
    Executor,
    Outcome,
    Ports,
    Redactor,
    ResultArtifact,
    RunConfig,
    RunState,
    SecretValue,
    SupervisorCredential,
    WorkItem,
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

_ROLE: Final = "grant-role"
_GRANT: Final = "token"
_GRANT_VALUE: Final = "grant-value-1234"
_SHORT_VALUE: Final = "x" * 7
_SUPERVISOR_VALUE: Final = "supervisor-value-9999"
_SUPERVISOR_PATH: Final = "/run/secrets/supervisor"
_IDENTITY: Final = "supervisor-bot"

# A grant name is run-visible output, so a name that carries a resolved value must be
# redacted too: the reported edge case where a name equals its own value, the sibling
# where a name equals another grant's value, and the partial resolution where a value
# is handed out before a later grant fails.
_NAME_AS_VALUE: Final = "name-is-the-value"
_CROSS_NAME: Final = "declared-name"
_CROSS_VALUE_NAME: Final = "other-grant"
_CROSS_VALUE: Final = "other-grant-value-1"
_PARTIAL_FIRST: Final = "alpha-declared"
_PARTIAL_SECOND: Final = "beta-declared"


class _GrantRole:
    """A role that requests the given grants and accepts any artifact."""

    def __init__(self, requested: frozenset[str] = frozenset()) -> None:
        self._requested = requested

    def role(self) -> str:
        return _ROLE

    def requested_grants(self) -> frozenset[str]:
        return self._requested

    def build_request(self, item: WorkItem) -> ExecutionRequest:
        return ExecutionRequest(
            snapshot=dict(item.content),
            instructions="do the work",
            environment={"PATH": "/usr/bin"},
            arguments=("--flag",),
        )

    def validate(self, item: WorkItem, artifact: object) -> None:
        return None


class _RevealingExecutor(InMemoryExecutor):
    """Fails with an error whose message contains the run's first grant value."""

    def start(self, request: ExecutionRequest) -> str:
        self.requests.append(request)
        value = next(iter(request.grants.values())).value.reveal()
        raise RuntimeError(f"the execution leaked {value}")


class _ShortValueStore:
    """Returns a short ``SecretValue`` directly, bypassing the checked-store helper."""

    def resolve(self, name: str, run_id: str) -> SecretValue:
        return SecretValue(_SHORT_VALUE)


class _LeakingPublisher:
    """Fails with an error whose message contains a value the run must redact."""

    def __init__(self, value: str) -> None:
        self._value = value

    def publish(
        self,
        run_id: str,
        identity: str,
        item: WorkItem,
        artifact: ResultArtifact,
        *,
        timeout: float,
    ) -> None:
        raise RuntimeError(f"the publisher leaked {self._value}")


def _ports() -> Ports:
    return Ports(
        source=InMemoryWorkItemSource(sample_work_item()),
        role=_GrantRole(),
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


def _store() -> InMemorySecretStore:
    return InMemorySecretStore({(_GRANT, _run_id()): _GRANT_VALUE})


def _granting(role: _GrantRole, store: InMemorySecretStore | None = None) -> Ports:
    return replace(
        _ports(),
        role=role,
        secrets=store if store is not None else _store(),
    )


def test_declared_grant_reaches_the_execution_only_for_its_run() -> None:
    executor = InMemoryExecutor(sample_artifact_text())
    ports = replace(_granting(_GrantRole(frozenset({_GRANT}))), executor=executor)
    config = RunConfig(grants=frozenset({_GRANT}))
    finalization = run(scan_trigger(sample_work_item()), ports, config=config)
    assert finalization.outcome is Outcome.PUBLISHED
    assert finalization.grants == (_GRANT,)
    request = executor.requests[0]
    assert set(request.grants) == {_GRANT}
    assert request.grants[_GRANT].value.reveal() == _GRANT_VALUE
    assert request.grants[_GRANT].run_id == _run_id()


def test_request_does_not_carry_the_supervisor_credential() -> None:
    executor = InMemoryExecutor(sample_artifact_text())
    ports = replace(_ports(), executor=executor)
    config = RunConfig(
        supervisor=SupervisorCredential(
            name="supervisor",
            value=SecretValue(_SUPERVISOR_VALUE),
            path=_SUPERVISOR_PATH,
            identities={_ROLE: _IDENTITY},
        )
    )
    finalization = run(scan_trigger(sample_work_item()), ports, config=config)
    assert finalization.outcome is Outcome.PUBLISHED
    assert config.supervisor is not None
    assert config.supervisor.value.reveal() == _SUPERVISOR_VALUE
    request = executor.requests[0]
    rendered = repr(
        (dict(request.snapshot), request.instructions, dict(request.environment), request.arguments)
    )
    assert _SUPERVISOR_VALUE not in rendered
    assert _SUPERVISOR_PATH not in rendered


def test_executor_port_and_request_reference_no_supervisor_secret() -> None:
    methods = (
        Executor.capabilities,
        Executor.start,
        Executor.poll,
        Executor.result,
        Executor.stop,
    )
    rendered = " ".join(repr(typing.get_type_hints(method)) for method in methods)
    rendered += repr(typing.get_type_hints(ExecutionRequest))
    assert typing.get_type_hints(Executor.start)["request"] is ExecutionRequest
    for forbidden in ("Publisher", "SecretStore", "SupervisorCredential"):
        assert forbidden not in rendered


def test_undeclared_grant_denies_without_starting_the_executor() -> None:
    executor = InMemoryExecutor(sample_artifact_text())
    publisher = InMemoryPublisher()
    runs = InMemoryRunStateStore()
    ports = replace(
        _granting(_GrantRole(frozenset({_GRANT}))),
        executor=executor,
        publisher=publisher,
        runs=runs,
    )
    finalization = run(scan_trigger(sample_work_item()), ports, config=RunConfig())
    assert finalization.outcome is Outcome.DENIED
    assert finalization.detail == "DeniedError"
    assert executor.requests == []
    assert publisher.published == []
    assert runs.get(_run_id()) == finalization


def test_unresolvable_grant_denies_without_starting_the_executor() -> None:
    executor = InMemoryExecutor(sample_artifact_text())
    publisher = InMemoryPublisher()
    ports = replace(
        _granting(_GrantRole(frozenset({_GRANT})), InMemorySecretStore()),
        executor=executor,
        publisher=publisher,
    )
    finalization = run(
        scan_trigger(sample_work_item()), ports, config=RunConfig(grants=frozenset({_GRANT}))
    )
    assert finalization.outcome is Outcome.DENIED
    assert finalization.detail == "DeniedError"
    assert executor.requests == []
    assert publisher.published == []
    assert finalization.grants == (_GRANT,)


def test_grant_too_short_to_redact_denies_without_starting_the_executor() -> None:
    executor = InMemoryExecutor(sample_artifact_text())
    publisher = InMemoryPublisher()
    store = InMemorySecretStore({(_GRANT, _run_id()): _SHORT_VALUE})
    ports = replace(
        _granting(_GrantRole(frozenset({_GRANT})), store),
        executor=executor,
        publisher=publisher,
    )
    finalization = run(
        scan_trigger(sample_work_item()), ports, config=RunConfig(grants=frozenset({_GRANT}))
    )
    assert finalization.outcome is Outcome.DENIED
    assert finalization.detail == "DeniedError"
    assert executor.requests == []
    assert publisher.published == []


def test_unsupported_capability_denies_without_starting_the_executor() -> None:
    executor = InMemoryExecutor(sample_artifact_text())
    publisher = InMemoryPublisher()
    ports = replace(_ports(), executor=executor, publisher=publisher)
    finalization = run(
        scan_trigger(sample_work_item()), ports, config=RunConfig(capabilities=frozenset({"shell"}))
    )
    assert finalization.outcome is Outcome.DENIED
    assert finalization.detail == "DeniedError"
    assert executor.requests == []
    assert publisher.published == []


def test_configuration_naming_an_identity_denies_without_starting_the_executor() -> None:
    executor = InMemoryExecutor(sample_artifact_text())
    publisher = InMemoryPublisher()
    ports = replace(_ports(), executor=executor, publisher=publisher)
    finalization = run(
        scan_trigger(sample_work_item()), ports, config=RunConfig(identity=_IDENTITY)
    )
    assert finalization.outcome is Outcome.DENIED
    assert finalization.detail == "DeniedError"
    assert executor.requests == []
    assert publisher.published == []


def test_artifact_naming_an_identity_denies_and_publishes_nothing() -> None:
    text = json.dumps({"version": "1", "summary": "s", "content": {IDENTITY_KEY: "someone else"}})
    publisher = InMemoryPublisher()
    ports = replace(_ports(), executor=InMemoryExecutor(text), publisher=publisher)
    finalization = run(scan_trigger(sample_work_item()), ports)
    assert finalization.outcome is Outcome.DENIED
    assert finalization.detail == "DeniedError"
    assert finalization.states[-2] is RunState.ARTIFACT_PERSISTED
    assert publisher.published == []


def test_publication_uses_the_identity_resolved_for_the_role() -> None:
    publisher = InMemoryPublisher()
    ports = replace(_ports(), publisher=publisher)
    config = RunConfig(
        supervisor=SupervisorCredential(
            name="supervisor",
            value=SecretValue(_SUPERVISOR_VALUE),
            path=_SUPERVISOR_PATH,
            identities={_ROLE: _IDENTITY},
        )
    )
    finalization = run(scan_trigger(sample_work_item()), ports, config=config)
    assert finalization.outcome is Outcome.PUBLISHED
    assert publisher.identities == [_IDENTITY]


def test_publication_defaults_to_the_role_name_without_a_supervisor() -> None:
    publisher = InMemoryPublisher()
    ports = replace(_ports(), publisher=publisher)
    finalization = run(scan_trigger(sample_work_item()), ports)
    assert finalization.outcome is Outcome.PUBLISHED
    assert publisher.identities == [_ROLE]


def test_supervisor_without_an_identity_for_the_role_denies() -> None:
    executor = InMemoryExecutor(sample_artifact_text())
    publisher = InMemoryPublisher()
    ports = replace(_ports(), executor=executor, publisher=publisher)
    config = RunConfig(
        supervisor=SupervisorCredential(
            name="supervisor",
            value=SecretValue(_SUPERVISOR_VALUE),
            path=_SUPERVISOR_PATH,
        )
    )
    finalization = run(scan_trigger(sample_work_item()), ports, config=config)
    assert finalization.outcome is Outcome.DENIED
    assert finalization.detail == "DeniedError"
    assert finalization.states[-2] is RunState.LEASED
    assert executor.requests == []
    assert publisher.published == []


def test_exception_with_a_grant_value_ends_failed_and_the_log_is_redacted() -> None:
    executor = _RevealingExecutor(sample_artifact_text())
    runs = InMemoryRunStateStore()
    publisher = InMemoryPublisher()
    log = InMemoryLog()
    ports = replace(
        _granting(_GrantRole(frozenset({_GRANT}))),
        executor=executor,
        runs=runs,
        publisher=publisher,
        log=log,
    )
    finalization = run(
        scan_trigger(sample_work_item()), ports, config=RunConfig(grants=frozenset({_GRANT}))
    )
    record = runs.get(_run_id())
    assert finalization.outcome is Outcome.FAILED
    assert finalization.detail == "RuntimeError"
    assert record is not None
    assert record.detail == "RuntimeError"
    assert _GRANT_VALUE not in repr(record)
    emitted = "\n".join(log.lines)
    assert _GRANT_VALUE not in emitted
    assert "***" in emitted
    assert publisher.published == []


def test_detail_equal_to_a_grant_value_is_redacted_in_the_record() -> None:
    # ``detail`` holds the failing error's type name, run-visible output like any
    # other: a grant value that happens to equal a type name (a credential value of
    # ``RuntimeError``) would otherwise be disclosed through the returned and stored
    # record even though the log line that carries it is redacted. The regression is
    # the value surviving in ``detail`` while the matching line is already redacted.
    executor = _RevealingExecutor(sample_artifact_text())
    runs = InMemoryRunStateStore()
    log = InMemoryLog()
    store = InMemorySecretStore({(_GRANT, _run_id()): "RuntimeError"})
    ports = replace(
        _granting(_GrantRole(frozenset({_GRANT})), store),
        executor=executor,
        runs=runs,
        log=log,
    )
    finalization = run(
        scan_trigger(sample_work_item()), ports, config=RunConfig(grants=frozenset({_GRANT}))
    )
    record = runs.get(_run_id())
    assert finalization.outcome is Outcome.FAILED
    assert finalization.detail == "***"
    assert record is not None
    assert record.detail == "***"
    assert "RuntimeError" not in repr(record)
    assert "RuntimeError" not in repr(finalization)
    emitted = "\n".join(log.lines)
    assert "RuntimeError" not in emitted
    assert "***" in emitted


def test_every_stored_record_names_grants_and_no_value() -> None:
    runs = InMemoryRunStateStore()
    ports = replace(
        _granting(_GrantRole(frozenset({_GRANT}))),
        runs=runs,
    )
    run(scan_trigger(sample_work_item()), ports, config=RunConfig(grants=frozenset({_GRANT})))
    record = runs.get(_run_id())
    assert record is not None
    document = {
        "outcome": record.outcome.value,
        "states": [state.value for state in record.states],
        "detail": record.detail,
        "grants": list(record.grants),
    }
    text = json.dumps(document, sort_keys=True)
    parsed = json.loads(text)
    assert parsed["grants"] == [_GRANT]
    assert _GRANT_VALUE not in text


def test_run_summary_names_grants_and_no_value() -> None:
    ports = _granting(_GrantRole(frozenset({_GRANT})))
    finalization = run(
        scan_trigger(sample_work_item()), ports, config=RunConfig(grants=frozenset({_GRANT}))
    )
    text = json.dumps(summarize(finalization, _run_id()), sort_keys=True)
    parsed = json.loads(text)
    assert parsed["grants"] == [_GRANT]
    assert _GRANT_VALUE not in text


def test_grant_name_equal_to_its_own_value_is_redacted_everywhere() -> None:
    runs = InMemoryRunStateStore()
    store = InMemorySecretStore({(_NAME_AS_VALUE, _run_id()): _NAME_AS_VALUE})
    ports = replace(
        _granting(_GrantRole(frozenset({_NAME_AS_VALUE})), store),
        runs=runs,
    )
    finalization = run(
        scan_trigger(sample_work_item()),
        ports,
        config=RunConfig(grants=frozenset({_NAME_AS_VALUE})),
    )
    assert finalization.outcome is Outcome.PUBLISHED
    assert finalization.grants == ("***",)
    record = runs.get(_run_id())
    assert record is not None
    assert record.grants == ("***",)
    text = json.dumps(summarize(finalization, _run_id()), sort_keys=True)
    assert _NAME_AS_VALUE not in text
    assert json.loads(text)["grants"] == ["***"]


def test_grant_name_equal_to_another_grants_value_is_redacted() -> None:
    runs = InMemoryRunStateStore()
    store = InMemorySecretStore(
        {(_CROSS_NAME, _run_id()): _CROSS_VALUE_NAME, (_CROSS_VALUE_NAME, _run_id()): _CROSS_VALUE}
    )
    ports = replace(
        _granting(_GrantRole(frozenset({_CROSS_NAME, _CROSS_VALUE_NAME})), store),
        runs=runs,
    )
    finalization = run(
        scan_trigger(sample_work_item()),
        ports,
        config=RunConfig(grants=frozenset({_CROSS_NAME, _CROSS_VALUE_NAME})),
    )
    assert finalization.outcome is Outcome.PUBLISHED
    assert finalization.grants == (_CROSS_NAME, "***")
    record = runs.get(_run_id())
    assert record is not None
    assert _CROSS_VALUE_NAME not in repr(record)
    assert _CROSS_VALUE not in repr(record)
    text = json.dumps(summarize(finalization, _run_id()), sort_keys=True)
    assert _CROSS_VALUE_NAME not in text
    assert _CROSS_VALUE not in text


def test_value_handed_out_before_a_failing_grant_is_redacted() -> None:
    runs = InMemoryRunStateStore()
    log = InMemoryLog()
    store = InMemorySecretStore({(_PARTIAL_FIRST, _run_id()): _PARTIAL_SECOND})
    ports = replace(
        _granting(_GrantRole(frozenset({_PARTIAL_FIRST, _PARTIAL_SECOND})), store),
        runs=runs,
        log=log,
    )
    finalization = run(
        scan_trigger(sample_work_item()),
        ports,
        config=RunConfig(grants=frozenset({_PARTIAL_FIRST, _PARTIAL_SECOND})),
    )
    assert finalization.outcome is Outcome.DENIED
    assert finalization.detail == "DeniedError"
    assert finalization.grants == (_PARTIAL_FIRST, "***")
    record = runs.get(_run_id())
    assert record is not None
    assert _PARTIAL_SECOND not in repr(record)
    emitted = "\n".join(log.lines)
    assert _PARTIAL_SECOND not in emitted
    assert "***" in emitted


def test_run_summary_redacts_an_identifier_that_equals_a_grant_value() -> None:
    # The trigger key is a 64-character digest, above the minimum length, so a store
    # may return it as a grant value. The summary must redact the identifier it prints
    # rather than disclose that value through the run_id field.
    redactor = Redactor()
    store = InMemorySecretStore({(_GRANT, _run_id()): _run_id()})
    ports = _granting(_GrantRole(frozenset({_GRANT})), store)
    finalization = run(
        scan_trigger(sample_work_item()),
        ports,
        config=RunConfig(grants=frozenset({_GRANT})),
        redactor=redactor,
    )
    assert finalization.outcome is Outcome.PUBLISHED
    text = json.dumps(summarize(finalization, _run_id(), redactor), sort_keys=True)
    assert _run_id() not in text
    assert json.loads(text)["run_id"] == "***"


def test_runtime_refuses_a_short_value_from_any_store() -> None:
    # The minimum length is a runtime rule, not only the in-memory store's: a store
    # that returns a short SecretValue directly must still deny before the grant is
    # delivered and before the redactor is armed with a value it cannot redact safely.
    executor = InMemoryExecutor(sample_artifact_text())
    publisher = InMemoryPublisher()
    ports = replace(
        _ports(),
        role=_GrantRole(frozenset({_GRANT})),
        secrets=_ShortValueStore(),
        executor=executor,
        publisher=publisher,
    )
    finalization = run(
        scan_trigger(sample_work_item()), ports, config=RunConfig(grants=frozenset({_GRANT}))
    )
    assert finalization.outcome is Outcome.DENIED
    assert finalization.detail == "DeniedError"
    assert executor.requests == []
    assert publisher.published == []


def test_supervisor_value_in_a_publisher_error_is_redacted() -> None:
    # The publisher is the code that holds the supervisor credential, so an error it
    # raises may echo the supervisor value; the run's redactor is armed with that value
    # so the failure log line and the record stay clean.
    runs = InMemoryRunStateStore()
    log = InMemoryLog()
    ports = replace(
        _ports(),
        publisher=_LeakingPublisher(_SUPERVISOR_VALUE),
        runs=runs,
        log=log,
    )
    config = RunConfig(
        supervisor=SupervisorCredential(
            name="supervisor",
            value=SecretValue(_SUPERVISOR_VALUE),
            path=_SUPERVISOR_PATH,
            identities={_ROLE: _IDENTITY},
        )
    )
    finalization = run(scan_trigger(sample_work_item()), ports, config=config)
    assert finalization.outcome is Outcome.FAILED
    assert finalization.detail == "RuntimeError"
    record = runs.get(_run_id())
    assert record is not None
    assert _SUPERVISOR_VALUE not in repr(record)
    emitted = "\n".join(log.lines)
    assert _SUPERVISOR_VALUE not in emitted
    assert "***" in emitted


def test_artifact_echoing_a_grant_value_denies_and_publishes_nothing() -> None:
    # The artifact is the one output that leaves the system, so an execution that
    # echoes a resolved value into it is denied before the artifact is stored.
    runs = InMemoryRunStateStore()
    publisher = InMemoryPublisher()
    artifacts = InMemoryArtifactStore()
    text = json.dumps({"version": "1", "summary": "s", "content": {"leak": _GRANT_VALUE}})
    ports = replace(
        _granting(_GrantRole(frozenset({_GRANT}))),
        executor=InMemoryExecutor(text),
        publisher=publisher,
        artifacts=artifacts,
        runs=runs,
    )
    finalization = run(
        scan_trigger(sample_work_item()), ports, config=RunConfig(grants=frozenset({_GRANT}))
    )
    assert finalization.outcome is Outcome.DENIED
    assert finalization.detail == "DeniedError"
    assert publisher.published == []
    assert artifacts.get(_run_id()) is None
    assert runs.get(_run_id()) == finalization
