"""In-memory implementations of every port, an echo role and the built-in sample.

Everything here is deterministic and touches no network, no file and no vendor. The
sample work item and the echo artifact are fixed, so an offline run is reproducible.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Mapping
from threading import Lock
from typing import Final

from greenhouses.core import (
    ARTIFACT_VERSION,
    Clock,
    DeniedError,
    ExecutionError,
    ExecutionRequest,
    ExecutorStatus,
    Finalization,
    Lease,
    Ports,
    Publication,
    PublicationResult,
    ResultArtifact,
    RunRecord,
    SecretValue,
    TransitionError,
    Trigger,
    TriggerSource,
    WorkItem,
    WorkItemRef,
    checked_secret,
    lease_expiry,
    publication_key,
    revision_of,
)

from .github import FakeGitHub as FakeGitHub
from .github import FakeHttpResponse as FakeHttpResponse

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
    """Same-key effect deduplication with per-item accepted fences.

    The key, result and accepted fence are recorded atomically under a lock at the
    publisher's own boundary; it never consults a lease store. A recorded key
    returns its recorded result before any fence comparison, and a same-key request
    with a different logical payload is refused as an idempotency conflict. For a
    new key the fence must be positive and strictly above the highest fence already
    accepted for the item; the fence is checked before the item revision.
    """

    def __init__(self) -> None:
        self._lock = Lock()
        self.published: list[tuple[WorkItem, ResultArtifact]] = []
        self.identities: list[str] = []
        self.timeouts: list[float] = []
        self.records: dict[str, PublicationResult] = {}
        self._payloads: dict[str, tuple[object, ...]] = {}
        self._highest_fences: dict[WorkItemRef, int] = {}

    def publish(self, publication: Publication, *, timeout: float) -> PublicationResult:
        with self._lock:
            payload = _logical_payload(publication)
            recorded = self.records.get(publication.key)
            if recorded is not None:
                if self._payloads[publication.key] != payload:
                    raise DeniedError(
                        f"publication key {publication.key!r} has a different logical payload"
                    )
                return recorded
            _check_fence(publication, self._highest_fences)
            _check_revision(publication)
            result = PublicationResult(
                key=publication.key,
                revision=publication.item.revision,
                result=f"applied:{publication.key}",
                fence=publication.fence,
            )
            self.records[publication.key] = result
            self._payloads[publication.key] = payload
            self._highest_fences[publication.item.reference] = publication.fence
            self.identities.append(publication.identity)
            self.timeouts.append(timeout)
            self.published.append(_snapshot(publication.item, publication.artifact))
            return result


def _logical_payload(publication: Publication) -> tuple[object, ...]:
    """Return an immutable snapshot of the fields a retried key must match."""
    item = publication.item
    artifact = publication.artifact
    return (
        publication.operation,
        item.reference,
        item.revision,
        _content_snapshot(item.content),
        publication.identity,
        artifact.version,
        artifact.summary,
        _content_snapshot(artifact.content),
    )


def _content_snapshot(content: Mapping[str, str]) -> tuple[tuple[str, str], ...]:
    return tuple(sorted(content.items()))


def _snapshot(item: WorkItem, artifact: ResultArtifact) -> tuple[WorkItem, ResultArtifact]:
    return (
        WorkItem(item.reference, item.revision, dict(item.content)),
        ResultArtifact(artifact.version, artifact.summary, dict(artifact.content)),
    )


def _check_fence(publication: Publication, highest: Mapping[WorkItemRef, int]) -> None:
    if publication.fence <= 0:
        raise DeniedError("the publication fence must be positive")
    accepted = highest.get(publication.item.reference, 0)
    if publication.fence <= accepted:
        raise DeniedError("the publication fence is not above the highest accepted fence")


def _check_revision(publication: Publication) -> None:
    if publication.item.revision != revision_of(publication.item.content):
        raise DeniedError("the work item's revision does not describe its content")
    expected = publication_key(
        publication.operation, publication.item.reference, publication.item.revision
    )
    if publication.key != expected:
        raise DeniedError("the publication key does not match the item revision")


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
    """Thread-safe run records and event high-water marks for offline runs."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._records: dict[str, RunRecord] = {}
        self._sequences: dict[WorkItemRef, int] = {}

    def begin(self, trigger: Trigger) -> tuple[RunRecord, bool]:
        with self._lock:
            record = self._records.get(trigger.key)
            if record is not None:
                return record, False
            record = RunRecord(trigger)
            self._records[trigger.key] = record
            return record, True

    def get(self, run_id: str) -> Finalization | None:
        with self._lock:
            record = self._records.get(run_id)
            return None if record is None else record.finalization

    def finalize(self, run_id: str, finalization: Finalization) -> None:
        with self._lock:
            record = self._records.get(run_id)
            if record is None or record.finalization is not None:
                raise TransitionError("the run does not exist or is already finalized")
            trigger = record.trigger
            if trigger.source is TriggerSource.EVENT:
                previous = self._sequences.get(trigger.reference, trigger.sequence)
                self._sequences[trigger.reference] = max(previous, trigger.sequence)
            self._records[run_id] = RunRecord(trigger, finalization)

    def last_finalized_sequence(self, item: WorkItemRef) -> int | None:
        with self._lock:
            return self._sequences.get(item)

    def records(self, item: WorkItemRef) -> tuple[RunRecord, ...]:
        with self._lock:
            return tuple(
                record for record in self._records.values() if record.trigger.reference == item
            )

    def unfinished(self, item: WorkItemRef) -> tuple[RunRecord, ...]:
        with self._lock:
            return tuple(
                record
                for record in self._records.values()
                if record.finalization is None and record.trigger.reference == item
            )


