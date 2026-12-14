"""The run lifecycle: walk one trigger through every state, offline and exactly.

Eleven states, the closed transition table in ``greenhouses.core`` and one named
function per step. ``leased`` and ``granted`` are explicit no-ops until their ports
arrive. The runtime never lets an error escape: it maps the error to a terminal
outcome, records the run and returns the finalization. A failure of the
``resolved`` step itself (the work-item source read) leaves no record by design. A
run-state store that rejects the finalization is surfaced the same way: the store
error maps to a terminal outcome, so the caller never receives ``published`` for a
run whose record was not stored.

The trigger key is the run's idempotency key. Before any work, the runtime reads
the run-state store for that key: a key that already published returns its stored
finalization without executing again, so a retry cannot repeat the side effect. A
key that ended any other way performed no side effect and is not cached, so it can
be retried. If the store cannot be read, the run cannot know whether the side
effect already happened, so it fails closed and does not execute.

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
from collections.abc import Mapping
from typing import Final

from greenhouses.core import (
    ArtifactError,
    ExecutionError,
    ExecutorStatus,
    Finalization,
    Outcome,
    Ports,
    ResultArtifact,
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


def configure(ports: Ports, item: WorkItem) -> Mapping[str, str]:
    """The ``configured`` step: build the execution request."""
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


def grant() -> None:
    """The ``granted`` step: a no-op until the grant port arrives."""
    return None


def execute(ports: Ports, request: Mapping[str, str], deadline: float) -> str:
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


def persist(ports: Ports, run_id: str, text: str) -> ResultArtifact:
    """The ``artifact-persisted`` step: parse the result and store it."""
    artifact = parse_artifact(text)
    ports.artifacts.put(run_id, artifact)
    stored = ports.artifacts.get(run_id)
    if stored != artifact:
        raise ArtifactError("the artifact store did not return the stored artifact")
    return artifact


def validate(ports: Ports, trigger: Trigger, item: WorkItem, artifact: ResultArtifact) -> None:
    """The ``validated`` step: re-read the item, then let the role validate.

    The execution may have taken the whole budget, so the current item is read
    again: the same reference must still resolve, its revision must describe its
    own content, and it must be the revision the run started with, or the run ends
    ``stale`` instead of publishing. The content-integrity check is the same one
    ``resolved`` applies, so changed content returned under an unchanged revision
    field cannot pass.
    """
    current = ports.source.read(trigger.reference)
    verify_reference(trigger, current)
    verify_revision(trigger, current)
    if current.revision != item.revision:
        raise StaleError("the work item changed during the execution")
    ports.role.validate(item, artifact)


def publish(ports: Ports, run_id: str, item: WorkItem, artifact: ResultArtifact) -> None:
    """The ``published`` step: the publisher performs the side effect.

    The run id is the trigger's idempotency key, so a repeated publish for a key
    that already published is a no-op and the side effect happens at most once.
    """
    ports.publisher.publish(run_id, item, artifact)


def _advance(states: list[RunState], target: RunState) -> None:
    """Move to ``target`` through the transition table and record it."""
    if states:
        advance(states[-1], target)
    states.append(target)


def _record(ports: Ports, run_id: str, finalization: Finalization) -> Finalization:
    """Store the finalization, surfacing a store failure as a ``failed`` finalization.

    A store that rejects the finalization has not recorded the run, so the caller
    must not be told the run ended with the outcome that could not be stored: a
    ``published`` would invite a retry that repeats the side effect. The store error
    maps through the same outcome function as every other error, and only its type
    name is kept, never its message. No store failure escapes the runtime.
    """
    try:
        ports.runs.put(run_id, finalization)
    except Exception as error:  # noqa: BLE001 - a store failure must not escape
        return Finalization(outcome_for(error), finalization.states, type(error).__name__)
    return finalization


def _finalize(
    ports: Ports, run_id: str, states: list[RunState], outcome: Outcome, detail: str | None
) -> Finalization:
    """Advance to ``finalized`` and return the finalization that was recorded."""
    _advance(states, RunState.FINALIZED)
    return _record(ports, run_id, Finalization(outcome, tuple(states), detail))


def _walk(
    trigger: Trigger, item: WorkItem, ports: Ports, budget: float, states: list[RunState]
) -> Outcome:
    """Walk the steps from ``configured`` to ``published``, returning the outcome."""
    request = configure(ports, item)
    _advance(states, RunState.CONFIGURED)
    deadline = prepare(ports, budget)
    _advance(states, RunState.PREPARED)
    lease()
    _advance(states, RunState.LEASED)
    grant()
    _advance(states, RunState.GRANTED)
    text = execute(ports, request, deadline)
    _advance(states, RunState.EXECUTING)
    artifact = persist(ports, trigger.key, text)
    _advance(states, RunState.ARTIFACT_PERSISTED)
    validate(ports, trigger, item, artifact)
    _advance(states, RunState.VALIDATED)
    publish(ports, trigger.key, item, artifact)
    _advance(states, RunState.PUBLISHED)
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


def run(trigger: Trigger, ports: Ports, budget: float = EXECUTION_BUDGET) -> Finalization:
    """Walk ``trigger`` through every state and say how the run ended.

    The trigger key is the run id the finalization is recorded under, and its
    idempotency key: a key that already published returns its stored finalization
    without executing again.
    """
    states: list[RunState] = []
    try:
        stored = _stored_publish(ports, trigger.key)
    except Exception as error:  # noqa: BLE001 - a store read failure must not escape
        # Without the idempotency read the run cannot know whether the side effect
        # already happened, so it fails closed rather than risk publishing twice.
        return _finalize(ports, trigger.key, states, outcome_for(error), type(error).__name__)
    if stored is not None:
        return stored
    try:
        item = resolve(ports, trigger)
    except Exception as error:  # noqa: BLE001 - a source failure leaves no record
        return Finalization(Outcome.FAILED, (), type(error).__name__)
    _advance(states, RunState.RECEIVED)
    _advance(states, RunState.RESOLVED)
    detail: str | None = None
    try:
        verify_reference(trigger, item)
        verify_revision(trigger, item)
        outcome = _walk(trigger, item, ports, budget, states)
    except Exception as error:  # noqa: BLE001 - every escaping error maps to an outcome
        outcome = outcome_for(error)
        detail = type(error).__name__
    return _finalize(ports, trigger.key, states, outcome, detail)
