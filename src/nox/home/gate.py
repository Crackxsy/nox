"""A short home command said or typed by the owner is carried out without asking a model.

The same matcher as `home.command` (`nox.home.intent`) behind the same tool calls, so permission
rules, confirmations and the plugin's limits apply unchanged. The gate answers only for what the
matcher understood completely; everything else goes on to the model, and in doubt nothing is
switched. Once a command has been sent it is answered here, whatever came of it, so it is never
sent a second time. The reply names no device or room: those names come from Home Assistant.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from typing import Any, Final

from nox.core.logging import get_logger
from nox.home import lexicon
from nox.home.intent import IntentMatch, IntentRefusal, IntentSnapshot, normalize, resolve_intent
from nox.security.taint import CONVERSATION
from nox.tools.executor import ERR_PERMISSION_DENIED, ToolResult

log = get_logger(__name__)

__all__ = ["HomeGate"]

#: Longer than this is no short command.
_MAX_WORDS: Final = 16
#: Without a word for a kind of device ("Stehlampe an") only a very short sentence is looked at.
_MAX_BARE_WORDS: Final = 5
#: How long the list of devices may take before the sentence goes to the model instead.
LIST_TIMEOUT_S: Final = 3.0

_KINDS: Final = frozenset(lexicon.DOMAIN_HINTS) | lexicon.SCENE_WORDS | lexicon.SCRIPT_WORDS
_ACTIONS: Final = (
    lexicon.TURN_ON
    | lexicon.TURN_OFF
    | lexicon.COVER_OPEN
    | lexicon.COVER_CLOSE
    | lexicon.DIM_WORDS
    | lexicon.BRIGHTNESS_UP
    | lexicon.BRIGHTNESS_DOWN
    | lexicon.MEDIA_PLAY
    | lexicon.MEDIA_PAUSE
    | lexicon.VOLUME_UP
    | lexicon.VOLUME_DOWN
)

#: Runs one tool as the companion, in the conversation that is current while it is awaited.
Execute = Callable[[str, dict[str, Any]], Awaitable[ToolResult]]

_Texts = tuple[str, str]
_DONE: _Texts = ("Erledigt", "Done")
_SWITCHED: Final[dict[tuple[str, bool], _Texts]] = {
    ("home.light", True): ("Licht an", "Lights on"),
    ("home.light", False): ("Licht aus", "Lights off"),
    ("home.switch", True): ("Eingeschaltet", "Switched on"),
    ("home.switch", False): ("Ausgeschaltet", "Switched off"),
}
_COUNT: _Texts = (" ({} Geräte)", " ({} devices)")
_EXCLUDED: _Texts = (" Einige sind ausgenommen.", " Some are left out.")
_KEPT: _Texts = (" {} geschützt und nicht geschaltet.", " {} protected and not switched.")
_UNREACHABLE: _Texts = (" {} nicht erreichbar.", " {} not reachable.")
_DENIED: _Texts = ("Das darf ich gerade nicht.", "I may not do that right now.")
_FAILED: _Texts = ("Das hat nicht geklappt.", "That did not work.")


def _could_be_command(text: str) -> bool:
    """Whether the home is worth asking at all (each look is a tool call)."""
    words = normalize(text)
    if not words or len(words) > _MAX_WORDS:
        return False
    # Locks, alarms and questions about them never get as far as the list of devices.
    if isinstance(resolve_intent(text, IntentSnapshot(entities=(), areas=())), IntentRefusal):
        return False
    if any(word in _KINDS or word.endswith(("licht", "lampe", "light")) for word in words):
        return True
    return len(words) <= _MAX_BARE_WORDS and any(word in _ACTIONS for word in words)


class HomeGate:
    def __init__(
        self,
        *,
        execute: Execute,
        available: Callable[[], bool],
        released: Callable[[], Sequence[str]],
        list_timeout_s: float = LIST_TIMEOUT_S,
    ) -> None:
        self._execute = execute
        self._available = available
        self._released = released
        self._list_timeout_s = list_timeout_s

    def claims(self, text: str) -> bool:
        """Whether `text` may be a home command; looks nothing up."""
        return _could_be_command(text) and self._available()

    async def handle(self, text: str, language: str, conversation: str) -> str | None:
        """The reply to a home command that was carried out or tried; None: not one."""
        if not _could_be_command(text) or not self._available():
            return None
        pick = 0 if language.lower().startswith("de") else 1
        token = CONVERSATION.set(conversation)
        try:
            intent = await self._match(text)
            if intent is None:
                return None
            try:
                result = await self._execute(intent.tool, dict(intent.arguments))
            except Exception as exc:  # noqa: BLE001 - said, never tried a second time
                log.warning("home.gate_failed", tool=intent.tool, error=type(exc).__name__)
                return _FAILED[pick]
            return _reply(intent, result, pick)
        finally:
            CONVERSATION.reset(token)

    async def _match(self, text: str) -> IntentMatch | None:
        try:
            listing = await asyncio.wait_for(
                self._execute("home.list", {"area": "", "domain": ""}), self._list_timeout_s
            )
        except Exception as exc:  # noqa: BLE001 - nothing was switched: the model can answer
            log.info("home.gate_no_list", error=type(exc).__name__)
            return None
        data = listing.data
        if not listing.ok or not data or data.get("ok") is False:
            return None
        snapshot = IntentSnapshot.from_payload(data, released=self._released())
        intent = resolve_intent(text, snapshot)
        return intent if isinstance(intent, IntentMatch) else None


def _reply(intent: IntentMatch, result: ToolResult, pick: int) -> str:
    data = result.data or {}
    if not result.ok or data.get("ok") is not True:
        return (_DENIED if result.error == ERR_PERMISSION_DENIED else _FAILED)[pick]
    on = intent.arguments.get("on")
    words = _SWITCHED.get((intent.tool, on), _DONE) if isinstance(on, bool) else _DONE
    count = len(data.get("entity_ids") or intent.entity_ids)
    reply = words[pick] + (_COUNT[pick].format(count) if count > 1 else "") + "."
    if "(ohne " in intent.summary:
        reply += _EXCLUDED[pick]
    if kept := data.get("kept"):
        reply += _KEPT[pick].format(len(kept))
    if unreachable := data.get("unavailable"):
        reply += _UNREACHABLE[pick].format(len(unreachable))
    return reply
