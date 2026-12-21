"""The rotation policy, the periodic backup, its health, and the one before a migration."""

from __future__ import annotations

import asyncio
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from nox.core.boot.persistence import open_database
from nox.core.config import BackupConfig
from nox.core.events import HealthStatus
from nox.data import db as db_module
from nox.data.backup import (
    BackupError,
    BackupProblem,
    PreMigrationBackupError,
    list_backups,
    startup_hint,
)
from nox.data.backup_service import BackupManager, BackupScheduler
from nox.data.db import Database
from nox.data.recovery import RecoveryNotice, save_notice


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2030, 3, 1, 12, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now


def manager(tmp_path: Path, clock: Clock | None = None, **policy: object) -> BackupManager:
    return BackupManager(
        tmp_path / "database" / "nox.db",
        tmp_path / "backups",
        BackupConfig.model_validate(policy),
        clock=clock or Clock(),
    )


def make_database(target: BackupManager) -> None:
    db = Database(target.db_path)
    db.migrate()
    db.close()


def test_a_backup_is_due_at_first_and_then_once_per_interval(tmp_path: Path) -> None:
    clock = Clock()
    backups = manager(tmp_path, clock, interval_hours=24)
    assert backups.due() is False  # no database yet
    make_database(backups)
    assert backups.due() is True
    backups.create("auto")
    assert backups.due() is False
    clock.now += timedelta(hours=23, minutes=59)
    assert backups.due() is False
    clock.now += timedelta(minutes=1)
    assert backups.due() is True


def test_a_backup_from_the_future_does_not_stop_further_ones(tmp_path: Path) -> None:
    clock = Clock()
    backups = manager(tmp_path, clock)
    make_database(backups)
    backups.create("auto")
    clock.now -= timedelta(days=30)
    assert backups.due() is True


def test_switched_off_means_no_automatic_backup_but_still_rotation(tmp_path: Path) -> None:
    clock = Clock()
    backups = manager(tmp_path, clock, max_age_days=5)
    make_database(backups)
    backups.create("manual")
    clock.now += timedelta(days=1)
    backups.create("manual")
    off = manager(tmp_path, clock, enabled=False, max_age_days=5)
    clock.now += timedelta(days=4, hours=12)
    assert off.due() is False
    off.tick()
    assert len(off.backups()) == 1  # the old one expired, the newest stays


def test_creating_rotates_to_the_configured_count(tmp_path: Path) -> None:
    clock = Clock()
    backups = manager(tmp_path, clock, keep_count=3)
    make_database(backups)
    for _ in range(5):
        backups.create("auto")
        clock.now += timedelta(hours=1)
    assert len(backups.backups()) == 3


def test_deleted_data_leaves_the_backups_within_the_age_limit(tmp_path: Path) -> None:
    clock = Clock()
    backups = manager(tmp_path, clock, keep_count=100, max_age_days=14)
    make_database(backups)
    for _ in range(30):
        backups.tick()
        clock.now += timedelta(days=1)
    oldest = min(info.created_at for info in backups.backups())
    assert clock.now - oldest <= timedelta(days=15)


