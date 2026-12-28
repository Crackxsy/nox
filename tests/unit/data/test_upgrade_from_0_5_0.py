"""Updating a database made by Nox v0.5.0: backed up first, migrated whole, and restorable.

The schema is the one v0.5.0 shipped (`fixtures/schema_v0_5_0.sql`, its migrations from the git
tag without their comments). Every row in it is made up for this test.
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

import nox.data.db as db_module
from nox.core.boot.persistence import open_database
from nox.core.config import BackupConfig
from nox.data.backup import is_valid_backup, list_backups
from nox.data.backup_service import BackupManager
from nox.data.db import Database, MigrationError
from nox.data.recovery import restore_backup

FIXTURE = Path(__file__).with_name("fixtures") / "schema_v0_5_0.sql"
V0_5_0_MIGRATIONS = [1, 2, 3, 4, 5, 6, 8, 9, 10, 11]
STAMP = "2030-01-15T09:30:00+00:00"
MEMORIES = ["the example plant on the desk needs water on Mondays", "favourite tea: peppermint"]


def v0_5_0_migrations(folder: Path) -> Path:
    """The v0.5.0 migrations as the files that release applied."""
    chunks = re.split(r"^-- migration (\S+)$", FIXTURE.read_text(encoding="utf-8"), flags=re.M)
    folder.mkdir()
    for name, script in zip(chunks[1::2], chunks[2::2], strict=True):
        (folder / f"{name}.sql").write_text(script, encoding="utf-8")
    return folder


def make_v0_5_0_database(path: Path, migrations: Path) -> None:
    db = Database(path)
    try:
        db.migrate(migrations)
        assert db.applied_migrations() == V0_5_0_MIGRATIONS
        db.execute(
            "INSERT INTO sessions (id, started_at, mode, privacy_mode) "
            "VALUES ('session-1', ?, 'companion', 'balanced')",
            (STAMP,),
        )
        for role, text in (("user", "hello there"), ("assistant", "hello, test user")):
            db.execute(
                "INSERT INTO turns (session_id, ts, role, text) VALUES ('session-1', ?, ?, ?)",
                (STAMP, role, text),
            )
        for text in MEMORIES:
            db.execute(
                "INSERT INTO memory_items (type, text, created_at) VALUES ('fact', ?, ?)",
                (text, STAMP),
            )
        db.execute(
            "INSERT INTO paired_devices (id, name, paired_at) VALUES ('device-1', 'Test Phone', ?)",
            (STAMP,),
        )
        db.execute(
            "INSERT INTO temporary_grants (grant_id, expires_at, created_at) "
            "VALUES ('grant-1', '2099-01-01T00:00:00+00:00', ?)",
            (STAMP,),
        )
        db.execute(
            "INSERT INTO reminders (id, text, due_at, created_at) "
            "VALUES ('reminder-1', 'call the example office', ?, ?)",
            (STAMP, STAMP),
        )
    finally:
        db.close()


def rows(path: Path, sql: str) -> list[tuple[object, ...]]:
    conn = sqlite3.connect(path)
    try:
        return [tuple(row) for row in conn.execute(sql)]
    finally:
        conn.close()


def applied(path: Path) -> list[int]:
    return [int(row[0]) for row in rows(path, "SELECT id FROM schema_migrations ORDER BY id")]


@pytest.fixture
def old_install(tmp_path: Path) -> Iterator[BackupManager]:
    path = tmp_path / "database" / "nox.db"
    make_v0_5_0_database(path, v0_5_0_migrations(tmp_path / "migrations-0.5.0"))
    yield BackupManager(path, tmp_path / "backups", BackupConfig())


def current_migrations() -> list[int]:
    return [mig_id for mig_id, _name, _file in Database.list_migrations(db_module.MIGRATIONS_DIR)]


def test_the_fixture_is_the_schema_v0_5_0_shipped() -> None:
    # Every migration of v0.5.0 is still shipped under its id; later ones only add to it.
    assert set(V0_5_0_MIGRATIONS) < set(current_migrations())


def test_an_update_from_0_5_0_is_backed_up_first_and_keeps_everything(
    old_install: BackupManager,
) -> None:
    path = old_install.db_path
    db = open_database(path, old_install)
    try:
        assert db.applied_migrations() == current_migrations()
        # What 0.5.0 knew is all there, in the new columns too, and the search index still works.
        assert [r["text"] for r in db.fetch_all("SELECT text FROM memory_items ORDER BY id")] == (
            MEMORIES
        )
        hits = db.fetch_all(
            "SELECT rowid FROM memory_items_fts WHERE memory_items_fts MATCH 'peppermint'"
        )
        assert len(hits) == 1
        turns = db.fetch_all("SELECT text, private, conversation FROM turns ORDER BY id")
        assert [(t["text"], t["private"], t["conversation"]) for t in turns] == [
            ("hello there", 0, ""),
            ("hello, test user", 0, ""),
        ]
        assert db.fetch_one("SELECT text FROM reminders")["text"] == "call the example office"  # type: ignore[index]
        assert db.integrity_check()
    finally:
        db.close()

    [backup] = list_backups(old_install.backups_dir)
    assert backup.kind == "pre-migration"
    assert is_valid_backup(backup.path)
    # The backup is the database as 0.5.0 left it.
    assert applied(backup.path) == V0_5_0_MIGRATIONS
    assert rows(backup.path, "SELECT text FROM memory_items ORDER BY id") == [
        (text,) for text in MEMORIES
    ]
    assert "consents" not in {
        str(r[0]) for r in rows(backup.path, "SELECT name FROM sqlite_master")
    }

    # Nothing pending any more: the next start makes no further pre-migration copy.
    open_database(path, old_install).close()
    assert len(list_backups(old_install.backups_dir)) == 1


def test_the_backup_from_before_the_update_can_be_put_back_and_updated_again(
    old_install: BackupManager,
) -> None:
    path = old_install.db_path
    open_database(path, old_install).close()
    [before_update] = list_backups(old_install.backups_dir)

    notice = restore_backup(path, old_install.backups_dir, before_update.path)

    assert notice.outcome == "restored_by_user"
    assert applied(path) == V0_5_0_MIGRATIONS
    assert rows(path, "SELECT text FROM memory_items ORDER BY id") == [(t,) for t in MEMORIES]
    # Trust given before the backup does not come back with it.
    assert rows(path, "SELECT revoked_at IS NOT NULL FROM temporary_grants") == [(1,)]
    # The updated database it replaced was kept as a backup first.
    assert {info.kind for info in list_backups(old_install.backups_dir)} == {
        "pre-migration",
        "pre-restore",
    }

    db = open_database(path, old_install)
    try:
        assert db.applied_migrations() == current_migrations()
        assert len(db.fetch_all("SELECT id FROM memory_items")) == len(MEMORIES)
    finally:
        db.close()


def test_a_failed_update_from_0_5_0_leaves_the_old_database_whole(
    old_install: BackupManager, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A migration that fails late takes every earlier one of the same update back with it: the
    database stays at the version the pre-migration backup holds, never somewhere in between."""
    folder = tmp_path / "migrations-next"
    folder.mkdir()
    for file in db_module.MIGRATIONS_DIR.glob("*.sql"):
        (folder / file.name).write_text(file.read_text(encoding="utf-8"), encoding="utf-8")
    (folder / "9999_broken.sql").write_text("CREATE TABLE broken (;\n", encoding="utf-8")
    monkeypatch.setattr(db_module, "MIGRATIONS_DIR", folder)
    monkeypatch.setattr("nox.core.boot.persistence.MIGRATIONS_DIR", folder)
    path = old_install.db_path
    before = rows(path, "SELECT type, name, sql FROM sqlite_master ORDER BY name")

    with pytest.raises(MigrationError, match="9999_broken"):
        open_database(path, old_install)

    assert applied(path) == V0_5_0_MIGRATIONS
    assert rows(path, "SELECT type, name, sql FROM sqlite_master ORDER BY name") == before
    assert rows(path, "SELECT text FROM memory_items ORDER BY id") == [(t,) for t in MEMORIES]
    [backup] = list_backups(old_install.backups_dir)
    assert backup.kind == "pre-migration"
    assert applied(backup.path) == V0_5_0_MIGRATIONS
