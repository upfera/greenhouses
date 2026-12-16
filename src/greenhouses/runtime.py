"""The run lifecycle: walk one trigger through every state, offline and exactly.

Eleven states, the closed transition table in ``greenhouses.core`` and one named
function per step. ``lease`` is an explicit no-op until its port arrives; the
``granted`` step resolves exactly the grants the run declared and ends the run
``denied``, before the executor is started, when a grant is undeclared, cannot be
resolved or needs a capability the executor does not declare.

The credential boundary is enforced here. A run's configuration declares its
grants and its required capabilities and may carry a supervisor credential; an
identity named there, or by the result artifact, ends the run ``denied``. The
executor receives one ``ExecutionRequest`` and nothing else: no publisher, no
secret store and no supervisor credential is reachable from it. A redactor built
from the supervisor value and every value handed out is applied to every log line
the run emits, to the grant names in the stored record and the summary, and to the
result artifact before it is stored, so no resolved value reaches a line, a record,
a summary or a published artifact; it sees only those values. A secret value
shorter than ``MIN_SECRET_LENGTH`` cannot be redacted safely, so a short supervisor
value or a short grant ends the run ``denied`` before the redactor is armed with it.

The runtime never lets an error escape: it maps the error to a terminal outcome,
records the run and returns the finalization. A failure of the ``resolved`` step
itself (the work-item source read) leaves no record by design, but its returned
detail is redacted like every other. A run-state store
that rejects the finalization is surfaced the same way: the store error maps to a
terminal outcome, so the caller never receives ``published`` for a run whose
record was not stored.

Logging is best-effort on top of that guarantee. The ``emit`` helper applies the
run's redactor and swallows any failure of the log sink, so a sink that raises
cannot interrupt a step or the finalization: a sink failure never changes a run's
outcome and never leaves a published side effect unrecorded.

The trigger key is the run's idempotency key. Before any work, the runtime reads
the run-state store for that key: a key that already published does not execute
again, so a retry cannot repeat the side effect. The current supervisor value arms
the shared redactor before the cached finalization is returned with its detail and
grant names redacted. If the value cannot arm the redactor, the replay is denied
without returning cached data. Neither path rewrites the record. A key that ended
any other way is not cached, so it can be retried. If the store cannot be read,
the run fails closed rather than risk repeating the side effect.

The published record is the fast path, not the only guard. When the side effect
succeeds but the finalization write is rejected, no record exists for a retry to
find, so the retry walks the lifecycle again. The publisher is therefore keyed by
the run id and performs the side effect at most once per key: a repeated
``publish`` for a key that already published is a no-op, so the failure window
cannot duplicate the side effect.

Freshness is checked twice, with the same content-integrity invariant. At
``resolved`` the item must carry the reference the trigger named and its revision
must describe its own content, and a scan trigger must still derive the key it was
keyed with. Before the side effect, ``validated`` re-reads the item and applies the
same checks before requiring the revision the run started with. A reference
mismatch is a source contract violation and ends the run ``failed``; changed
content, including content returned under a stale revision field, ends it
``stale``, so stale content is never published.
"""

from __future__ import annotations

import math
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from typing import Final

from greenhouses.core import (
    IDENTITY_KEY,
    MIN_SECRET_LENGTH,
    ArtifactError,
    DeniedError,
    ExecutionError,
    ExecutionGrant,
    ExecutionRequest,
    ExecutorStatus,
    Finalization,
    Outcome,
    Ports,
    Redactor,
    ResultArtifact,
    RunConfig,
    RunState,
    SourceError,
    StaleError,
    Trigger,
    TriggerSource,
    WorkItem,
    advance,
    outcome_for,
    parse_artifact,
    revision_of,
    scan_trigger,
)

# The execution budget, in seconds, measured from the ``prepared`` instant. The
# polling loop never sleeps; a future executor adapter owns the real wait.
EXECUTION_BUDGET: Final = 600.0


