"""What was deleted stays deleted when a backup takes the database's place."""

from __future__ import annotations

import os
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from nox.core.config import BackupConfig
from nox.data import recovery
from nox.data.backup import BackupError
from nox.data.backup_service import BackupManager
from nox.data.db import Database
from nox.data.recovery import prepare_database, record_history_cleared, restore_backup
from nox.data.repos import MemoryItemRepository, SessionRepository, TurnRepository
from nox.data.stream_repos import ViewerMemoryRepository, ViewerRepository
from nox.day.reminders import ReminderRepository
from nox.security.audit import SqliteAuditLog

NOW = datetime(2030, 3, 1, 12, 0, tzinfo=UTC)


class Install:
    def __init__(self, root: Path) -> None:
        self.db_path = root / "database" / "nox.db"
        self.backups_dir = root / "backups"
        self.now = NOW
        self.manager = BackupManager(
            self.db_path, self.backups_dir, BackupConfig(), clock=lambda: self.now
        )
        db = Database(self.db_path)
        db.migrate()
        db.close()

    def database(self) -> Database:
        return Database(self.db_path)

    def backup(self) -> Path:
        self.now += timedelta(hours=1)
        return self.manager.create("auto").path

    def restore(self, backup: Path) -> None:
        restore_backup(self.db_path, self.backups_dir, backup, now=self.now + timedelta(hours=1))

    def column(self, sql: str) -> list[object]:
        with closing(sqlite3.connect(self.db_path)) as conn:
            return [row[0] for row in conn.execute(sql)]

    def facts(self) -> list[object]:
        return self.column("SELECT text FROM memory_items ORDER BY id")

    def run(self, sql: str, params: tuple[object, ...] = ()) -> None:
        with closing(sqlite3.connect(self.db_path, isolation_level=None)) as conn:
            conn.execute(sql, params)

    def add_fact(self, text: str) -> int:
        db = self.database()
        try:
            return MemoryItemRepository(db).add(type="user", text=text, importance=0.5).id
        finally:
            db.close()

    def forget_fact(self, item_id: int) -> None:
        db = self.database()
        try:
            assert MemoryItemRepository(db).delete(item_id)
        finally:
            db.close()


@pytest.fixture
def install(tmp_path: Path) -> Iterator[Install]:
    yield Install(tmp_path)


def test_a_deleted_fact_stays_deleted_after_a_restore(install: Install) -> None:
    install.add_fact("likes green tea")
    secret = install.add_fact("zanzibar holiday plan")
    backup = install.backup()
    install.forget_fact(secret)

    install.restore(backup)

    assert install.facts() == ["likes green tea"]
    assert install.column(
        "SELECT count(*) FROM memory_items_fts WHERE memory_items_fts MATCH 'zanzibar'"
    ) == [0]
    assert b"zanzibar" not in install.db_path.read_bytes()


def test_deleted_conversations_stay_deleted(install: Install) -> None:
    db = install.database()
    SessionRepository(db).create("companion", "balanced", session_id="s1")
    TurnRepository(db).add("s1", "user", "remember the umbrella")
    db.close()
    backup = install.backup()
    db = install.database()
    TurnRepository(db).delete_all()
    db.close()

    install.restore(backup)

    assert install.column("SELECT count(*) FROM turns") == [0]


def test_cancelled_reminders_and_deleted_watchers_stay_withdrawn(install: Install) -> None:
    install.run(
        "INSERT INTO reminders (id, text, due_at, created_at) VALUES ('r1', 'call', 'z', 'a')"
    )
    install.run(
        "INSERT INTO watchers (id, title, tool, op, interval_min, cooldown_min, created_at, "
        "next_check_at) VALUES ('w1', 't', 'x', 'changed', 5, 5, 'a', 'b')"
    )
    backup = install.backup()
    install.run("UPDATE reminders SET cancelled_at = 'c' WHERE id = 'r1'")
    install.run("UPDATE watchers SET deleted_at = 'd' WHERE id = 'w1'")

    install.restore(backup)

    assert install.column("SELECT cancelled_at FROM reminders") == ["c"]
    assert install.column("SELECT deleted_at FROM watchers") == ["d"]


def test_the_block_on_a_forgotten_fact_survives_a_restore(install: Install) -> None:
    backup = install.backup()
    install.run("INSERT INTO memory_forgotten (digest, forgotten_at) VALUES ('abc', 'now')")

    install.restore(backup)

    assert install.column("SELECT digest FROM memory_forgotten") == ["abc"]


def test_a_deletion_outlives_the_database_it_was_made_in(install: Install) -> None:
    secret = install.add_fact("old secret")
    install.backup()
    install.forget_fact(secret)
    install.manager.tick()  # the scheduler writes down what was deleted
    install.db_path.write_bytes(os.urandom(8192))

    notice = prepare_database(install.db_path, install.backups_dir, now=install.now)

    assert notice is not None and notice.outcome == "restored"
    assert install.facts() == []


