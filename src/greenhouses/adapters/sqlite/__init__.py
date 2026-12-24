"""Run state and fenced leases in one caller-supplied SQLite database file."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import asdict
from pathlib import Path
from typing import Final

from greenhouses.core import (
    Clock,
    Finalization,
    Lease,
    Outcome,
    RunRecord,
    RunState,
    TransitionError,
    Trigger,
    TriggerSource,
    WorkItemRef,
    lease_expiry,
)

_SCHEMA: Final = """
CREATE TABLE IF NOT EXISTS runs (
    key TEXT PRIMARY KEY, item TEXT NOT NULL, sequence INTEGER NOT NULL,
    source TEXT NOT NULL, occurrence TEXT NOT NULL DEFAULT '', finalization TEXT
);
CREATE TABLE IF NOT EXISTS finalized_sequences (item TEXT PRIMARY KEY, sequence INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS leases (
    item TEXT PRIMARY KEY, fence INTEGER NOT NULL, run_id TEXT,
    sequence INTEGER NOT NULL, expiry REAL NOT NULL
);
"""


def _migrate(db: sqlite3.Connection) -> None:
    columns = {row[1] for row in db.execute("PRAGMA table_info(runs)")}
    if "occurrence" not in columns:
        db.execute("ALTER TABLE runs ADD COLUMN occurrence TEXT NOT NULL DEFAULT ''")


def _decode(text: str | None) -> Finalization | None:
    if text is None:
        return None
    data = json.loads(text)
    return Finalization(
        Outcome(data["outcome"]),
        tuple(map(RunState, data["states"])),
        data["detail"],
        tuple(data["grants"]),
    )


class SQLiteStore:
    """Implements both state ports; each operation uses its own connection."""

    def __init__(self, path: Path | str) -> None:
        self._path = Path(path).resolve()
        with closing(sqlite3.connect(self._path)) as db, db:
            db.executescript(_SCHEMA)
            _migrate(db)

    @contextmanager
    def _write(self) -> Iterator[sqlite3.Connection]:
        with closing(sqlite3.connect(self._path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            yield db

    def begin(self, trigger: Trigger) -> tuple[RunRecord, bool]:
        with self._write() as db:
            row = db.execute(
                "SELECT item, sequence, source, occurrence, finalization FROM runs WHERE key = ?",
                (trigger.key,),
            ).fetchone()
            if row is not None:
                item, sequence, source, occurrence, finalization = row
                original = Trigger(
                    trigger.key, WorkItemRef(item), sequence, TriggerSource(source), occurrence
                )
                return RunRecord(original, _decode(finalization)), False
            db.execute(
                "INSERT INTO runs (key, item, sequence, source, occurrence) VALUES (?, ?, ?, ?, ?)",
                (
                    trigger.key,
                    trigger.reference.id,
                    trigger.sequence,
                    trigger.source,
                    trigger.occurrence,
                ),
            )
            return RunRecord(trigger), True

    def get(self, run_id: str) -> Finalization | None:
        with closing(sqlite3.connect(self._path)) as db:
            row = db.execute("SELECT finalization FROM runs WHERE key = ?", (run_id,)).fetchone()
        return None if row is None else _decode(row[0])

    def finalize(self, run_id: str, finalization: Finalization) -> None:
        with self._write() as db:
            row = db.execute(
                """UPDATE runs SET finalization = ? WHERE key = ? AND finalization IS NULL
                   RETURNING item, sequence, source""",
                (json.dumps(asdict(finalization)), run_id),
            ).fetchone()
            if row is None:
                raise TransitionError("the run does not exist or is already finalized")
            item, sequence, source = row
            if source == TriggerSource.EVENT:
                db.execute(
                    """INSERT INTO finalized_sequences (item, sequence) VALUES (?, ?)
                       ON CONFLICT(item) DO UPDATE SET
                           sequence = max(sequence, excluded.sequence)""",
                    (item, sequence),
                )

    def last_finalized_sequence(self, item: WorkItemRef) -> int | None:
        with closing(sqlite3.connect(self._path)) as db:
            row = db.execute(
                "SELECT sequence FROM finalized_sequences WHERE item = ?", (item.id,)
            ).fetchone()
        return None if row is None else int(row[0])

    def records(self, item: WorkItemRef) -> tuple[RunRecord, ...]:
        with closing(sqlite3.connect(self._path)) as db:
            rows = db.execute(
                "SELECT key, item, sequence, source, occurrence, finalization FROM runs "
                "WHERE item = ? ORDER BY rowid",
                (item.id,),
            ).fetchall()
        return tuple(
            RunRecord(
                Trigger(key, WorkItemRef(item_id), sequence, TriggerSource(source), occurrence),
                _decode(finalization),
            )
            for key, item_id, sequence, source, occurrence, finalization in rows
        )

    def unfinished(self, item: WorkItemRef) -> tuple[RunRecord, ...]:
        with closing(sqlite3.connect(self._path)) as db:
            rows = db.execute(
                "SELECT key, item, sequence, source, occurrence FROM runs WHERE item = ? "
                "AND finalization IS NULL ORDER BY sequence, key",
                (item.id,),
            ).fetchall()
        return tuple(
            RunRecord(
                Trigger(key, WorkItemRef(item_id), sequence, TriggerSource(source), occurrence)
            )
            for key, item_id, sequence, source, occurrence in rows
        )

    def acquire(self, trigger: Trigger, duration: float, clock: Clock) -> Lease | None:
        item = trigger.reference
        with self._write() as db:
            row = db.execute(
                "SELECT fence, run_id, sequence, expiry FROM leases WHERE item = ?", (item.id,)
            ).fetchone()
            now = clock.now()
            expiry = lease_expiry(now, duration)
            fence = 1
            if row is not None:
                previous_fence, run_id, sequence, previous_expiry = row
                if run_id is not None and now < previous_expiry and trigger.sequence <= sequence:
                    return None
                fence = previous_fence + 1
            db.execute(
                """INSERT INTO leases (item, fence, run_id, sequence, expiry) VALUES (?, ?, ?, ?, ?)
                   ON CONFLICT(item) DO UPDATE SET fence = excluded.fence, run_id = excluded.run_id,
                       sequence = excluded.sequence, expiry = excluded.expiry""",
                (item.id, fence, trigger.key, trigger.sequence, expiry),
            )
            return Lease(item, trigger.key, fence, now, expiry)

    def release(self, lease: Lease) -> None:
        # Retain the counter even after the holder is gone.
        with self._write() as db:
            db.execute(
                "UPDATE leases SET run_id = NULL WHERE item = ? AND run_id = ? AND fence = ?",
                (lease.item.id, lease.run_id, lease.fence),
            )

    def is_current(self, lease: Lease, clock: Clock) -> bool:
        with closing(sqlite3.connect(self._path)) as db:
            row = db.execute(
                "SELECT expiry FROM leases WHERE item = ? AND run_id = ? AND fence = ?",
                (lease.item.id, lease.run_id, lease.fence),
            ).fetchone()
        return row is not None and clock.now() < float(row[0])

    def is_expired(self, item: WorkItemRef, run_id: str, clock: Clock) -> bool:
        with closing(sqlite3.connect(self._path)) as db:
            row = db.execute(
                "SELECT expiry FROM leases WHERE item = ? AND run_id = ?",
                (item.id, run_id),
            ).fetchone()
        return row is not None and clock.now() >= float(row[0])

    def release_run(self, item: WorkItemRef, run_id: str) -> None:
        with self._write() as db:
            db.execute(
                "UPDATE leases SET run_id = NULL WHERE item = ? AND run_id = ?",
                (item.id, run_id),
            )