@dataclass
class _Run:
    """The mutable state one run's steps share, so a step records and logs without a bundle."""

    trigger: Trigger
    ports: Ports
    config: RunConfig
    budget: float
    states: list[RunState] = field(default_factory=list)
    grants: tuple[str, ...] = ()
    redactor: Redactor = field(default_factory=Redactor)
    identity: str = ""

    def emit(self, line: str) -> None:
        """Emit one log line with the run's redactor applied, best-effort.

        A log sink is not part of a run's outcome: a sink that raises must not
        interrupt a step or the finalization, so its failure is swallowed here.
        This matters most for the failure line emitted from inside the ``except``
        handler below, where a second sink failure would otherwise escape before the
        run is recorded, and for the success line emitted after the side effect,
        where it would otherwise leave a published side effect without a record.
        """
        try:
            self.ports.log.emit(self.redactor.redact(line))
        except Exception:  # noqa: BLE001 - a log sink failure must not escape
            return None

    def advance_to(self, target: RunState) -> None:
        """Move through the transition table and record the state."""
        if self.states:
            advance(self.states[-1], target)
        self.states.append(target)


def resolve(ports: Ports, trigger: Trigger) -> WorkItem:
    """The ``resolved`` step: read the current work item."""
    return ports.source.read(trigger.reference)


def verify_reference(trigger: Trigger, item: WorkItem) -> None:
    """Reject an item a source returned for a reference the trigger did not name.

    Returning another item is a source contract violation, not content that moved
    on, so the run ends ``failed`` rather than ``stale``.
    """
    if item.reference != trigger.reference:
        raise SourceError(
            f"the source returned {item.reference.id!r}, not {trigger.reference.id!r}"
        )


def verify_revision(trigger: Trigger, item: WorkItem) -> None:
    """The checks shared by ``resolved`` and ``validated``: a mismatch ends ``stale``.

    The item's revision must still describe its own content — a source that returns
    changed content under the old revision field is rejected — and recomputing the
    scan key from the item must match the trigger's key, so a run never publishes
    newer content under a stale key.
    """
    if item.revision != revision_of(item.content):
        raise StaleError("the work item's revision does not describe its content")
    if trigger.source is TriggerSource.SCAN and scan_trigger(item).key != trigger.key:
        raise StaleError("the work item changed since it was scanned")


def configure(ports: Ports, item: WorkItem) -> ExecutionRequest:
    """The ``configured`` step: build the base execution request, before its grants."""
    return ports.role.build_request(item)


def prepare(ports: Ports, budget: float) -> float:
    """The ``prepared`` step: start the execution budget at the current instant.

    The budget must be finite, and so must the deadline it forms: adding two finite
    floats can overflow to infinity, and a non-finite deadline would make
    ``clock.now() >= deadline`` never hold, so the poll loop would never spend the
    budget. ``NaN`` and a non-finite clock reading are rejected the same way.
    """
    if not math.isfinite(budget):
        raise ExecutionError(f"the execution budget must be finite, not {budget!r}")
    deadline = ports.clock.now() + budget
    if not math.isfinite(deadline):
        raise ExecutionError(f"the execution deadline must be finite, not {deadline!r}")
    return deadline


def lease() -> None:
    """The ``leased`` step: a no-op until the lease port arrives."""
    return None


def _check_configuration(ports: Ports, config: RunConfig) -> None:
    """Deny a run whose configuration names an identity or needs a missing capability."""
    if config.identity is not None:
        raise DeniedError("the run configuration names a publishing identity")
    missing = config.capabilities - ports.executor.capabilities()
    if missing:
        raise DeniedError(f"the executor does not declare the capability {min(missing)!r}")


def _resolve_grants(run: _Run) -> dict[str, ExecutionGrant]:
    """Resolve exactly the declared grants; an undeclared or missing one denies the run.

    The redactor is armed with each value as it is handed out, not only once every
    grant resolved, so a value the store returned before a later grant fails is still
    known to the redactor that redacts the run's record, summary and log lines. A
    value shorter than ``MIN_SECRET_LENGTH`` is refused here, not only by the store,
    because a value that short cannot be redacted safely and would corrupt the
    redactor; it is denied before the grant is delivered or the redactor armed.
    """
    undeclared = run.ports.role.requested_grants() - run.config.grants
    if undeclared:
        raise DeniedError(f"the run requested the undeclared grant {min(undeclared)!r}")
    grants: dict[str, ExecutionGrant] = {}
    for name in sorted(run.config.grants):
        try:
            value = run.ports.secrets.resolve(name, run.trigger.key)
        except Exception as error:
            raise DeniedError(f"the grant {name!r} cannot be resolved") from error
        if len(value.reveal()) < MIN_SECRET_LENGTH:
            raise DeniedError(f"the grant {name!r} is shorter than {MIN_SECRET_LENGTH} characters")
        grants[name] = ExecutionGrant(name=name, run_id=run.trigger.key, value=value)
        run.redactor.arm([value])
    return grants


