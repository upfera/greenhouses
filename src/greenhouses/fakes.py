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
    ExecutionRequest,
    ExecutorStatus,
    Finalization,
    Ports,
    ResultArtifact,
    SecretValue,
    WorkItem,
    WorkItemRef,
    checked_secret,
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
    the side effect. The identity each publication used is recorded separately, so a
    test can see which identity the run resolved for its role.
    """

    def __init__(self) -> None:
        self.published: list[tuple[WorkItem, ResultArtifact]] = []
        self.identities: list[str] = []
        self._published_keys: set[str] = set()

    def publish(self, run_id: str, identity: str, item: WorkItem, artifact: ResultArtifact) -> None:
        if run_id in self._published_keys:
            return
        self._published_keys.add(run_id)
        self.identities.append(identity)
        self.published.append((item, artifact))


class InMemoryExecutor:
    """Reports success with a fixed result text on its first poll.

    The executor API is honoured, but the fake ignores the opaque handle the runtime
    hands back. Every request it is started with is recorded, so a test can inspect
    the one channel an execution receives. It declares the capabilities it is given.
    """

    def __init__(self, result_text: str, capabilities: frozenset[str] = frozenset()) -> None:
        self._result = result_text
        self._capabilities = capabilities
        self._handles = 0
        self.requests: list[ExecutionRequest] = []

    def capabilities(self) -> frozenset[str]:
        return self._capabilities

    def start(self, request: ExecutionRequest) -> str:
        self.requests.append(request)
        self._handles += 1
        return str(self._handles)

    def poll(self, _: str) -> ExecutorStatus:
        return ExecutorStatus.SUCCEEDED

    def result(self, _: str) -> str:
        return self._result

    def stop(self, _: str) -> None:
        return None


class InMemorySecretStore:
    """Resolves a grant from a fixed mapping of ``(name, run_id)`` to text.

    A name that is not present for that run is refused, and so is a value shorter
    than ``MIN_SECRET_LENGTH`` characters, because one too short cannot be redacted.
    """

    def __init__(self, values: Mapping[tuple[str, str], str] | None = None) -> None:
        self._values = dict(values or {})

    def resolve(self, name: str, run_id: str) -> SecretValue:
        try:
            value = self._values[(name, run_id)]
        except KeyError as error:
            raise LookupError(f"no grant {name!r} for the run {run_id!r}") from error
        return checked_secret(value)


class InMemoryLog:
    """Keeps every line the run emits, so a test can check what it saw."""

    def __init__(self) -> None:
        self.lines: list[str] = []

    def emit(self, line: str) -> None:
        self.lines.append(line)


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

    def role(self) -> str:
        return SAMPLE_SUMMARY

    def requested_grants(self) -> frozenset[str]:
        return frozenset()

    def build_request(self, item: WorkItem) -> ExecutionRequest:
        return ExecutionRequest(
            snapshot=dict(item.content),
            instructions="",
            environment={},
            arguments=(),
        )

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
        secrets=InMemorySecretStore(),
        log=InMemoryLog(),
    )
