"""In the privacy modes PRIVATE and OFFLINE no window title stays stored - neither in the live
state nor anywhere in the checkpoint history."""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from nox.core.bus import AsyncEventBus
from nox.core.state import PrivacyMode
from nox.core.statemgr import NoxStateManager
from nox.data.db import Database
from nox.data.repos import StateCheckpointRepository
from nox.security.privacy import PrivacyService

TITLE = "Entwurf Beispielbrief Quastenflosser"
OLDER = "Notizen Beispielgarten Zwergmispel"
LOCAL_ONLY = [PrivacyMode.PRIVATE, PrivacyMode.OFFLINE]


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "nox.db")
    database.migrate()
    yield database
    database.close()


@pytest.fixture
def repo(db: Database) -> StateCheckpointRepository:
    return StateCheckpointRepository(db)


@pytest.fixture
def bus() -> AsyncEventBus:
    return AsyncEventBus()


def _rows(db: Database) -> list[tuple[str, str]]:
    found = db.fetch_all("SELECT reason, json FROM state_checkpoints ORDER BY id")
    return [(str(row["reason"]), str(row["json"])) for row in found]


def _titled(db: Database) -> list[str]:
    return [reason for reason, text in _rows(db) if TITLE in text or OLDER in text]


async def _sampled(manager: NoxStateManager) -> None:
    """Two windows one after the other, each written to the history."""
    for title in (OLDER, TITLE):
        await manager.update("user.window_title", title, reason="sensor.foreground")
        await manager.checkpoint(immediate=True)


@pytest.mark.parametrize("mode", LOCAL_ONLY)
async def test_privacy_set_takes_titles_out_of_the_history_and_its_own_checkpoint(
    db: Database, repo: StateCheckpointRepository, bus: AsyncEventBus, mode: PrivacyMode
) -> None:
    privacy = PrivacyService(mode=PrivacyMode.BALANCED, bus=bus)
    manager = NoxStateManager(bus, repo, checkpoint_interval_s=10)
    await _sampled(manager)

    await privacy.set_mode(mode)
    await manager.update("privacy.mode", privacy.mode.value, reason="privacy.set")

    assert manager.state.user.window_title == ""
    assert _titled(db) == []
    assert _rows(db)[-1][0] == "privacy.set"
    await manager.close()


async def test_a_mode_change_announced_only_on_the_bus_is_enough(
    db: Database, repo: StateCheckpointRepository, bus: AsyncEventBus
) -> None:
    """Panic and the phone bridge change the mode without writing it to the state."""
    privacy = PrivacyService(mode=PrivacyMode.BALANCED, bus=bus)
    manager = NoxStateManager(bus, repo, checkpoint_interval_s=10)
    await _sampled(manager)

    await privacy.set_mode(PrivacyMode.OFFLINE, by="system")

    assert manager.state.user.window_title == ""
    assert _titled(db) == []
    await manager.close()


async def test_private_mode_takes_titles_out_and_no_late_write_brings_one_back(
    db: Database, repo: StateCheckpointRepository, bus: AsyncEventBus
) -> None:
    privacy = PrivacyService(mode=PrivacyMode.BALANCED, bus=bus)
    manager = NoxStateManager(bus, repo, checkpoint_interval_s=10)
    await _sampled(manager)

    await privacy.set_private_session(True, by="user")
    await manager.update("user.window_title", TITLE, reason="sensor.foreground")
    await manager.checkpoint(immediate=True)

    assert manager.state.user.window_title == ""
    assert _titled(db) == []
    await manager.close()


async def test_titles_are_kept_again_after_leaving_private(
    repo: StateCheckpointRepository, bus: AsyncEventBus
) -> None:
    privacy = PrivacyService(mode=PrivacyMode.BALANCED, bus=bus)
    manager = NoxStateManager(bus, repo, checkpoint_interval_s=10)
    await privacy.set_mode(PrivacyMode.PRIVATE)
    await privacy.set_mode(PrivacyMode.BALANCED)

    await manager.update("user.window_title", TITLE, reason="sensor.foreground")

    assert manager.state.user.window_title == TITLE
    await manager.close()


