"""`nox backup` / `nox restore`: nothing is replaced or deleted without a yes."""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from nox.cli import app
from nox.core.config import BackupConfig
from nox.data import backup_cli
from nox.data.backup_service import BackupManager
from nox.data.db import Database
from nox.data.repos import MemoryItemRepository


class Console:
    def __init__(self, answer: bool = False) -> None:
        self.lines: list[str] = []
        self.questions: list[str] = []
        self.answer = answer

    def say(self, line: str) -> None:
        self.lines.append(line)

    def confirm(self, question: str) -> bool:
        self.questions.append(question)
        return self.answer

    @property
    def text(self) -> str:
        return "\n".join(self.lines)


@pytest.fixture
def manager(tmp_path: Path) -> BackupManager:
    target = BackupManager(tmp_path / "database" / "nox.db", tmp_path / "backups", BackupConfig())
    db = Database(target.db_path)
    db.migrate()
    db.execute("INSERT INTO memory_items (type, text, created_at) VALUES ('fact', 'a', 'x')")
    db.close()
    return target


def count(manager: BackupManager) -> int:
    db = Database(manager.db_path)
    row = db.fetch_one("SELECT count(*) FROM memory_items")
    db.close()
    assert row is not None
    return int(row[0])


def add_fact(manager: BackupManager) -> None:
    db = Database(manager.db_path)
    MemoryItemRepository(db).add(type="user", text="added later", importance=0.5)
    db.close()


def forget_all(manager: BackupManager) -> None:
    db = Database(manager.db_path)
    db.execute("DELETE FROM memory_items")
    db.close()


def test_restore_asks_and_a_no_changes_nothing(manager: BackupManager) -> None:
    backup_cli.create_now(manager, lambda _line: None)
    forget_all(manager)
    console = Console(answer=False)
    code = backup_cli.restore(manager, "latest", say=console.say, confirm=console.confirm)
    assert code == 1
    assert console.questions == ["Restore this backup?"]
    assert count(manager) == 0
    assert "Nothing was changed." in console.text
    assert len(manager.backups()) == 1


def test_restore_after_a_yes_and_latest_skips_its_own_safety_copy(
    manager: BackupManager,
) -> None:
    backup_cli.create_now(manager, lambda _line: None)
    add_fact(manager)  # what tells the live database from the backup: deletions are not undone
    console = Console(answer=True)
    for _ in range(2):
        code = backup_cli.restore(manager, "latest", say=console.say, confirm=console.confirm)
        assert code == 0, console.text
        assert count(manager) == 1  # not the copy of two the first restore saved


def test_restore_refuses_names_that_are_no_backup(manager: BackupManager) -> None:
    console = Console(answer=True)
    for name in ("latest", "nope.db", str(manager.db_path), "../database/nox.db"):
        assert backup_cli.restore(manager, name, say=console.say, confirm=console.confirm) == 1
    assert console.questions == []
    assert count(manager) == 1


def test_purge_asks_and_keeps_damaged_files_unless_told(manager: BackupManager) -> None:
    backup_cli.create_now(manager, lambda _line: None)
    damaged = manager.db_path.parent / "damaged" / "20300101"
    damaged.mkdir(parents=True)
    (damaged / "nox.db").write_bytes(b"old")

    console = Console(answer=False)
    assert backup_cli.purge(manager, damaged=True, say=console.say, confirm=console.confirm) == 1
    assert "cannot be undone" in console.questions[0]
    assert len(manager.backups()) == 1 and damaged.exists()

    console = Console(answer=True)
    assert backup_cli.purge(manager, damaged=False, say=console.say, confirm=console.confirm) == 0
    assert manager.backups() == [] and damaged.exists()
    assert "--damaged" in console.text

    assert backup_cli.purge(manager, damaged=True, say=console.say, confirm=console.confirm) == 0
    assert not damaged.exists()
    assert count(manager) == 1  # the live database is never part of a purge


def test_the_commands_are_wired(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, _isolated_nox_home: Path
) -> None:
    db = Database(_isolated_nox_home / "database" / "nox.db")
    db.migrate()
    db.close()
    runner = CliRunner()

    made = runner.invoke(app, ["backup"])
    assert made.exit_code == 0, made.output
    listed = runner.invoke(app, ["backup", "list"])
    assert "manual" in listed.output
    status = runner.invoke(app, ["backup", "status"])
    assert "deleted after 14 days" in status.output
    for command in (["restore", "latest"], ["backup", "restore", "latest"]):
        refused = runner.invoke(app, command, input="n\n")
        assert refused.exit_code == 1, refused.output
        assert "Nothing was changed." in refused.output
    done = runner.invoke(app, ["restore", "latest", "--yes"])
    assert done.exit_code == 0, done.output
    kept = runner.invoke(app, ["backup", "purge"], input="\n")
    assert kept.exit_code == 1
    gone = runner.invoke(app, ["backup", "purge", "--yes"])
    assert gone.exit_code == 0
    assert "No backups" in runner.invoke(app, ["backup", "list"]).output
    assert "no unread notice" in runner.invoke(app, ["backup", "acknowledge"]).output
