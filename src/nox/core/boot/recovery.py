"""Telling the user, and holding Nox back, after the database was recovered.

`nox.data.recovery` has already done the file work when these run. Here the notice reaches the
audit log, a fresh database where there was one before puts Nox into safe mode until the user
leaves it (which acknowledges the notice), and the user is told once in plain words.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from typing import Any

from nox.core.logging import get_logger
from nox.core.state import StateManager, SystemLevel
from nox.data.backup_service import BackupManager
from nox.data.recovery import acknowledge, notice_text, save_notice
from nox.security.service import SecurityContext

__all__ = ["announce_recovery", "apply_recovery"]

log = get_logger(__name__)

#: The kill switch origin of the safe mode after a lost database.
ORIGIN = "database"


async def apply_recovery(
    backups: BackupManager, security: SecurityContext, state: StateManager
) -> None:
    """Audit what happened, once, and enter safe mode while a lost database is unacknowledged."""
    notice = await asyncio.to_thread(backups.notice)
    if notice is None:
        return
    directory = backups.db_path.parent
    if not notice.audited:
        security.audit.append(
            actor="system",
            tool="data",
            action="database.recovery",
            target=notice.outcome,
            decision="allow",
            result="ok",
            details={"cause": notice.cause, "restored_from": notice.restored_from},
        )
        notice = notice.model_copy(update={"audited": True})
        await asyncio.to_thread(save_notice, directory, notice)
    if not (notice.restricted and notice.pending):
        return
    # Leaving safe mode is the user saying "I have seen it": with the PIN, if one is set.
    await security.killswitch.engage(
        ORIGIN,
        f"database {notice.cause}: running on a fresh database, see nox backup status",
        security_path=True,
    )
    await state.update("system.level", SystemLevel.SAFE_MODE.value, reason="database.recovery")

    async def acknowledged() -> None:
        await asyncio.to_thread(acknowledge, directory)

    security.killswitch.register_resume_hook("database.acknowledge", acknowledged)


async def announce_recovery(
    backups: BackupManager, extensions: Mapping[str, Any], language: str
) -> None:
    """One notice in plain words, shown (and spoken where speaking is allowed)."""
    notice = await asyncio.to_thread(backups.notice)
    if notice is None or notice.announced or not notice.pending:
        return
    proactive = extensions.get("proactive")
    if proactive is None:
        return
    try:
        await proactive.service.notify("urgent", "data_loss", notice_text(notice, language))
    except Exception as exc:  # noqa: BLE001 - the health page still says it
        log.error("db.recovery_announce_failed", error=f"{type(exc).__name__}: {exc}")
        return
    await asyncio.to_thread(
        save_notice, backups.db_path.parent, notice.model_copy(update={"announced": True})
    )