def test_a_deletion_known_only_from_a_newer_backup_counts(install: Install) -> None:
    secret = install.add_fact("old secret")
    older = install.backup()
    install.forget_fact(secret)
    install.backup()
    for suffix in ("", "-wal", "-shm"):
        install.db_path.with_name("nox.db" + suffix).unlink(missing_ok=True)
    (install.db_path.parent / "deletions.json").unlink(missing_ok=True)

    install.restore(older)

    assert install.facts() == []


def test_another_row_with_the_same_number_is_left_alone(install: Install) -> None:
    install.add_fact("from before")
    backup = install.backup()
    # A fresh database (a stand-in after a loss) numbers from one again.
    for suffix in ("", "-wal", "-shm"):
        install.db_path.with_name("nox.db" + suffix).unlink(missing_ok=True)
    db = install.database()
    db.migrate()
    db.close()
    install.manager.create("manual")
    install.forget_fact(install.add_fact("typed into the stand-in"))

    install.restore(backup)

    assert install.facts() == ["from before"]


def test_vectors_of_deleted_facts_go_with_them(install: Install) -> None:
    secret = install.add_fact("old secret")
    install.run("INSERT INTO vec_map (kind, ref_id) VALUES ('memory_item', ?)", (secret,))
    backup = install.backup()
    install.forget_fact(secret)

    install.restore(backup)

    assert install.column("SELECT count(*) FROM vec_map") == [0]


def test_expiring_stream_chat_does_not_fill_the_deletion_record(install: Install) -> None:
    install.backup()
    install.run(
        "INSERT INTO chat_events (ts, text, retain_until) "
        "VALUES ('a', 'old', '2000-01-01T00:00:00+00:00')"
    )
    install.run("DELETE FROM chat_events")

    assert install.column("SELECT count(*) FROM deletion_log") == [0]


