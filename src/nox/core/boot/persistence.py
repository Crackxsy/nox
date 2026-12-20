"""Opening the database, and the conversation store built on it.

Both are boot concerns rather than plain composition: opening carries the recovery and backup
policy (`nox.data.recovery`), and the turn store carries the retention rule.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path

from nox.core.logging import get_logger
from nox.core.orchestrator import RecordedTurn
from nox.data.backup_service import BackupManager
from nox.data.db import MIGRATIONS_DIR, Database
from nox.data.recovery import prepare_database
from nox.data.repos import TurnRepository

log = get_logger(__name__)

__all__ = ["DbTurnStore", "open_database"]


def open_database(path: Path, backups: BackupManager) -> Database:
    """Check `path`, recover it if it is damaged, back it up before a migration, and open it.

    A damaged file is set aside and the newest good backup takes its place; without one the
    database is fresh and the boot goes into safe mode (`nox.data.recovery`, which also raises -
    leaving everything in place - when the file merely cannot be read right now). With automatic
    backups on, no migration runs without a backup from just before it: if that copy cannot be
    made, the migration does not happen.

    Synchronous by design and slow on a cold disk - checks, copies, migrations plus the vector
    extension - so the caller runs it in a worker thread.
    """
    prepare_database(path, backups.backups_dir)
    db = Database(path)
    try:
        applied_before = set(db.applied_migrations())
        pending = [m for m in db.list_migrations(MIGRATIONS_DIR) if m[0] not in applied_before]
        # An empty stand-in after a recovery is not backed up, and must not block its update.
        if pending and applied_before and backups.policy.enabled and not backups.held():
            backups.create("pre-migration")
        applied = db.migrate()
    except Exception:
        db.close()
        raise
    if applied:
        log.info("db.migrated", migrations=applied)
    return db


class DbTurnStore:
    """The orchestrator's conversation store, on the SQLite repositories.

    Text only. How long a turn is kept comes from the privacy retention setting; `None` means the
    turn has no expiry of its own and is covered by the general retention job.
    """

    def __init__(self, turns: TurnRepository, retention_days: int | None) -> None:
        self._turns = turns
        self._retention_days = retention_days

    async def record(
        self,
        session_id: str,
        role: str,
        text: str,
        *,
        provider: str = "",
        latency_ms: int = 0,
        private: bool = False,
        conversation: str = "",
    ) -> None:
        retain_until = (
            datetime.now(UTC) + timedelta(days=self._retention_days)
            if self._retention_days is not None
            else None
        )
        await asyncio.to_thread(
            self._turns.add,
            session_id,
            role,
            text,
            provider=provider,
            latency_ms=latency_ms or None,
            retain_until=retain_until,
            private=private,
            conversation=conversation,
        )

    async def purge_expired(self) -> int:
        """Delete the turns whose `retain_until` has passed (`nox.core.boot.retention`).

        With no retention window (`None`: the setting says keep) nothing is deleted, not even
        turns stamped while a window was set - whoever switched it off wants to keep them.
        """
        if self._retention_days is None:
            return 0
        return await asyncio.to_thread(self._turns.purge_expired)

    async def recent(self, session_id: str, limit: int) -> list[tuple[str, str]]:
        rows = await asyncio.to_thread(self._turns.list_for_session, session_id, 1000)
        return [(row.role, row.text) for row in rows[-limit:]]

    async def recent_turns(
        self, session_id: str, limit: int, *, conversation: str = ""
    ) -> list[RecordedTurn]:
        """The last `limit` turns of one conversation, with each turn's privacy mark."""
        rows = await asyncio.to_thread(
            self._turns.latest_for_conversation, session_id, conversation, limit
        )
        return [RecordedTurn(row.role, row.text, row.private) for row in rows]
