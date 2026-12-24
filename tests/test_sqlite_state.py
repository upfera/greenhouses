"""Run records survive reopening the database and are claimed once."""

from __future__ import annotations

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from multiprocessing import get_context
from multiprocessing.queues import Queue
from multiprocessing.synchronize import Barrier as ProcessBarrier
from pathlib import Path
from threading import Barrier

import pytest

from greenhouses.adapters.sqlite import SQLiteStore
from greenhouses.core import (
    Finalization,
    Outcome,
    RunRecord,
    RunState,
    TransitionError,
    event_trigger,
    scan_trigger,
)
from greenhouses.fakes import sample_work_item


def test_finalization_is_durable_and_cannot_be_replaced(tmp_path: Path) -> None:
    path = tmp_path / "runs.sqlite"
    store = SQLiteStore(path)
    trigger = event_trigger(sample_work_item().reference, 10)
    record, created = store.begin(trigger)
    assert created and record.finalization is None
    assert SQLiteStore(path).begin(trigger) == (record, False)
    failed = Finalization(Outcome.FAILED, (RunState.FINALIZED,), "ExecutionError", ("grant",))
    store.finalize(trigger.key, failed)
    reopened = SQLiteStore(path)
    with pytest.raises(TransitionError):
        reopened.finalize(trigger.key, Finalization(Outcome.PUBLISHED, (RunState.FINALIZED,)))
    assert reopened.get(trigger.key) == failed
    assert reopened.last_finalized_sequence(trigger.reference) == 10


def test_scan_occurrence_is_persisted_and_reconstructed(tmp_path: Path) -> None:
    path = tmp_path / "runs.sqlite"
    store = SQLiteStore(path)
    trigger = scan_trigger(sample_work_item(), occurrence="fence-2")
    record, created = store.begin(trigger)
    assert created and record.trigger == trigger
    reopened = SQLiteStore(path)
    assert reopened.begin(trigger) == (record, False)
    assert reopened.unfinished(trigger.reference) == (record,)


def test_records_returns_finished_and_unfinished_runs_for_the_item(tmp_path: Path) -> None:
    path = tmp_path / "runs.sqlite"
    store = SQLiteStore(path)
    item = sample_work_item()
    first = scan_trigger(item)
    second = scan_trigger(item, occurrence="fence-2")
    other = event_trigger(item.reference, 1)
    first_record, _ = store.begin(first)
    second_record, _ = store.begin(second)
    store.begin(other)
    failed = Finalization(Outcome.FAILED, (RunState.FINALIZED,), "ExecutionError")
    store.finalize(first.key, failed)
    assert store.records(item.reference) == (
        RunRecord(first, failed),
        second_record,
        RunRecord(other),
    )
    assert SQLiteStore(path).records(item.reference) == store.records(item.reference)
    assert first_record.finalization is None


def test_prior_schema_without_occurrence_is_migrated_on_open(tmp_path: Path) -> None:
    path = tmp_path / "runs.sqlite"
    item = sample_work_item()
    trigger = scan_trigger(item)
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript("""
            CREATE TABLE runs (
                key TEXT PRIMARY KEY, item TEXT NOT NULL, sequence INTEGER NOT NULL,
                source TEXT NOT NULL, finalization TEXT
            );
            CREATE TABLE finalized_sequences (
                item TEXT PRIMARY KEY, sequence INTEGER NOT NULL
            );
            CREATE TABLE leases (
                item TEXT PRIMARY KEY, fence INTEGER NOT NULL, run_id TEXT,
                sequence INTEGER NOT NULL, expiry REAL NOT NULL
            );
        """)
        db.execute(
            "INSERT INTO runs (key, item, sequence, source) VALUES (?, ?, ?, ?)",
            (trigger.key, trigger.reference.id, trigger.sequence, trigger.source.value),
        )
    store = SQLiteStore(path)
    record, created = store.begin(trigger)
    assert not created
    assert record.trigger == trigger
    changed = scan_trigger(item, occurrence="fence-2")
    changed_record, changed_created = store.begin(changed)
    assert changed_created
    assert set(store.unfinished(trigger.reference)) == {record, changed_record}
    assert SQLiteStore(path).begin(changed) == (changed_record, False)


def _claim(path: Path, barrier: ProcessBarrier, results: Queue[bool]) -> None:
    store = SQLiteStore(path)
    barrier.wait(timeout=10)
    _, created = store.begin(event_trigger(sample_work_item().reference, 10))
    results.put(created)


def test_two_processes_claim_one_record(tmp_path: Path) -> None:
    path = tmp_path / "runs.sqlite"
    context = get_context("spawn")
    barrier = context.Barrier(2)
    with closing(context.Queue()) as results:
        children = [context.Process(target=_claim, args=(path, barrier, results)) for _ in range(2)]
        for child in children:
            child.start()
        try:
            assert sorted(results.get(timeout=15) for _ in children) == [False, True]
        finally:
            for child in children:
                child.join(timeout=5)
                if child.is_alive():
                    child.kill()
                    child.join(timeout=5)
        assert [child.exitcode for child in children] == [0, 0]
        for child in children:
            child.close()
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT count(*) FROM runs").fetchone() == (1,)


@pytest.mark.parametrize("outcome", list(Outcome))
def test_finalization_rolls_back_if_sequence_write_fails(tmp_path: Path, outcome: Outcome) -> None:
    path = tmp_path / "runs.sqlite"
    store = SQLiteStore(path)
    trigger = event_trigger(sample_work_item().reference, -3)
    record, _ = store.begin(trigger)
    with closing(sqlite3.connect(path)) as db:
        db.execute("""
            CREATE TRIGGER reject_sequence BEFORE INSERT ON finalized_sequences
            BEGIN SELECT RAISE(ABORT, 'sequence write rejected'); END
        """)
        finalization = Finalization(outcome, (RunState.RECEIVED, RunState.FINALIZED))
        with pytest.raises(sqlite3.IntegrityError, match="sequence write rejected"):
            store.finalize(trigger.key, finalization)
        assert store.begin(trigger) == (record, False)
        assert store.last_finalized_sequence(trigger.reference) is None
        db.execute("DROP TRIGGER reject_sequence")
    store.finalize(trigger.key, finalization)
    assert store.get(trigger.key) == finalization
    assert store.last_finalized_sequence(trigger.reference) == -3
    assert store.get("unknown") is None


def test_concurrent_finalizations_keep_the_highest_sequence(tmp_path: Path) -> None:
    path = tmp_path / "runs.sqlite"
    store = SQLiteStore(path)
    item = sample_work_item().reference
    barrier = Barrier(2)
    result = Finalization(Outcome.FAILED, (RunState.FINALIZED,))

    def finish(sequence: int) -> None:
        conn = SQLiteStore(path)
        trigger = event_trigger(item, sequence)
        conn.begin(trigger)
        barrier.wait(timeout=5)
        conn.finalize(trigger.key, result)

    with ThreadPoolExecutor(2) as pool:
        assert list(pool.map(finish, [3, 10])) == [None, None]
    assert store.last_finalized_sequence(item) == 10
    assert store.get(event_trigger(item, 3).key) == result
    assert store.get(event_trigger(item, 10).key) == result
