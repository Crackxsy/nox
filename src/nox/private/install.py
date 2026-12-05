"""Wiring private mode into a running core."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ConfigDict

from nox.core.logging import get_logger
from nox.ipc.dispatch import RequestContext
from nox.ipc.roles import LOCAL_UI_ROLES
from nox.private.session import PrivateSession

log = get_logger(__name__)

__all__ = ["PrivateRuntime", "PrivateSet", "install"]


class PrivateSet(BaseModel):
    model_config = ConfigDict(extra="forbid")
    active: bool


@dataclass
class PrivateRuntime:
    """Nothing to stop: what private mode holds lives in memory and ends with the process."""

    session: PrivateSession
    reset: asyncio.Task[Any] | None = None


def install(core: Any) -> PrivateRuntime:
    privacy = core.security.privacy
    orchestrator = core.orchestrator
    session = PrivateSession(privacy, core.state, orchestrator)
    orchestrator.private_session = lambda: privacy.private_session
    runtime = PrivateRuntime(session)
    language = core.config.identity.ui_language

    async def _set(ctx: RequestContext, payload: PrivateSet) -> dict[str, Any]:
        # `LOCAL_UI_ROLES` only: no paired device, phone bridge, plugin, node or overlay.
        message = await session.set(payload.active, by=ctx.role, language=language)
        return {"ok": True, "active": session.active, "message": message}

    core.registry.register("privacy.private_session", PrivateSet, _set, roles=LOCAL_UI_ROLES)

    # The restored state checkpoint may still say "on" from before the stop; the switch is off.
    runtime.reset = asyncio.get_running_loop().create_task(
        core.state.update("privacy.private_session", False, reason="boot")
    )
    return runtime
