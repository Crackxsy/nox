"""Every table that promises a period is emptied by the hourly run."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from nox.core.boot.persistence import DbTurnStore
from nox.core.boot.retention import purge_expired_text
from nox.data.db import Database
from nox.data.repos import TurnRepository
from nox.remote.repo import (
    AUDIT_MAX_ROWS,
    AUDIT_RETENTION_DAYS,
    AUDIT_UNPAIRED_MAX_ROWS,
    RemoteRepository,
)

#: Emptied by the memory area's own loop (`nox.memory.install.keep_forgetting`).
ELSEWHERE = {"memory_items"}


class _Audit:
    def append(self, **_entry: Any) -> int:
        return 1


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "nox.db")
    database.migrate()
    yield database
    database.close()


def _with_deadline(db: Database) -> list[str]:
    tables = db.fetch_all("SELECT name FROM sqlite_master WHERE type = 'table'")
    return sorted(
        str(t["name"])
        for t in tables
        if any(c["name"] == "retain_until" for c in db.fetch_all(f"PRAGMA table_info({t['name']})"))
    )


def _insert(db: Database, table: str, key: int, retain_until: datetime) -> None:
    """One row with every required column filled with a made-up value."""
    values: dict[str, Any] = {"retain_until": retain_until.isoformat()}
    for column in db.fetch_all(f"PRAGMA table_info({table})"):
        name, kind = str(column["name"]), str(column["type"]).upper()
        if column["pk"]:
            values[name] = key if "INT" in kind else f"row-{key}"
        elif column["notnull"] and column["dflt_value"] is None and name not in values:
            values[name] = key if "INT" in kind or "REAL" in kind else f"made-up-{key}"
    db.execute("PRAGMA foreign_keys = OFF")
    db.execute(
        f"INSERT INTO {table} ({', '.join(values)}) VALUES ({', '.join('?' * len(values))})",
        tuple(values.values()),
    )


async def test_every_table_with_a_deadline_is_emptied_once_it_passes(db: Database) -> None:
    now = datetime.now(UTC)
    tables = [t for t in _with_deadline(db) if t not in ELSEWHERE]
    assert {"rl_events", "rl_matches", "rl_vision_frames"} <= set(tables)
    for table in tables:
        _insert(db, table, 1, now - timedelta(hours=1))
        _insert(db, table, 2, now + timedelta(days=1))

    counts = await purge_expired_text(DbTurnStore(TurnRepository(db), 7), db, _Audit())  # type: ignore[arg-type]

    left = {t: len(db.fetch_all(f"SELECT * FROM {t}")) for t in tables}
    assert left == dict.fromkeys(tables, 1)
    assert {t: counts[t] for t in ("rl_events", "rl_matches", "rl_vision_frames")} == {
        "rl_events": 1,
        "rl_matches": 1,
        "rl_vision_frames": 1,
    }


def _note(db: Database, when: datetime, *, device_id: str = "") -> None:
    RemoteRepository(db).append_audit(
        ts=when,
        channel="telegram",
        sender_id="made-up-sender",
        device_id=device_id,
        command="status",
        decision="allow" if device_id else "deny",
    )


async def test_the_remote_protocol_forgets_after_its_period(db: Database) -> None:
    now = datetime.now(UTC)
    _note(db, now - timedelta(days=AUDIT_RETENTION_DAYS + 1))
    _note(db, now - timedelta(days=AUDIT_RETENTION_DAYS + 1), device_id="phone")
    _note(db, now - timedelta(days=AUDIT_RETENTION_DAYS - 1), device_id="phone")

    counts = await purge_expired_text(DbTurnStore(TurnRepository(db), 7), db, _Audit())  # type: ignore[arg-type]

    assert counts["remote_audit"] == 2
    assert len(RemoteRepository(db).audit_entries()) == 1


def test_strangers_cannot_grow_the_remote_protocol_or_push_out_the_owner(db: Database) -> None:
    now = datetime.now(UTC)
    _note(db, now - timedelta(days=1), device_id="phone")
    for n in range(AUDIT_UNPAIRED_MAX_ROWS + 25):
        _note(db, now - timedelta(seconds=1000 - n % 1000))
    repo = RemoteRepository(db)

    assert repo.purge_audit(now) == 25

    rows = repo.audit_entries(AUDIT_MAX_ROWS)
    assert sum(not r["device_id"] for r in rows) == AUDIT_UNPAIRED_MAX_ROWS
    assert sum(r["device_id"] == "phone" for r in rows) == 1


def test_the_remote_protocol_has_an_upper_bound_for_everyone(db: Database) -> None:
    now = datetime.now(UTC)
    with db.transaction():
        for _ in range(AUDIT_MAX_ROWS + 3):
            _note(db, now, device_id="phone")

    assert RemoteRepository(db).purge_audit(now) == 3