def test_a_failed_backup_deletes_nothing_and_shows_in_health(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = Clock()
    backups = manager(tmp_path, clock, keep_count=1, max_age_days=1)
    make_database(backups)
    backups.create("auto")
    clock.now += timedelta(days=10)

    def fail(*_args: object, **_kwargs: object) -> None:
        raise BackupError("disk is full")

    monkeypatch.setattr("nox.data.backup_service.create_backup", fail)
    backups.tick()
    assert len(backups.backups()) == 1
    status, reason = backups.status()
    assert status is HealthStatus.LIMITED
    assert "failed" in reason


def test_health_names_no_path_and_reports_age_and_switches(tmp_path: Path) -> None:
    clock = Clock()
    backups = manager(tmp_path, clock)
    assert backups.status() == (HealthStatus.AVAILABLE, "backup_pending")
    make_database(backups)
    backups.create("auto")
    clock.now += timedelta(hours=5)
    assert backups.status() == (HealthStatus.AVAILABLE, "ok")
    clock.now += timedelta(days=4)
    assert backups.status() == (HealthStatus.LIMITED, "backup_overdue")
    assert manager(tmp_path, clock, enabled=False).status() == (HealthStatus.LIMITED, "backups_off")
    save_notice(
        backups.db_path.parent,
        RecoveryNotice(at=clock.now, cause="corrupt", outcome="restored", set_aside="C:/x/y"),
    )
    status, reason = backups.status()
    assert status is HealthStatus.LIMITED
    assert reason == "db_restored"
    save_notice(
        backups.db_path.parent,
        RecoveryNotice(at=clock.now, cause="corrupt", outcome="started_empty", set_aside="C:/x/y"),
    )
    assert backups.status() == (HealthStatus.LIMITED, "db_started_empty")


def test_while_a_recovery_is_unread_the_last_good_backup_is_not_rotated_out(
    tmp_path: Path,
) -> None:
    clock = Clock()
    backups = manager(tmp_path, clock, keep_count=2, max_age_days=14)
    make_database(backups)
    good = backups.create("auto")
    clock.now += timedelta(hours=1)
    save_notice(
        backups.db_path.parent,
        RecoveryNotice(at=clock.now, cause="corrupt", outcome="restored"),
    )
    for _ in range(4):
        clock.now += timedelta(days=1)
        backups.create("auto")
    assert good.path in [info.path for info in backups.backups()]
    clock.now += timedelta(days=11)
    backups.create("auto")
    assert good.path not in [info.path for info in backups.backups()]  # the age still holds


# ---- the scheduler -------------------------------------------------------------------------------


async def test_the_scheduler_copies_in_a_worker_thread_and_survives_a_bad_step(
    tmp_path: Path,
) -> None:
    backups = manager(tmp_path)
    threads: list[threading.Thread] = []
    done = asyncio.Event()
    loop = asyncio.get_running_loop()

    def tick() -> None:
        threads.append(threading.current_thread())
        if len(threads) == 1:
            raise RuntimeError("one bad step")
        loop.call_soon_threadsafe(done.set)

    backups.tick = tick  # type: ignore[method-assign]
    scheduler = BackupScheduler(backups, initial_delay_s=0.0, check_every_s=0.01)
    scheduler.start()
    await asyncio.wait_for(done.wait(), 5)
    await scheduler.stop()
    assert threading.main_thread() not in threads
    count = len(threads)
    await asyncio.sleep(0.05)
    assert len(threads) == count  # stopped means stopped


async def test_the_scheduler_waits_before_its_first_look(tmp_path: Path) -> None:
    backups = manager(tmp_path)
    make_database(backups)
    scheduler = BackupScheduler(backups, initial_delay_s=60.0)
    scheduler.start()
    await asyncio.sleep(0.05)
    await scheduler.stop()
    assert backups.backups() == []


# ---- before a migration --------------------------------------------------------------------------


def migrations_with_one_more(tmp_path: Path, statement: str) -> Path:
    folder = tmp_path / "migrations"
    folder.mkdir()
    for file in db_module.MIGRATIONS_DIR.glob("*.sql"):
        (folder / file.name).write_text(file.read_text(encoding="utf-8"), encoding="utf-8")
    (folder / "9999_extra.sql").write_text(statement, encoding="utf-8")
    return folder


def point_at(monkeypatch: pytest.MonkeyPatch, folder: Path) -> None:
    monkeypatch.setattr(db_module, "MIGRATIONS_DIR", folder)
    monkeypatch.setattr("nox.core.boot.persistence.MIGRATIONS_DIR", folder)


def test_a_first_start_migrates_without_a_backup(tmp_path: Path) -> None:
    backups = manager(tmp_path)
    open_database(backups.db_path, backups).close()
    assert backups.backups() == []


def test_a_pending_migration_is_preceded_by_a_backup_of_the_old_schema(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    backups = manager(tmp_path)
    open_database(backups.db_path, backups).close()
    point_at(monkeypatch, migrations_with_one_more(tmp_path, "CREATE TABLE extra (a);"))
    db = open_database(backups.db_path, backups)
    assert "extra" in db.table_names()
    db.close()
    [info] = list_backups(backups.backups_dir)
    assert info.kind == "pre-migration"
    old = Database(info.path)
    assert "extra" not in old.table_names()
    old.close()
    # Nothing pending any more: no further backup.
    open_database(backups.db_path, backups).close()
    assert len(list_backups(backups.backups_dir)) == 1


def test_no_migration_without_its_backup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    backups = manager(tmp_path)
    open_database(backups.db_path, backups).close()
    point_at(monkeypatch, migrations_with_one_more(tmp_path, "CREATE TABLE extra (a);"))

    def fail(*_args: object, **_kwargs: object) -> None:
        raise BackupError("disk is full")

    monkeypatch.setattr("nox.data.backup_service.create_backup", fail)
    with pytest.raises(BackupError):
        open_database(backups.db_path, backups)
    db = Database(backups.db_path)
    assert "extra" not in db.table_names()
    db.close()


def test_switched_off_backups_do_not_block_a_migration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    backups = manager(tmp_path, enabled=False)
    open_database(backups.db_path, backups).close()
    point_at(monkeypatch, migrations_with_one_more(tmp_path, "CREATE TABLE extra (a);"))
    open_database(backups.db_path, backups).close()
    assert backups.backups() == []


# ---- a start that fails over its backup says why, plainly ---------------------------------------


@pytest.mark.parametrize(
    ("problem", "german", "english"),
    [
        ("no_space", "nicht genug Platz", "not enough space"),
        ("not_private", "nur für dein Konto", "your account only"),
        ("failed", "fehlgeschlagen", "failed"),
    ],
)
def test_a_failed_backup_before_an_update_gives_a_plain_start_message(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    problem: BackupProblem,
    german: str,
    english: str,
) -> None:
    backups = manager(tmp_path)
    open_database(backups.db_path, backups).close()
    point_at(monkeypatch, migrations_with_one_more(tmp_path, "CREATE TABLE extra (a);"))

    def fail(*_args: object, **_kwargs: object) -> None:
        raise BackupError(f"backup failed at {tmp_path}", problem)

    monkeypatch.setattr("nox.data.backup_service.create_backup", fail)
    with pytest.raises(PreMigrationBackupError) as caught:
        open_database(backups.db_path, backups)
    for language, words in (("de", german), ("en", english)):
        hint = startup_hint(RuntimeError("boot"), language)
        assert hint == ""
        hint = startup_hint(caught.value, language)
        assert words in hint
        assert str(tmp_path) not in hint and "backup failed at" not in hint
    status, reason = backups.status()
    assert (status, reason) == (HealthStatus.LIMITED, f"backup_{problem}")


def test_the_start_message_reaches_the_console(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from nox import entrypoints  # noqa: PLC0415

    class _Core:
        class config:  # noqa: N801 - mirrors the attribute path the entry point reads
            class identity:  # noqa: N801
                ui_language = "de"

        shutdown_requested = asyncio.Event()

        async def start(self) -> None:
            raise PreMigrationBackupError(f"disk full at {tmp_path}", "no_space")

        async def stop(self) -> None:
            return None

    assert asyncio.run(entrypoints._run(_Core())) == 1  # type: ignore[arg-type]
    err = capsys.readouterr().err
    assert "nicht genug Platz für die Sicherung vor dem Update" in err
    assert str(tmp_path) not in err