def _request_text(request: ExecutionRequest) -> Iterator[str]:
    yield from request.snapshot.keys()
    yield from request.snapshot.values()
    yield request.instructions
    yield from request.environment.keys()
    yield from request.environment.values()
    yield from request.arguments
    for grant in request.grants.values():
        yield grant.name  # The runtime keys the mapping by this same name.
        yield grant.run_id
        yield grant.value.reveal()


def _check_request_isolation(config: RunConfig, request: ExecutionRequest) -> None:
    supervisor = config.supervisor
    if supervisor is None:
        return
    value = supervisor.value.reveal()
    path = supervisor.path
    if any(value in text or (path and path in text) for text in _request_text(request)):
        raise DeniedError("the execution request contains supervisor credential material")


def grant(run: _Run, request: ExecutionRequest) -> ExecutionRequest:
    """The ``granted`` step: resolve declared grants and check the completed request.

    The publishing identity is resolved here too, from the run's role, so a role the
    supervisor cannot name a publishing identity for denies the run before the
    executor is started rather than at publication.
    """
    _check_configuration(run.ports, run.config)
    run.grants = tuple(sorted(run.config.grants))
    run.identity = _publishing_identity(run.ports, run.config)
    resolved = _resolve_grants(run)
    request = replace(
        request,
        snapshot=dict(request.snapshot),
        environment=dict(request.environment),
        grants=resolved,
    )
    _check_request_isolation(run.config, request)
    return request


def execute(ports: Ports, request: ExecutionRequest, deadline: float) -> str:
    """The ``executing`` step: start the executor and poll within the budget."""
    handle = ports.executor.start(request)
    while True:
        status = ports.executor.poll(handle)
        if ports.clock.now() >= deadline:
            ports.executor.stop(handle)
            raise ExecutionError("the execution budget is spent")
        if status is not ExecutorStatus.RUNNING:
            break
    if status is ExecutorStatus.SUCCEEDED:
        return ports.executor.result(handle)
    raise ExecutionError(f"the executor ended {status.value}")


def persist(ports: Ports, run_id: str, text: str, redactor: Redactor) -> ResultArtifact:
    """The ``artifact-persisted`` step: parse the result, check it, and store it.

    The artifact is the one output that leaves the system, so it is checked against
    the redactor before it is stored: an execution that echoes a resolved value into
    the artifact ends the run ``denied`` here, before the artifact is persisted or
    published, rather than carrying the value out through the store and the publisher.
    """
    artifact = parse_artifact(text)
    if redactor.redact(text) != text:
        raise DeniedError("the result artifact contains a grant value")
    ports.artifacts.put(run_id, artifact)
    stored = ports.artifacts.get(run_id)
    if stored != artifact:
        raise ArtifactError("the artifact store did not return the stored artifact")
    return artifact


def validate(run: _Run, item: WorkItem, artifact: ResultArtifact) -> None:
    """The ``validated`` step: re-read the item, reject a named identity, then validate.

    The execution may have taken the whole budget, so the current item is read
    again: the same reference must still resolve, its revision must describe its
    own content, and it must be the revision the run started with, or the run ends
    ``stale`` instead of publishing. An artifact that names a publishing identity is
    denied instead.
    """
    current = run.ports.source.read(run.trigger.reference)
    verify_reference(run.trigger, current)
    verify_revision(run.trigger, current)
    if current.revision != item.revision:
        raise StaleError("the work item changed during the execution")
    if IDENTITY_KEY in artifact.content:
        raise DeniedError("the result artifact names a publishing identity")
    run.ports.role.validate(item, artifact)


def _publishing_identity(ports: Ports, config: RunConfig) -> str:
    """The identity the supervisor resolved for the run's role, or the role itself.

    The role-name fallback exists only for the in-memory slice: with no supervisor
    credential wired there is nothing to resolve an identity from. A real publisher
    must not inherit it, and the ADR records that it goes when the first real
    publisher lands.
    """
    role = ports.role.role()
    if config.supervisor is None:
        return role
    return config.supervisor.identity_for(role)


