"""A database that cannot be used: never silently empty, never deleted, never trusted too much."""

from __future__ import annotations

import os
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from nox.data import recovery
from nox.data.backup import (
    BackupError,
    DbCheck,
    check_database_file,
    create_backup,
    list_backups,
)
from nox.data.db import Database
from nox.data.recovery import (
    DatabaseUnavailableError,
    RecoveryNotice,
    acknowledge,
    load_notice,
    notice_text,
    prepare_database,
    restore_backup,
    save_notice,
)

NOW = datetime(2030, 3, 1, 12, 0, tzinfo=UTC)


class Install:
    def __init__(self, root: Path) -> None:
        self.db_path = root / "database" / "nox.db"
        self.backups = root / "backups"

    def create(self, *texts: str) -> Database:
        db = Database(self.db_path)
        db.migrate()
        for text in texts:
            db.execute(
                "INSERT INTO memory_items (type, text, created_at) VALUES ('fact', ?, 'x')",
                (text,),
            )
        return db

    def backup(self, age: timedelta = timedelta(hours=1)) -> Path:
        return create_backup(self.db_path, self.backups, "auto", now=NOW - age).path

    def corrupt(self) -> bytes:
        raw = os.urandom(8192)
        self.db_path.write_bytes(raw)
        return raw

    def texts(self) -> list[str]:
        conn = sqlite3.connect(self.db_path)
        try:
            return [r[0] for r in conn.execute("SELECT text FROM memory_items ORDER BY id")]
        finally:
            conn.close()

    def prepare(self) -> RecoveryNotice | None:
        return prepare_database(self.db_path, self.backups, now=NOW)


@pytest.fixture
def install(tmp_path: Path) -> Install:
    return Install(tmp_path)


def damaged_files(install: Install) -> list[Path]:
    folder = install.db_path.parent / "damaged"
    return sorted(p for p in folder.rglob("*") if p.is_file()) if folder.is_dir() else []


def test_a_first_start_changes_nothing(install: Install) -> None:
    assert install.prepare() is None
    assert not install.db_path.parent.exists() or not any(install.db_path.parent.iterdir())


def test_a_healthy_database_is_left_alone(install: Install) -> None:
    install.create("a").close()
    before = install.db_path.read_bytes()
    assert install.prepare() is None
    assert install.db_path.read_bytes() == before


def test_a_damaged_database_is_replaced_by_the_newest_good_backup_and_kept(
    install: Install,
) -> None:
    db = install.create("old")
    install.backup(timedelta(days=2))
    db.execute("INSERT INTO memory_items (type, text, created_at) VALUES ('fact', 'newer', 'x')")
    newest = install.backup(timedelta(hours=1))
    db.close()
    raw = install.corrupt()

    notice = install.prepare()

    assert notice is not None
    assert (notice.cause, notice.outcome) == ("corrupt", "restored")
    assert notice.restored_from == newest.name
    assert notice.pending and not notice.restricted
    assert install.texts() == ["old", "newer"]
    # The damaged file is kept, byte for byte.
    [kept] = damaged_files(install)
    assert kept.name == "nox.db"
    assert kept.read_bytes() == raw
    assert Path(notice.set_aside) == kept.parent
    assert load_notice(install.db_path.parent) == notice
    assert not list(install.db_path.parent.glob("*.restoring*"))


def test_an_invalid_newest_backup_is_skipped(install: Install) -> None:
    db = install.create("good")
    good = install.backup(timedelta(days=1))
    broken = install.backup(timedelta(hours=1))
    broken.write_bytes(os.urandom(4096))
    db.close()
    install.corrupt()
    notice = install.prepare()
    assert notice is not None and notice.restored_from == good.name
    assert broken.exists()  # nothing is deleted here


