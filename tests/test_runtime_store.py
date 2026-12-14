"""A run-state store that rejects the finalization must not report success.

The finalization is the run's record. When the store refuses it the run has not
been recorded, so the runtime must not return the outcome that could not be
stored — a ``published`` would invite a retry that repeats the side effect. The
store error is surfaced through the same outcome mapping and only its type name is
kept, and no store failure escapes the runtime.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Final

import pytest

from greenhouses.core import (
    DomainError,
    Finalization,
    LeaseLostError,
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
    InMemoryPublisher,
    InMemoryRunStateStore,
    InMemoryWorkItemSource,
    sample_artifact_text,
    sample_work_item,
)
from greenhouses.runtime import run

_MARKER: Final = "SECRET-MARKER-123"


class _RejectingRunStateStore:
    """Rejects every finalization write, as a failing durable store would.

    Reads still work, so a test can prove the rejected write left no record.
    """

    def __init__(self, error: BaseException) -> None:
        self.error = error
        self.puts = 0
        self.records: dict[str, Finalization] = {}

    def get(self, run_id: str) -> Finalization | None:
        return self.records.get(run_id)

    def put(self, run_id: str, finalization: Finalization) -> None:
        self.puts += 1
        raise self.error


def _ports() -> Ports:
    return Ports(
        source=InMemoryWorkItemSource(sample_work_item()),
        role=EchoRole(),
        executor=InMemoryExecutor(sample_artifact_text()),
        artifacts=InMemoryArtifactStore(),
        runs=InMemoryRunStateStore(),
        publisher=InMemoryPublisher(),
        clock=FakeClock(),
    )


def test_rejected_finalization_is_not_reported_as_published() -> None:
    # The side effect already happened before the store was asked to record it.
    # Reporting the original ``published`` would invite a retry that repeats it.
    publisher = InMemoryPublisher()
    store = _RejectingRunStateStore(RuntimeError(_MARKER))
    trigger = scan_trigger(sample_work_item())
    ports = replace(_ports(), runs=store, publisher=publisher)
    finalization = run(trigger, ports)
    assert len(publisher.published) == 1
    assert store.puts == 1
    assert store.get(trigger.key) is None
    assert finalization.outcome is Outcome.FAILED
    assert finalization.detail == "RuntimeError"
    assert finalization.states[-1] is RunState.FINALIZED
    assert _MARKER not in repr(finalization)


@pytest.mark.parametrize(
    ("error", "outcome"),
    [
        (RuntimeError("x"), Outcome.FAILED),
        (DomainError("x"), Outcome.FAILED),
        (LeaseLostError("x"), Outcome.LEASE_LOST),
    ],
)
def test_rejected_finalization_maps_the_store_error(error: BaseException, outcome: Outcome) -> None:
    ports = replace(_ports(), runs=_RejectingRunStateStore(error))
    finalization = run(scan_trigger(sample_work_item()), ports)
    assert finalization.outcome is outcome
    assert finalization.detail == type(error).__name__
    assert finalization.states[-1] is RunState.FINALIZED
