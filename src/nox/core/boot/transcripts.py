"""`privacy.retention.raw_transcripts_days: 0` - keep no conversation text - said and done safely.

0 used to mean "no expiry". It now means what it says: a turn's text is not written at all
(`DbTurnStore` keeps the conversation in memory while Nox runs). Whoever set 0 before may have
meant "forever", so the change is handled gently:

* it is said once, in plain words, the first time 0 is in force (`announce_zero_retention`), and
  the way to keep everything - `null`, "forever" in the dashboard - is named;
* nothing stored before goes by itself. With 0 in force no new turn is written, so every stored
  turn is an older one - without an expiry (the old meaning of 0, or "forever") or with one from an
  earlier number of days. Until the user has decided (`nox transcripts forget-older`, which asks
  first), the retention job removes none of them, not even those whose expiry has passed
  (`DbTurnStore.purge_expired`, `older_released`): someone who set 0 to mean "forever" must not
  lose the last week's turns at the first start, before the notice is heard. The health page
  says they are waiting for that decision.

Nothing here names a folder: the texts are shown and spoken.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ValidationError

from nox.core.events import HealthStatus
from nox.core.health import Check
from nox.core.health_reasons import OK, note_detail
from nox.core.logging import get_logger
from nox.data.db import Database
from nox.data.repos import TurnRepository

__all__ = [
    "NOTICE_FILE",
    "RETENTION_SETTING",
    "TRANSCRIPTS_COMPONENT",
    "TranscriptNotice",
    "announce_zero_retention",
    "forget_older",
    "health_check",
    "load_notice",
    "notice_text",
    "older_released",
    "older_turns",
    "save_notice",
    "show_status",
    "status",
]

log = get_logger(__name__)

NOTICE_FILE = "transcripts.json"
TRANSCRIPTS_COMPONENT = "privacy.transcripts"
#: The setting behind all of this. A `fallback` below means: it is 0 only because a settings file
#: could not be used (`NoxConfig.is_fallback`), so nobody chose it and nothing is done about it.
RETENTION_SETTING = "privacy.retention.raw_transcripts_days"
_FALLBACK = (
    "Nox is using 0 days only because the settings file is broken or has an invalid value, "
    "not because you chose it."
)

Say = Callable[[str], None]
Confirm = Callable[[str], bool]


class TranscriptNotice(BaseModel):
    """What the user was told about a retention of 0, and what they decided."""

    #: The one notice about 0 days has reached the user.
    announced: bool = False
    #: The user deleted the older turns on purpose (`forget_older`).
    acknowledged_at: datetime | None = None


def load_notice(database_dir: Path) -> TranscriptNotice:
    path = database_dir / NOTICE_FILE
    try:
        return TranscriptNotice.model_validate_json(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return TranscriptNotice()
    except (OSError, ValueError, ValidationError) as exc:
        log.error("transcripts.notice_unreadable", error=type(exc).__name__)
        return TranscriptNotice()


def save_notice(database_dir: Path, notice: TranscriptNotice) -> None:
    database_dir.mkdir(parents=True, exist_ok=True)
    path = database_dir / NOTICE_FILE
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(notice.model_dump_json(indent=2), encoding="utf-8")
    os.replace(temporary, path)


def older_turns(db: Database) -> int:
    """With 0 days in force nothing new is written: every stored turn is an older one."""
    return TurnRepository(db).count_all()


def older_released(database_dir: Path, *, fallback: bool = False) -> bool:
    """Whether the user has decided about the older turns (`forget_older`). Until then the
    retention job leaves every stored turn alone while 0 days is in force."""
    return not fallback and load_notice(database_dir).acknowledged_at is not None


def notice_text(older: int, language: str) -> str:
    """The one notice about 0 days, in plain words."""
    if language.startswith("de"):
        lead = (
            "Ich bewahre Gesprächstexte jetzt gar nicht mehr auf, denn die Aufbewahrung steht auf "
            "0 Tage. "
        )
        rest = (
            "Ältere Gespräche von vorher bleiben gespeichert, bis du entscheidest: nox transcripts "
            "forget-older löscht sie. "
            if older
            else ""
        )
        return (
            lead + rest + "Wenn du Gespräche für immer behalten willst, stell die Aufbewahrung in "
            "den Einstellungen auf „für immer“."
        )
    lead = "I no longer keep any conversation text: retention is set to 0 days. "
    rest = (
        "Older conversations from before stay stored until you decide: nox transcripts "
        "forget-older deletes them. "
        if older
        else ""
    )
    return (
        lead + rest + 'To keep conversations forever, set retention to "forever" in the settings.'
    )


def status(
    retention_days: int | None, db: Database, database_dir: Path
) -> tuple[HealthStatus, str]:
    """For the health page, which needs no authentication: a fixed code
    (`nox.core.health_reasons`), never text or folders; the count goes to the local log."""
    if retention_days is None or retention_days > 0:
        return HealthStatus.AVAILABLE, OK
    older = older_turns(db)
    if older and load_notice(database_dir).acknowledged_at is None:
        detail = f"{older} older turns wait for a decision"
        return (
            HealthStatus.LIMITED,
            note_detail(TRANSCRIPTS_COMPONENT, "transcripts_older_waiting", detail),
        )
    return HealthStatus.AVAILABLE, "transcripts_not_kept"


def health_check(retention_days: int | None, db: Database, database_dir: Path) -> Check:
    async def probe() -> tuple[HealthStatus, str]:
        return await asyncio.to_thread(status, retention_days, db, database_dir)

    return Check(TRANSCRIPTS_COMPONENT, probe)


async def announce_zero_retention(
    retention_days: int | None,
    db: Database,
    database_dir: Path,
    extensions: Mapping[str, Any],
    language: str,
    *,
    fallback: bool = False,
) -> None:
    """Say once, the first time 0 days is in force, what it means and how to keep everything."""
    if retention_days != 0 or fallback:
        return
    notice = await asyncio.to_thread(load_notice, database_dir)
    if notice.announced:
        return
    proactive = extensions.get("proactive")
    if proactive is None:
        return
    older = await asyncio.to_thread(older_turns, db)
    try:
        decision = await proactive.service.notify(
            "urgent", "data_loss", notice_text(older, language)
        )
    except Exception as exc:  # noqa: BLE001 - the health page still says it
        log.error("transcripts.announce_failed", error=f"{type(exc).__name__}: {exc}")
        return
    if not getattr(decision, "allowed", False):
        return  # not heard or shown: the next start tries again
    await asyncio.to_thread(
        save_notice, database_dir, notice.model_copy(update={"announced": True})
    )


def forget_older(
    retention_days: int | None,
    db_path: Path,
    *,
    say: Say,
    confirm: Confirm,
    assume_yes: bool = False,
    now: datetime | None = None,
    fallback: bool = False,
) -> int:
    """`nox transcripts forget-older`: with 0 days, delete every stored turn, on purpose."""
    if retention_days != 0:
        say(
            "Conversation text is kept (retention is not 0 days), so nothing is deleted here. "
            "Set privacy.retention.raw_transcripts_days to 0 first."
        )
        return 1
    if fallback:
        say(f"{_FALLBACK} Nothing was deleted. Fix the settings (nox doctor shows what is wrong).")
        return 1
    if not db_path.is_file():
        say("There is no database yet.")
        return 0
    db = Database(db_path)
    try:
        older = older_turns(db)
        if not older:
            say("There are no stored conversation turns.")
            save_notice(
                db_path.parent,
                load_notice(db_path.parent).model_copy(
                    update={"acknowledged_at": now or datetime.now(UTC)}
                ),
            )
            return 0
        if not assume_yes and not confirm(
            f"Delete ALL {older} stored conversation turns? This cannot be undone (backups keep "
            "them until they expire)."
        ):
            say("Nothing was changed.")
            return 1
        removed = TurnRepository(db).delete_all()
    finally:
        db.close()
    save_notice(
        db_path.parent,
        load_notice(db_path.parent).model_copy(
            update={"acknowledged_at": now or datetime.now(UTC)}
        ),
    )
    log.info("transcripts.older_forgotten", turns=removed)
    say(f"Deleted {removed} stored conversation turns.")
    return 0


def show_status(
    retention_days: int | None, db_path: Path, say: Say, *, fallback: bool = False
) -> int:
    """`nox transcripts status`."""
    if retention_days is None:
        say("Conversation text: kept without a time limit.")
    elif retention_days > 0:
        say(f"Conversation text: kept {retention_days} days.")
    else:
        say("Conversation text: not kept (0 days).")
        if fallback:
            say(_FALLBACK)
    if db_path.is_file():
        db = Database(db_path)
        try:
            older = older_turns(db)
        finally:
            db.close()
        say(f"Stored conversation turns: {older}.")
        if older and retention_days == 0 and not fallback:
            say("They stay until you run: nox transcripts forget-older (removes all of them)")
    return 0
