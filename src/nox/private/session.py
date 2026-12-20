"""Switching private mode on and off, and what Nox says about it."""

from __future__ import annotations

from typing import Protocol

from nox.core.logging import get_logger
from nox.core.state import StateManager
from nox.security.privacy import PrivacyService

log = get_logger(__name__)

__all__ = ["PrivateSession", "confirmation", "how_to_switch"]

_ON = {
    "de": (
        "Privatmodus an. Ich speichere ab jetzt nichts aus unserem Gespräch und nutze nur "
        "lokale Modelle, nichts geht an die Cloud."
    ),
    "en": (
        "Private mode is on. From now on I save nothing of our conversation and use local "
        "models only; nothing goes to the cloud."
    ),
}
_OFF = {
    "de": "Privatmodus aus. Ich habe das private Gespräch vergessen.",
    "en": "Private mode is off. I have forgotten the private conversation.",
}


_HOW = {
    "de": (
        "Das habe ich nicht als Befehl verstanden und nichts umgeschaltet. Sag zum Einschalten "
        "nur: Nox, privat. Zum Ausschalten: Nox, privat aus."
    ),
    "en": (
        "I did not take that as a command and switched nothing. To turn it on, just say: Nox, "
        "private mode. To turn it off: Nox, private mode off."
    ),
}


def how_to_switch(language: str) -> str:
    """The answer to a sentence that names private mode but is no command."""
    return _HOW["de" if language.lower().startswith("de") else "en"]


def confirmation(language: str, *, active: bool) -> str:
    key = "de" if language.lower().startswith("de") else "en"
    return _ON[key] if active else _OFF[key]


class _Conversations(Protocol):
    async def end_private_session(self) -> None: ...


class PrivateSession:
    """The one switch. Callers are a local UI request and the local microphone - never a tool."""

    def __init__(
        self, privacy: PrivacyService, state: StateManager, conversations: _Conversations
    ) -> None:
        self._privacy = privacy
        self._state = state
        self._conversations = conversations

    @property
    def active(self) -> bool:
        return self._privacy.private_session

    async def set(self, active: bool, *, by: str, language: str) -> str:
        """Switch and return the confirmation to say.

        While the mode is on the privacy service reports PRIVATE (local only), so the router, the
        network policy and the tools stop using the cloud by themselves. The state the router
        reads is updated here too, so a request in flight sees it.
        """
        if not active and self.active:
            # While the mode is still on: a turn that is cancelled here must not be stored, and
            # what it still audits or logs must not carry its words.
            await self._conversations.end_private_session()
        await self._privacy.set_private_session(active, by=by)
        await self._state.update("privacy.mode", self._privacy.mode.value, reason="private_mode")
        await self._state.update("privacy.private_session", active, reason="private_mode")
        return confirmation(language, active=active)
