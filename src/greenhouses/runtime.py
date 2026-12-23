"""Walk one trigger through the closed lifecycle under a fenced lease."""

from __future__ import annotations

import math
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Final

from greenhouses.core import (
    IDENTITY_KEY,
    MIN_SECRET_LENGTH,
    ArtifactError,
    Clock,
    DeniedError,
    ExecutionError,
    ExecutionGrant,
    ExecutionRequest,
    ExecutorStatus,
    Finalization,
    Lease,
    LeaseLostError,
    Outcome,
    Ports,
    Publication,
    Redactor,
    ResultArtifact,
    RunConfig,
    RunState,
    RunStateStore,
    SourceError,
    StaleError,
    SupersededError,
    TransitionError,
    Trigger,
    TriggerSource,
    WorkItem,
    WorkItemRef,
    advance,
    outcome_for,
    parse_artifact,
    revision_of,
    scan_trigger,
)

EXECUTION_BUDGET: Final = 600.0
MAX_SCAN_ATTEMPTS: Final = 3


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
    lease: Lease | None = None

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
    if (
        trigger.source is TriggerSource.SCAN
        and scan_trigger(item, occurrence=trigger.occurrence).key != trigger.key
    ):
        raise StaleError("the work item changed since it was scanned")


@dataclass(frozen=True)
class ScanRetry:
    """The scan trigger to run next, or the exhaustion detail when the cap is reached."""

    trigger: Trigger | None
    detail: str | None = None


def retryable_scan_trigger(
    item: WorkItem,
    runs: RunStateStore,
    occurrence_of: Callable[[WorkItemRef], str],
) -> ScanRetry:
    """Return a fresh scan trigger for a denied or failed run, or the idempotent one.

    A terminal ``denied`` or ``failed`` result is replayed with the current
    approval occurrence for up to ``MAX_SCAN_ATTEMPTS`` attempts per item
    revision; once the cap is reached no execution starts and the last failure
    type is reported. A successful run keeps its key and an unchanged denial
    keeps its occurrence.
    """
    trigger = scan_trigger(item)
    record = runs.get(trigger.key)
    if record is None or record.outcome not in {Outcome.DENIED, Outcome.FAILED}:
        return ScanRetry(trigger)
    occurrence = occurrence_of(item.reference)
    if not occurrence:
        return ScanRetry(trigger)
    failures = 1 if record.outcome is Outcome.FAILED else 0
    detail = record.detail if record.outcome is Outcome.FAILED else None
    attempt = 0
    while True:
        suffix = "" if attempt == 0 else f":{attempt}"
        candidate = scan_trigger(item, occurrence=f"{occurrence}{suffix}")
        stored = runs.get(candidate.key)
        if stored is None or stored.outcome is not Outcome.FAILED:
            return ScanRetry(candidate)
        failures += 1
        detail = stored.detail or detail
        if failures >= MAX_SCAN_ATTEMPTS:
            return ScanRetry(None, detail or "failed")
        attempt += 1


def configure(ports: Ports, item: WorkItem) -> ExecutionRequest:
    """The ``configured`` step: build the base execution request, before its grants."""
    return ports.role.build_request(item)


REF_KEY: Final = "ref"
REVISION_KEY: Final = "revision"


def read_instructions(module_file: str, filename: str = "instructions.txt") -> str:
    """Read a role's packaged instructions from beside its module."""
    return Path(module_file).with_name(filename).read_text(encoding="utf-8")


def role_request(
    item: WorkItem,
    instructions: str,
    *,
    extra: Mapping[str, str] | None = None,
) -> ExecutionRequest:
    """Build the shared role request: item content, reference, revision and extra keys."""
    snapshot = dict(item.content)
    snapshot[REF_KEY] = item.reference.id
    snapshot[REVISION_KEY] = item.revision
    if extra is not None:
        snapshot.update(extra)
    return ExecutionRequest(
        snapshot=snapshot,
        instructions=instructions,
        environment={},
        arguments=(),
    )


