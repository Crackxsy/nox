""" "Nox, richte dich ein": the setup by talking, for someone who knows nothing about computers.

Four questions, one at a time: the name, a stricter privacy level, learning about the user, a
female or male voice. Nox says each question, and says back what it understood; the name is written
only after a yes. No model takes part.

It is a command gate (`nox.core.orchestrator.CommandGate`), so only the owner's own words at this
computer reach it: nothing from a chat, a paired device, a node's microphone or a web page, and no
follow-up without the name or the key.

While a question stands, only a clear answer is taken: every other sentence goes its ordinary way
and the question waits until its time is up; a stop phrase or the emergency stop ends it. A name
comes from "ich heiße ..." only, because a single word ("leiser", "Pause") may as well be an
order.

What it writes is what the settings page writes, with the same PIN gate. Talking only ever makes
things stricter: the privacy level is raised and learning is switched off, never the other way -
whoever is in the room, or a television, could say yes. A yes is judged by what holds when it is
given, not when the question was asked. Passwords, accounts, payments and the microphone switch are
not asked.
"""

from __future__ import annotations

import re
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import Enum, auto
from typing import Any

from nox.core.config import NoxConfig
from nox.core.feedback import Unrecorded
from nox.core.logging import get_logger
from nox.core.spoken_confirmation import match_answer
from nox.core.state import PrivacyMode
from nox.voice.barge_in import is_stop_phrase

log = get_logger(__name__)

__all__ = ["ANSWER_WITHIN_S", "SetupGate"]

#: How long a question stands.
ANSWER_WITHIN_S = 120.0
MAX_NAME_LENGTH = 40

_START = re.compile(
    r"(?:richte (?:dich|nox) ein|(?:lass uns )?dich einrichten|(?:die )?einrichtung(?: starten)?"
    r"|(?:starte|start) die einrichtung"
    r"|hilf mir (?:beim|mit dem|bei der) (?:einrichten|einrichtung)|hilf mir dich einzurichten"
    r"|set (?:yourself|nox) up|(?:start )?(?:the )?setup|help me set (?:you|nox) up)",
    re.IGNORECASE,
)
_END = re.compile(
    r"(?:(?:die )?einrichtung beenden|beende die einrichtung|beenden|hör auf|lass gut sein"
    r"|(?:end|stop|quit) (?:the )?setup)",
    re.IGNORECASE,
)
_SKIP = re.compile(
    r"(?:weiter|überspringen|überspring (?:das|es)|egal|nächstes|skip(?: it)?|next)",
    re.IGNORECASE,
)
_YES_TOO = frozenset(
    {"richtig", "genau", "stimmt", "das stimmt", "ja richtig", "ja genau", "ja stimmt", "correct"}
)
_NO_TOO = frozenset({"falsch", "nein falsch", "stimmt nicht", "das stimmt nicht", "wrong"})
_FEMALE = re.compile(
    r"(?:(?:eine|die|a) )?(?:frau|frauenstimme|weiblich|female(?: voice)?|woman)", re.IGNORECASE
)
_MALE = re.compile(
    r"(?:(?:ein|die|a) )?(?:mann|männerstimme|männlich|male(?: voice)?|man)", re.IGNORECASE
)
_NAME_PHRASES = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        r"(?:ich heiße|ich heisse|mein name ist|nenne? mich|my name is|call me) (?P<name>.+)",
        r"(?:du kannst mich|sag) (?P<name>.+?) (?:nennen|zu mir)",
    )
)
#: "ich bin Kim" names, "ich bin müde" does not: asked for in a plainer sentence.
_MAYBE_NAME = re.compile(r"(?:ich bin|i am|i'm) (?P<name>.+)", re.IGNORECASE)
_NAME_WORD = re.compile(r"[^\W\d_]+(?:['-][^\W\d_]+)*")
#: Words that are never a name.
_NO_NAME = frozenset(
    "ja nein nee nö yes no weiter egal stopp stop hallo hey danke bitte okay ok gut keine ahnung "
    "wie was wann wo wer warum welche licht musik nichts niemand hello thanks what who why "
    "how ich du mir das es nicht so doch i it not".split()
)


