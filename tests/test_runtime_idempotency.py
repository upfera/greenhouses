"""Idempotency: the atomic run-state claim and the idempotent publish.

A repeated trigger returns its recorded finalization without executing again; a
simultaneous call for the same trigger is turned away by the atomic claim; and a
completion whose record was lost cannot repeat the publish, because publishing is
idempotent per run id.
"""

from __future__ import annotations

import threading
from collections.abc import Mapping
from dataclasses import replace
from typing import Final

from greenhouses.core import (
    ExecutorStatus,
    Finalization,
    Outcome,
    parse_artifact,
    scan_trigger,
)
from greenhouses.fakes import (
    InMemoryExecutor,
    InMemoryPublisher,
    InMemoryRunStateStore,
    sample_artifact_text,
    sample_ports,
    sample_work_item,
)
from greenhouses.runtime import run

_TRIGGER: Final = scan_trigger(sample_work_item())


class _CountingExecutor(InMemoryExecutor):
    """Counts how many executions were started."""

    def __init__(self, result_text: str) -> None:
        super().__init__(result_text)
        self.starts = 0

    def start(self, request: Mapping[str, str]) -> str:
        self.starts += 1
        return super().start(request)


class _BlockingExecutor:
    """Signals when it starts, then waits for release before succeeding."""

    def __init__(self, started: threading.Event, release: threading.Event) -> None:
        self._started = started
        self._release = release
        self.starts = 0

    def start(self, request: Mapping[str, str]) -> str:
        self.starts += 1
        self._started.set()
        self._release.wait(timeout=5)
        return "handle"

    def poll(self, handle: str) -> ExecutorStatus:
        return ExecutorStatus.SUCCEEDED

    def result(self, handle: str) -> str:
        return sample_artifact_text()

    def stop(self, handle: str) -> None:
        return None


class _UnrecordableRunStateStore(InMemoryRunStateStore):
    """Claims run ids but loses every finalization write."""

    def put(self, run_id: str, finalization: Finalization) -> None:
        raise RuntimeError("store down")


def test_a_repeated_trigger_is_returned_without_executing_again() -> None:
    executor = _CountingExecutor(sample_artifact_text())
    publisher = InMemoryPublisher()
    runs = InMemoryRunStateStore()
    ports = replace(sample_ports(), executor=executor, publisher=publisher, runs=runs)
    first = run(_TRIGGER, ports)
    second = run(_TRIGGER, ports)
    third = run(_TRIGGER, ports)
    assert first.outcome is Outcome.PUBLISHED
    assert second == first
    assert third == first
    assert executor.starts == 1
    assert len(publisher.published) == 1


def test_publish_is_idempotent_when_the_completion_is_not_recorded() -> None:
    executor = _CountingExecutor(sample_artifact_text())
    publisher = InMemoryPublisher()
    runs = _UnrecordableRunStateStore()
    ports = replace(sample_ports(), executor=executor, publisher=publisher, runs=runs)
    first = run(_TRIGGER, ports)
    assert first.outcome is Outcome.PUBLISHED
    assert len(publisher.published) == 1
    second = run(_TRIGGER, ports)
    # The record was lost, so the run may execute again, but the side effect is
    # idempotent per run id and happens exactly once.
    assert second.outcome is Outcome.PUBLISHED
    assert runs.get(_TRIGGER.key) is None
    assert executor.starts == 2
    assert len(publisher.published) == 1


def test_simultaneous_calls_publish_once() -> None:
    started = threading.Event()
    release = threading.Event()
    executor = _BlockingExecutor(started, release)
    publisher = InMemoryPublisher()
    runs = InMemoryRunStateStore()
    ports = replace(sample_ports(), executor=executor, publisher=publisher, runs=runs)
    threaded: list[Finalization] = []
    worker = threading.Thread(target=lambda: threaded.append(run(_TRIGGER, ports)))
    worker.start()
    assert started.wait(timeout=5)
    # The first run holds the claim while blocked inside ``start``; the second
    # call must be turned away instead of executing and publishing as well.
    overlapping = run(_TRIGGER, ports)
    release.set()
    worker.join(timeout=5)
    assert not worker.is_alive()
    assert overlapping.outcome is Outcome.FAILED
    assert overlapping.detail == "ConcurrentRunError"
    assert overlapping.states == ()
    assert executor.starts == 1
    assert publisher.published == [(sample_work_item(), parse_artifact(sample_artifact_text()))]
    assert threaded[0].outcome is Outcome.PUBLISHED