def role_artifact_content(
    item: WorkItem,
    artifact: ResultArtifact,
    keys: frozenset[str],
    *,
    label: str,
) -> Mapping[str, str]:
    """Check the shared artifact envelope and return its content."""
    content = artifact.content
    unknown = set(content) - keys
    if unknown:
        raise ArtifactError(f"the {label} artifact has the unknown key {min(unknown)!r}")
    missing = keys - set(content)
    if missing:
        raise ArtifactError(f"the {label} artifact misses the key {min(missing)!r}")
    if content[REF_KEY] != item.reference.id:
        raise ArtifactError(f"the {label} artifact names a different work item")
    if content[REVISION_KEY] != item.revision:
        raise ArtifactError(f"the {label} artifact names a different revision")
    return content


def prepare(budget: float, duration: float) -> None:
    """Validate the time limits before attempting to acquire a lease."""
    if not math.isfinite(budget):
        raise ExecutionError("the execution budget must be finite")
    if not math.isfinite(duration) or duration <= max(budget, 0):
        raise DeniedError("the lease duration must be longer than the execution budget")


def _check_sequence(run: _Run) -> None:
    if run.trigger.source is TriggerSource.EVENT:
        highest = run.ports.runs.last_finalized_sequence(run.trigger.reference)
        if highest is not None and run.trigger.sequence <= highest:
            raise SupersededError("the event sequence has already been finalized or overtaken")


def lease(run: _Run) -> Lease:
    """Acquire the lease and establish the start of the execution budget."""
    acquired = run.ports.leases.acquire(run.trigger, run.config.lease_duration, run.ports.clock)
    if acquired is None:
        raise LeaseLostError("a live lease already owns the work item")
    run.lease = acquired
    # A newer run could have finished and released while this run was preparing.
    _check_sequence(run)
    return acquired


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


def _remaining(clock: Clock, deadline: float) -> float:
    remaining = deadline - clock.now()
    if not 0 < remaining < math.inf:
        raise ExecutionError("the execution budget is spent")
    return remaining


def execute(ports: Ports, request: ExecutionRequest, deadline: float) -> str:
    """The ``executing`` step: start the executor and poll within the budget."""
    _remaining(ports.clock, deadline)
    handle = ports.executor.start(request)
    while True:
        status = ports.executor.poll(handle)
        try:
            _remaining(ports.clock, deadline)
        except ExecutionError:
            ports.executor.stop(handle)
            raise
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


def publish(
    run: _Run, item: WorkItem, artifact: ResultArtifact, held: Lease, deadline: float
) -> None:
    """Check the fence and budget immediately before starting the side effect."""
    if not run.ports.leases.is_current(held, run.ports.clock):
        raise LeaseLostError("the run no longer holds the work item lease")
    remaining = _remaining(run.ports.clock, deadline)
    publication = Publication.for_item(
        operation=run.ports.role.role(),
        item=item,
        identity=run.identity,
        artifact=artifact,
        fence=held.fence,
    )
    run.ports.publisher.publish(publication, timeout=remaining)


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


def _finalize(run: _Run, outcome: Outcome, detail: str | None) -> Finalization:
    grants = tuple(run.redactor.redact(name) for name in run.grants)
    states = tuple(run.states)
    run.advance_to(RunState.FINALIZED)
    finalization = Finalization(outcome, tuple(run.states), _redacted(run.redactor, detail), grants)
    try:
        run.ports.runs.finalize(run.trigger.key, finalization)
    except Exception as error:  # noqa: BLE001 - return an unrecorded result on a store failure
        return Finalization(
            outcome_for(error), states, _redacted(run.redactor, type(error).__name__), grants
        )
    return finalization


def _release(run: _Run) -> None:
    if run.lease is not None:
        try:
            run.ports.leases.release(run.lease)
        except Exception as error:  # noqa: BLE001 - a failed release cannot undo finalization
            run.emit(f"lease release failed: {_describe(error)}")


