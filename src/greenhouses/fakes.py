"""In-memory implementations of every port, an echo role and the built-in sample.

Everything here is deterministic and touches no network, no file and no vendor. The
sample work item and the echo artifact are fixed, so an offline run is reproducible.
The run-state store claims a run id atomically and the publisher is idempotent per
run id, so the in-memory run keeps the same concurrency and retry guarantees a
durable store would have to provide.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Mapping
from typing import Final

from greenhouses.core import (
    ARTIFACT_VERSION,
    ConcurrentRunError,
    DeniedError,
    ExecutorStatus,
    Finalization,
    Ports,
    ResultArtifact,
    WorkItem,
    WorkItemRef,
    revision_of,
)

SAMPLE_REFERENCE: Final = WorkItemRef("greenhouses-sample")
SAMPLE_CONTENT: Final = {"message": "hello from greenhouses"}
SAMPLE_SUMMARY: Final = "echo"


def sample_work_item() -> WorkItem:
    """Return the fixed work item every offline run uses."""
    return WorkItem(
        reference=SAMPLE_REFERENCE,
        revision=revision_of(SAMPLE_CONTENT),
        content=SAMPLE_CONTENT,
    )


def sample_artifact_text() -> str:
    """Return the artifact text the echo execution produces, canonically."""
    document = {
        "version": ARTIFACT_VERSION,
        "summary": SAMPLE_SUMMARY,
        "content": SAMPLE_CONTENT,
    }
    return json.dumps(document, sort_keys=True, separators=(",", ":"))


class FakeClock:
    """A clock that starts at ``start`` and advances by ``step`` on every call."""

    def __init__(self, *, start: float = 0.0, step: float = 1.0) -> None:
        self._instant = start
        self._step = step

    def now(self) -> float:
        instant = self._instant
        self._instant += self._step
        return instant


class InMemoryWorkItemSource:
    """Holds one work item and returns it for its own reference."""

    def __init__(self, item: WorkItem) -> None:
        self._item = item

    def read(self, reference: WorkItemRef) -> WorkItem:
        if reference != self._item.reference:
            raise LookupError(f"no work item for {reference.id!r}")
        return self._item


class InMemoryPublisher:
    """Remembers the first publication per run id, so a repeat is a no-op."""

    def __init__(self) -> None:
        self.published: list[tuple[WorkItem, ResultArtifact]] = []
        self._run_ids: set[str] = set()

    def publish(self, run_id: str, item: WorkItem, artifact: ResultArtifact) -> None:
        if run_id in self._run_ids:
            return
        self._run_ids.add(run_id)
        self.published.append((item, artifact))


class InMemoryExecutor:
    """Reports success with a fixed result text on its first poll."""

    def __init__(self, result_text: str) -> None:
        self._result = result_text
        self._handles = 0

    def start(self, request: Mapping[str, str]) -> str:
        self._handles += 1
        return str(self._handles)

    def poll(self, handle: str) -> ExecutorStatus:
        return ExecutorStatus.SUCCEEDED

    def result(self, handle: str) -> str:
        return self._result

    def stop(self, handle: str) -> None:
        return None


class InMemoryArtifactStore:
    """Keeps result artifacts in a dictionary."""

    def __init__(self) -> None:
        self._artifacts: dict[str, ResultArtifact] = {}

    def put(self, run_id: str, artifact: ResultArtifact) -> None:
        self._artifacts[run_id] = artifact

    def get(self, run_id: str) -> ResultArtifact | None:
        return self._artifacts.get(run_id)


class InMemoryRunStateStore:
    """Keeps finalizations in a dictionary and claims run ids atomically."""

    def __init__(self) -> None:
        self._records: dict[str, Finalization] = {}
        self._claimed: set[str] = set()
        self._lock = threading.Lock()

    def get(self, run_id: str) -> Finalization | None:
        with self._lock:
            return self._records.get(run_id)

    def put(self, run_id: str, finalization: Finalization) -> None:
        with self._lock:
            self._records[run_id] = finalization

    def claim(self, run_id: str) -> Finalization | None:
        with self._lock:
            completed = self._records.get(run_id)
            if completed is not None:
                return completed
            if run_id in self._claimed:
                raise ConcurrentRunError(f"{run_id!r} is already being run")
            self._claimed.add(run_id)
            return None

    def release(self, run_id: str) -> None:
        with self._lock:
            self._claimed.discard(run_id)


class EchoRole:
    """Builds a request from the item and echoes the same content as the artifact."""

    def build_request(self, item: WorkItem) -> Mapping[str, str]:
        return dict(item.content)

    def validate(self, item: WorkItem, artifact: ResultArtifact) -> None:
        if dict(artifact.content) != dict(item.content):
            raise DeniedError("the echo result does not match the work item")


def sample_ports() -> Ports:
    """Wire every port in memory for the offline sample run."""
    return Ports(
        source=InMemoryWorkItemSource(sample_work_item()),
        role=EchoRole(),
        executor=InMemoryExecutor(sample_artifact_text()),
        artifacts=InMemoryArtifactStore(),
        runs=InMemoryRunStateStore(),
        publisher=InMemoryPublisher(),
        clock=FakeClock(),
    )
