"""Recognise Nox's own words in a transcript - the text side of the echo protection.

The detector opens a segment for whatever sounds like speech, also while Nox talks: the stop phrase
and the kill phrase are recognised from those segments. Over loudspeakers some of them are Nox's own
voice, and its transcript must not be answered. This module remembers what was just said
(`SpokenLog`) and compares a transcript with it (`judge`). It is pure text work: whether an echo is
possible at all (headphones: it is not) is `nox.voice.echo`'s answer.

The comparison is deliberately cautious about what it throws away: at least `MIN_OWN_WORDS` words
have to be Nox's, in runs of two or more, and they have to make up `ECHO_SHARE` of the transcript.
A stop phrase that Nox did not say itself is never thrown away, however much echo surrounds it.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass
from difflib import SequenceMatcher
from enum import StrEnum

from nox.voice.barge_in import STOP_PHRASES
from nox.voice.stt.wake_word import normalize

#: Fewer of Nox's words than this in a transcript say nothing: "ja" or "zehn Minuten" are answers.
MIN_OWN_WORDS = 3
#: The share of a transcript that has to be Nox's own words for it to count as echo.
ECHO_SHARE = 0.75

Words = tuple[str, ...]


class Verdict(StrEnum):
    #: Not (mostly) Nox's own words: handle the transcript as usual.
    USER = "user"
    #: Nox heard itself.
    ECHO = "echo"
    #: Nox heard itself, and somebody said a stop phrase into it.
    STOP = "stop"


@dataclass(slots=True)
class _Sentence:
    #: The words as written and as spoken (numbers written out); an engine may transcribe either.
    written: Words
    spoken: Words
    ended_at: float | None = None


class SpokenLog:
    """The last sentences Nox played."""

    def __init__(self, keep: int = 8) -> None:
        self._sentences: deque[_Sentence] = deque(maxlen=keep)

    def started(self, written: str, spoken: str) -> _Sentence:
        sentence = _Sentence(tuple(normalize(written).split()), tuple(normalize(spoken).split()))
        self._sentences.append(sentence)
        return sentence

    def since(self, moment: float) -> tuple[Words, ...]:
        """The words of every sentence that was still playing at `moment` or later: one run of
        words per form (written, spoken), so a transcript may span two sentences."""
        heard = [s for s in self._sentences if s.ended_at is None or s.ended_at >= moment]
        if not heard:
            return ()
        written = tuple(word for s in heard for word in s.written)
        spoken = tuple(word for s in heard for word in s.spoken)
        return (written,) if written == spoken else (written, spoken)


def _own_words_in(heard: Sequence[str], own: Words) -> int:
    """How many words of `heard` appear in `own` in the same order, in runs of at least two."""
    matcher = SequenceMatcher(None, heard, own, autojunk=False)
    return sum(block.size for block in matcher.get_matching_blocks() if block.size >= 2)


def _contains(words: Sequence[str], phrase: Words) -> bool:
    size = len(phrase)
    return any(tuple(words[i : i + size]) == phrase for i in range(len(words) - size + 1))


def judge(text: str, own: tuple[Words, ...]) -> Verdict:
    """What a transcript is, given the words Nox played while it was recorded."""
    heard = normalize(text).split()
    if not heard or not own:
        return Verdict.USER
    matched = max(_own_words_in(heard, words) for words in own)
    if matched < MIN_OWN_WORDS:
        return Verdict.USER
    for phrase in STOP_PHRASES:
        if _contains(heard, phrase) and not any(_contains(words, phrase) for words in own):
            return Verdict.STOP
    return Verdict.ECHO if matched / len(heard) >= ECHO_SHARE else Verdict.USER
