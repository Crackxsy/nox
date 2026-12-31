"""Forgetting what has expired: conversation turns, the Stream Bot's chat, the Rocket League tables
and the remote protocol, when Nox starts and then every hour (`docs/PRIVACY.md`, "What is stored,
and for how long").

Rows that carry a `retain_until` of their own are deleted only once it has passed; `remote_audit`
has a fixed period (`nox.remote.repo`). The audit log is trimmed too, by its own two periods
(`security.audit`), when the caller passes them. Every run that deleted something is audited with
the counts, never with the text. A table that gets a `retain_until` column belongs in here
(`memory_items` has a loop of its own, `nox.memory.install`).
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable

from nox.core.boot.persistence import DbTurnStore
from nox.core.config.security import AuditConfig
from nox.core.logging import get_logger
from nox.data.db import Database
from nox.data.rl_repos import RlEventRepository, RlMatchRepository
from nox.data.rl_vision_repos import RlVisionFrameRepository
from nox.data.stream_repos import (
    ChatEventRepository,
    ViewerMemoryRepository,
    ViewerRepository,
    purge_all_expired,
)
from nox.remote.repo import RemoteRepository
from nox.security.model import AuditLog

log = get_logger(__name__)

PURGE_INTERVAL_S = 3600.0

#: Table -> what empties it of expired rows. One failing does not keep the others from running.
_TABLES: tuple[tuple[str, Callable[[Database], int]], ...] = (
    ("rl_events", lambda db: RlEventRepository(db).purge_expired()),
    ("rl_vision_frames", lambda db: RlVisionFrameRepository(db).purge_expired()),
    ("rl_matches", lambda db: RlMatchRepository(db).purge_expired()),
    ("remote_audit", lambda db: RemoteRepository(db).purge_audit()),
)


async def purge_expired_text(
    turns: DbTurnStore, db: Database, audit: AuditLog, *, audit_config: AuditConfig | None = None
) -> dict[str, int]:
    """One run. A failing part is logged and does not keep the others from running. Without
    `audit_config` the audit log is left as it is, with a warning."""
    counts: dict[str, int] = {}
    try:
        counts["turns"] = await turns.purge_expired()
    except Exception as exc:  # noqa: BLE001 - the next run tries again
        log.warning("retention.purge_failed", what="turns", error=f"{type(exc).__name__}: {exc}")
    try:
        counts.update(
            await asyncio.to_thread(
                purge_all_expired,
                ViewerRepository(db),
                ViewerMemoryRepository(db),
                ChatEventRepository(db),
            )
        )
    except Exception as exc:  # noqa: BLE001 - the next run tries again
        log.warning("retention.purge_failed", what="stream", error=f"{type(exc).__name__}: {exc}")
    for table, purge in _TABLES:
        try:
            counts[table] = await asyncio.to_thread(purge, db)
        except Exception as exc:  # noqa: BLE001 - the next run tries again
            log.warning("retention.purge_failed", what=table, error=f"{type(exc).__name__}: {exc}")
    # A queued log hands out the store that holds the rows.
    store = getattr(audit, "inner", audit)
    if audit_config is None:
        if hasattr(store, "purge_expired"):
            log.warning("retention.audit_not_configured")
    elif hasattr(store, "purge_expired"):
        try:
            counts["audit_log"] = await asyncio.to_thread(
                store.purge_expired,
                security_days=audit_config.retention_days_security,
                normal_days=audit_config.retention_days_normal,
            )
        except Exception as exc:  # noqa: BLE001 - the next run tries again
            log.warning(
                "retention.purge_failed", what="audit", error=f"{type(exc).__name__}: {exc}"
            )

    total = sum(counts.values())
    if total:
        log.info("retention.purged", **counts)
        try:
            audit.append(
                actor="system",
                tool="retention",
                action="retention.purge",
                target=f"{total} rows",
                decision="allow",
                result="ok",
                details={table: str(count) for table, count in counts.items() if count},
            )
        except Exception as exc:  # noqa: BLE001 - audit failure must not stop retention
            log.error("retention.audit_failed", error=str(exc))
    return counts


async def keep_purging(
    turns: DbTurnStore,
    db: Database,
    audit: AuditLog,
    *,
    audit_config: AuditConfig | None = None,
    interval_s: float = PURGE_INTERVAL_S,
) -> None:
    """`purge_expired_text` now and then every `interval_s`, until cancelled."""
    while True:
        await purge_expired_text(turns, db, audit, audit_config=audit_config)
        await asyncio.sleep(interval_s)
