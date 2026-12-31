"""Wiring private mode into a running core."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, ConfigDict

from nox.core.logging import get_logger
from nox.ipc.dispatch import RequestContext
from nox.ipc.errors import ERR_UNAVAILABLE, IpcError
from nox.ipc.roles import LOCAL_UI_ROLES
from nox.private.phrases import match_private_command, mentions_private_mode
from nox.private.session import PrivateSession, how_to_switch
from nox.security.privacy import PrivacyNotSavedError, PrivacyService
from nox.settings.first_start import keep_microphone_closed_until_asked

log = get_logger(__name__)

__all__ = ["PrivateRuntime", "PrivateSet", "announce_unreadable_choice", "install"]

_NOT_SAVED = {
    "de": "Das gilt jetzt, konnte aber nicht gespeichert werden.",
    "en": "This is in force now but could not be saved.",
}
_UNREADABLE = {
    "de": (
        "Deine gespeicherte Privatsphäre-Wahl war nicht lesbar. Deshalb bin ich offline, im "
        "Privatmodus und ohne Mikrofon, Kamera und Bildschirm. So änderst du das: Wähle im "
        "Dashboard die Stufe Standard. Schalte danach in den Einstellungen jedes Gerät, das du "
        "nutzen willst, einmal aus und wieder ein."
    ),
    "en": (
        "Your saved privacy choice could not be read. So I am offline, in private mode, with "
        "microphone, camera and screen off. To change that: choose the level Standard in the "
        "dashboard. Then, in Settings, switch each device you want to use off and on again."
    ),
}


def _in(texts: Mapping[str, str], language: str) -> str:
    return texts["de" if language.lower().startswith("de") else "en"]


async def announce_unreadable_choice(
    privacy: PrivacyService, extensions: Mapping[str, Any], language: str
) -> None:
    """Say why Nox is closed and how to open it, while no new choice is saved."""
    proactive = extensions.get("proactive")
    if not privacy.kept_choice_unreadable or proactive is None:
        return
    try:
        await proactive.service.notify("urgent", "data_loss", _in(_UNREADABLE, language))
    except Exception as exc:  # noqa: BLE001 - one notice must not stop the boot
        log.error("private.announce_failed", error=type(exc).__name__)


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
    #: Switching the microphone off on a new installation; None on every other start.
    first_start: asyncio.Task[Any] | None = None


def install(core: Any) -> PrivateRuntime:
    privacy = core.security.privacy
    orchestrator = core.orchestrator
    session = PrivateSession(privacy, core.state, orchestrator)
    orchestrator.private_session = lambda: privacy.private_session
    runtime = PrivateRuntime(session)
    # Here because this is one of the first extensions: little has run that could listen.
    runtime.first_start = keep_microphone_closed_until_asked(core)
    language = core.config.identity.ui_language

    async def _saved() -> bool:
        try:
            await privacy.flush()
        except PrivacyNotSavedError:
            return False
        return True

    async def _set(ctx: RequestContext, payload: PrivateSet) -> dict[str, Any]:
        # `LOCAL_UI_ROLES` only: no paired device, phone bridge, plugin, node or overlay.
        message = await session.set(payload.active, by=ctx.role, language=language)
        saved = await _saved()
        if not saved:
            message = f"{message} {_in(_NOT_SAVED, language)}"
        # Not awaited: the answer to the dashboard must not wait for the sentence to be spoken.
        spoken = asyncio.create_task(orchestrator.say_notice(message, language))
        runtime.speaking.add(spoken)
        spoken.add_done_callback(runtime.speaking.discard)
        if not saved:
            raise IpcError(ERR_UNAVAILABLE, _in(_NOT_SAVED, "en"))
        return {"ok": True, "active": session.active, "message": message}

    async def _spoken(text: str, spoken_language: str, named: bool) -> str | None:
        wanted = match_private_command(text)
        if wanted is not None and not named:
            # A follow-up without name or key switches nothing, in either direction.
            return how_to_switch(spoken_language)
        if wanted is None:
            # Names the mode without being a command: say how, switch nothing, ask no model.
            return how_to_switch(spoken_language) if mentions_private_mode(text) else None
        message = await session.set(wanted, by="voice", language=spoken_language)
        if not await _saved():
            message = f"{message} {_in(_NOT_SAVED, spoken_language)}"
        return message

    orchestrator.private_command = _spoken
    core.registry.register("privacy.private_session", PrivateSet, _set, roles=LOCAL_UI_ROLES)

    # The restored state checkpoint may be older than the last switch: the privacy service knows.
    runtime.reset = asyncio.get_running_loop().create_task(
        core.state.update("privacy.private_session", privacy.private_session, reason="boot")
    )
    return runtime