def publish(run: _Run, item: WorkItem, artifact: ResultArtifact) -> None:
    """The ``published`` step: the supervisor performs the side effect under its identity.

    The run id is the trigger's idempotency key, so a repeated publish for a key
    that already published is a no-op and the side effect happens at most once. The
    identity was resolved for the run's role at ``granted`` and is never chosen by
    the execution.
    """
    run.ports.publisher.publish(run.trigger.key, run.identity, item, artifact)


def _redacted(redactor: Redactor, text: str | None) -> str | None:
    """Redact a run-visible detail string, leaving ``None`` unchanged.

    ``detail`` holds an exception type name, which is run-visible output like any
    other: a resolved value that happens to equal a type name (a credential value of
    ``RuntimeError``, say) would otherwise be disclosed through the returned and
    stored record even though the log line that carries it is redacted. Redacting it
    here, before the finalization is built, closes that route the same way the grant
    names and the log lines are closed.
    """
    return None if text is None else redactor.redact(text)


def _record(
    ports: Ports, run_id: str, finalization: Finalization, redactor: Redactor
) -> Finalization:
    """Store the finalization, surfacing a store failure as a ``failed`` finalization.

    A store that rejects the finalization has not recorded the run, so the caller
    must not be told the run ended with the outcome that could not be stored: a
    ``published`` would invite a retry that repeats the side effect. The store error
    maps through the same outcome function as every other error, and only its type
    name is kept, never its message. That type name is run-visible output too, so it
    is passed through the run's redactor before it is stored. No store failure
    escapes the runtime.
    """
    try:
        ports.runs.put(run_id, finalization)
    except Exception as error:  # noqa: BLE001 - a store failure must not escape
        return Finalization(
            outcome_for(error),
            finalization.states,
            _redacted(redactor, type(error).__name__),
            finalization.grants,
        )
    return finalization


def _finalize(run: _Run, outcome: Outcome, detail: str | None) -> Finalization:
    """Advance to ``finalized`` and return the finalization that was recorded.

    The grant names and the detail are redacted too: both are run-visible output, and
    either that carries a resolved value would otherwise disclose it through the
    record and the summary even though the redactor is armed. A name is kept only
    when it shares no value with the run, so a record still names its grants in the
    ordinary case.
    """
    run.advance_to(RunState.FINALIZED)
    grants = tuple(run.redactor.redact(name) for name in run.grants)
    finalization = Finalization(outcome, tuple(run.states), _redacted(run.redactor, detail), grants)
    return _record(run.ports, run.trigger.key, finalization, run.redactor)


def _walk(run: _Run, item: WorkItem) -> Outcome:
    """Walk the steps from ``configured`` to ``published``, returning the outcome."""
    request = configure(run.ports, item)
    run.advance_to(RunState.CONFIGURED)
    deadline = prepare(run.ports, run.budget)
    run.advance_to(RunState.PREPARED)
    lease()
    run.advance_to(RunState.LEASED)
    request = grant(run, request)
    run.advance_to(RunState.GRANTED)
    text = execute(run.ports, request, deadline)
    run.advance_to(RunState.EXECUTING)
    artifact = persist(run.ports, run.trigger.key, text, run.redactor)
    run.advance_to(RunState.ARTIFACT_PERSISTED)
    validate(run, item, artifact)
    run.advance_to(RunState.VALIDATED)
    publish(run, item, artifact)
    run.advance_to(RunState.PUBLISHED)
    run.emit(f"published {run.trigger.key}")
    return Outcome.PUBLISHED


def _stored_publish(ports: Ports, run_id: str) -> Finalization | None:
    """Return the finalization of an already-published run, or ``None``.

    The trigger key is the run's idempotency key: the side effect already happened
    for a key that published, so a repeated invocation returns the stored record
    instead of calling the publisher again. A run that ended any other way
    performed no side effect and is not cached, so it can be retried.
    """
    stored = ports.runs.get(run_id)
    if stored is not None and stored.outcome is Outcome.PUBLISHED:
        return stored
    return None


def _redacted_stored(finalization: Finalization, redactor: Redactor) -> Finalization:
    """Return a replay's run-visible view without changing its stored record."""
    return Finalization(
        finalization.outcome,
        finalization.states,
        _redacted(redactor, finalization.detail),
        tuple(redactor.redact(name) for name in finalization.grants),
    )


