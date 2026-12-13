"""The run lifecycle: walk one trigger through every state, offline and exactly.

Eleven states, the closed transition table in ``greenhouses.core`` and one named
function per step. ``leased`` and ``granted`` are explicit no-ops until their ports
arrive. The runtime never lets an error escape: it maps the error to a terminal
outcome, records the run and returns the finalization. A failure of the
``resolved`` step itself (the work-item source read) leaves no record by design.
A resolved item whose revision no longer describes its content, or a scan whose
re-read item no longer matches the revision the scan keyed on, ends ``stale`` with
a record, so stale content is never published under an old key.

The trigger key is the run id. Before any step the runtime atomically claims that
key in the run-state store: a key that already has a record returns that record
as-is, a simultaneous call cannot execute or publish the same unit of work twice,
and the claim is released once the run is over. Publishing is idempotent per run
id, so a completion whose record was lost can be retried without a second side
effect.
"""

from __future__ import annotations

import contextlib
from collections.abc import Mapping
from typing import Final

from greenhouses.core import (
    ArtifactError,
    ConcurrentRunError,
    ExecutionError,
    ExecutorStatus,
    Finalization,
    Outcome,
    Ports,
    ResultArtifact,
    RunState,
    RunStateStore,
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


def verify_revision(trigger: Trigger, item: WorkItem) -> None:
    """The ``resolved`` step's check: an item that no longer matches ends ``stale``.

    A scan trigger's key is the revision it saw. The item's revision must still
    describe its own content — a source that returns changed content under the old
    revision field is rejected — and recomputing the scan key from the re-read item
    must match the trigger's key. Together those prove the item has not moved on,
    so a run never publishes newer content under a stale key.
    """
    if item.revision != revision_of(item.content):
        raise StaleError("the work item's revision does not describe its content")
    if trigger.source is TriggerSource.SCAN and scan_trigger(item).key != trigger.key:
        raise StaleError("the work item changed since it was scanned")


def configure(ports: Ports, item: WorkItem) -> Mapping[str, str]:
    """The ``configured`` step: build the execution request."""
    return ports.role.build_request(item)


def prepare(ports: Ports, budget: float) -> float:
    """The ``prepared`` step: start the execution budget at the current instant."""
    return ports.clock.now() + budget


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


def validate(ports: Ports, item: WorkItem, artifact: ResultArtifact) -> None:
    """The ``validated`` step: the role validates the artifact."""
    ports.role.validate(item, artifact)


def publish(ports: Ports, run_id: str, item: WorkItem, artifact: ResultArtifact) -> None:
    """The ``published`` step: the publisher performs the side effect once per run."""
    ports.publisher.publish(run_id, item, artifact)


def _advance(states: list[RunState], target: RunState) -> None:
    """Move to ``target`` through the transition table and record it."""
    if states:
        advance(states[-1], target)
    states.append(target)


def _record(runs: RunStateStore, run_id: str, finalization: Finalization) -> None:
    """Store the finalization, letting no store failure escape the runtime."""
    with contextlib.suppress(Exception):
        runs.put(run_id, finalization)


def _release(runs: RunStateStore, run_id: str) -> None:
    """Release the claim, letting no store failure escape the runtime."""
    with contextlib.suppress(Exception):
        runs.release(run_id)


def _finalize(
    ports: Ports, run_id: str, states: list[RunState], outcome: Outcome, detail: str | None
) -> Finalization:
    """Advance to ``finalized``, record the run and return it."""
    _advance(states, RunState.FINALIZED)
    finalization = Finalization(outcome, tuple(states), detail)
    _record(ports.runs, run_id, finalization)
    return finalization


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
    validate(ports, item, artifact)
    _advance(states, RunState.VALIDATED)
    publish(ports, trigger.key, item, artifact)
    _advance(states, RunState.PUBLISHED)
    return Outcome.PUBLISHED


def run(trigger: Trigger, ports: Ports, budget: float = EXECUTION_BUDGET) -> Finalization:
    """Walk ``trigger`` through every state and say how the run ended.

    The trigger key is the run id. Before any work the runtime atomically claims
    that key, so a key that already has a record returns that record as-is and a
    simultaneous call cannot execute or publish the same unit of work twice. The
    claim is released once the run is over, and publishing is idempotent per run
    id, so even a completion whose record was lost cannot repeat the side effect.
    """
    states: list[RunState] = []
    try:
        completed = ports.runs.claim(trigger.key)
    except ConcurrentRunError:
        return Finalization(Outcome.FAILED, (), ConcurrentRunError.__name__)
    except Exception as error:  # noqa: BLE001 - a store failure ends the run, never escapes
        return _finalize(ports, trigger.key, states, outcome_for(error), type(error).__name__)
    if completed is not None:
        return completed
    try:
        try:
            item = resolve(ports, trigger)
        except Exception as error:  # noqa: BLE001 - a source failure leaves no record
            return Finalization(Outcome.FAILED, (), type(error).__name__)
        _advance(states, RunState.RECEIVED)
        _advance(states, RunState.RESOLVED)
        detail: str | None = None
        try:
            verify_revision(trigger, item)
            outcome = _walk(trigger, item, ports, budget, states)
        except Exception as error:  # noqa: BLE001 - every escaping error maps to an outcome
            outcome = outcome_for(error)
            detail = type(error).__name__
        return _finalize(ports, trigger.key, states, outcome, detail)
    finally:
        _release(ports.runs, trigger.key)
