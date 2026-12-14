"""The ports the run lifecycle consumes, and the bundle the runtime is wired with.

Only the ports this run consumes are here. Each is a ``typing.Protocol``, so an
implementation can live anywhere and the core stays free of any vendor.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from .artifacts import ResultArtifact
from .work import Finalization, WorkItem, WorkItemRef


class ExecutorStatus(StrEnum):
    """What an execution reports when it is polled."""

    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    STOPPED = "stopped"


class WorkItemSource(Protocol):
    """Reads the current state of a work item."""

    def read(self, reference: WorkItemRef) -> WorkItem: ...


class Publisher(Protocol):
    """Performs the side effect under the supervisor's own identity.

    ``publish`` is keyed by the run id, which is the trigger's idempotency key. An
    implementation must perform the side effect at most once per run id and treat a
    repeated call as a no-op, so a retry after a failure that left no stored record
    cannot repeat it.
    """

    def publish(self, run_id: str, item: WorkItem, artifact: ResultArtifact) -> None: ...


class Executor(Protocol):
    """An isolated execution; the handle it returns is opaque to the runtime."""

    def start(self, request: Mapping[str, str]) -> str: ...

    def poll(self, handle: str) -> ExecutorStatus: ...

    def result(self, handle: str) -> str: ...

    def stop(self, handle: str) -> None: ...


class ArtifactStore(Protocol):
    """Persists a result artifact by run id."""

    def put(self, run_id: str, artifact: ResultArtifact) -> None: ...

    def get(self, run_id: str) -> ResultArtifact | None: ...


class RunStateStore(Protocol):
    """Persists a finalization by run id."""

    def get(self, run_id: str) -> Finalization | None: ...

    def put(self, run_id: str, finalization: Finalization) -> None: ...


class Clock(Protocol):
    """The runtime's only source of time."""

    def now(self) -> float: ...


class RoleContract(Protocol):
    """Builds the execution request and validates the result artifact."""

    def build_request(self, item: WorkItem) -> Mapping[str, str]: ...

    def validate(self, item: WorkItem, artifact: ResultArtifact) -> None: ...


@dataclass(frozen=True)
class Ports:
    """Every port the runtime is wired with, in one bundle."""

    source: WorkItemSource
    role: RoleContract
    executor: Executor
    artifacts: ArtifactStore
    runs: RunStateStore
    publisher: Publisher
    clock: Clock
