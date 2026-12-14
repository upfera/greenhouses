"""The ports the run lifecycle consumes, and the bundle the runtime is wired with.

Only the ports this run consumes are here. Each is a ``typing.Protocol``, so an
implementation can live anywhere and the core stays free of any vendor.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Protocol

from .artifacts import ResultArtifact
from .errors import DeniedError
from .execution import ExecutionRequest
from .secrets import SecretValue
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
    cannot repeat it. The identity is the one the supervisor resolved for the run's
    role; the execution never chooses it.
    """

    def publish(
        self, run_id: str, identity: str, item: WorkItem, artifact: ResultArtifact
    ) -> None: ...


class Executor(Protocol):
    """An isolated execution; the handle it returns is opaque to the runtime.

    The executor declares the capabilities it offers, so a run can be denied before
    it is started when it needs one the executor does not declare. It receives one
    ``ExecutionRequest`` and nothing else.
    """

    def capabilities(self) -> frozenset[str]: ...

    def start(self, request: ExecutionRequest) -> str: ...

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


class SecretStore(Protocol):
    """Resolves one named value for one run, and refuses a value too short to redact."""

    def resolve(self, name: str, run_id: str) -> SecretValue: ...


class Log(Protocol):
    """A sink for the run's log lines."""

    def emit(self, line: str) -> None: ...


class RoleContract(Protocol):
    """Names the role, the grants it requests, and builds and validates the run."""

    def role(self) -> str: ...

    def requested_grants(self) -> frozenset[str]: ...

    def build_request(self, item: WorkItem) -> ExecutionRequest: ...

    def validate(self, item: WorkItem, artifact: ResultArtifact) -> None: ...


class NullSecretStore:
    """A store with no values; resolving anything ends the run denied."""

    def resolve(self, name: str, run_id: str) -> SecretValue:
        raise DeniedError(f"no secret store holds the grant {name!r}")


class NullLog:
    """A log that discards every line; the default when a run has none wired."""

    def emit(self, line: str) -> None:
        return None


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
    secrets: SecretStore = field(default_factory=NullSecretStore)
    log: Log = field(default_factory=NullLog)