def test_a_restore_that_cannot_apply_the_deletions_changes_nothing(
    install: Install, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret = install.add_fact("old secret")
    backup = install.backup()
    install.forget_fact(secret)
    install.add_fact("newer")

    def fail(*_args: object, **_kwargs: object) -> None:
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(recovery, "_apply_deletions", fail)
    with pytest.raises(BackupError):
        install.restore(backup)

    assert install.facts() == ["newer"]
    assert not list(install.db_path.parent.glob("*.restoring*"))


def test_a_damaged_deletion_record_does_not_stop_a_restore(install: Install) -> None:
    install.add_fact("kept")
    backup = install.backup()
    (install.db_path.parent / "deletions.json").write_text('{"rows": [[1, 2', encoding="utf-8")

    install.restore(backup)

    assert install.facts() == ["kept"]


def test_the_record_stays_small_once_no_backup_holds_the_row(install: Install) -> None:
    install.forget_fact(install.add_fact("gone"))
    install.backup()
    # Long before every copy there is: nothing could bring the row back.
    install.run("UPDATE deletion_log SET at = '2000-01-01T00:00:00.000Z'")
    install.manager.tick()

    assert install.column("SELECT count(*) FROM deletion_log") == [0]


def test_a_deleted_history_stays_deleted_after_a_restore(install: Install) -> None:
    def note(audit: SqliteAuditLog, target: str) -> None:
        audit.append(
            actor="nox.chat", tool="network", action="request", target=target,
            decision="allow", result="ok",
        )  # fmt: skip

    with closing(sqlite3.connect(install.db_path)) as conn:
        audit = SqliteAuditLog(conn)
        note(audit, "zanzibar.example")
        note(audit, "second.example")
    backup = install.backup()
    record_history_cleared(install.db_path, datetime.now(UTC) + timedelta(seconds=1))

    install.restore(backup)

    assert "zanzibar.example" not in install.column("SELECT target FROM audit_log")
    with closing(sqlite3.connect(install.db_path)) as conn:
        assert SqliteAuditLog(conn).verify_chain()
    assert b"zanzibar" not in install.db_path.read_bytes()


# ---- what Nox deletes by itself is not noted -----------------------------------------------------

_ASHORE = "SELECT count(*) FROM turns UNION ALL SELECT count(*) FROM memory_items UNION ALL " + (
    "SELECT count(*) FROM viewers UNION ALL SELECT count(*) FROM viewer_memory"
)


def _wrong_clock(db: Database, ahead: timedelta) -> datetime:
    """A computer clock that is `ahead`, for the caller and for the database alike."""
    wrong = datetime.now(UTC) + ahead
    with db.transaction() as conn:
        conn.create_function("strftime", -1, lambda form, _when: wrong.strftime(form))
    return wrong


def _fill_expiring(install: Install) -> None:
    until = datetime.now(UTC) + timedelta(days=30)
    db = install.database()
    try:
        SessionRepository(db).create("companion", "balanced", session_id="s1")
        TurnRepository(db).add("s1", "user", "important", retain_until=until)
        MemoryItemRepository(db).add(type="user", text="fact", importance=0.5, retain_until=until)
        ViewerRepository(db).touch("u1", "Sam", retain_until=until)
        # Outlives its viewer's own date: it only goes because the viewer goes.
        ViewerMemoryRepository(db).add("u1", "likes chess")
    finally:
        db.close()


def _purge_a_year_ahead(install: Install) -> None:
    db = install.database()
    try:
        wrong = _wrong_clock(db, timedelta(days=365))
        assert TurnRepository(db).purge_expired(wrong) == 1
        assert MemoryItemRepository(db).purge_expired(wrong) == 1
        ViewerMemoryRepository(db).purge_expired(wrong)
        assert ViewerRepository(db).purge_expired(wrong) == 1
    finally:
        db.close()


def test_what_expired_under_a_wrong_clock_comes_back_with_a_restore(install: Install) -> None:
    _fill_expiring(install)
    backup = install.backup()

    _purge_a_year_ahead(install)
    install.manager.tick()
    install.restore(backup)

    assert install.column(_ASHORE) == [1, 1, 1, 1]


def test_a_forgotten_viewer_stays_forgotten_after_a_restore(install: Install) -> None:
    _fill_expiring(install)
    backup = install.backup()

    db = install.database()
    try:
        assert ViewerRepository(db).delete("u1")
    finally:
        db.close()
    install.restore(backup)

    assert install.column(_ASHORE) == [1, 1, 0, 0]


def test_triggers_of_an_earlier_form_are_replaced(install: Install) -> None:
    _fill_expiring(install)
    install.backup()
    for table, key in (("turns", "ts"), ("reminders", "created_at")):
        install.run(f"DROP TRIGGER IF EXISTS deletion_log_{table}")
        install.run(
            f"CREATE TRIGGER deletion_log_{table} AFTER DELETE ON {table} BEGIN "
            f"INSERT OR IGNORE INTO deletion_log VALUES ('{table}', old.id, old.{key}, '', "
            "strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), ''); END"
        )
    backup = install.backup()  # holds the earlier form too
    install.run("DROP TRIGGER deletion_log_turns")
    install.run("CREATE TRIGGER deletion_log_turns AFTER DELETE ON turns BEGIN SELECT 1; END")
    install.manager.tick()

    triggers = "SELECT sql FROM sqlite_master WHERE type = 'trigger' AND name = "
    assert "retain_until" in str(install.column(triggers + "'deletion_log_turns'")[0])
    assert install.column(triggers + "'deletion_log_reminders'") == []
    install.restore(backup)
    assert "retain_until" in str(install.column(triggers + "'deletion_log_turns'")[0])
    assert install.column(triggers + "'deletion_log_reminders'") == []


def test_what_nox_tidies_up_by_itself_is_not_noted(install: Install) -> None:
    install.backup()
    install.run(
        "INSERT INTO reminders (id, text, due_at, created_at, fired_at, source) "
        "VALUES ('r1', 'old', '2000-01-01T00:00:00+00:00', '2000-01-01T00:00:00+00:00', "
        "'2000-01-01T00:00:00+00:00', 'chat')"
    )
    db = install.database()
    try:
        assert ReminderRepository(db).purge() == 1
    finally:
        db.close()
    install.run("DELETE FROM proactive_notifications")

    assert install.column("SELECT count(*) FROM deletion_log") == [0]
    names = "SELECT name FROM sqlite_master WHERE type = 'trigger' AND name = "
    assert install.column(names + "'deletion_log_proactive_notifications'") == []


# ---- a deletion record that cannot be read -------------------------------------------------------


def test_a_damaged_deletion_record_is_set_aside_not_written_over(install: Install) -> None:
    install.backup()
    record = install.db_path.parent / "deletions.json"
    record.write_text('{"rows": [[1, 2', encoding="utf-8")

    install.forget_fact(install.add_fact("gone"))
    install.manager.tick()

    aside = list(record.parent.glob("deletions.json.unreadable-*"))
    assert [path.read_text(encoding="utf-8") for path in aside] == ['{"rows": [[1, 2']
    assert "memory_items" in record.read_text(encoding="utf-8")


def test_a_deletion_record_that_cannot_be_opened_is_left_as_it_is(
    install: Install, monkeypatch: pytest.MonkeyPatch
) -> None:
    install.backup()
    install.forget_fact(install.add_fact("gone"))
    install.manager.tick()
    record = install.db_path.parent / "deletions.json"
    before = record.read_bytes()
    install.forget_fact(install.add_fact("also gone"))
    read_text = Path.read_text

    def locked(path: Path, *args: object, **kwargs: object) -> str:
        if path.name == "deletions.json":
            raise PermissionError("in use")
        return read_text(path, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(Path, "read_text", locked)
    install.manager.tick()
    with pytest.raises(OSError, match="in use"):
        record_history_cleared(install.db_path, datetime.now(UTC))

    assert record.read_bytes() == before
    assert not list(record.parent.glob("deletions.json.unreadable-*"))
