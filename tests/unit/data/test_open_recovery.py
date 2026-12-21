"""While a restricted recovery is open, the empty stand-in database never displaces a backup."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from nox.core.boot import persistence
from nox.core.boot.persistence import open_database
from nox.core.config import BackupConfig
from nox.data.backup import BackupError, create_backup, list_backups
from nox.data.backup_cli import restore
from nox.data.backup_service import BackupManager
from nox.data.recovery import acknowledge, load_notice, prepare_database

NOW = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
LOST = NOW - timedelta(minutes=5)


def lost_database(tmp_path: Path) -> BackupManager:
    """A database that disappeared although a (30 day old) backup of it exists."""
    manager = BackupManager(
        tmp_path / "db" / "nox.db", tmp_path / "backups", BackupConfig(), clock=lambda: NOW
    )
    manager.db_path.parent.mkdir(parents=True)
    db = open_database(manager.db_path, manager)
    db.execute("INSERT INTO memory_items (type, text, created_at) VALUES ('fact', 'kept', 'x')")
    db.close()
    for days in (30, 29):
        create_backup(manager.db_path, manager.backups_dir, "auto", now=NOW - timedelta(days=days))
    for suffix in ("", "-wal", "-shm"):
        manager.db_path.with_name("nox.db" + suffix).unlink(missing_ok=True)
    prepare_database(manager.db_path, manager.backups_dir, now=LOST)
    open_database(manager.db_path, manager).close()  # the empty stand-in
    notice = load_notice(manager.db_path.parent)
    assert notice is not None and notice.outcome == "database_missing"
    # The start that created the stand-in looked again: the loss keeps its first date.
    assert notice.at == LOST
    return manager


def names(manager: BackupManager) -> list[str]:
    return [info.name for info in list_backups(manager.backups_dir)]


def test_nothing_is_backed_up_or_rotated_while_the_recovery_is_open(tmp_path: Path) -> None:
    manager = lost_database(tmp_path)
    before = names(manager)

    assert manager.due() is False
    manager.tick()
    assert manager.rotate() == []
    with pytest.raises(BackupError, match="stand-in"):
        manager.create("manual")

    assert names(manager) == before
    assert len(before) == 2


def test_backups_resume_once_the_notice_is_acknowledged(tmp_path: Path) -> None:
    manager = lost_database(tmp_path)
    acknowledge(manager.db_path.parent)
    assert manager.due() is True


def test_latest_is_never_a_copy_made_after_the_loss(tmp_path: Path) -> None:
    manager = lost_database(tmp_path)
    newest_before = names(manager)[0]
    # A copy of the stand-in, however it got there.
    create_backup(manager.db_path, manager.backups_dir, "manual", now=NOW)
    said: list[str] = []

    assert restore(manager, "latest", say=said.append, confirm=lambda _q: True) == 0

    assert any(newest_before in line for line in said)
    db = open_database(manager.db_path, manager)
    assert [r["text"] for r in db.fetch_all("SELECT text FROM memory_items")] == ["kept"]
    db.close()


def test_a_pending_update_does_not_stop_the_stand_in_from_opening(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = lost_database(tmp_path)
    before = names(manager)
    later = tmp_path / "later"
    later.mkdir()
    (later / "9999_later.sql").write_text("SELECT 1;", encoding="utf-8")
    monkeypatch.setattr(persistence, "MIGRATIONS_DIR", later)

    open_database(manager.db_path, manager).close()

    assert names(manager) == before
