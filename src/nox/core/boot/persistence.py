"""Opening the database, and the conversation store built on it.

Both are boot concerns rather than plain composition: opening carries the recovery and backup
policy (`nox.data.recovery`), and the turn store carries the retention rule.
"""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

from nox.core.logging import get_logger
from nox.core.orchestrator import RecordedTurn
from nox.data.backup import BackupError, PreMigrationBackupError
from nox.data.backup_service import BackupManager
from nox.data.db import MIGRATIONS_DIR, Database
from nox.data.recovery import prepare_database
from nox.data.repos import TurnRepository

log = get_logger(__name__)

__all__ = ["DbTurnStore", "open_database"]

#: Turns kept in memory with a retention of 0 days: far more than any prompt takes.
VOLATILE_TURNS = 200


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
            try:
                backups.create("pre-migration")
            except BackupError as exc:
                raise PreMigrationBackupError(str(exc), exc.problem) from exc
        applied = db.migrate()
    except Exception:
        db.close()
        raise
    if applied:
        log.info("db.migrated", migrations=applied)
    return db


class DbTurnStore:
    """The orchestrator's conversation store, on the SQLite repositories.

    Text only. How long a turn is kept comes from `privacy.retention.raw_transcripts_days`:

    * a number of days: each turn carries that expiry and the retention job removes it after;
    * `None` (`null`, "forever" in the dashboard): no expiry - the turn stays until it is removed
      on purpose;
    * `0`: nothing is written at all. The conversation lives in memory while Nox runs, so Nox can
      still follow what was just said, and it is gone when Nox stops.
    """

    def __init__(
        self,
        turns: TurnRepository,
        retention_days: int | None,
        *,
        older_released: Callable[[], bool] = lambda: False,
    ) -> None:
        self._turns = turns
        self._retention_days = retention_days
        #: With 0 days: whether the user has decided about the turns stored before
        #: (`nox.core.boot.transcripts.older_released`). Until then the job removes none.
        self._older_released = older_released
        #: Retention 0: (session, conversation, turn), never written to the database.
        self._volatile: deque[tuple[str, str, RecordedTurn]] = deque(maxlen=VOLATILE_TURNS)

    @property
    def keeps_text(self) -> bool:
        return self._retention_days != 0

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
        if not self.keeps_text:
            self._volatile.append((session_id, conversation, RecordedTurn(role, text, private)))
            return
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

        "Forever" (`None`) removes nothing, not even turns stamped while a window was set -
        whoever chose it wants to keep them. Turns without an expiry are never touched here,
        whatever the setting (`nox.core.boot.transcripts`). With 0 days nothing new is written, so
        every stored turn is from before: none goes until the user has decided about them - not
        even one whose expiry has passed. Whoever set 0 when it still meant "forever" must not lose
        the last days' turns at the first start, before the notice is heard.
        """
        if self._retention_days is None:
            return 0
        if self._retention_days == 0 and not await asyncio.to_thread(self._older_released):
            return 0
        return await asyncio.to_thread(self._turns.purge_expired)

    async def recent(self, session_id: str, limit: int) -> list[tuple[str, str]]:
        if not self.keeps_text:
            kept = [turn for session, _talk, turn in self._volatile if session == session_id]
            return [(turn.role, turn.text) for turn in kept[-limit:]]
        rows = await asyncio.to_thread(self._turns.list_for_session, session_id, 1000)
        return [(row.role, row.text) for row in rows[-limit:]]

    async def recent_turns(
        self, session_id: str, limit: int, *, conversation: str = ""
    ) -> list[RecordedTurn]:
        """The last `limit` turns of one conversation, with each turn's privacy mark."""
        if not self.keeps_text:
            kept = [
                turn
                for session, talk, turn in self._volatile
                if session == session_id and talk == conversation
            ]
            return kept[-limit:] if limit > 0 else []
        rows = await asyncio.to_thread(
            self._turns.latest_for_conversation, session_id, conversation, limit
        )
        return [RecordedTurn(row.role, row.text, row.private) for row in rows]