class _Step(Enum):
    NAME = auto()
    #: The name question once more, after a no: nothing is offered to keep.
    NEW_NAME = auto()
    CONFIRM_NAME = auto()
    PRIVACY = auto()
    LEARN = auto()
    VOICE = auto()


_NAME_STEPS = (_Step.NAME, _Step.NEW_NAME)

_TEXTS: Mapping[str, Mapping[str, str]] = {
    "de": {
        "intro": (
            "Gern. Ich frage dich ein paar Dinge. Antworte immer mit meinem Namen davor, "
            "zum Beispiel „Nox, ja“. Mit „Nox, weiter“ überspringst du eine Frage, mit "
            "„Nox, Einrichtung beenden“ hören wir auf."
        ),
        "name": "Wie soll ich dich nennen? Sag zum Beispiel „Nox, ich heiße Kim“.",
        "keep_name": (
            "Ich nenne dich {name}. Soll das so bleiben? Sag „Nox, ja“ oder den neuen Namen."
        ),
        "confirm_name": "Ich nenne dich {name}. Stimmt das?",
        "name_set": "Gut, ich nenne dich {name}.",
        "privacy": (
            "Soll ich besonders zurückhaltend sein? Dann nutze ich keine Cloud und merke mir "
            "nichts Neues. Ohne ein Sprachmodell auf diesem Computer kann ich dann nur einfache "
            "Dinge. Ja oder nein?"
        ),
        "privacy_on": "Gut, ab jetzt bleibt alles auf diesem Computer, und ich merke mir nichts.",
        "privacy_kept": "Gut, das bleibt, wie es ist.",
        "privacy_already": "Das ist schon so oder strenger eingestellt und bleibt.",
        "learn": "Ich merke mir, was du mir über dich erzählst. Soll das so bleiben? Ja oder nein?",
        "learn_kept": "Gut, das bleibt so.",
        "learn_off": "Gut. Ich merke mir nichts über dich.",
        "changed": "Das wurde inzwischen in den Einstellungen geändert, ich lasse es so.",
        "voice": (
            "Soll ich mit einer Frauenstimme oder einer Männerstimme sprechen? Sag „Nox, Frau“, "
            "„Nox, Mann“ oder „Nox, weiter“."
        ),
        "voice_set": "Gut. Die neue Stimme hörst du ab dem nächsten Start.",
        "done": (
            "Fertig. Mikrofon, PIN, Anmeldungen und das Einschalten vom Merken gehen nur am "
            "Bildschirm. Alles andere kannst du dort jederzeit ändern."
        ),
        "say_name": ("Wenn das dein Name ist, sag: „Nox, ich heiße …“. Sonst sag „Nox, weiter“."),
        "interrupted": "Wir waren noch bei einer Frage.",
        "ended": "Gut, wir hören auf. Weiter geht es mit „Nox, richte dich ein“.",
        "needs_pin": "Dafür braucht es deine PIN. Die gibst du nur am Bildschirm ein.",
        "not_saved": "Das konnte ich nicht speichern.",
        "on_air": "Während du live bist, richte ich nichts ein.",
        "remote": "Einrichten geht nur am Computer. Sag es mir dort.",
    },
    "en": {
        "intro": (
            "Sure. I will ask you a few things. Start every answer with my name, for example "
            "“Nox, yes”. “Nox, next” skips a question, “Nox, end setup” ends it."
        ),
        "name": "What should I call you? Say for example “Nox, my name is Kim”.",
        "keep_name": "I call you {name}. Keep it? Say “Nox, yes” or the new name.",
        "confirm_name": "I will call you {name}. Is that right?",
        "name_set": "Good, I will call you {name}.",
        "privacy": (
            "Should I be especially careful? Then I use no cloud and remember nothing new. "
            "Without a language model on this computer I can then only do simple things. "
            "Yes or no?"
        ),
        "privacy_on": "Good, from now on everything stays on this computer and I keep nothing.",
        "privacy_kept": "Good, that stays as it is.",
        "privacy_already": "That is already set, or stricter, and stays.",
        "learn": "I remember what you tell me about yourself. Keep it that way? Yes or no?",
        "learn_kept": "Good, that stays.",
        "learn_off": "Good. I will remember nothing about you.",
        "changed": "That was changed in the settings meanwhile, so I leave it.",
        "voice": (
            "Should I speak with a female or a male voice? Say “Nox, woman”, “Nox, man” or "
            "“Nox, next”."
        ),
        "voice_set": "Good. You will hear the new voice from the next start.",
        "done": (
            "Done. Microphone, PIN, sign-ins and switching memory on are done on the screen. "
            "You can change everything else there at any time."
        ),
        "say_name": "If that is your name, say: “Nox, my name is …”. Or say “Nox, next”.",
        "interrupted": "We were still at a question.",
        "ended": "Fine, we stop. To go on, say “Nox, set yourself up”.",
        "needs_pin": "That needs your PIN. You only enter it on the screen.",
        "not_saved": "I could not save that.",
        "on_air": "I set nothing up while you are live.",
        "remote": "Setup works only at the computer. Say it to me there.",
    },
}