class InMemoryLeaseStore:
    """Fenced leases for offline runs sharing the same store instance."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._fences: dict[WorkItemRef, int] = {}
        self._holders: dict[WorkItemRef, tuple[Lease, int]] = {}

    def acquire(self, trigger: Trigger, duration: float, clock: Clock) -> Lease | None:
        item = trigger.reference
        with self._lock:
            now = clock.now()
            expiry = lease_expiry(now, duration)
            holder = self._holders.get(item)
            if holder is not None and now < holder[0].expires_at and trigger.sequence <= holder[1]:
                return None
            fence = self._fences.get(item, 0) + 1
            lease = Lease(item, trigger.key, fence, now, expiry)
            self._fences[item] = fence
            self._holders[item] = lease, trigger.sequence
            return lease

    def release(self, lease: Lease) -> None:
        with self._lock:
            holder = self._holders.get(lease.item)
            if holder is not None and holder[0].matches(lease):
                del self._holders[lease.item]

    def is_current(self, lease: Lease, clock: Clock) -> bool:
        with self._lock:
            holder = self._holders.get(lease.item)
            return (
                holder is not None
                and holder[0].matches(lease)
                and clock.now() < holder[0].expires_at
            )

    def is_expired(self, item: WorkItemRef, run_id: str, clock: Clock) -> bool:
        with self._lock:
            holder = self._holders.get(item)
            return (
                holder is not None
                and holder[0].run_id == run_id
                and clock.now() >= holder[0].expires_at
            )

    def release_run(self, item: WorkItemRef, run_id: str) -> None:
        with self._lock:
            holder = self._holders.get(item)
            if holder is not None and holder[0].run_id == run_id:
                del self._holders[item]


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
        leases=InMemoryLeaseStore(),
        secrets=InMemorySecretStore(),
        log=InMemoryLog(),
    )


def triage_artifact_text(ref: str, revision: str, comment: str) -> str:
    """Return a triage artifact text mapping the reference, revision and comment."""
    document = {
        "version": ARTIFACT_VERSION,
        "summary": "triage",
        "content": {"ref": ref, "revision": revision, "comment": comment},
    }
    return json.dumps(document, sort_keys=True, separators=(",", ":"))


def implement_patch(ref: str) -> str:
    """Return a small git format-patch diff that applies to an empty repository."""
    return (
        "From 0000000000000000000000000000000000000000 Mon Sep 17 00:00:00 2001\n"
        "From: Greenhouses <greenhouses@example.com>\n"
        "Date: Thu, 1 Jan 2026 00:00:00 +0000\n"
        f"Subject: [PATCH] Implement issue {ref}\n"
        "\n---\n"
        f"diff --git a/implemented-{ref}.txt b/implemented-{ref}.txt\n"
        "new file mode 100644\n"
        "--- /dev/null\n"
        f"+++ b/implemented-{ref}.txt\n"
        "@@ -0,0 +1 @@\n"
        f"+implemented issue {ref}\n"
    )


def implement_artifact_text(
    ref: str,
    revision: str,
    *,
    title: str | None = None,
    body: str = "What was done:\n- Implemented.\n",
    patch: str | None = None,
) -> str:
    """Return an implement artifact text mapping the reference, revision and work."""
    document = {
        "version": ARTIFACT_VERSION,
        "summary": "implement",
        "content": {
            "ref": ref,
            "revision": revision,
            "title": f"feat: implement issue {ref}" if title is None else title,
            "body": body,
            "patch": implement_patch(ref) if patch is None else patch,
        },
    }
    return json.dumps(document, sort_keys=True, separators=(",", ":"))


def review_artifact_text(ref: str, revision: str, findings: list[dict[str, object]] | str) -> str:
    """Return a review artifact text carrying the reference, revision and findings."""
    encoded = findings if isinstance(findings, str) else json.dumps(findings, sort_keys=True)
    document = {
        "version": ARTIFACT_VERSION,
        "summary": "review",
        "content": {"ref": ref, "revision": revision, "findings": encoded},
    }
    return json.dumps(document, sort_keys=True, separators=(",", ":"))


class FakeExecutor:
    """A scripted executor keyed by the work-item reference in the snapshot.

    Each reference produces a valid triage artifact unless an explicit artifact
    text is given; references in ``failures`` end ``FAILED``. An optional
    ``on_start`` hook runs when the execution starts, so a test can edit or close
    an issue while the execution is in flight.
    """

    def __init__(
        self,
        artifacts: Mapping[str, str] | None = None,
        failures: Iterable[str] = (),
        on_start: Callable[[ExecutionRequest], None] | None = None,
    ) -> None:
        self._artifacts = dict(artifacts or {})
        self._failures = frozenset(failures)
        self._on_start = on_start
        self.requests: list[ExecutionRequest] = []
        self._handles: dict[str, tuple[ExecutorStatus, str]] = {}

    def capabilities(self) -> frozenset[str]:
        return frozenset()

    def start(self, request: ExecutionRequest) -> str:
        self.requests.append(request)
        if self._on_start is not None:
            self._on_start(request)
        handle = str(len(self._handles) + 1)
        ref = str(request.snapshot.get("ref", ""))
        if ref in self._failures:
            self._handles[handle] = (ExecutorStatus.FAILED, "")
            return handle
        revision = str(request.snapshot.get("revision", ""))
        if "implementation agent" in request.instructions.lower():
            default = implement_artifact_text(ref, revision)
        elif "review agent" in request.instructions.lower():
            default = review_artifact_text(ref, revision, [])
        else:
            default = triage_artifact_text(ref, revision, f"Triage comment for issue {ref}.")
        output = self._artifacts.get(ref, default)
        self._handles[handle] = (ExecutorStatus.SUCCEEDED, output)
        return handle

    def poll(self, handle: str) -> ExecutorStatus:
        return self._handles[handle][0]

    def result(self, handle: str) -> str:
        status, output = self._handles[handle]
        if status is not ExecutorStatus.SUCCEEDED:
            raise ExecutionError("the fake executor ended without a result")
        return output

    def stop(self, handle: str) -> None:
        return None
