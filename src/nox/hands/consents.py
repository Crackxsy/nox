"""The consent store and the guard that `mic.record_long` must pass.

Recording a conversation that includes other people is lawful only with their consent (§ 201
StGB). The rule is enforced below the model: `has_consent(context)` is a database read, and
`mic.record_long` refuses when it returns False. The model cannot talk its way past an empty table.

A consent is per *context* - a stable key for the situation ("lesson:math-mr-weber") - so consent
given for one setting never leaks into another. Consent can be revoked without erasing the record
of what was once agreed. Every consent runs out `CONSENT_LIFETIME` after it was given; granting it
again starts a new period.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from nox.data.db import Database

__all__ = ["CONSENT_LIFETIME", "ConsentRepository", "ConsentRow"]

#: How long a consent counts. Migration 0020 applies the same period to older rows.
CONSENT_LIFETIME = timedelta(days=30)


def _utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True, slots=True)
class ConsentRow:
    id: str
    context: str
    who: str
    wording: str
    granted_at: str
    revoked_at: str | None = None
    #: How it was recorded: "dashboard (shell)", "conversation, confirmed by the user" (0015).
    recorded_by: str = ""
    #: From then on the consent no longer counts (0020). Empty counts as expired.
    expires_at: str = ""

    def active(self, now: datetime) -> bool:
        if self.revoked_at is not None:
            return False
        try:
            return now < datetime.fromisoformat(self.expires_at)
        except (ValueError, TypeError):
            return False


class ConsentRepository:
    """Reads and writes the `consents` table (migration 0014)."""

    def __init__(self, db: Database, *, now: Callable[[], datetime] = _utc_now) -> None:
        self._db = db
        self._now = now

    def grant(self, *, context: str, who: str, wording: str, recorded_by: str = "") -> ConsentRow:
        context = context.strip()
        if not context or not who.strip() or not wording.strip():
            raise ValueError("a consent needs a context, who gave it, and the wording agreed")
        cid = uuid.uuid4().hex
        granted = self._now()
        self._db.execute(
            "INSERT INTO consents "
            "(id, context, who, wording, granted_at, recorded_by, expires_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                cid,
                context,
                who.strip(),
                wording.strip(),
                granted.isoformat(),
                recorded_by.strip(),
                (granted + CONSENT_LIFETIME).isoformat(),
            ),
        )
        row = self.get(cid)
        assert row is not None
        return row

    def get(self, consent_id: str) -> ConsentRow | None:
        row = self._db.fetch_one("SELECT * FROM consents WHERE id = ?", (consent_id,))
        return None if row is None else ConsentRow(**dict(row))

    def has_consent(self, context: str) -> bool:
        """Whether a consent that still counts exists for exactly this context."""
        return bool(self.active_for(context))

    def active_for(self, context: str) -> list[ConsentRow]:
        """The consents that count for exactly this context, the newest first."""
        return [row for row in self.list_active() if row.context == context.strip()]

    def list_active(self) -> list[ConsentRow]:
        """Every consent that is neither withdrawn nor expired, the newest first."""
        rows = self._db.fetch_all(
            "SELECT * FROM consents WHERE revoked_at IS NULL ORDER BY granted_at DESC"
        )
        now = self._now()
        return [row for r in rows if (row := ConsentRow(**dict(r))).active(now)]

    def revoke(self, context: str) -> int:
        cur = self._db.execute(
            "UPDATE consents SET revoked_at = ? WHERE context = ? AND revoked_at IS NULL",
            (self._now().isoformat(), context.strip()),
        )
        return int(cur.rowcount)
