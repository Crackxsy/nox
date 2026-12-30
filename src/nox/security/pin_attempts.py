"""Where failed PIN attempts are counted, and that a PIN exists at all.

The count and the lockout deadline used to live in the `PinManager` instance, which meant they
were gone the moment the core restarted - and the supervisor restarts the core on request. Five
guesses per restart is not a lockout. The counter therefore lives in the same database as the
audit log and survives a restart; `InMemoryPinAttemptStore` is the equivalent for a test or for a
`PinManager` built without a database.

Two more facts are kept here because neither the secret store nor the wall clock can be relied on
for them alone: that a PIN was set (another or emptied secret store must not read as "no PIN"),
and the running time at which a lockout began (a clock set forward must not end it).

Each table holds exactly one row. Neither is part of the append-only audit log: this is mutable
state by nature, and the attempts themselves are audited separately.
"""

from __future__ import annotations

import sqlite3
import threading
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

__all__ = [
    "InMemoryPinAttemptStore",
    "PinAttemptState",
    "PinAttemptStore",
    "SqlitePinAttemptStore",
]

_SCHEMA = """
CREATE TABLE IF NOT EXISTS pin_attempts (
    id           INTEGER PRIMARY KEY CHECK (id = 1),
    failed       INTEGER NOT NULL DEFAULT 0,
    locked_until TEXT
);
"""

_GUARD_SCHEMA = """
CREATE TABLE IF NOT EXISTS pin_guard (
    id           INTEGER PRIMARY KEY CHECK (id = 1),
    pin_recorded INTEGER NOT NULL DEFAULT 0,
    locked_mono  REAL
);
"""


@dataclass(frozen=True, slots=True)
class PinAttemptState:
    """Consecutive failures, and when the lockout they caused ends."""

    failed: int = 0
    locked_until: datetime | None = None
    #: `time.monotonic` when that lockout began; it counts from the computer's start.
    locked_mono: float | None = None


class PinAttemptStore(Protocol):
    def load(self) -> PinAttemptState: ...
    def save(self, state: PinAttemptState) -> None: ...
    def clear(self) -> None:
        """Forget the failures and the lockout; not that a PIN exists."""
        ...

    def pin_recorded(self) -> bool: ...
    def record_pin(self, present: bool) -> None: ...


class InMemoryPinAttemptStore:
    """Keeps the counter for the lifetime of the process. For tests and for offline tools."""

    def __init__(self) -> None:
        self._state = PinAttemptState()
        self._pin_recorded = False

    def load(self) -> PinAttemptState:
        return self._state

    def save(self, state: PinAttemptState) -> None:
        self._state = state

    def clear(self) -> None:
        self._state = PinAttemptState()

    def pin_recorded(self) -> bool:
        return self._pin_recorded

    def record_pin(self, present: bool) -> None:
        self._pin_recorded = present


class SqlitePinAttemptStore:
    """Keeps the counter in the Nox database, so a restart does not reset a lockout.

    The connection is the core's shared one (`nox.data.db.Database`), so `lock` must be that
    database's lock - with a lock of its own the store wrote in the middle of another thread's
    `db.transaction()`. And it never calls COMMIT on an autocommit connection: the only transaction
    such a COMMIT could end is someone else's.
    """

    def __init__(self, conn: sqlite3.Connection, *, lock: threading.RLock | None = None) -> None:
        self._conn = conn
        self._lock = lock or threading.RLock()
        with self._lock:
            self._conn.execute(_SCHEMA)
            self._conn.execute(_GUARD_SCHEMA)
            self._commit()

    def _commit(self) -> None:
        if self._conn.isolation_level is not None:  # a connection with implicit transactions
            self._conn.commit()

    def load(self) -> PinAttemptState:
        with self._lock:
            row = self._conn.execute(
                "SELECT failed, locked_until FROM pin_attempts WHERE id = 1"
            ).fetchone()
            guard = self._conn.execute("SELECT locked_mono FROM pin_guard WHERE id = 1").fetchone()
        if row is None:
            return PinAttemptState()
        locked_until = datetime.fromisoformat(row[1]) if row[1] else None
        locked_mono = None if guard is None or guard[0] is None else float(guard[0])
        return PinAttemptState(
            failed=int(row[0]), locked_until=locked_until, locked_mono=locked_mono
        )

    def save(self, state: PinAttemptState) -> None:
        locked = state.locked_until.isoformat() if state.locked_until is not None else None
        with self._lock:
            self._conn.execute(
                "INSERT INTO pin_guard (id, locked_mono) VALUES (1, ?)"
                " ON CONFLICT(id) DO UPDATE SET locked_mono = excluded.locked_mono",
                (state.locked_mono,),
            )
            self._conn.execute(
                "INSERT INTO pin_attempts (id, failed, locked_until) VALUES (1, ?, ?)"
                " ON CONFLICT(id) DO UPDATE SET failed = excluded.failed,"
                " locked_until = excluded.locked_until",
                (state.failed, locked),
            )
            self._commit()

    def clear(self) -> None:
        self.save(PinAttemptState())

    def pin_recorded(self) -> bool:
        with self._lock:
            row = self._conn.execute("SELECT pin_recorded FROM pin_guard WHERE id = 1").fetchone()
        return row is not None and bool(row[0])

    def record_pin(self, present: bool) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO pin_guard (id, pin_recorded) VALUES (1, ?)"
                " ON CONFLICT(id) DO UPDATE SET pin_recorded = excluded.pin_recorded",
                (int(present),),
            )
            self._commit()
