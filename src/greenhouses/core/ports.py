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
from .leases import Lease
from .publications import Publication, PublicationResult
from .secrets import SecretValue
from .work import Finalization, RunRecord, Trigger, WorkItem, WorkItemRef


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

    The client must bound its wait by ``timeout`` seconds. The execution never
    chooses the identity, which the supervisor resolved for the run's role.

    A supported publisher provides effect deduplication for the publication's
    stable key as well as state convergence. It records the key, result and
    accepted fence atomically at its own boundary, without depending on the lease
    store. A key it has already recorded returns the recorded result before any
    fence comparison; a same-key attempt with a different logical payload is an
    idempotency conflict and is refused.
    """

    def publish(self, publication: Publication, *, timeout: float) -> PublicationResult: ...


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
    """Claims trigger keys and persists terminal transitions."""

    def begin(self, trigger: Trigger) -> tuple[RunRecord, bool]:
        """Return the record and whether this call created it, atomically."""
        ...

    def get(self, run_id: str) -> Finalization | None: ...

    def finalize(self, run_id: str, finalization: Finalization) -> None:
        """Finalize an unfinished record and advance its event sequence atomically."""
        ...

    def last_finalized_sequence(self, item: WorkItemRef) -> int | None: ...

    def unfinished(self, item: WorkItemRef) -> tuple[RunRecord, ...]:
        """Return every unfinished record for ``item``."""
        ...

    def records(self, item: WorkItemRef) -> tuple[RunRecord, ...]:
        """Return every finished or unfinished record for ``item``."""
        ...


class LeaseStore(Protocol):
    """Coordinates time-limited, fenced ownership of work items."""

    def acquire(self, trigger: Trigger, duration: float, clock: Clock) -> Lease | None:
        """Take an absent, expired or lower-sequence lease, or return None."""
        ...

    def release(self, lease: Lease) -> None: ...

    def is_current(self, lease: Lease, clock: Clock) -> bool: ...

    def is_expired(self, item: WorkItemRef, run_id: str, clock: Clock) -> bool:
        """Whether ``item`` still records an expired lease held by ``run_id``."""
        ...

    def release_run(self, item: WorkItemRef, run_id: str) -> None:
        """Release the lease recorded for ``run_id`` if it is still the holder."""
        ...


class Clock(Protocol):
    """Seconds on a common time base for all processes sharing a lease store."""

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

    def resolve(self, name: str, _: str) -> SecretValue:
        raise DeniedError(f"no secret store holds the grant {name!r}")


class NullLog:
    """A log that discards every line; the default when a run has none wired."""

    def emit(self, _: str) -> None:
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
    leases: LeaseStore
    secrets: SecretStore = field(default_factory=NullSecretStore)
    log: Log = field(default_factory=NullLog)
