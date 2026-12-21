"""A recovery or restore that cannot be carried out leaves everything where it was."""

from __future__ import annotations

import os
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from nox.core.boot.persistence import open_database
from nox.core.config import BackupConfig
from nox.data import recovery
from nox.data.backup import BackupError, DbCheck, check_database_file, create_backup, list_backups
from nox.data.backup_cli import purge
from nox.data.backup_service import BackupManager
from nox.data.recovery import DatabaseUnavailableError, load_notice, prepare_database

NOW = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)


def with_backups(tmp_path: Path) -> BackupManager:
    manager = BackupManager(
        tmp_path / "db" / "nox.db", tmp_path / "backups", BackupConfig(), clock=lambda: NOW
    )
    manager.db_path.parent.mkdir(parents=True)
    db = open_database(manager.db_path, manager)
    db.execute("INSERT INTO memory_items (type, text, created_at) VALUES ('fact', 'kept', 'x')")
    db.close()
    for hours in (3, 2, 1):
        create_backup(
            manager.db_path, manager.backups_dir, "auto", now=NOW - timedelta(hours=hours)
        )
    return manager


def damage(manager: BackupManager) -> bytes:
    for suffix in ("-wal", "-shm"):
        manager.db_path.with_name("nox.db" + suffix).unlink(missing_ok=True)
    garbage = b"not a database " * 400
    manager.db_path.write_bytes(garbage)
    return garbage


def untouched(manager: BackupManager, content: bytes) -> None:
    assert manager.db_path.read_bytes() == content
    assert load_notice(manager.db_path.parent) is None
    assert not list(manager.db_path.parent.glob("*.restoring*"))
    assert not (manager.db_path.parent / "damaged").exists()
    assert len(list_backups(manager.backups_dir)) == 3


@pytest.mark.parametrize("message", ["database or disk is full", "database is locked"])
def test_an_operational_error_never_ends_in_an_empty_database(
    message: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = with_backups(tmp_path)
    content = damage(manager)

    def fail(_source: Path, destination: Path, **_options: object) -> None:
        destination.write_bytes(b"half")
        raise sqlite3.OperationalError(message)

    monkeypatch.setattr(recovery, "copy_database", fail)

    with pytest.raises(DatabaseUnavailableError, match="nothing was changed"):
        prepare_database(manager.db_path, manager.backups_dir, now=NOW)

    untouched(manager, content)


def test_a_backup_that_cannot_be_read_right_now_stops_the_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = with_backups(tmp_path)
    content = damage(manager)

    def locked(path: Path, **kwargs: float) -> DbCheck:
        if path.parent == manager.backups_dir:
            return DbCheck("unreadable", "locked")
        return check_database_file(path, **kwargs)

    monkeypatch.setattr(recovery, "check_database_file", locked)

    with pytest.raises(DatabaseUnavailableError, match="cannot be read"):
        prepare_database(manager.db_path, manager.backups_dir, now=NOW)

    monkeypatch.undo()
    untouched(manager, content)


def fail_the_swap(monkeypatch: pytest.MonkeyPatch) -> None:
    real = os.replace

    def replace(source: str, destination: str) -> None:
        if str(source).endswith(".restoring"):
            raise PermissionError("held by another program")
        real(source, destination)

    monkeypatch.setattr(os, "replace", replace)


def texts(manager: BackupManager) -> list[str]:
    db = open_database(manager.db_path, manager)
    rows = [row["text"] for row in db.fetch_all("SELECT text FROM memory_items")]
    db.close()
    return rows


def test_a_restore_whose_last_step_fails_puts_the_database_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = with_backups(tmp_path)
    oldest = list_backups(manager.backups_dir)[-1]
    db = open_database(manager.db_path, manager)
    db.execute("INSERT INTO memory_items (type, text, created_at) VALUES ('fact', 'newer', 'x')")
    db.close()
    fail_the_swap(monkeypatch)

    with pytest.raises(BackupError, match="restore failed"):
        recovery.restore_backup(manager.db_path, manager.backups_dir, oldest.path, now=NOW)

    monkeypatch.undo()
    assert load_notice(manager.db_path.parent) is None
    assert not list(manager.db_path.parent.glob("*.restoring*"))
    assert texts(manager) == ["kept", "newer"]


def test_if_putting_it_back_fails_too_the_next_start_knows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = with_backups(tmp_path)
    oldest = list_backups(manager.backups_dir)[-1]
    fail_the_swap(monkeypatch)

    def no_way_back(_folder: Path, _db: Path) -> None:
        raise PermissionError("still held")

    monkeypatch.setattr(recovery, "_move_back", no_way_back)

    with pytest.raises(BackupError):
        recovery.restore_backup(manager.db_path, manager.backups_dir, oldest.path, now=NOW)

    monkeypatch.undo()
    notice = load_notice(manager.db_path.parent)
    assert notice is not None and notice.outcome == "in_progress"
    after = prepare_database(manager.db_path, manager.backups_dir, now=NOW)
    assert after is not None and after.outcome == "restored"
    assert texts(manager) == ["kept"]


def test_a_failed_automatic_swap_leaves_no_copy_and_is_finished_later(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = with_backups(tmp_path)
    damage(manager)
    fail_the_swap(monkeypatch)

    with pytest.raises(DatabaseUnavailableError):
        prepare_database(manager.db_path, manager.backups_dir, now=NOW)

    assert not list(manager.db_path.parent.glob("*.restoring*"))
    monkeypatch.undo()
    prepare_database(manager.db_path, manager.backups_dir, now=NOW)
    assert texts(manager) == ["kept"]


@pytest.mark.parametrize("by", ["purge", "next start"])
def test_a_copy_left_by_a_killed_restore_does_not_stay(by: str, tmp_path: Path) -> None:
    manager = with_backups(tmp_path)
    leftover = manager.db_path.with_name("nox.db.restoring")
    leftover.write_bytes(b"a full copy of the data")

    if by == "purge":
        assert purge(manager, damaged=False, say=print, confirm=lambda _q: True) == 0
    else:
        prepare_database(manager.db_path, manager.backups_dir, now=NOW)

    assert not leftover.exists()
