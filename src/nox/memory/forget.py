""" "Vergiss, dass ...": forgetting by voice or chat, without a model in between.

The sentence is matched by rule, the matching entries are read back, and nothing is deleted until
the user says which: in the next sentence of that conversation, within a minute. What is deleted
stays forgotten (`MemoryService.delete`).
Vault notes are the user's own files and are not touched.
"""

from __future__ import annotations

import math
import re
import time
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

from nox.core.feedback import Unrecorded
from nox.data.repos import MemoryItemRow
from nox.memory.embeddings import fts_query, search_terms
from nox.memory.items import MemoryService, may_reach_a_model

__all__ = ["ForgetGate"]

#: How long the question "which of these?" stands.
ANSWER_WITHIN_S = 60.0
#: Most entries one question lists.
MAX_LISTED = 5
#: How many keyword matches are looked at.
_CANDIDATES = 100

_COMMAND = tuple(
    re.compile(pattern)
    for pattern in (
        r"vergiss (?:wieder )?dass (?P<what>.+)",
        r"vergiss (?:alles |das )?was (?:du|ich dir) (?:über|zu) (?P<what>.+?)"
        r" (?:weißt|gespeichert hast|gesagt habe)",
        r"vergiss alles (?:über|zu) (?P<what>.+)",
        r"(?:lösche?|streiche?) aus (?:deinem|dem) gedächtnis (?:dass )?(?P<what>.+)",
        r"forget that (?P<what>.+)",
        r"forget (?:everything|what you know) about (?P<what>.+)",
    )
)
_YES = re.compile(
    r"(?:ja|jawohl|yes|yeah|genau)"
    r"(?: (?:klar|gerne|genau|mach das|do that|(?:vergiss|lösche?) (?:es|das)))*"
)
_NO = re.compile(r"(?:nein|nee|no|abbrechen|cancel|lass (?:das|es)|vergiss es)(?: .*)?")
_ALL = re.compile(r"(?:ja )?(?:alle|alles|beide|all|both)(?: vergessen| löschen)?")
_NUMBER = re.compile(r"(?:ja )?(?:(?:nummer|number|die|den|das) )?(?P<n>\d|\w+)")
_NUMBER_WORDS = {
    "eins": 1,
    "zwei": 2,
    "drei": 3,
    "vier": 4,
    "fünf": 5,
    "erste": 1,
    "zweite": 2,
    "dritte": 3,
    "vierte": 4,
    "fünfte": 5,
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
}

_TEXTS = {
    "de": {
        "none": "Dazu habe ich nichts gespeichert. Notizen im Vault ändere ich dabei nicht.",
        "one": "Soll ich das vergessen: „{entry}“? Sag „Nox, ja“ oder „Nox, nein“.",
        "many": "Dazu habe ich {count} Einträge: {entries} "
        "Sag „Nox, Nummer 1“, „Nox, alle“ oder „Nox, nein“.",
        "which": "Welchen meinst du? Sag „Nox, Nummer 1“, „Nox, alle“ oder „Nox, nein“.",
        "done": "Vergessen.",
        "kept": "Gut, ich behalte es.",
        "withheld": "ein vertraulicher Eintrag",
        "on_air": "Während du live bist, lese und lösche ich keine Erinnerungen.",
        "remote": "Vergessen geht nur am Computer. Sag oder schreib es mir dort.",
    },
    "en": {
        "none": "I have nothing stored about that. Vault notes are not changed by this.",
        "one": "Shall I forget this: “{entry}”? Say “Nox, yes” or “Nox, no”.",
        "many": "I have {count} entries about that: {entries} "
        "Say “Nox, number 1”, “Nox, all” or “Nox, no”.",
        "which": "Which one? Say “Nox, number 1”, “Nox, all” or “Nox, no”.",
        "done": "Forgotten.",
        "kept": "Fine, I will keep it.",
        "withheld": "a confidential entry",
        "on_air": "I do not read or delete memories while you are live.",
        "remote": "Forgetting works only at the computer. Say or type it to me there.",
    },
}


class AuditSink(Protocol):
    def append(self, **line: Any) -> Any: ...


@dataclass(slots=True)
class _Question:
    ids: list[int]
    asked_at: float
    #: A "no" was heard: nothing can be deleted any more, only the reply to it is outstanding.
    declined: bool = False


def _plain(text: str) -> str:
    """Lower case, no punctuation, without the name and the "please"."""
    words = re.sub(r"[^\w\s]", " ", text.lower()).split()
    while words and words[0] in ("hey", "nox", "bitte", "please"):
        words = words[1:]
    return " ".join(w for w in words if w not in ("bitte", "please"))


def _fold(word: str) -> str:
    decomposed = unicodedata.normalize("NFKD", word.casefold())
    return "".join(c for c in decomposed if not unicodedata.combining(c))


def _subject(text: str) -> str:
    """What a "forget" sentence is about, empty when `text` is none."""
    plain = _plain(text)
    for pattern in _COMMAND:
        match = pattern.fullmatch(plain)
        if match is not None:
            what = match["what"]
            return what if search_terms(what) else ""
    return ""


