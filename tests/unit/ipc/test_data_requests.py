"""`data.*`: deleting backups and history from the dashboard, only with the PIN, and on record."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from nox.core.config import BackupConfig, NoxConfig
from nox.data.backup_service import BackupManager
from nox.data.db import Database
from nox.data.recovery import RecoveryNotice, save_notice
from nox.ipc.errors import ERR_PERMISSION, ERR_UNAVAILABLE, IpcError
from nox.ipc.handlers.core import CoreHandlers, DataBackupsDelete, DataHistoryDelete
from nox.security.audit import SqliteAuditLog
from nox.security.secrets import InMemorySecretStore, PinManager
from nox.security.service import QueuedAuditLog

CTX = cast("Any", SimpleNamespace(role="dashboard"))
PIN = "4711-test"


class Setup:
    def __init__(self, root: Path) -> None:
        self.db_path = root / "database" / "nox.db"
        db = Database(self.db_path)
        db.migrate()
        db.close()
        self.conn = sqlite3.connect(self.db_path, check_same_thread=False)
        store = SqliteAuditLog(self.conn)
        self.audit = QueuedAuditLog(store)
        self.pin = PinManager(InMemorySecretStore(), prefer_argon2=False)
        self.backups = BackupManager(self.db_path, root / "backups", BackupConfig())
        security = SimpleNamespace(pin=self.pin, audit=self.audit, audit_store=store)
        self.core = SimpleNamespace(security=security, config=NoxConfig(), backups=self.backups)
        self.handlers = CoreHandlers(cast("Any", self.core))
        store.append(
            actor="nox.chat",
            tool="network",
            action="request",
            target="zanzibar.example",
            decision="allow",
            result="ok",
        )
        self.backups.create("manual")

    def actions(self) -> list[str]:
        self.audit.flush()
        return [r[0] for r in self.conn.execute("SELECT action FROM audit_log ORDER BY seq")]

    async def refused(self, call: Any) -> tuple[str, str]:
        with pytest.raises(IpcError) as caught:
            await call
        return caught.value.code, str(caught.value.details["reason"])


@pytest.fixture
def setup(tmp_path: Path) -> Iterator[Setup]:
    made = Setup(tmp_path)
    with closing(made.conn):
        yield made
    made.audit.stop()


async def test_nothing_is_deleted_without_a_pin_or_with_a_wrong_one(setup: Setup) -> None:
    handlers = setup.handlers
    for call in (
        handlers.data_backups_delete(CTX, DataBackupsDelete(pin="")),
        handlers.data_history_delete(CTX, DataHistoryDelete(pin="", backups=True)),
    ):
        assert await setup.refused(call) == (ERR_PERMISSION, "no_pin")
    setup.pin.set_pin(PIN, by="test")
    for call in (
        handlers.data_backups_delete(CTX, DataBackupsDelete(pin="0000-wrong")),
        handlers.data_history_delete(CTX, DataHistoryDelete(pin="0000-wrong", backups=True)),
    ):
        assert await setup.refused(call) == (ERR_PERMISSION, "wrong_pin")
    assert len(setup.backups.backups()) == 1
    assert "request" in setup.actions()


async def test_deleting_the_backups_is_written_down(setup: Setup) -> None:
    setup.pin.set_pin(PIN, by="test")
    result = await setup.handlers.data_backups_delete(CTX, DataBackupsDelete(pin=PIN))
    assert result == {"ok": True, "files": 1}
    assert setup.backups.backups() == []
    assert setup.actions()[-1] == "backups.delete"


async def test_deleting_the_history_keeps_backups_unless_asked(setup: Setup) -> None:
    setup.pin.set_pin(PIN, by="test")
    result = await setup.handlers.data_history_delete(CTX, DataHistoryDelete(pin=PIN))
    assert result["ok"] is True
    assert setup.actions() == ["history.delete", "audit.purge_segment"]  # nothing older
    assert len(setup.backups.backups()) == 1
    assert (setup.db_path.parent / "deletions.json").is_file()  # a restore removes it again

    await setup.handlers.data_history_delete(CTX, DataHistoryDelete(pin=PIN, backups=True))
    assert setup.backups.backups() == []
    assert "history.delete" in setup.actions()
    assert setup.actions()[-1] == "backups.delete"


async def test_held_backups_and_a_broken_history_are_left_alone(setup: Setup) -> None:
    setup.pin.set_pin(PIN, by="test")
    save_notice(
        setup.db_path.parent,
        RecoveryNotice(at="2030-01-01T00:00:00Z", cause="corrupt", outcome="started_empty"),
    )
    for call in (
        setup.handlers.data_backups_delete(CTX, DataBackupsDelete(pin=PIN)),
        setup.handlers.data_history_delete(CTX, DataHistoryDelete(pin=PIN, backups=True)),
    ):
        assert await setup.refused(call) == (ERR_UNAVAILABLE, "held")
    assert "request" in setup.actions()

    setup.conn.execute("DROP TRIGGER audit_log_no_update")
    setup.conn.execute("UPDATE audit_log SET target = 'changed' WHERE seq = 1")
    setup.conn.commit()
    call = setup.handlers.data_history_delete(CTX, DataHistoryDelete(pin=PIN))
    assert await setup.refused(call) == (ERR_UNAVAILABLE, "audit_broken")
    assert "request" in setup.actions()


async def test_the_status_says_what_there_is_to_delete(setup: Setup) -> None:
    result = await setup.handlers.data_status(CTX, cast("Any", None))
    newest = setup.backups.backups()[0].created_at.isoformat()
    assert result == {
        "backups": 1,
        "newest": newest,
        "automatic": True,
        "held": False,
        "pin_set": False,
    }
