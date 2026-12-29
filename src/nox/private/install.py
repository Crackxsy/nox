"""Wiring private mode into a running core."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, ConfigDict

from nox.core.logging import get_logger
from nox.ipc.dispatch import RequestContext
from nox.ipc.roles import LOCAL_UI_ROLES
from nox.private.phrases import match_private_command, mentions_private_mode
from nox.private.session import PrivateSession, how_to_switch

log = get_logger(__name__)

__all__ = ["PrivateRuntime", "PrivateSet", "install"]


class PrivateSet(BaseModel):
    model_config = ConfigDict(extra="forbid")
    active: bool


@dataclass
class PrivateRuntime:
    """Nothing to stop: the conversation lives in memory; the switch is kept by `PrivacyService`."""

    session: PrivateSession
    reset: asyncio.Task[Any] | None = None
    #: Confirmations being spoken, held so they are not collected mid-sentence.
    speaking: set[asyncio.Task[None]] = field(default_factory=set)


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
        # Not awaited: the answer to the dashboard must not wait for the sentence to be spoken.
        spoken = asyncio.create_task(orchestrator.say_notice(message, language))
        runtime.speaking.add(spoken)
        spoken.add_done_callback(runtime.speaking.discard)
        return {"ok": True, "active": session.active, "message": message}

    async def _spoken(text: str, spoken_language: str, named: bool) -> str | None:
        wanted = match_private_command(text)
        if wanted is not None and not named:
            # A follow-up without name or key switches nothing, in either direction.
            return how_to_switch(spoken_language)
        if wanted is None:
            # Names the mode without being a command: say how, switch nothing, ask no model.
            return how_to_switch(spoken_language) if mentions_private_mode(text) else None
        return await session.set(wanted, by="voice", language=spoken_language)

    orchestrator.private_command = _spoken
    core.registry.register("privacy.private_session", PrivateSet, _set, roles=LOCAL_UI_ROLES)

    # The restored state checkpoint may be older than the last switch: the privacy service knows.
    runtime.reset = asyncio.get_running_loop().create_task(
        core.state.update("privacy.private_session", privacy.private_session, reason="boot")
    )
    return runtime