def test_the_write_ahead_log_moves_with_the_damaged_database(install: Install) -> None:
    install.create("a").close()
    install.corrupt()
    wal = install.db_path.with_name("nox.db-wal")
    wal.write_bytes(b"the last words")
    install.prepare()
    assert not wal.exists()
    assert {p.name for p in damaged_files(install)} >= {"nox.db", "nox.db-wal"}
    [kept_wal] = [p for p in damaged_files(install) if p.name == "nox.db-wal"]
    assert kept_wal.read_bytes() == b"the last words"


@pytest.mark.skipif(os.name != "posix", reason="no POSIX file modes")
def test_what_is_set_aside_is_for_the_owner_only(install: Install) -> None:
    install.create("a").close()
    os.chmod(install.db_path, 0o644)  # SQLite creates a database readable by others
    install.corrupt()
    install.db_path.with_name("nox.db-wal").write_bytes(b"the last words")
    install.prepare()
    files = damaged_files(install)
    assert files
    for file in files:
        assert file.stat().st_mode & 0o077 == 0
        assert file.parent.stat().st_mode & 0o077 == 0


def test_without_a_backup_the_fresh_start_is_restricted_and_said(install: Install) -> None:
    install.create("a").close()
    raw = install.corrupt()
    notice = install.prepare()
    assert notice is not None
    assert (notice.cause, notice.outcome) == ("corrupt", "started_empty")
    assert notice.restricted and notice.pending
    assert not install.db_path.exists()
    assert [p.read_bytes() for p in damaged_files(install)] == [raw]
    # The next start, on the fresh database, still knows.
    install.create().close()
    again = install.prepare()
    assert again is not None and again.restricted and again.pending


def test_an_empty_file_is_not_a_fresh_start(install: Install) -> None:
    install.create("remember me").close()
    install.backup()
    install.db_path.write_bytes(b"")
    notice = install.prepare()
    assert notice is not None and (notice.cause, notice.outcome) == ("empty", "restored")
    assert install.texts() == ["remember me"]


def test_a_database_without_a_schema_while_backups_exist_is_not_trusted(
    install: Install,
) -> None:
    install.create("remember me").close()
    install.backup()
    install.db_path.unlink()
    conn = sqlite3.connect(install.db_path)
    conn.execute("CREATE TABLE t (a)")
    conn.commit()
    conn.close()
    notice = install.prepare()
    assert notice is not None and notice.outcome == "restored"
    assert install.texts() == ["remember me"]


def test_a_missing_database_with_backups_is_not_restored_by_itself(install: Install) -> None:
    install.create("maybe deleted on purpose").close()
    backup = install.backup()
    install.db_path.unlink()
    wal = install.db_path.with_name("nox.db-wal")
    wal.write_bytes(b"leftover")
    notice = install.prepare()
    assert notice is not None
    assert (notice.cause, notice.outcome) == ("missing", "database_missing")
    assert notice.restricted
    assert not install.db_path.exists()
    assert backup.exists()
    assert [p.name for p in damaged_files(install)] == ["nox.db-wal"]


def test_a_database_that_cannot_be_read_now_is_not_touched(
    install: Install, monkeypatch: pytest.MonkeyPatch
) -> None:
    install.create("a").close()
    install.backup()
    before = install.db_path.read_bytes()
    monkeypatch.setattr(
        recovery, "check_database_file", lambda _path: DbCheck("unreadable", "disk I/O error")
    )
    with pytest.raises(DatabaseUnavailableError, match="nothing was changed"):
        install.prepare()
    assert install.db_path.read_bytes() == before
    assert damaged_files(install) == []
    assert load_notice(install.db_path.parent) is None


