""" "In zehn Minuten nochmal": put off the reminder that just went off, without a model in between.

The callout is not part of any conversation, so a model would not know what "nochmal" means.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import datetime, timedelta

from nox.day.reminders import ReminderRepository, ReminderRow

__all__ = ["SnoozeGate"]

#: A reminder that went off longer ago than this is not what "again" means.
RECENT = timedelta(hours=1)
DEFAULT_MINUTES = 10
MAX_MINUTES = 24 * 60

_NUMBERS = {
    "ein": 1,
    "eine": 1,
    "einer": 1,
    "one": 1,
    "zwei": 2,
    "two": 2,
    "drei": 3,
    "three": 3,
    "vier": 4,
    "fünf": 5,
    "five": 5,
    "sechs": 6,
    "sieben": 7,
    "acht": 8,
    "neun": 9,
    "zehn": 10,
    "ten": 10,
    "elf": 11,
    "zwölf": 12,
    "fünfzehn": 15,
    "zwanzig": 20,
    "dreißig": 30,
    "dreissig": 30,
    "fünfundvierzig": 45,
}
_AMOUNT = "|".join(sorted(_NUMBERS, key=len, reverse=True))
_DURATION = (
    r"(?:(?P<half>einer halben stunde)|(?P<quarter>einer viertelstunde)"
    rf"|(?P<n>\d{{1,4}}|{_AMOUNT}) (?P<unit>minuten?|minutes?|stunden?|hours?))"
)
_AGAIN = r"(?:noch ?mal|wieder|erneut|again)"
_ASK = r"(?:(?:erinnere? mich|remind me) )?"
_TAIL = r"(?: daran)?(?: erinnern)?"
_PATTERNS = tuple(
    re.compile(pattern)
    for pattern in (
        rf"{_ASK}{_AGAIN} in {_DURATION}{_TAIL}",
        rf"{_ASK}in {_DURATION} {_AGAIN}{_TAIL}",
        rf"{_ASK}(?:später {_AGAIN}|{_AGAIN} später){_TAIL}",
        rf"(?:schlummern|snooze)(?: (?:für|for) {_DURATION})?",
    )
)

_REPLY = {
    "de": ("Gut, in {n} {unit} erinnere ich dich noch einmal", "Minute", "Minuten"),
    "en": ("Fine, I will remind you again in {n} {unit}", "minute", "minutes"),
}


def _minutes(text: str) -> int | None:
    """The delay a snooze sentence asks for; None when `text` is none."""
    words = re.sub(r"[^\w\s]", " ", text.lower()).split()
    while words and words[0] in ("hey", "nox"):
        words = words[1:]
    plain = " ".join(w for w in words if w not in ("bitte", "please"))
    for pattern in _PATTERNS:
        match = pattern.fullmatch(plain)
        if match is None:
            continue
        found = match.groupdict()
        if found.get("half"):
            return 30
        if found.get("quarter"):
            return 15
        amount = found.get("n")
        if amount is None:
            return DEFAULT_MINUTES
        value = int(amount) if amount.isdigit() else _NUMBERS[amount]
        if found["unit"].startswith(("stunde", "hour")):
            value *= 60
        return value if 1 <= value <= MAX_MINUTES else None
    return None


class SnoozeGate:
    def __init__(self, repo: ReminderRepository, *, clock: Callable[[], datetime]) -> None:
        self._repo = repo
        self._clock = clock

    def _last(self) -> ReminderRow | None:
        return self._repo.last_fired(self._clock() - RECENT)

    def claims(self, text: str) -> bool:
        return _minutes(text) is not None and self._last() is not None

    async def handle(
        self, text: str, language: str, conversation: str, *, on_air: bool
    ) -> str | None:
        minutes = _minutes(text)
        if minutes is None:
            return None
        row = self._last()
        if row is None or not self._repo.snooze(row.id, self._clock() + timedelta(minutes=minutes)):
            return None
        sentence, one, many = _REPLY.get(language[:2], _REPLY["en"])
        reply = sentence.format(n=minutes, unit=one if minutes == 1 else many)
        return f"{reply}." if on_air else f"{reply}: {row.text}"