#: `values -> the `config.set` response`; raises `PermissionError` where the PIN is needed.
Apply = Callable[[dict[str, Any]], Awaitable[Mapping[str, Any]]]


@dataclass(slots=True)
class _Question:
    step: _Step
    asked_at: float
    #: The name that waits for its yes.
    name: str = ""
    #: The name set when the question was last said.
    before: str = ""
    #: A doubtful name was answered with how to say it; that is done once.
    hinted: bool = False
    #: A sentence heard here that was no answer: whoever answered it may have asked something.
    other: str = ""


def _said(text: str) -> str:
    """The sentence without punctuation, the address and the "please"; the case stays."""
    words = re.sub(r"[^\w\s'-]", " ", text.replace("’", "'")).split()
    while words and words[0].lower() in ("hey", "nox"):
        words = words[1:]
    return " ".join(w for w in words if w.lower() not in ("bitte", "please", "mal"))


def _yes_or_no(said: str) -> bool | None:
    if said.lower() in _YES_TOO:
        return True
    if said.lower() in _NO_TOO:
        return False
    return match_answer(said)


def _valid_name(candidate: str) -> str:
    """`candidate` as a name, or "" when it cannot be one."""
    words = candidate.split()
    if not 0 < len(words) <= 3 or len(candidate) > MAX_NAME_LENGTH:
        return ""
    if not all(_NAME_WORD.fullmatch(word) for word in words):
        return ""
    if any(word.lower() in _NO_NAME for word in words):
        return ""
    return " ".join(word[0].upper() + word[1:] for word in words)


def _name_in(said: str) -> str:
    """The name in a sentence that gives one, or ""."""
    for pattern in _NAME_PHRASES:
        match = pattern.fullmatch(said)
        if match is not None:
            return _valid_name(match["name"])
    return ""


def _single_name(said: str) -> str:
    """`said` as a name when it is one word that could be one, or ""."""
    if len(said.split()) != 1 or len(said) < 2 or _yes_or_no(said) is not None:
        return ""
    return "" if _SKIP.fullmatch(said) else _valid_name(said)