@pytest.mark.parametrize("mode", LOCAL_ONLY)
async def test_a_start_in_private_or_offline_cleans_what_was_restored(
    db: Database, repo: StateCheckpointRepository, bus: AsyncEventBus, mode: PrivacyMode
) -> None:
    before = NoxStateManager(AsyncEventBus(), repo, checkpoint_interval_s=10)
    await _sampled(before)
    await before.close()

    manager = NoxStateManager(bus, repo, checkpoint_interval_s=10)
    assert await manager.restore_latest() is True
    await manager.update("privacy.mode", mode.value, reason="boot")

    assert manager.state.user.window_title == ""
    assert _titled(db) == []
    await manager.close()


async def test_an_unreadable_old_row_does_not_keep_its_title(
    db: Database, repo: StateCheckpointRepository, bus: AsyncEventBus
) -> None:
    repo.save(1, "damaged", '{"user": {"window_title": "' + TITLE)
    manager = NoxStateManager(bus, repo, checkpoint_interval_s=10)

    await manager.update("privacy.mode", "offline", reason="privacy.set")

    assert _titled(db) == []
    await manager.close()


async def test_a_failed_clean_up_is_retried_with_the_next_checkpoint(
    db: Database,
    repo: StateCheckpointRepository,
    bus: AsyncEventBus,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = NoxStateManager(bus, repo, checkpoint_interval_s=10)
    await _sampled(manager)
    working = repo.forget_window_titles
    calls: list[int] = []

    def locked_twice() -> int:
        calls.append(1)
        if len(calls) <= 2:  # at the switch and with its own checkpoint
            raise sqlite3.OperationalError("database is locked")
        return working()

    monkeypatch.setattr(repo, "forget_window_titles", locked_twice)

    await manager.update("privacy.mode", "private", reason="privacy.set")  # must not raise
    assert manager.state.user.window_title == ""
    assert _titled(db)

    await manager.update("voice.listening", True)
    await manager.checkpoint(immediate=True)

    assert _titled(db) == []
    await manager.close()


async def test_no_title_stays_in_the_database_files(tmp_path: Path, bus: AsyncEventBus) -> None:
    """Also not in pages freed by the history limit, or in the write-ahead log."""
    database = Database(tmp_path / "erase.db")
    database.migrate()
    repo = StateCheckpointRepository(database, keep=2)
    manager = NoxStateManager(bus, repo, checkpoint_interval_s=10)
    long_title = "Zwergmispel " * 2000  # fills whole pages, which the limit then frees
    await manager.update("user.window_title", long_title, reason="sensor.foreground")
    await manager.checkpoint(immediate=True)
    for number in range(4):
        await manager.update("user.window_title", f"{TITLE} {number}", reason="sensor.foreground")
        await manager.checkpoint(immediate=True)

    await manager.update("privacy.mode", "offline", reason="privacy.set")

    for name in ("erase.db", "erase.db-wal"):
        data = (tmp_path / name).read_bytes() if (tmp_path / name).exists() else b""
        assert b"Zwergmispel" not in data, name
        assert b"Quastenflosser" not in data, name
    await manager.close()
    database.close()


async def test_a_busy_write_ahead_log_is_emptied_with_a_later_checkpoint(
    tmp_path: Path, db: Database, repo: StateCheckpointRepository, bus: AsyncEventBus
) -> None:
    manager = NoxStateManager(bus, repo, checkpoint_interval_s=10)
    await _sampled(manager)
    reader = sqlite3.connect(tmp_path / "nox.db", isolation_level=None)
    reader.execute("BEGIN")
    reader.execute("SELECT COUNT(*) FROM state_checkpoints").fetchone()  # holds the old pages
    wal = tmp_path / "nox.db-wal"
    before = db.execute("PRAGMA busy_timeout").fetchone()[0]

    started = time.monotonic()
    await manager.update("privacy.mode", "private", reason="privacy.set")  # must not raise

    assert time.monotonic() - started < 2.0  # the core is not held up for the busy timeout
    assert TITLE.encode() in wal.read_bytes()  # noqa: ASYNC240 - a test reading a file
    assert db.execute("PRAGMA busy_timeout").fetchone()[0] == before

    reader.close()
    await manager.update("voice.listening", True)
    await manager.checkpoint(immediate=True)

    for path in (wal, tmp_path / "nox.db"):
        assert TITLE.encode() not in path.read_bytes(), path.name  # noqa: ASYNC240
        assert OLDER.encode() not in path.read_bytes(), path.name  # noqa: ASYNC240
    await manager.close()