def test_a_recovery_that_cannot_write_leaves_the_damaged_file_where_it_is(
    install: Install, monkeypatch: pytest.MonkeyPatch
) -> None:
    install.create("a").close()
    install.backup()
    raw = install.corrupt()

    def disk_full(_source: Path, _destination: Path, **_options: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(recovery, "copy_database", disk_full)
    with pytest.raises(DatabaseUnavailableError):
        install.prepare()
    assert install.db_path.read_bytes() == raw
    assert damaged_files(install) == []


def test_a_recovery_cut_off_between_the_moves_is_finished_next_start(
    install: Install, monkeypatch: pytest.MonkeyPatch
) -> None:
    install.create("a").close()
    install.backup()
    install.corrupt()
    real_replace = os.replace

    def die_before_the_copy_lands(source: object, target: object) -> None:
        if str(source).endswith(".restoring"):
            raise OSError("power cut")
        real_replace(source, target)  # type: ignore[arg-type]

    monkeypatch.setattr(recovery.os, "replace", die_before_the_copy_lands)
    with pytest.raises(DatabaseUnavailableError):
        install.prepare()
    assert not install.db_path.exists()
    interrupted = load_notice(install.db_path.parent)
    assert interrupted is not None and interrupted.outcome == "in_progress"

    monkeypatch.setattr(recovery.os, "replace", real_replace)
    notice = install.prepare()
    assert notice is not None and (notice.cause, notice.outcome) == ("corrupt", "restored")
    assert install.texts() == ["a"]


def test_acknowledge_ends_the_notice_once(install: Install) -> None:
    save_notice(
        install.db_path.parent,
        RecoveryNotice(at=NOW, cause="corrupt", outcome="started_empty"),
    )
    assert acknowledge(install.db_path.parent, now=NOW) is True
    notice = load_notice(install.db_path.parent)
    assert notice is not None and not notice.pending
    assert acknowledge(install.db_path.parent) is False


def seed_trust(db: Database) -> None:
    db.execute(
        "INSERT INTO paired_devices (id, name, role, public_key, paired_at) "
        "VALUES ('phone', 'Phone', 'remote', 'k', 'x')"
    )
    db.execute(
        "INSERT INTO paired_devices (id, name, role, public_key, paired_at, revoked_at,"
        " revoked_reason) VALUES ('old', 'Old', 'remote', 'k2', 'x', '2029-01-01', 'lost')"
    )
    db.execute(
        "INSERT INTO nodes (device_id, created_at) VALUES ('phone', 'x')",
    )
    db.execute(
        "INSERT INTO node_certs (serial, device_id, spki_sha256, issued_at, not_after) "
        "VALUES ('s1', 'phone', 'h', 'x', 'y')"
    )
    db.execute(
        "INSERT INTO node_capabilities (device_id, grp, enabled_on_node, core_opted_in,"
        " updated_at) VALUES ('phone', 'voice', 1, 1, 'x')"
    )
    db.execute(
        "INSERT INTO remote_pairings (id, code_hash, salt, created_at, expires_at) "
        "VALUES ('open', 'h', 's', 'x', '2999-01-01')"
    )
    db.execute(
        "INSERT INTO consents (id, context, who, wording, granted_at) "
        "VALUES ('c', 'lesson', 'class', 'yes', 'x')"
    )


def trust_state(path: Path) -> dict[str, list[tuple[object, ...]]]:
    conn = sqlite3.connect(path)
    queries = {
        "devices": "SELECT id, revoked_at IS NULL, revoked_reason FROM paired_devices ORDER BY id",
        "certs": "SELECT serial, revoked_at IS NULL FROM node_certs",
        "codes": "SELECT id FROM remote_pairings",
        "consents": "SELECT id, revoked_at IS NULL FROM consents",
        "opt_in": "SELECT core_opted_in FROM node_capabilities",
    }
    try:
        return {name: conn.execute(sql).fetchall() for name, sql in queries.items()}
    finally:
        conn.close()


@pytest.mark.parametrize("by_hand", [False, True])
def test_a_restore_never_brings_trust_back(install: Install, by_hand: bool) -> None:
    db = install.create("a")
    seed_trust(db)
    backup = install.backup()
    db.close()
    if by_hand:
        restore_backup(install.db_path, install.backups, backup, now=NOW)
    else:
        install.corrupt()
        install.prepare()
    state = trust_state(install.db_path)
    assert state["devices"] == [
        ("old", 0, "lost"),
        ("phone", 0, "database restored from a backup"),
    ]
    assert state["certs"] == [("s1", 0)]
    assert state["codes"] == []
    assert state["consents"] == [("c", 0)]
    assert state["opt_in"] == [(0,)]
    # The backup itself is not rewritten.
    assert trust_state(backup)["devices"][1][1] == 1


# ---- restoring by hand ---------------------------------------------------------------------------


def test_restoring_over_a_healthy_database_backs_it_up_first(install: Install) -> None:
    db = install.create("old")
    backup = install.backup(timedelta(days=1))
    db.execute("INSERT INTO memory_items (type, text, created_at) VALUES ('fact', 'new', 'x')")
    db.close()
    notice = restore_backup(install.db_path, install.backups, backup, now=NOW)
    assert install.texts() == ["old"]
    assert notice.outcome == "restored_by_user"
    assert not notice.pending
    [safety] = [i for i in list_backups(install.backups) if i.kind == "pre-restore"]
    conn = sqlite3.connect(safety.path)
    assert conn.execute("SELECT count(*) FROM memory_items").fetchone()[0] == 2
    conn.close()
    # No second copy that would never expire.
    assert not (install.db_path.parent / "replaced").exists() or not any(
        (install.db_path.parent / "replaced").iterdir()
    )


def test_restoring_over_a_damaged_database_keeps_it(install: Install) -> None:
    install.create("a").close()
    backup = install.backup()
    raw = install.corrupt()
    notice = restore_backup(install.db_path, install.backups, backup, now=NOW)
    assert install.texts() == ["a"]
    assert [p.read_bytes() for p in damaged_files(install)] == [raw]
    assert notice.set_aside


def test_restoring_is_refused_while_nox_runs(install: Install) -> None:
    db = install.create("a")
    backup = install.backup()
    with pytest.raises(BackupError, match="stop Nox"):
        restore_backup(install.db_path, install.backups, backup, now=NOW)
    db.close()
    assert install.texts() == ["a"]
    assert [i.kind for i in list_backups(install.backups)] == ["auto"]


def test_a_bad_backup_is_refused_before_anything_changes(install: Install) -> None:
    install.create("a").close()
    backup = install.backup()
    backup.write_bytes(os.urandom(4096))
    before = install.db_path.read_bytes()
    with pytest.raises(BackupError, match="not a usable backup"):
        restore_backup(install.db_path, install.backups, backup, now=NOW)
    assert install.db_path.read_bytes() == before


def test_a_failed_safety_backup_stops_the_restore(
    install: Install, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = install.create("old")
    backup = install.backup()
    db.execute("INSERT INTO memory_items (type, text, created_at) VALUES ('fact', 'new', 'x')")
    db.close()

    def fail(*_args: object, **_kwargs: object) -> None:
        raise BackupError("disk is full")

    monkeypatch.setattr(recovery, "create_backup", fail)
    with pytest.raises(BackupError, match="disk is full"):
        restore_backup(install.db_path, install.backups, backup, now=NOW)
    assert install.texts() == ["old", "new"]


@pytest.mark.parametrize("language", ["de", "en"])
@pytest.mark.parametrize(
    "outcome", ["restored", "restored_by_user", "started_empty", "database_missing"]
)
def test_the_notice_speaks_plainly_and_names_no_folder(language: str, outcome: str) -> None:
    notice = RecoveryNotice(
        at=NOW,
        cause="corrupt",
        outcome=outcome,  # type: ignore[arg-type]
        restored_backup_at=NOW - timedelta(days=1),
        set_aside="C:/private/place",
    )
    text = notice_text(notice, language)
    assert "private" not in text
    assert ("Datenbank" if language == "de" else "atabase") in text
    if notice.restricted:
        assert ("sicheren Modus" if language == "de" else "safe mode") in text
    else:
        assert "2030" in text


def test_check_is_ok_after_every_recovery(install: Install) -> None:
    install.create("a").close()
    install.backup()
    install.corrupt()
    install.prepare()
    assert check_database_file(install.db_path).status == "ok"


# ---- setting aside: together, and owner-only -----------------------------------------------------


def test_set_aside_files_are_restricted_and_a_failure_is_not_silent(
    install: Install, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    install.create("a").close()
    install.corrupt()
    install.db_path.with_name("nox.db-wal").write_bytes(b"the last words")
    calls: list[tuple[str, bool]] = []

    def refuse(path: Path, *, directory: bool = False, strict: bool = True) -> bool:
        assert strict is False
        calls.append((path.name, directory))
        return False

    monkeypatch.setattr("nox.data.recovery.restrict_to_owner", refuse)
    monkeypatch.setattr("nox.data.backup.restrict_to_owner", refuse)
    events: list[str] = []
    monkeypatch.setattr(
        recovery.log, "error", lambda event, **_kw: events.append(event), raising=False
    )
    notice = install.prepare()
    assert notice is not None and notice.outcome == "started_empty"
    assert ("nox.db", False) in calls and ("nox.db-wal", False) in calls
    assert any(directory for _name, directory in calls)
    # Not restricted, but still set aside - and said in the log.
    assert {"nox.db", "nox.db-wal"} <= {p.name for p in damaged_files(install)}
    assert events.count("db.set_aside_not_restricted") >= 2


def test_the_database_and_its_log_are_set_aside_together_or_not_at_all(
    install: Install, monkeypatch: pytest.MonkeyPatch
) -> None:
    install.create("a").close()
    raw = install.corrupt()
    wal = install.db_path.with_name("nox.db-wal")
    wal.write_bytes(b"the last words")
    real_replace = os.replace
    fail = {"on": True}

    def flaky(source: object, target: object) -> None:
        if fail["on"] and str(source).endswith("nox.db-wal"):
            raise PermissionError("the log is held open")
        real_replace(source, target)  # type: ignore[arg-type]

    monkeypatch.setattr(recovery.os, "replace", flaky)
    with pytest.raises(DatabaseUnavailableError):
        install.prepare()
    # The database went back next to its log: neither is split off.
    assert install.db_path.read_bytes() == raw
    assert wal.read_bytes() == b"the last words"
    assert damaged_files(install) == []

    fail["on"] = False
    install.prepare()
    files = damaged_files(install)
    assert {"nox.db", "nox.db-wal"} <= {p.name for p in files}
    assert len({p.parent for p in files}) == 1


def test_a_cut_off_set_aside_is_finished_in_the_same_folder(
    install: Install, monkeypatch: pytest.MonkeyPatch
) -> None:
    install.create("a").close()
    install.corrupt()
    wal = install.db_path.with_name("nox.db-wal")
    wal.write_bytes(b"the last words")
    real_replace = os.replace

    def stuck(source: object, target: object) -> None:
        name = str(source)
        if name.endswith("nox.db-wal"):
            raise PermissionError("the log is held open")
        if "damaged" in name:  # moving the database back fails as well
            raise PermissionError("no way back")
        real_replace(source, target)  # type: ignore[arg-type]

    monkeypatch.setattr(recovery.os, "replace", stuck)
    with pytest.raises(DatabaseUnavailableError):
        install.prepare()
    [moved] = damaged_files(install)
    assert moved.name == "nox.db" and wal.exists()

    monkeypatch.setattr(recovery.os, "replace", real_replace)
    install.prepare()
    files = damaged_files(install)
    assert {"nox.db", "nox.db-wal"} <= {p.name for p in files}
    assert {p.parent for p in files} == {moved.parent}
