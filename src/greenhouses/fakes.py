"""In-memory implementations of every port, an echo role and the built-in sample.

Everything here is deterministic and touches no network, no file and no vendor. The
sample work item and the echo artifact are fixed, so an offline run is reproducible.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Final

from greenhouses.core import (
    ARTIFACT_VERSION,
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
    """Records each publication once, deduplicated by run id.

    The run id is the trigger's idempotency key, so a repeated publish for the same
    key is a no-op: a retry after a store failure that left no record cannot repeat
    the side effect.
    """

    def __init__(self) -> None:
        self.published: list[tuple[WorkItem, ResultArtifact]] = []
        self._published_keys: set[str] = set()

    def publish(self, run_id: str, item: WorkItem, artifact: ResultArtifact) -> None:
        if run_id in self._published_keys:
            return
        self._published_keys.add(run_id)
        self.published.append((item, artifact))


class InMemoryExecutor:
    """Reports success with a fixed result text on its first poll.

    The executor API is honoured, but the fake ignores the request it is given
    and the opaque handle the runtime hands back.
    """

    def __init__(self, result_text: str) -> None:
        self._result = result_text
        self._handles = 0

    def start(self, _: Mapping[str, str]) -> str:
        self._handles += 1
        return str(self._handles)

    def poll(self, _: str) -> ExecutorStatus:
        return ExecutorStatus.SUCCEEDED

    def result(self, _: str) -> str:
        return self._result

    def stop(self, _: str) -> None:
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
    """Keeps finalizations in a dictionary."""

    def __init__(self) -> None:
        self._records: dict[str, Finalization] = {}

    def get(self, run_id: str) -> Finalization | None:
        return self._records.get(run_id)

    def put(self, run_id: str, finalization: Finalization) -> None:
        self._records[run_id] = finalization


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
