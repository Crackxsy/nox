"""Expired conversation and chat text is really deleted (`nox.core.boot.retention`)."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from nox.app import NoxCore
from nox.core.boot.persistence import DbTurnStore
from nox.core.boot.retention import keep_purging, purge_expired_text
from nox.core.config import load_config
from nox.data.db import Database
from nox.data.repos import SessionRepository, TurnRepository
from nox.data.stream_repos import ChatEventRepository
from tests._ports import free_port_base

DEFAULTS_PATH = Path(__file__).resolve().parents[2] / "config" / "defaults.yaml"


class _Audit:
    def __init__(self) -> None:
        self.entries: list[dict[str, Any]] = []

    def append(self, **entry: Any) -> int:
        self.entries.append(entry)
        return len(self.entries)

    def verify_chain(self) -> bool:
        return True


def _seed(db: Database) -> None:
    """One expired, one still valid and one never-expiring row of each kind."""
    session_id = SessionRepository(db).create("companion", "balanced").id
    now = datetime.now(UTC)
    for label, until in (
        ("old", now - timedelta(days=1)),
        ("fresh", now + timedelta(days=1)),
        ("kept", None),
    ):
        TurnRepository(db).add(session_id, "user", f"{label} turn", retain_until=until)
        ChatEventRepository(db).add(session_id=None, text=f"{label} chat", retain_until=until)


def _texts(db: Database, table: str) -> list[str]:
    return [row["text"] for row in db.fetch_all(f"SELECT text FROM {table} ORDER BY id")]


@pytest.fixture
def db(tmp_path: Path) -> Any:
    database = Database(tmp_path / "nox.db")
    database.migrate()
    _seed(database)
    yield database
    database.close()


async def test_only_expired_text_is_deleted_and_the_run_is_audited(db: Database) -> None:
    audit = _Audit()
    counts = await purge_expired_text(DbTurnStore(TurnRepository(db), 7), db, audit)
    assert counts["turns"] == 1 and counts["chat_events"] == 1
    assert _texts(db, "turns") == ["fresh turn", "kept turn"]
    assert _texts(db, "chat_events") == ["fresh chat", "kept chat"]
    assert [entry["action"] for entry in audit.entries] == ["retention.purge"]
    await purge_expired_text(DbTurnStore(TurnRepository(db), 7), db, audit)
    assert len(audit.entries) == 1  # nothing left to delete, nothing to audit


async def test_without_a_retention_window_no_turn_is_deleted(db: Database) -> None:
    counts = await purge_expired_text(DbTurnStore(TurnRepository(db), None), db, _Audit())
    assert counts["turns"] == 0
    assert _texts(db, "turns") == ["old turn", "fresh turn", "kept turn"]


async def _until(condition: Callable[[], bool]) -> None:
    async with asyncio.timeout(5):
        while not condition():  # noqa: ASYNC110 - rows in a database raise no event
            await asyncio.sleep(0.01)


async def test_the_purge_repeats(db: Database) -> None:
    store = DbTurnStore(TurnRepository(db), 7)
    task = asyncio.create_task(keep_purging(store, db, _Audit(), interval_s=0.01))
    try:
        await _until(lambda: "old turn" not in _texts(db, "turns"))
        _seed(db)
        await _until(lambda: "old turn" not in _texts(db, "turns"))
    finally:
        task.cancel()


async def test_the_core_purges_when_it_starts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    user_config = tmp_path / "user.yaml"
    user_config.write_text("", encoding="utf-8")
    monkeypatch.setenv("NOX_USER_CONFIG", str(user_config))
    monkeypatch.setenv("NOX_CONFIG_DEFAULTS", str(DEFAULTS_PATH))
    (tmp_path / "vault_dir").mkdir()
    names = ("data", "vault", "index", "database", "cache", "backups", "runtime", "logs")
    base = free_port_base()
    overrides = {
        "paths": {f"{name}_dir": str(tmp_path / f"{name}_dir") for name in names},
        "ipc": {"port": base, "http_port": base + 1},
        "plugins": {"enabled": []},
    }
    config = load_config(DEFAULTS_PATH, None, None, overrides)
    first = NoxCore(config, voice=False)
    await asyncio.wait_for(first.start(), timeout=60)
    assert first.db is not None
    _seed(first.db)
    await asyncio.wait_for(first.stop(), timeout=30)

    second = NoxCore(config, voice=False)
    await asyncio.wait_for(second.start(), timeout=60)
    try:
        database = second.db
        assert database is not None
        await _until(lambda: "old turn" not in _texts(database, "turns"))
        await _until(lambda: "old chat" not in _texts(database, "chat_events"))
        assert "kept turn" in _texts(database, "turns")
    finally:
        await asyncio.wait_for(second.stop(), timeout=30)
