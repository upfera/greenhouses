"""One failure-injection table for the lifecycle's publication boundary."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, NoReturn, cast

import pytest
from runtime_support import run

from greenhouses.adapters.sqlite import SQLiteStore
from greenhouses.core import (
    ExecutionRequest,
    ExecutorStatus,
    Outcome,
    Ports,
    RunConfig,
    RunState,
    SecretStore,
    SecretValue,
    WorkItemRef,
    checked_secret,
    event_trigger,
)
from greenhouses.fakes import (
    EchoRole,
    InMemoryArtifactStore,
    InMemoryExecutor,
    InMemoryLog,
    InMemoryPublisher,
    InMemoryWorkItemSource,
    sample_artifact_text,
    sample_work_item,
)
from greenhouses.runtime import run as run_trigger


class ManualClock:
    now_at = 100.0

    def now(self) -> float:
        return self.now_at


class _EchoGrantRole(EchoRole):
    def requested_grants(self) -> frozenset[str]:
        return frozenset({"token"})


class _AnySecretStore:
    def resolve(self, name: str, run_id: str) -> SecretValue:
        return checked_secret("long-enough-value")


class _Injecting:
    """Delegate to a real port, raising on one named operation."""

    def __init__(self, target: object, failing: str) -> None:
        self._target = target
        self._failing = failing

    def __getattr__(self, name: str) -> Any:
        if name == self._failing:

            def fail(*_: object, **__: object) -> NoReturn:
                raise RuntimeError(f"{name} failed")

            return fail
        return getattr(self._target, name)


@dataclass(frozen=True)
class _Row:
    name: str
    target: str
    method: str
    outcome: Outcome
    effect: int
    record: str
    lease: str
    redelivery: str


_ROWS: tuple[_Row, ...] = (
    _Row("runs.begin", "runs", "begin", Outcome.FAILED, 0, "absent", "none", "fresh"),
    _Row(
        "runs.last_finalized_sequence",
        "runs",
        "last_finalized_sequence",
        Outcome.FAILED,
        0,
        "finalized",
        "none",
        "retry-after-finalized",
    ),
    _Row(
        "runs.unfinished",
        "runs",
        "unfinished",
        Outcome.FAILED,
        0,
        "finalized",
        "none",
        "retry-after-finalized",
    ),
    _Row(
        "runs.finalize",
        "runs",
        "finalize",
        Outcome.FAILED,
        1,
        "unfinished",
        "released",
        "unfinished-retry",
    ),
    _Row(
        "source.read",
        "source",
        "read",
        Outcome.FAILED,
        0,
        "finalized",
        "none",
        "retry-after-finalized",
    ),
    _Row(
        "role.build_request",
        "role",
        "build_request",
        Outcome.FAILED,
        0,
        "finalized",
        "none",
        "retry-after-finalized",
    ),
    _Row(
        "role.role",
        "role",
        "role",
        Outcome.FAILED,
        0,
        "finalized",
        "released",
        "retry-after-finalized",
    ),
    _Row(
        "role.requested_grants",
        "role",
        "requested_grants",
        Outcome.FAILED,
        0,
        "finalized",
        "released",
        "retry-after-finalized",
    ),
    _Row(
        "secrets.resolve",
        "secrets",
        "resolve",
        Outcome.DENIED,
        0,
        "finalized",
        "released",
        "retry-after-finalized",
    ),
    _Row(
        "leases.acquire",
        "leases",
        "acquire",
        Outcome.FAILED,
        0,
        "finalized",
        "none",
        "retry-after-finalized",
    ),
    _Row(
        "executor.capabilities",
        "executor",
        "capabilities",
        Outcome.FAILED,
        0,
        "finalized",
        "released",
        "retry-after-finalized",
    ),
    _Row(
        "executor.start",
        "executor",
        "start",
        Outcome.FAILED,
        0,
        "finalized",
        "released",
        "retry-after-finalized",
    ),
    _Row(
        "executor.poll",
        "executor",
        "poll",
        Outcome.FAILED,
        0,
        "finalized",
        "released",
        "retry-after-finalized",
    ),
    _Row(
        "executor.result",
        "executor",
        "result",
        Outcome.FAILED,
        0,
        "finalized",
        "released",
        "retry-after-finalized",
    ),
    _Row(
        "artifacts.put",
        "artifacts",
        "put",
        Outcome.FAILED,
        0,
        "finalized",
        "released",
        "retry-after-finalized",
    ),
    _Row(
        "artifacts.get",
        "artifacts",
        "get",
        Outcome.FAILED,
        0,
        "finalized",
        "released",
        "retry-after-finalized",
    ),
    _Row(
        "role.validate",
        "role",
        "validate",
        Outcome.FAILED,
        0,
        "finalized",
        "released",
        "retry-after-finalized",
    ),
    _Row(
        "leases.is_current",
        "leases",
        "is_current",
        Outcome.FAILED,
        0,
        "finalized",
        "released",
        "retry-after-finalized",
    ),
    _Row(
        "clock.now",
        "clock",
        "now",
        Outcome.FAILED,
        0,
        "finalized",
        "none",
        "retry-after-finalized",
    ),
    _Row(
        "publisher.publish",
        "publisher",
        "publish",
        Outcome.FAILED,
        0,
        "finalized",
        "released",
        "retry-after-finalized",
    ),
    _Row(
        "leases.release",
        "leases",
        "release",
        Outcome.PUBLISHED,
        1,
        "finalized",
        "live",
        "published-replay",
    ),
    _Row(
        "log.emit",
        "log",
        "emit",
        Outcome.PUBLISHED,
        1,
        "finalized",
        "released",
        "published-replay",
    ),
)

_CONFIG = RunConfig(grants=frozenset({"token"}))


def _healthy(
    runs: SQLiteStore,
    leases: SQLiteStore,
    publisher: InMemoryPublisher,
    clock: ManualClock,
) -> Ports:
    return Ports(
        source=InMemoryWorkItemSource(sample_work_item()),
        role=_EchoGrantRole(),
        executor=InMemoryExecutor(sample_artifact_text()),
        artifacts=InMemoryArtifactStore(),
        runs=runs,
        leases=leases,
        publisher=publisher,
        clock=clock,
        secrets=cast("SecretStore", _AnySecretStore()),
        log=InMemoryLog(),
    )


def _inject(ports: Ports, target: str, method: str) -> Ports:
    if target == "runs":
        return replace(ports, runs=cast("Any", _Injecting(ports.runs, method)))
    if target == "leases":
        return replace(ports, leases=cast("Any", _Injecting(ports.leases, method)))
    if target == "source":
        return replace(ports, source=cast("Any", _Injecting(ports.source, method)))
    if target == "role":
        return replace(ports, role=cast("Any", _Injecting(ports.role, method)))
    if target == "executor":
        return replace(ports, executor=cast("Any", _Injecting(ports.executor, method)))
    if target == "artifacts":
        return replace(ports, artifacts=cast("Any", _Injecting(ports.artifacts, method)))
    if target == "publisher":
        return replace(ports, publisher=cast("Any", _Injecting(ports.publisher, method)))
    if target == "clock":
        return replace(ports, clock=cast("Any", _Injecting(ports.clock, method)))
    if target == "secrets":
        return replace(ports, secrets=cast("Any", _Injecting(ports.secrets, method)))
    return replace(ports, log=cast("Any", _Injecting(ports.log, method)))


def _lease_rows(path: Path, item: WorkItemRef) -> list[tuple[object, object]]:
    with closing(sqlite3.connect(path)) as db:
        return db.execute("SELECT run_id, expiry FROM leases WHERE item = ?", (item.id,)).fetchall()


@pytest.mark.parametrize("row", _ROWS, ids=[row.name for row in _ROWS])
def test_failure_table(tmp_path: Path, row: _Row) -> None:
    path = tmp_path / f"{row.name}.sqlite"
    store = SQLiteStore(path)
    publisher = InMemoryPublisher()
    clock = ManualClock()
    base = _healthy(store, store, publisher, clock)
    ports = _inject(base, row.target, row.method)
    item = sample_work_item()
    trigger = event_trigger(item.reference, 1)
    result = run(trigger, ports, config=_CONFIG)

    assert result.outcome is row.outcome
    assert len(publisher.published) == row.effect

    stored = store.get(trigger.key)
    unfinished = [record.trigger.key for record in store.unfinished(item.reference)]
    if row.record == "absent":
        assert stored is None and unfinished == []
    elif row.record == "unfinished":
        assert stored is None and trigger.key in unfinished
    else:
        assert stored == result
        assert RunState.FINALIZED in stored.states

    lease_rows = _lease_rows(path, item.reference)
    if row.lease == "none":
        assert lease_rows == []
    elif row.lease == "released":
        assert len(lease_rows) == 1 and lease_rows[0][0] is None
    else:
        assert len(lease_rows) == 1 and lease_rows[0][0] == trigger.key

    healthy = _healthy(store, store, publisher, clock)
    higher = event_trigger(item.reference, 2)
    if row.redelivery == "fresh":
        assert run(trigger, healthy, config=_CONFIG).outcome is Outcome.PUBLISHED
        assert len(publisher.published) == 1
    elif row.redelivery == "retry-after-finalized":
        assert run(trigger, healthy, config=_CONFIG) == result
        assert len(publisher.published) == 0
        assert run(higher, healthy, config=_CONFIG).outcome is Outcome.PUBLISHED
        assert len(publisher.published) == 1
    elif row.redelivery == "unfinished-retry":
        assert run_trigger(trigger, healthy, config=_CONFIG) is None
        assert run(higher, healthy, config=_CONFIG).outcome is Outcome.PUBLISHED
        assert len(publisher.published) == 1
    else:
        assert run(trigger, healthy, config=_CONFIG) == result
        assert run(higher, healthy, config=_CONFIG).outcome is Outcome.PUBLISHED
        assert len(publisher.published) == 1


def test_executor_stop_failure_during_budget_exhaustion_is_finalized(
    tmp_path: Path,
) -> None:
    class _ExhaustingExecutor:
        def __init__(self, clock: ManualClock) -> None:
            self._clock = clock

        def capabilities(self) -> frozenset[str]:
            return frozenset()

        def start(self, request: ExecutionRequest) -> str:
            return "handle"

        def poll(self, handle: str) -> ExecutorStatus:
            self._clock.now_at += 10
            return ExecutorStatus.RUNNING

        def result(self, handle: str) -> str:
            return ""

        def stop(self, handle: str) -> None:
            raise RuntimeError("stop failed")

    clock = ManualClock()
    store = SQLiteStore(tmp_path / "stop.sqlite")
    publisher = InMemoryPublisher()
    ports = replace(
        _healthy(store, store, publisher, clock),
        executor=_ExhaustingExecutor(clock),
    )
    trigger = event_trigger(sample_work_item().reference, 1)
    result = run(
        trigger,
        ports,
        budget=5,
        config=RunConfig(grants=frozenset({"token"}), lease_duration=10),
    )
    assert result.outcome is Outcome.FAILED
    assert result.detail == "RuntimeError"
    assert RunState.FINALIZED in result.states
    assert publisher.published == []