def _walk(run: _Run, item: WorkItem) -> Outcome:
    """Walk the steps from ``configured`` to ``published``, returning the outcome."""
    request = configure(run.ports, item)
    run.advance_to(RunState.CONFIGURED)
    prepare(run.budget, run.config.lease_duration)
    run.advance_to(RunState.PREPARED)
    held = lease(run)
    deadline = held.acquired_at + run.budget
    run.advance_to(RunState.LEASED)
    request = grant(run, request)
    run.advance_to(RunState.GRANTED)
    text = execute(run.ports, request, deadline)
    run.advance_to(RunState.EXECUTING)
    artifact = persist(run.ports, run.trigger.key, text, run.redactor)
    run.advance_to(RunState.ARTIFACT_PERSISTED)
    validate(run, item, artifact)
    run.advance_to(RunState.VALIDATED)
    publish(run, item, artifact, held, deadline)
    run.advance_to(RunState.PUBLISHED)
    run.emit(f"published {run.trigger.key}")
    return Outcome.PUBLISHED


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
) -> Finalization | None:
    """Run a newly claimed trigger or return a duplicate's stored outcome.

    An unfinished duplicate returns None without waiting. A storage failure
    returns a result without the ``finalized`` state. The shared redactor can
    also be used by the caller to redact the run id in its summary.
    """
    effective = config or RunConfig()
    shared = redactor if redactor is not None else Redactor()
    run_state = _Run(trigger=trigger, ports=ports, config=effective, budget=budget, redactor=shared)
    arm_error = _try_arm_supervisor(shared, effective)
    try:
        record, created = ports.runs.begin(trigger)
    except Exception as error:  # noqa: BLE001 - a failed begin must not start or finalize a run
        terminal_error = arm_error if arm_error is not None else error
        return Finalization(
            outcome_for(terminal_error), (), _redacted(shared, type(terminal_error).__name__)
        )
    if not created:
        if arm_error is not None:
            return Finalization(outcome_for(arm_error), ())
        stored = record.finalization
        return None if stored is None else _redacted_stored(stored, shared)
    run_state.advance_to(RunState.RECEIVED)
    if arm_error is not None:
        return _finalize(run_state, outcome_for(arm_error), type(arm_error).__name__)
    return _run_claimed(run_state)


def _recover(run: _Run) -> None:
    """Recover expired unfinished records before a higher-sequence delivery proceeds."""
    if run.trigger.source is not TriggerSource.EVENT:
        return
    for record in run.ports.runs.unfinished(run.trigger.reference):
        if record.trigger.sequence >= run.trigger.sequence:
            continue
        if not run.ports.leases.is_expired(
            run.trigger.reference, record.trigger.key, run.ports.clock
        ):
            continue
        try:
            run.ports.runs.finalize(
                record.trigger.key, Finalization(Outcome.FAILED, (RunState.FINALIZED,))
            )
        except TransitionError:
            if run.ports.runs.get(record.trigger.key) is None:
                raise
        try:
            run.ports.leases.release_run(run.trigger.reference, record.trigger.key)
        except Exception as error:  # noqa: BLE001 - an expired lease may expire on its own
            run.emit(f"lease release failed: {_describe(error)}")


def _run_claimed(run_state: _Run) -> Finalization:
    detail: str | None = None
    try:
        _check_sequence(run_state)
        _recover(run_state)
        item = resolve(run_state.ports, run_state.trigger)
        run_state.advance_to(RunState.RESOLVED)
        verify_reference(run_state.trigger, item)
        verify_revision(run_state.trigger, item)
        outcome = _walk(run_state, item)
    except Exception as error:  # noqa: BLE001 - every escaping error maps to an outcome
        outcome = outcome_for(error)
        detail = type(error).__name__
        run_state.emit(_describe(error))
    try:
        return _finalize(run_state, outcome, detail)
    finally:
        _release(run_state)
