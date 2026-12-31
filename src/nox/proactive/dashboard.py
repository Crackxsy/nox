"""dashboard request handlers wired in by `nox.proactive.install.install` (see that module's
docstring
for why these live here instead of `app.py`): `health.history` (health-history panel) and
`config.effective` (Settings view, read-only). Neither is about proactivity itself - they are
bundled into this task's one `install(core)` integration point because the task that added them
also owns wiring; a future change can move them to their own module without changing behaviour.
"""

from __future__ import annotations

import asyncio
import re
from dataclasses import asdict
from datetime import date, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from nox.core.config import NoxConfig
from nox.core.error_log import recent_errors
from nox.core.health_reasons import (
    DETAIL_IN_LOG,
    is_reason_code,
    is_shown_component,
    unnamed_component,
)
from nox.data.db import Database
from nox.data.repos import HealthHistoryRepository
from nox.ipc.dispatch import RequestContext
from nox.ipc.protocol import (
    ConfigEffective,
    HealthErrorEntry,
    HealthErrorsResult,
    HealthHistoryEntry,
    HealthHistoryResult,
)
from nox.ipc.roles import is_owner_role

#: Any dotted key matching this is redacted in `config.effective` (defence in depth: `NoxConfig`
# must never carry secrets per the project standards, but the schema is not guaranteed to stay that
# way).
_SECRET_KEY = re.compile(r"(token|secret|password|api_key)", re.IGNORECASE)


class HealthHistoryRequest(BaseModel):
    limit: int = Field(default=100, ge=1, le=1000)
    component: str = ""


class HealthErrorsRequest(BaseModel):
    limit: int = Field(default=30, ge=1, le=200)


def make_health_errors_handler(logs_dir: Path) -> Any:
    async def handler(_ctx: RequestContext, p: HealthErrorsRequest) -> dict[str, Any]:
        found = await asyncio.to_thread(recent_errors, logs_dir, p.limit)
        entries = [HealthErrorEntry(**asdict(e)) for e in found]
        return HealthErrorsResult(entries=entries).model_dump(mode="json")

    return handler


def _redact(value: Any, *, key: str = "") -> Any:
    if _SECRET_KEY.search(key):
        return "***"
    if isinstance(value, dict):
        return {str(k): _redact(v, key=str(k)) for k, v in value.items()}
    if isinstance(value, list):
        return [_redact(v) for v in value]
    if isinstance(value, datetime | date):
        return value.isoformat()
    if isinstance(value, Path):
        return str(value)
    return value


def _shown_reason(reason: str) -> str:
    """A stored reason as a paired device may see it.

    Rows written before the fixed codes carry the checks' own words (a folder, an exception text);
    they stay readable on the computer Nox runs on and become `detail_in_log` everywhere else.
    """
    return reason if is_reason_code(reason) else DETAIL_IN_LOG


def _shown_component(component: str) -> str:
    """A stored component name as a paired device may see it (see `HealthService._public_name`)."""
    return component if is_shown_component(component) else unnamed_component(component)


def make_health_history_handler(db: Database) -> Any:
    repo = HealthHistoryRepository(db)

    async def handler(ctx: RequestContext, p: HealthHistoryRequest) -> dict[str, Any]:
        # "code defensively if not yet present" - an empty/missing table is not an error;
        # `list_recent` already returns [] rather than raising when there is nothing to show.
        try:
            rows = repo.list_recent(limit=p.limit, component=p.component or None)
        except Exception:  # noqa: BLE001 - a history panel must degrade, never break the dashboard
            rows = []
        owner = is_owner_role(ctx.role)
        entries = [
            HealthHistoryEntry(
                id=r.id,
                ts=r.ts.isoformat(),
                component=r.component if owner else _shown_component(r.component),
                status=r.status,
                reason=r.reason if owner else _shown_reason(r.reason),
            )
            for r in rows
        ]
        return HealthHistoryResult(entries=entries).model_dump(mode="json")

    return handler


def make_config_effective_handler(config: NoxConfig) -> Any:
    async def handler(_ctx: RequestContext, _p: BaseModel) -> dict[str, Any]:
        dumped = config.model_dump(mode="json")
        redacted = _redact(dumped)
        return ConfigEffective(config=redacted).model_dump(mode="json")

    return handler