def _describe(error: BaseException) -> str:
    """Return a log-safe ``TypeName: message`` for ``error``, or just the type name.

    ``emit`` swallows a failing sink, but the message itself is built here, before
    ``emit`` is called and outside any ``try``. An error whose ``__str__`` raises (or
    returns a non-string) would otherwise escape ``run`` from the ``except`` handler
    that exists to keep every error inside the runtime, so formatting it is guarded.
    """
    try:
        return f"{type(error).__name__}: {error}"
    except Exception:  # noqa: BLE001 - a broken __str__ must not escape the runtime
        return type(error).__name__


def _arm_supervisor(redactor: Redactor, config: RunConfig) -> None:
    """Arm the redactor with the supervisor value, denying one too short to redact.

    The redactor checks a value before registering it: a one-character value would
    replace every occurrence of that character in every log line and in the summary,
    and an empty one matches at every text boundary. That is the same check every
    grant value passes, so the supervisor credential and each execution grant are
    held to one rule.
    """
    if config.supervisor is not None:
        redactor.arm([config.supervisor.value])


def _try_arm_supervisor(redactor: Redactor, config: RunConfig) -> BaseException | None:
    """Arm the supervisor value, returning the error instead of raising it.

    ``None`` means the redactor carries the value, or the run has no supervisor to
    arm. On failure, the caller still checks for a published record so the denial
    does not overwrite it.
    """
    try:
        _arm_supervisor(redactor, config)
    except Exception as error:  # noqa: BLE001 - the caller denies the run with it
        return error
    return None


def run(
    trigger: Trigger,
    ports: Ports,
    budget: float = EXECUTION_BUDGET,
    *,
    config: RunConfig | None = None,
    redactor: Redactor | None = None,
) -> Finalization:
    """Walk ``trigger`` through every state and say how the run ended.

    The trigger key is the run id the finalization is recorded under, and its
    idempotency key: a key that already published never executes again.
    The third positional argument is the execution ``budget`` in seconds.
    The keyword-only ``config`` declares the run's grants and required capabilities
    and carries its supervisor credential.

    ``redactor`` is the redactor the run arms with the supervisor value it starts
    with and every grant value it hands out. A composition root passes one in and
    reuses it to redact the run id it prints, so the summary cannot expose a value
    that happens to equal that identifier; the run id is the one run-visible output
    the runtime itself never formats. A supervisor value that cannot arm the
    redactor denies the invocation before execution. For a published key, that
    denial carries no cached data and leaves the stored record unchanged.
    """
    effective = config or RunConfig()
    shared = redactor if redactor is not None else Redactor()
    run_state = _Run(trigger=trigger, ports=ports, config=effective, budget=budget, redactor=shared)
    arm_error = _try_arm_supervisor(shared, effective)
    try:
        stored = _stored_publish(ports, trigger.key)
    except Exception as error:  # noqa: BLE001 - a store read failure must not escape
        # Without the idempotency read the run cannot know whether the side effect
        # already happened, so it fails closed rather than risk publishing twice.
        terminal_error = arm_error if arm_error is not None else error
        return _finalize(run_state, outcome_for(terminal_error), type(terminal_error).__name__)
    if stored is not None:
        if arm_error is not None:
            return Finalization(outcome_for(arm_error), ())
        return _redacted_stored(stored, shared)
    if arm_error is not None:
        return _finalize(run_state, outcome_for(arm_error), type(arm_error).__name__)
    try:
        item = resolve(ports, trigger)
    except Exception as error:  # noqa: BLE001 - a source failure leaves no record
        # No record is stored by design, but the returned detail is run-visible
        # output like any other and passes through the redactor the value armed.
        return Finalization(Outcome.FAILED, (), _redacted(run_state.redactor, type(error).__name__))
    run_state.advance_to(RunState.RECEIVED)
    run_state.advance_to(RunState.RESOLVED)
    detail: str | None = None
    try:
        verify_reference(trigger, item)
        verify_revision(trigger, item)
        outcome = _walk(run_state, item)
    except Exception as error:  # noqa: BLE001 - every escaping error maps to an outcome
        outcome = outcome_for(error)
        detail = type(error).__name__
        run_state.emit(_describe(error))
    return _finalize(run_state, outcome, detail)