class SetupGate:
    def __init__(
        self,
        *,
        config: NoxConfig,
        apply: Apply,
        level: Callable[[], PrivacyMode],
        tighten: Callable[[], Awaitable[bool]],
        voices: Callable[[], Sequence[str]],
        remembers: Callable[[], bool],
        claimed: Callable[[str], bool],
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._config = config
        self._apply = apply
        #: The privacy level the owner chose.
        self._level = level
        #: Switches to the level `private`; False when the choice could not be saved.
        self._tighten = tighten
        #: The installed voices of the configured engine.
        self._voices = voices
        #: Whether Nox may remember now (privacy level, private and work mode, zones).
        self._remembers = remembers
        #: Whether a path behind this gate would take the sentence (playback, home, small talk).
        self._claimed = claimed
        self._clock = clock
        self._questions: dict[str, _Question] = {}

    # -- what is heard -----------------------------------------------------------------------------

    def _open(self, conversation: str) -> _Question | None:
        question = self._questions.get(conversation)
        if question is not None and self._clock() - question.asked_at > ANSWER_WITHIN_S:
            del self._questions[conversation]
            return None
        return question

    def claims(self, text: str, conversation: str = "") -> bool:
        if "?" in text:
            return False
        said = _said(text)
        if _START.fullmatch(said):
            return True
        question = self._open(conversation)
        if question is None:
            return False
        return bool(_END.fullmatch(said) or self._reads(question, said))

    def heard(self, text: str, conversation: str) -> None:
        question = self._open(conversation)
        if question is None:
            return
        if is_stop_phrase(text):  # also the emergency stop: the question ends
            del self._questions[conversation]
        elif not self.claims(text, conversation):
            question.other = text

    def handle_remote(self, text: str, language: str) -> str | None:
        if "?" in text or not _START.fullmatch(_said(text)):
            return None
        return Unrecorded(self._texts(language)["remote"])

    async def handle(
        self, text: str, language: str, conversation: str, *, on_air: bool
    ) -> str | None:
        t = self._texts(language)
        said = "" if "?" in text else _said(text)
        if _START.fullmatch(said):
            if on_air:
                return Unrecorded(t["on_air"])
            log.info("spoken_setup.started")
            first = _Question(_Step.NAME, self._clock())
            self._questions[conversation] = first
            return Unrecorded(f"{t['intro']} {self._ask(first, t)}")
        question = self._open(conversation)
        if question is None or on_air:
            return None
        if _END.fullmatch(said):
            del self._questions[conversation]
            return Unrecorded(t["ended"])
        if not self._reads(question, said):
            # No clear answer: the sentence goes its ordinary way, the question stands.
            if question.step in _NAME_STEPS and not question.hinted and self._maybe_name(said):
                question.hinted = True
                question.asked_at = self._clock()
                return Unrecorded(t["say_name"])
            return None
        came_between = bool(question.other) and question.other != text
        question.other = ""
        if came_between and _yes_or_no(said) is not None:
            question.asked_at = self._clock()
            return Unrecorded(f"{t['interrupted']} {self._ask(question, t)}")
        # Taken out before the first await: an answer counts once.
        del self._questions[conversation]
        return Unrecorded(await self._take(question, said, conversation, t))

    # -- the questions -----------------------------------------------------------------------------

    def _texts(self, language: str) -> Mapping[str, str]:
        return _TEXTS["de" if language.startswith("de") else "en"]

    def _ask(self, question: _Question, t: Mapping[str, str]) -> str:
        if question.step is _Step.NAME:
            name = self._config.identity.user_display_name
            return t["keep_name"].format(name=name) if name else t["name"]
        if question.step is _Step.NEW_NAME:
            return t["name"]
        if question.step is _Step.CONFIRM_NAME:
            question.before = self._config.identity.user_display_name
            return t["confirm_name"].format(name=question.name)
        return t[question.step.name.lower()]

    def _reads(self, question: _Question, said: str) -> bool:
        """Whether `said` answers `question`."""
        if not said:
            return False
        if _SKIP.fullmatch(said):
            return True
        step = question.step
        if step is _Step.NAME:
            answer = _yes_or_no(said)
            # "nein" without a name skips; with one it asks for another.
            if answer is not None:
                return answer is False or self._has_name()
            return bool(_name_in(said))
        if step is _Step.NEW_NAME:
            return bool(_name_in(said))
        if step is _Step.CONFIRM_NAME:
            return _yes_or_no(said) is not None or bool(self._correction(said))
        if step is _Step.VOICE:
            if _FEMALE.fullmatch(said) or _MALE.fullmatch(said):
                return True
            return _yes_or_no(said) is False
        return _yes_or_no(said) is not None

    def _maybe_name(self, said: str) -> bool:
        """Whether `said` may be a name and no other path would take it."""
        match = _MAYBE_NAME.fullmatch(said)
        word = match["name"] if match else said
        return bool(_single_name(word)) and not self._claimed(said)

    def _correction(self, said: str) -> str:
        """Another name instead of the one asked about: "ich heiße ...", "nein, ..."."""
        name = _name_in(said)
        first, _, rest = said.partition(" ")
        if name or first.lower() not in ("nein", "nee", "no") or not rest:
            return name
        return _name_in(rest) or ("" if self._claimed(rest) else _single_name(rest))

    async def _take(
        self, question: _Question, said: str, conversation: str, t: Mapping[str, str]
    ) -> str:
        """Carry out the answer and ask what comes next."""
        step = question.step
        skipped = bool(_SKIP.fullmatch(said))
        answer = None if skipped else _yes_or_no(said)
        reply = ""
        if step is _Step.NAME and answer is False and self._has_name():
            return self._next(conversation, _Step.NEW_NAME, t)
        if step in (_Step.NAME, _Step.NEW_NAME) and not skipped and answer is None:
            return self._next(conversation, _Step.CONFIRM_NAME, t, name=_name_in(said))
        if step is _Step.CONFIRM_NAME and not skipped:
            corrected = self._correction(said)
            if corrected:
                return self._next(conversation, _Step.CONFIRM_NAME, t, name=corrected)
            if not answer:
                return self._next(conversation, _Step.NEW_NAME, t)
            done = t["name_set"].format(name=question.name)
            if self._config.identity.user_display_name not in (question.before, question.name):
                reply = t["changed"]
            else:
                reply = await self._write("identity.user_display_name", question.name, done, t)
        if step is _Step.PRIVACY and answer is not None:
            if not answer:
                reply = t["privacy_kept"]
            elif self._level() in (PrivacyMode.PRIVATE, PrivacyMode.OFFLINE):
                reply = t["privacy_already"]
            else:
                reply = t["privacy_on"] if await self._tighten() else t["not_saved"]
        if step is _Step.LEARN and answer is not None:
            # Only a no writes: a yes keeps what is on, and nothing is switched on by talking.
            on = self._config.memory.capture_enabled
            if answer:
                reply = t["learn_kept"] if on else t["changed"]
            elif on:
                reply = await self._write("memory.capture_enabled", False, t["learn_off"], t)
            else:
                reply = t["learn_off"]
        if step is _Step.VOICE and not skipped and answer is None:
            voice = self._voice(female=bool(_FEMALE.fullmatch(said)))
            if voice:
                reply = await self._write("voice.tts.voice", voice, t["voice_set"], t)
        following = self._following(step)
        if following is None:
            log.info("spoken_setup.finished")
            return f"{reply} {t['done']}".strip()
        return f"{reply} {self._next(conversation, following, t)}".strip()

    def _next(self, conversation: str, step: _Step, t: Mapping[str, str], *, name: str = "") -> str:
        question = _Question(step, self._clock(), name=name)
        self._questions[conversation] = question
        return self._ask(question, t)

    def _following(self, step: _Step) -> _Step | None:
        """The next question that makes sense now."""
        level = self._level()
        if step in (_Step.NAME, _Step.NEW_NAME, _Step.CONFIRM_NAME):
            if level not in (PrivacyMode.PRIVATE, PrivacyMode.OFFLINE):
                return _Step.PRIVACY
            step = _Step.PRIVACY
        if step is _Step.PRIVACY:
            # Talking can only switch learning off, so it is asked only while it is on.
            if self._config.memory.capture_enabled and self._remembers():
                return _Step.LEARN
            step = _Step.LEARN
        if step is _Step.LEARN and self._voice(female=True) and self._voice(female=False):
            return _Step.VOICE
        return None

    def _has_name(self) -> bool:
        return bool(self._config.identity.user_display_name)

    def _voice(self, *, female: bool) -> str:
        """An installed voice of that kind (Supertonic names them F1.. and M1..), or ""."""
        kind, preferred = ("F", "F3") if female else ("M", "M3")
        found = sorted(v for v in self._voices() if re.fullmatch(rf"{kind}\d", v))
        if preferred in found:
            return preferred
        return found[0] if found else ""

    async def _write(self, path: str, value: Any, done: str, t: Mapping[str, str]) -> str:
        """Write one setting and say what came of it."""
        try:
            result = await self._apply({path: value})
        except PermissionError:
            return t["needs_pin"]
        except Exception as exc:  # noqa: BLE001 - an unreadable settings file must not end it
            log.warning("spoken_setup.not_saved", path=path, error=type(exc).__name__)
            return t["not_saved"]
        if result.get("errors"):
            log.warning("spoken_setup.not_saved", path=path)
            return t["not_saved"]
        return done
