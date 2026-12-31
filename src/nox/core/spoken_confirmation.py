"""An open permission question, by voice: said aloud, refused with a spoken no, never allowed.

Someone who does not look at the screen would otherwise not know that Nox waits, and whatever they
say cancels the turn. So the question of a spoken turn is said (the action only, never the target,
on the private channel), and a whole "nein" refuses it. A "ja" allows nothing: whoever is in the
room, a television or Nox's own speaker could say it, so the yes stays a click. It also cancels
nothing. Every other sentence does what it did before.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable, Coroutine
from typing import Any, Protocol

from nox.core.events import E, Event, EventBus
from nox.core.logging import get_logger
from nox.security.model import Decision, PermissionRequest
from nox.security.questions import action_question
from nox.security.taint import FOLLOW_UP_CONVERSATION

log = get_logger(__name__)

__all__ = ["SpokenConfirmation", "match_answer"]

_PUNCTUATION = re.compile(r"[^\w\s]")
_FILLER = frozenset({"nox", "hey", "bitte", "please", "mal"})

_NO_WORD = (
    r"(?:nein|nee|nö|no|nope|danke|nicht|ablehnen|(?:lehne?)(?: das| es)? ab|lass (?:es|das)"
    r"|(?:erlaube?|mach|tue?)(?: das| es)? nicht|nicht (?:erlauben|machen)|deny(?: it)?"
    r"|dont(?: do (?:it|that))?|do not(?: do (?:it|that)| allow (?:it|that))?)"
)
_NO = re.compile(rf"{_NO_WORD}(?: {_NO_WORD})*")
_YES_WORD = (
    r"(?:ja|jawohl|jo|yes|yeah|ok|okay|klar|gerne|erlauben|erlaube?(?: es| das)?"
    r"|(?:mach|tue?) (?:das|es)|allow(?: it| that)?|do it)"
)
_YES = re.compile(rf"{_YES_WORD}(?: {_YES_WORD})*")
#: "danke" alone or "nicht" alone is no answer.
_NOT_AN_ANSWER = frozenset({"danke", "nicht"})

_ASK = (
    "Dafür brauche ich dein Okay am Bildschirm. {question} Nein kannst du auch sagen.",
    "I need your okay on the screen for this. {question} You can also just say no.",
)
_REFUSED = ("Okay, dann nicht.", "Okay, I won't.")
_NOT_BY_VOICE = (
    "Ein Ja nehme ich nicht per Sprache an. Bitte klick am Bildschirm auf „Erlauben“.",
    "I don't take a yes by voice. Please click “Allow” on the screen.",
)


def match_answer(text: str) -> bool | None:
    """True for a whole spoken yes, False for a whole spoken no, None for anything else."""
    if "?" in text:
        return None
    words = _PUNCTUATION.sub("", text.lower()).split()
    said = " ".join(word for word in words if word not in _FILLER)
    if said in _NOT_AN_ANSWER:
        return None
    if _NO.fullmatch(said):
        return False
    return True if _YES.fullmatch(said) else None


class Questions(Protocol):
    """What this needs of the permission engine."""

    def pending(self) -> list[str]: ...
    def pending_request(self, grant_id: str) -> PermissionRequest | None: ...
    def reply(
        self, grant_id: str, decision: Decision, *, remember: bool = False, by: str = "user"
    ) -> bool: ...


def _pick(texts: tuple[str, str], language: str) -> str:
    return texts[0] if language.startswith("de") else texts[1]


class SpokenConfirmation:
    def __init__(
        self,
        *,
        engine: Questions,
        turn: Callable[[], str | None],
        say: Callable[[str, str], Coroutine[Any, Any, None]],
        language: Callable[[], str] = lambda: "de",
    ) -> None:
        self._engine = engine
        #: The conversation of the spoken turn that is running now; None without one.
        self._turn = turn
        self._say = say
        self._language = language
        self._speaking: set[asyncio.Task[None]] = set()

    def attach(self, bus: EventBus) -> None:
        bus.subscribe(E.SECURITY_PERMISSION_REQUESTED, self._on_question)

    def _open(self) -> dict[str, PermissionRequest]:
        """The open questions of the running spoken turn. One without a conversation belongs to
        no turn (the system's own, another screen's): a bare "nein" never answers it."""
        conversation = self._turn()
        if not conversation:
            return {}
        own = (conversation, f"{FOLLOW_UP_CONVERSATION}{conversation}")
        found = {grant: self._engine.pending_request(grant) for grant in self._engine.pending()}
        return {g: r for g, r in found.items() if r is not None and r.conversation in own}

    def answer(self, text: str, language: str) -> str | None:
        """What to say to `text` when it answers an open question; None: it is no answer, or
        nothing is asked. A no refuses the question here; a yes changes nothing."""
        wanted = match_answer(text)
        if wanted is None:
            return None
        asked = self._open()
        if not asked:
            return None
        if wanted:
            log.info("spoken_confirmation.yes_not_taken")
            return _pick(_NOT_BY_VOICE, language)
        for grant_id in asked:
            self._engine.reply(grant_id, Decision.DENY, by="voice")
        log.info("spoken_confirmation.refused", count=len(asked))
        return _pick(_REFUSED, language)

    async def _on_question(self, event: Event) -> None:
        request = self._open().get(str(event.payload.get("request_id", "")))
        if request is None:
            return
        language = self._language()
        text = _pick(_ASK, language).format(question=action_question(request.action, language))
        # Not awaited: this may run inside the delivery of a worker's own event, and saying
        # something asks the voice worker.
        task = asyncio.create_task(self._say(text, language), name="nox-ask-aloud")
        self._speaking.add(task)
        task.add_done_callback(self._speaking.discard)