def _picked(plain: str, ids: list[int]) -> list[int]:
    """The entries the answer `plain` says to delete; empty when it says none."""
    if _ALL.fullmatch(plain) or (len(ids) == 1 and _YES.fullmatch(plain)):
        return list(ids)
    number = _NUMBER.fullmatch(plain)
    if number is None:
        return []
    word = number["n"]
    if word.startswith(("erste", "zweite", "dritte", "vierte", "fünfte")):
        word = word.rstrip("nrs")
    index = int(word) if word.isdigit() else _NUMBER_WORDS.get(word, 0)
    return [ids[index - 1]] if 1 <= index <= len(ids) else []


class ForgetGate:
    def __init__(
        self,
        memory: MemoryService,
        *,
        clock: Callable[[], float] = time.monotonic,
        audit: AuditSink | None = None,
    ) -> None:
        self._memory = memory
        self._clock = clock
        self._audit = audit
        self._questions: dict[str, _Question] = {}

    def _open(self, conversation: str) -> _Question | None:
        question = self._questions.get(conversation)
        if question is not None and self._clock() - question.asked_at > ANSWER_WITHIN_S:
            del self._questions[conversation]
            return None
        return question

    def claims(self, text: str, conversation: str = "") -> bool:
        """A "forget" sentence, or an answer that would delete or choose in `conversation`."""
        if _subject(text):
            return True
        question = self._open(conversation)
        if question is None or question.declined:
            return False
        plain = _plain(text)
        return bool(_YES.fullmatch(plain) or _picked(plain, question.ids))

    def heard(self, text: str, conversation: str) -> None:
        """Every sentence of a conversation passes here, whoever answers it: the question stays
        open only for an answer to it."""
        question = self._open(conversation)
        if question is None:
            return
        if _NO.fullmatch(_plain(text)):
            question.declined = True
        elif not self.claims(text, conversation) or _subject(text):
            del self._questions[conversation]

    def handle_remote(self, text: str, language: str) -> str | None:
        """Away from the computer (a paired device, the phone, a caller that does not say) nothing
        is read out or deleted: a "forget" sentence is answered with where it works."""
        if not _subject(text):
            return None
        return Unrecorded(_TEXTS.get(language[:2], _TEXTS["en"])["remote"])

    async def handle(
        self, text: str, language: str, conversation: str, *, on_air: bool
    ) -> str | None:
        texts = _TEXTS.get(language[:2], _TEXTS["en"])
        # Taken before the first await: the question is answered at most once.
        question = self._open(conversation)
        self._questions.pop(conversation, None)
        subject = _subject(text)
        if subject:
            if on_air:
                return Unrecorded(texts["on_air"])
            return Unrecorded(self._ask(subject, conversation, texts))
        if question is None or on_air:
            return None
        plain = _plain(text)
        if _NO.fullmatch(plain):
            return Unrecorded(texts["kept"])
        if question.declined:
            return None
        picked = _picked(plain, question.ids)
        if picked:
            return await self._forget(picked, texts)
        if _YES.fullmatch(plain):  # several entries: a yes does not say which
            self._questions[conversation] = question
            return Unrecorded(texts["which"])
        return None

    def _ask(self, subject: str, conversation: str, texts: dict[str, str]) -> str:
        rows = self._matching(subject)
        if not rows:
            return texts["none"]
        shown = [r.text if may_reach_a_model(r.privacy_class) else texts["withheld"] for r in rows]
        self._questions[conversation] = _Question([r.id for r in rows], self._clock())
        if len(rows) == 1:
            return texts["one"].format(entry=shown[0])
        entries = " ".join(f"{n}) {entry}" for n, entry in enumerate(shown, 1))
        return texts["many"].format(count=len(rows), entries=entries)

    def _matching(self, subject: str) -> list[MemoryItemRow]:
        """Entries that carry most of the telling words of `subject`, best first."""
        terms = [_fold(term) for term in search_terms(subject)]
        needed = max(1, math.ceil(0.6 * len(terms)))
        scored: list[tuple[int, MemoryItemRow]] = []
        for row in self._memory.repo.search_fts(fts_query(subject), _CANDIDATES):
            words = [_fold(word) for word in re.findall(r"\w+", row.text)]
            score = sum(
                any(w == term or (len(term) >= 4 and w.startswith(term)) for w in words)
                for term in terms
            )
            if score >= needed:
                scored.append((score, row))
        scored.sort(key=lambda pair: pair[0], reverse=True)
        return [row for _, row in scored[:MAX_LISTED]]

    async def _forget(self, ids: list[int], texts: dict[str, str]) -> str:
        for item_id in ids:
            if await self._memory.delete(item_id, reason="forget") and self._audit is not None:
                self._audit.append(
                    actor="user",
                    tool="memory",
                    action="forget",
                    target=str(item_id),
                    decision="allow",
                    result="ok",
                )
        return Unrecorded(texts["done"])
