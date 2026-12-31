"""Typed repositories over `Database` (data layer). Rows are pydantic models; no ORM.

Time handling: every timestamp is stored as ISO-8601 UTC text; callers pass aware datetimes (naive
values are treated as UTC). Retention: `TurnRepository.purge_expired`,
`TemporaryGrantRepository.purge`,
`HealthHistoryRepository.purge_older_than` and `StateCheckpointRepository.prune` implement the
cleanup
rules of the Data Model and the Failure and Recovery Model.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from nox.core.logging import get_logger
from nox.data.db import Database

log = get_logger(__name__)


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).isoformat()


def _now() -> datetime:
    return datetime.now(UTC)


class Row(BaseModel):
    model_config = ConfigDict(frozen=True)


# ---- state checkpoints ---------------------------------------------------------------------------


def written_row[RowT: Row](row: RowT | None, table: str, key: object) -> RowT:
    """Return the row that was just written, or say which one went missing.

    Every `add`/`create` here writes a row and reads it back to return it. That read cannot fail
    in practice, but it used to be guarded by a bare `assert`, which reported nothing when it did
    fail - `AssertionError:` with no message - and which `python -O` removes entirely, letting a
    `None` flow on as though it were a record.
    """
    if row is None:
        raise LookupError(f"{table}: row {key!r} was written but could not be read back")
    return row


class StateCheckpointRow(Row):
    model_config = ConfigDict(frozen=True, populate_by_name=True)

    id: int
    version: int
    ts: datetime
    reason: str
    state_json: str = Field(alias="json")  # column `json`


#: How long `forget_window_titles` waits for readers of the write-ahead log.
_ERASE_WAIT_MS = 100


class StateCheckpointRepository:
    KEEP = 200

    def __init__(self, db: Database, *, keep: int = KEEP) -> None:
        self._db = db
        self._keep = keep

    def save(self, version: int, reason: str, state_json: str) -> int:
        # A row holds a window title: what the history limit drops is overwritten on disk.
        with _erasing(self._db), self._db.transaction() as conn:
            cur = conn.execute(
                "INSERT INTO state_checkpoints (version, ts, reason, json) VALUES (?, ?, ?, ?)",
                (version, _iso(_now()), reason, state_json),
            )
            self._prune(conn)
        return int(cur.lastrowid or 0)

    def forget_window_titles(self) -> int:
        """Take the window title out of the whole history; return how many rows changed. A row
        that is no JSON cannot be searched for one and is dropped. The old pages are overwritten
        and the write-ahead log is emptied. Raises `sqlite3.Error` when that did not happen (the
        rows, or only the log with the old pages in it): call again later."""
        with _erasing(self._db):
            with self._db.transaction() as conn:
                dropped = conn.execute(
                    "DELETE FROM state_checkpoints WHERE NOT json_valid(json)"
                ).rowcount
                changed = conn.execute(
                    "UPDATE state_checkpoints SET json = json_set(json, '$.user.window_title', '')"
                    " WHERE json_extract(json, '$.user.window_title') != ''"
                ).rowcount
            # A short wait only: this runs on the core's loop, and the caller tries again.
            patience = self._db.execute("PRAGMA busy_timeout").fetchone()[0]
            self._db.execute(f"PRAGMA busy_timeout={_ERASE_WAIT_MS}")
            try:
                busy = self._db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]
            finally:
                self._db.execute(f"PRAGMA busy_timeout={int(patience)}")
        if busy:
            raise sqlite3.OperationalError("the write-ahead log is busy")
        return int(dropped) + int(changed)

    def latest(self) -> StateCheckpointRow | None:
        row = self._db.fetch_one("SELECT * FROM state_checkpoints ORDER BY id DESC LIMIT 1")
        return None if row is None else StateCheckpointRow(**dict(row))

    def prune(self, keep: int | None = None) -> int:
        with self._db.transaction() as conn:
            return self._prune(conn, keep)

    def _prune(self, conn: sqlite3.Connection, keep: int | None = None) -> int:
        limit = self._keep if keep is None else keep
        cur = conn.execute(
            "DELETE FROM state_checkpoints WHERE id NOT IN "
            "(SELECT id FROM state_checkpoints ORDER BY id DESC LIMIT ?)",
            (limit,),
        )
        return int(cur.rowcount)

    def count(self) -> int:
        row = self._db.fetch_one("SELECT COUNT(*) FROM state_checkpoints")
        return int(row[0]) if row else 0


# ---- health history ------------------------------------------------------------------------------


class HealthHistoryRow(Row):
    id: int
    ts: datetime
    component: str
    status: str
    reason: str


class HealthHistoryRepository:
    def __init__(self, db: Database) -> None:
        self._db = db

    def add(self, component: str, status: str, reason: str = "", ts: datetime | None = None) -> int:
        cur = self._db.execute(
            "INSERT INTO health_history (ts, component, status, reason) VALUES (?, ?, ?, ?)",
            (_iso(ts or _now()), component, status, reason),
        )
        return int(cur.lastrowid or 0)

    def list_recent(self, limit: int = 100, component: str | None = None) -> list[HealthHistoryRow]:
        if component is None:
            rows = self._db.fetch_all(
                "SELECT * FROM health_history ORDER BY id DESC LIMIT ?", (limit,)
            )
        else:
            rows = self._db.fetch_all(
                "SELECT * FROM health_history WHERE component = ? ORDER BY id DESC LIMIT ?",
                (component, limit),
            )
        return [HealthHistoryRow(**dict(r)) for r in rows]

    def latest_per_component(self) -> dict[str, HealthHistoryRow]:
        rows = self._db.fetch_all(
            "SELECT h.* FROM health_history h JOIN "
            "(SELECT component, MAX(id) AS id FROM health_history GROUP BY component) m "
            "ON h.id = m.id ORDER BY h.component"
        )
        return {str(r["component"]): HealthHistoryRow(**dict(r)) for r in rows}

    def purge_older_than(self, days: int = 30, now: datetime | None = None) -> int:
        cutoff = _iso((now or _now()) - timedelta(days=days))
        cur = self._db.execute("DELETE FROM health_history WHERE ts < ?", (cutoff,))
        return int(cur.rowcount)


# ---- sessions & turns ----------------------------------------------------------------------------


class SessionRow(Row):
    id: str
    started_at: datetime
    ended_at: datetime | None = None
    mode: str
    privacy_mode: str
    summary: str = ""


class TurnRow(Row):
    id: int
    session_id: str
    ts: datetime
    role: str
    text: str
    provider: str = ""
    latency_ms: int | None = None
    retain_until: datetime | None = None
    #: Said while cloud models were not allowed; never sent to a cloud provider (0012).
    private: bool = False
    #: The conversation the turn belongs to: a channel's (0016).
    conversation: str = ""


class SessionRepository:
    def __init__(self, db: Database) -> None:
        self._db = db

    def create(
        self,
        mode: str,
        privacy_mode: str,
        *,
        session_id: str | None = None,
        started_at: datetime | None = None,
    ) -> SessionRow:
        sid = session_id or str(uuid.uuid4())
        started = started_at or _now()
        self._db.execute(
            "INSERT INTO sessions (id, started_at, mode, privacy_mode) VALUES (?, ?, ?, ?)",
            (sid, _iso(started), mode, privacy_mode),
        )
        return written_row(self.get(sid), "sessions", sid)

    def get(self, session_id: str) -> SessionRow | None:
        row = self._db.fetch_one("SELECT * FROM sessions WHERE id = ?", (session_id,))
        return None if row is None else SessionRow(**dict(row))

    def end(self, session_id: str, summary: str = "", ended_at: datetime | None = None) -> bool:
        cur = self._db.execute(
            "UPDATE sessions SET ended_at = ?, summary = ? WHERE id = ? AND ended_at IS NULL",
            (_iso(ended_at or _now()), summary, session_id),
        )
        return cur.rowcount == 1

    def list_recent(self, limit: int = 20) -> list[SessionRow]:
        rows = self._db.fetch_all(
            "SELECT * FROM sessions ORDER BY started_at DESC LIMIT ?", (limit,)
        )
        return [SessionRow(**dict(r)) for r in rows]

    def active(self) -> SessionRow | None:
        row = self._db.fetch_one(
            "SELECT * FROM sessions WHERE ended_at IS NULL ORDER BY started_at DESC LIMIT 1"
        )
        return None if row is None else SessionRow(**dict(row))


class TurnRepository:
    def __init__(self, db: Database) -> None:
        self._db = db

    def add(
        self,
        session_id: str,
        role: str,
        text: str,
        *,
        provider: str = "",
        latency_ms: int | None = None,
        retain_until: datetime | None = None,
        ts: datetime | None = None,
        private: bool = False,
        conversation: str = "",
    ) -> int:
        cur = self._db.execute(
            "INSERT INTO turns (session_id, ts, role, text, provider, latency_ms, retain_until, "
            "private, conversation) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                session_id,
                _iso(ts or _now()),
                role,
                text,
                provider,
                latency_ms,
                _iso(retain_until),
                int(private),
                conversation,
            ),
        )
        return int(cur.lastrowid or 0)

    def get(self, turn_id: int) -> TurnRow | None:
        row = self._db.fetch_one("SELECT * FROM turns WHERE id = ?", (turn_id,))
        return None if row is None else TurnRow(**dict(row))

    def list_for_session(self, session_id: str, limit: int = 1000) -> list[TurnRow]:
        rows = self._db.fetch_all(
            "SELECT * FROM turns WHERE session_id = ? ORDER BY id LIMIT ?", (session_id, limit)
        )
        return [TurnRow(**dict(r)) for r in rows]

    def latest_for_conversation(
        self, session_id: str, conversation: str, limit: int
    ) -> list[TurnRow]:
        """The last `limit` turns of one conversation, oldest first."""
        rows = self._db.fetch_all(
            "SELECT * FROM turns WHERE session_id = ? AND conversation = ? ORDER BY id DESC "
            "LIMIT ?",
            (session_id, conversation, limit),
        )
        return [TurnRow(**dict(r)) for r in reversed(rows)]

    def purge_expired(self, now: datetime | None = None) -> int:
        """Delete turns whose `retain_until` has passed.

        NULL = keep until the session is deleted.
        """
        cur = self._db.execute(
            "DELETE FROM turns WHERE retain_until IS NOT NULL AND retain_until <= ?",
            (_iso(now or _now()),),
        )
        return int(cur.rowcount)

    def count_all(self) -> int:
        """Every stored turn (`nox.core.boot.transcripts`)."""
        row = self._db.fetch_one("SELECT count(*) FROM turns")
        return int(row[0]) if row is not None else 0

    def delete_all(self) -> int:
        """Remove every stored turn - only ever on the user's explicit request.

        The text also leaves the database file and its log; `VACUUM` clears what earlier deletions
        left behind in free pages. Backups made before still hold it until they expire.
        """
        with _erasing(self._db):
            removed = int(self._db.execute("DELETE FROM turns").rowcount)
        _rewrite(self._db, "VACUUM")
        return removed


# ---- tasks ---------------------------------------------------------------------------------------


class TaskStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    PAUSED = "paused"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"


class TaskRow(Row):
    id: str
    kind: str
    priority: int = 0
    status: TaskStatus = TaskStatus.PENDING
    payload: dict[str, Any] = Field(default_factory=dict)
    checkpoint: dict[str, Any] | None = None
    error: str = ""
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> TaskRow:
        data = dict(row)
        data["payload"] = json.loads(data.pop("payload_json") or "{}")
        raw_checkpoint = data.pop("checkpoint_json")
        data["checkpoint"] = None if raw_checkpoint is None else json.loads(raw_checkpoint)
        return cls(**data)


class TaskRepository:
    """Minimal v0.1 task store. Higher `priority` runs first, ties by creation order."""

    def __init__(self, db: Database) -> None:
        self._db = db

    def add(
        self,
        kind: str,
        payload: dict[str, Any] | None = None,
        *,
        priority: int = 0,
        task_id: str | None = None,
    ) -> TaskRow:
        tid = task_id or str(uuid.uuid4())
        now = _iso(_now())
        self._db.execute(
            "INSERT INTO tasks (id, kind, priority, status, payload_json, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (tid, kind, priority, TaskStatus.PENDING, json.dumps(payload or {}), now, now),
        )
        return written_row(self.get(tid), "tasks", tid)

    def get(self, task_id: str) -> TaskRow | None:
        row = self._db.fetch_one("SELECT * FROM tasks WHERE id = ?", (task_id,))
        return None if row is None else TaskRow.from_row(row)

    def set_status(self, task_id: str, status: TaskStatus, *, error: str = "") -> bool:
        cur = self._db.execute(
            "UPDATE tasks SET status = ?, error = ?, updated_at = ? WHERE id = ?",
            (status, error, _iso(_now()), task_id),
        )
        return cur.rowcount == 1

    def save_checkpoint(self, task_id: str, checkpoint: dict[str, Any]) -> bool:
        cur = self._db.execute(
            "UPDATE tasks SET checkpoint_json = ?, updated_at = ? WHERE id = ?",
            (json.dumps(checkpoint), _iso(_now()), task_id),
        )
        return cur.rowcount == 1

    def next_pending(self) -> TaskRow | None:
        row = self._db.fetch_one(
            "SELECT * FROM tasks WHERE status = ? ORDER BY priority DESC, created_at, id LIMIT 1",
            (TaskStatus.PENDING,),
        )
        return None if row is None else TaskRow.from_row(row)

    def list_by_status(
        self, *statuses: TaskStatus, limit: int = 100, kind: str | None = None
    ) -> list[TaskRow]:
        """`limit=-1` returns every match."""
        wanted = statuses or (TaskStatus.PENDING, TaskStatus.RUNNING, TaskStatus.PAUSED)
        marks = ",".join("?" for _ in wanted)
        of_kind = "" if kind is None else "AND kind = ? "
        rows = self._db.fetch_all(
            f"SELECT * FROM tasks WHERE status IN ({marks}) {of_kind}"  # noqa: S608 - placeholders only
            "ORDER BY priority DESC, created_at, id LIMIT ?",
            (*wanted, *(() if kind is None else (kind,)), limit),
        )
        return [TaskRow.from_row(r) for r in rows]

    def reset_running(self) -> int:
        """After a crash: RUNNING tasks go back to PENDING (their checkpoint is kept)."""
        cur = self._db.execute(
            "UPDATE tasks SET status = ?, updated_at = ? WHERE status = ?",
            (TaskStatus.PENDING, _iso(_now()), TaskStatus.RUNNING),
        )
        return int(cur.rowcount)

    def delete(self, task_id: str) -> bool:
        return self._db.execute("DELETE FROM tasks WHERE id = ?", (task_id,)).rowcount == 1


# ---- temporary grants ----------------------------------------------------------------------------


class TemporaryGrantRow(Row):
    grant_id: str
    agent: str = "*"
    tool: str = "*"
    action_glob: str = "*"
    target_glob: str = "*"
    scope: str = ""
    max_risk: str = "low"
    expires_at: datetime
    origin: str = "user"
    created_at: datetime
    revoked_at: datetime | None = None


class TemporaryGrantRepository:
    def __init__(self, db: Database) -> None:
        self._db = db

    def add(
        self,
        *,
        expires_at: datetime,
        grant_id: str | None = None,
        agent: str = "*",
        tool: str = "*",
        action_glob: str = "*",
        target_glob: str = "*",
        scope: str = "",
        max_risk: str = "low",
        origin: str = "user",
    ) -> TemporaryGrantRow:
        gid = grant_id or str(uuid.uuid4())
        self._db.execute(
            "INSERT INTO temporary_grants (grant_id, agent, tool, action_glob, target_glob, scope, "
            "max_risk, expires_at, origin, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                gid,
                agent,
                tool,
                action_glob,
                target_glob,
                scope,
                max_risk,
                _iso(expires_at),
                origin,
                _iso(_now()),
            ),
        )
        return written_row(self.get(gid), "temporary_grants", gid)

    def get(self, grant_id: str) -> TemporaryGrantRow | None:
        row = self._db.fetch_one("SELECT * FROM temporary_grants WHERE grant_id = ?", (grant_id,))
        return None if row is None else TemporaryGrantRow(**dict(row))

    def list_active(self, now: datetime | None = None) -> list[TemporaryGrantRow]:
        rows = self._db.fetch_all(
            "SELECT * FROM temporary_grants WHERE revoked_at IS NULL AND expires_at > ? "
            "ORDER BY expires_at",
            (_iso(now or _now()),),
        )
        return [TemporaryGrantRow(**dict(r)) for r in rows]

    def revoke(self, grant_id: str, now: datetime | None = None) -> bool:
        cur = self._db.execute(
            "UPDATE temporary_grants SET revoked_at = ? WHERE grant_id = ? AND revoked_at IS NULL",
            (_iso(now or _now()), grant_id),
        )
        return cur.rowcount == 1

    def purge(self, now: datetime | None = None) -> int:
        """Delete expired or revoked grants (their existence is already in the audit log)."""
        cur = self._db.execute(
            "DELETE FROM temporary_grants WHERE expires_at <= ? OR revoked_at IS NOT NULL",
            (_iso(now or _now()),),
        )
        return int(cur.rowcount)


# ---- erasing -------------------------------------------------------------------------------------


@contextmanager
def _erasing(db: Database) -> Iterator[None]:
    """Deletions inside this block overwrite what they remove with zeroes."""
    with db.lock:
        before = db.execute("PRAGMA secure_delete").fetchone()[0]
        db.execute("PRAGMA secure_delete=ON")
        try:
            yield
        finally:
            db.execute(f"PRAGMA secure_delete={int(before)}")


def _rewrite(db: Database, statement: str) -> None:
    """Run `statement`, which rewrites pages, and empty the write-ahead log, which still holds the
    old ones. The rows are gone either way, so a database that is busy only gets a warning."""
    with _erasing(db):
        try:
            db.execute(statement)
            busy = db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]
        except sqlite3.Error as exc:
            log.warning("db.erase_incomplete", error=type(exc).__name__)
            return
    if busy:
        log.warning("db.erase_incomplete", error="busy")


# ---- memory items (the `memory_items` table) -----------------------------------------------------


class MemoryItemRow(Row):
    id: int
    type: str
    text: str
    importance: float
    source: str = ""
    vault_path: str | None = None
    created_at: datetime
    last_used_at: datetime | None = None
    retain_until: datetime | None = None
    privacy_class: str = "normal"


class MemoryItemRepository:
    """CRUD over `memory_items` (+ FTS5 shadow table `memory_items_fts`, triggers already in
    0001_initial.sql). No privacy/zone decision here - `nox.memory.items.MemoryService` is the
    write-refusal boundary; this repository only persists what it is given."""

    def __init__(self, db: Database) -> None:
        self._db = db

    def add(
        self,
        *,
        type: str,  # noqa: A002 - matches the column name, kept for call-site readability
        text: str,
        importance: float,
        source: str = "",
        vault_path: str | None = None,
        privacy_class: str = "normal",
        retain_until: datetime | None = None,
        created_at: datetime | None = None,
    ) -> MemoryItemRow:
        row = self._db.insert_returning(
            "INSERT INTO memory_items "
            "(type, text, importance, source, vault_path, created_at, retain_until, privacy_class) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?) RETURNING *",
            (
                type,
                text,
                importance,
                source,
                vault_path,
                _iso(created_at or _now()),
                _iso(retain_until),
                privacy_class,
            ),
        )
        return MemoryItemRow(**dict(row))

    def get(self, item_id: int) -> MemoryItemRow | None:
        row = self._db.fetch_one("SELECT * FROM memory_items WHERE id = ?", (item_id,))
        return None if row is None else MemoryItemRow(**dict(row))

    def touch(self, item_id: int, *, ts: datetime | None = None) -> None:
        self._db.execute(
            "UPDATE memory_items SET last_used_at = ? WHERE id = ?", (_iso(ts or _now()), item_id)
        )

    def delete(self, item_id: int) -> bool:
        with _erasing(self._db):
            cur = self._db.execute("DELETE FROM memory_items WHERE id = ?", (item_id,))
            deleted = int(cur.rowcount) == 1
        if deleted:
            # The full-text index keeps the words of a deleted row until it is built anew.
            _rewrite(self._db, "INSERT INTO memory_items_fts(memory_items_fts) VALUES ('rebuild')")
        return deleted

    def delete_by_vault_path(self, vault_path: str) -> int:
        cur = self._db.execute("DELETE FROM memory_items WHERE vault_path = ?", (vault_path,))
        return int(cur.rowcount)

    def add_forgotten(self, digest: str) -> None:
        self._db.execute(
            "INSERT OR REPLACE INTO memory_forgotten (digest, forgotten_at) VALUES (?, ?)",
            (digest, _iso(_now())),
        )

    def remove_forgotten(self, digest: str) -> None:
        self._db.execute("DELETE FROM memory_forgotten WHERE digest = ?", (digest,))

    def is_forgotten(self, digest: str) -> bool:
        row = self._db.fetch_one("SELECT 1 FROM memory_forgotten WHERE digest = ?", (digest,))
        return row is not None

    def has_forgotten(self) -> bool:
        return self._db.fetch_one("SELECT 1 FROM memory_forgotten LIMIT 1") is not None

    def search_fts(self, query: str, limit: int = 10) -> list[MemoryItemRow]:
        """FTS5 fallback search (no embeddings available/loaded)."""
        rows = self._db.fetch_all(
            "SELECT m.* FROM memory_items m JOIN memory_items_fts f ON f.rowid = m.id "
            "WHERE memory_items_fts MATCH ? ORDER BY bm25(memory_items_fts) LIMIT ?",
            (query, limit),
        )
        return [MemoryItemRow(**dict(r)) for r in rows]

    def set_source(self, item_id: int, source: str) -> bool:
        cur = self._db.execute("UPDATE memory_items SET source = ? WHERE id = ?", (source, item_id))
        return int(cur.rowcount) == 1

    def list_by_types(self, types: list[str], *, limit: int | None = 200) -> list[MemoryItemRow]:
        """Items of the given types, most important first and newest first within a tie.
        `limit=None` returns all of them."""
        if not types:
            return []
        marks = ",".join("?" for _ in types)
        rows = self._db.fetch_all(
            f"SELECT * FROM memory_items WHERE type IN ({marks}) "  # noqa: S608 - placeholders only
            "ORDER BY importance DESC, created_at DESC, id DESC LIMIT ?",
            (*types, -1 if limit is None else limit),
        )
        return [MemoryItemRow(**dict(r)) for r in rows]

    def list_by_ids(self, ids: list[int]) -> list[MemoryItemRow]:
        if not ids:
            return []
        marks = ",".join("?" for _ in ids)
        rows = self._db.fetch_all(
            f"SELECT * FROM memory_items WHERE id IN ({marks})",  # noqa: S608 - placeholders only
            tuple(ids),
        )
        return [MemoryItemRow(**dict(r)) for r in rows]

    def list_expired(self, now: datetime | None = None) -> list[MemoryItemRow]:
        rows = self._db.fetch_all(
            "SELECT * FROM memory_items WHERE retain_until IS NOT NULL AND retain_until <= ?",
            (_iso(now or _now()),),
        )
        return [MemoryItemRow(**dict(r)) for r in rows]

    def purge_expired(self, now: datetime | None = None) -> int:
        cur = self._db.execute(
            "DELETE FROM memory_items WHERE retain_until IS NOT NULL AND retain_until <= ?",
            (_iso(now or _now()),),
        )
        return int(cur.rowcount)


# ---- proactive notifications (the `proactive_notifications` table) -------------------------------

#: Fallback for `NotificationRepository.purge_expired`'s `retention_days` when the caller has none
#: configured. `nox.proactive.store` re-exports this so `ProactiveConfig` can grow a matching
#: `notifications_retention_days` field later without this module depending on `nox.core.config`.
DEFAULT_NOTIFICATIONS_RETENTION_DAYS = 30


class NotificationRow(Row):
    id: str
    created_at: datetime
    priority: str
    kind: str
    title: str = ""
    body: str = ""
    source: str = ""
    channel: str = ""
    spoken: bool = False
    announced: bool = False
    suppressed_reason: str = ""
    dismissed_at: datetime | None = None
    expires_at: datetime | None = None


class NotificationRepository:
    """CRUD over `proactive_notifications`. `nox.proactive.store.NotificationStore` is the only
    intended caller (keeps the `id`-is-a-uuid-hex convention and the in-memory-fallback behaviour
    for tests/db-less callers there); this repository itself has no opinion on either."""

    def __init__(self, db: Database) -> None:
        self._db = db

    def add(
        self,
        *,
        id: str,  # noqa: A002 - matches the column name, kept for call-site readability
        priority: str,
        kind: str,
        title: str = "",
        body: str = "",
        source: str = "",
        channel: str = "",
        spoken: bool = False,
        announced: bool = False,
        suppressed_reason: str = "",
        created_at: datetime | None = None,
        dismissed_at: datetime | None = None,
        expires_at: datetime | None = None,
    ) -> NotificationRow:
        self._db.execute(
            "INSERT INTO proactive_notifications "
            "(id, created_at, priority, kind, title, body, source, channel, spoken, announced, "
            "suppressed_reason, dismissed_at, expires_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                id,
                _iso(created_at or _now()),
                priority,
                kind,
                title,
                body,
                source,
                channel,
                int(spoken),
                int(announced),
                suppressed_reason,
                _iso(dismissed_at),
                _iso(expires_at),
            ),
        )
        return written_row(self.get(id), "proactive_notifications", id)

    def get(self, notification_id: str) -> NotificationRow | None:
        row = self._db.fetch_one(
            "SELECT * FROM proactive_notifications WHERE id = ?", (notification_id,)
        )
        return None if row is None else NotificationRow(**dict(row))

    def list_recent(
        self, limit: int = 50, *, include_dismissed: bool = True
    ) -> list[NotificationRow]:
        """Newest first, matching `NotificationStore.list_recent`'s (and
        `HealthHistoryRepository.list_recent`'s) convention."""
        if include_dismissed:
            rows = self._db.fetch_all(
                "SELECT * FROM proactive_notifications ORDER BY created_at DESC LIMIT ?", (limit,)
            )
        else:
            rows = self._db.fetch_all(
                "SELECT * FROM proactive_notifications WHERE dismissed_at IS NULL "
                "ORDER BY created_at DESC LIMIT ?",
                (limit,),
            )
        return [NotificationRow(**dict(r)) for r in rows]

    def dismiss(self, notification_id: str, *, dismissed_at: datetime | None = None) -> bool:
        cur = self._db.execute(
            "UPDATE proactive_notifications SET dismissed_at = ? "
            "WHERE id = ? AND dismissed_at IS NULL",
            (_iso(dismissed_at or _now()), notification_id),
        )
        return cur.rowcount == 1

    def purge_expired(
        self,
        *,
        now: datetime | None = None,
        retention_days: int = DEFAULT_NOTIFICATIONS_RETENTION_DAYS,
    ) -> int:
        """Removes rows whose own `expires_at` has passed, plus dismissed rows older than
        `retention_days` (Data Model retention convention: dismissing something is not an
        instruction to forget it immediately, only to stop showing it)."""
        ts = now or _now()
        cutoff = ts - timedelta(days=retention_days)
        cur = self._db.execute(
            "DELETE FROM proactive_notifications WHERE "
            "(expires_at IS NOT NULL AND expires_at <= ?) OR "
            "(dismissed_at IS NOT NULL AND dismissed_at <= ?)",
            (_iso(ts), _iso(cutoff)),
        )
        return int(cur.rowcount)
