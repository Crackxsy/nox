"""Sentence splitting: the one place that decides where a sentence ends.

Used twice, so that both cut at the same places: by the orchestrator, which hands a streamed answer
to the voice worker one sentence at a time (`split_stream`: what is complete so far, and the rest),
and by the engines, which synthesise a request sentence by sentence (`split_sentences`). Every cut
is a pause and a falling voice, so a cut in the wrong place is heard: "am 9. Mai", "z. B.",
"Dr. Meier" or "ca. 5" must stay in one piece.

A full stop is a sentence end unless the word in front of it is an abbreviation, a single letter
(an initial), or a number that is an ordinal or a date ("am 9. Mai", "am 22.11. um fünf", a list
marker such as "1." or "Schritt 2."). Where the word after the stop is a typical sentence opener
("Dann", "Ich", ...), a date or an abbreviation that often ends a sentence ("usw.") does end it.
That word may not have arrived yet in a stream: then the sentence is held back until it has (and
flushed when the stream ends). `!`, `?` and an ellipsis always end a sentence; a closing quote or
bracket after the mark stays with the sentence; a line break always ends one.

The work is linear in the length of the text: at each mark only a short stretch before it and the
one word after it are looked at, so a long answer cannot stall the event loop.
"""

from __future__ import annotations

import re

_MONTHS = frozenset(
    {
        "januar",
        "jänner",
        "februar",
        "märz",
        "april",
        "mai",
        "juni",
        "juli",
        "august",
        "september",
        "oktober",
        "november",
        "dezember",
        "january",
        "february",
        "march",
        "june",
        "july",
        "october",
        "december",
    }
)
#: A number in front of one of these is a list or section number, not the end of a sentence.
_LIST_WORDS = frozenset(
    {
        "schritt",
        "punkt",
        "kapitel",
        "abschnitt",
        "teil",
        "platz",
        "aufgabe",
        "frage",
        "option",
        "step",
        "point",
        "item",
        "chapter",
        "part",
        "question",
    }
)
_ABBREVIATIONS = frozenset(
    {
        "z.b",
        "z.t",
        "d.h",
        "u.a",
        "o.ä",
        "usw",
        "bzw",
        "bspw",
        "zzgl",
        "geb",
        "mio",
        "mrd",
        "ca",
        "dr",
        "prof",
        "nr",
        "hr",
        "fr",
        "evtl",
        "ggf",
        "vgl",
        "etc",
        "mr",
        "mrs",
        "ms",
        "vs",
        "e.g",
        "i.e",
        "st",
        "inkl",
        "min",
        "max",
        "sog",
    }
)
#: Abbreviations that are as often the last word of a sentence as not.
MAY_END_ABBREVIATIONS = frozenset({"usw", "etc", "u.a", "o.ä", "mio", "mrd", "e.g", "i.e"})
#: Words that open a sentence far more often than they continue one (written with a capital).
SENTENCE_STARTERS = frozenset(
    (
        "Dann Danach Aber Und Ich Er Sie Es Wir Du Ihr Der Die Das Dort Heute Morgen Also "
        "Außerdem Deshalb Trotzdem Dazu Dabei Jetzt Bitte Soll Kommst Wenn Weil Falls Magst Willst "
        "Then The It I We You And But So"
    ).split()
)
_ORDINAL = re.compile(r"\d{1,4}(?:\.\d{1,2})*")
_QUOTES = "\"'»«“”„‘’([{"
_WORD_EDGES = _QUOTES + ")]},;:.!?…"
#: Words in front of a number that make it an ordinal: "der 3. Versuch", "am 9. Mai".
_ORDINAL_CUES = frozenset(
    "der die das den dem des am im zum zur vom beim ein eine einen einem jeden jedem diesen".split()
)
#: Words that join two ordinals ("die 2. und 3. Zeile").
_JOINERS = frozenset({"und", "oder", "bis"})
_ENDS_IN_ORDINAL = re.compile(r"\d\.$")
#: A mark (or run of marks, matched from its first one) followed by closing quotes and brackets,
#: then white space or the end - or a line break.
_END = re.compile(r"(?<![.!?…])([.!?…]+)([\"'»«”“’)\]]*)(?=\s|$)|\n+")
_MARKS_THAT_ALWAYS_END = re.compile(r"[!?…]|\.{3}")
_TRAILING_PUNCT = re.compile(r"[.!?…]+$")
_NEXT_WORD = re.compile(r"\s*(\S{0,200})(\s?)")
_NON_SPACE = re.compile(r"\S")
#: How far back from a mark the two words in front of it are looked for.
_LOOKBACK = 200


def starts_sentence(word: str) -> bool:
    """Whether `word`, as written, is one that typically opens a sentence."""
    return word.strip(_WORD_EDGES) in SENTENCE_STARTERS


def _period_ends_sentence(
    buffer: str, start: int, stop: int, end: int, *, final: bool
) -> bool | None:
    """Does the full stop at `stop` (the mark ends at `end`) end the sentence that began at
    `start`? None: it depends on the word after it, which has not arrived yet (or not completely:
    "M" may become "Mai")."""
    window_start = max(start, stop - _LOOKBACK)
    tokens = buffer[window_start:stop].rsplit(None, 2)
    last = tokens[-1] if tokens else ""
    word = last.strip(_QUOTES)
    lowered = word.lower()
    may_end = lowered in MAY_END_ABBREVIATIONS
    if (lowered in _ABBREVIATIONS and not may_end) or (len(word) == 1 and word.isalpha()):
        return False
    ordinal = _ORDINAL.fullmatch(word) is not None
    if not ordinal and not may_end:
        return True
    cue = False
    if ordinal:
        word_start = buffer.rfind(last, window_start, stop)
        if _NON_SPACE.search(buffer, start, word_start) is None:
            return False  # "1." opening a list item
        before = tokens[-2].strip(_QUOTES + ":").lower() if len(tokens) > 1 else ""
        if before in _LIST_WORDS:
            return False  # "Schritt 1."
        cue = before in _ORDINAL_CUES or (
            # "die 2. und 3. Zeile": the second ordinal of a pair
            before in _JOINERS
            and len(tokens) > 2
            and _ENDS_IN_ORDINAL.search(tokens[0]) is not None
        )
    following = _NEXT_WORD.match(buffer, end)
    assert following is not None  # every part of the pattern may be empty
    nxt, complete = following.group(1), bool(following.group(2)) or final
    if not nxt or not complete:
        return None
    if may_end or cue:
        return starts_sentence(nxt)  # "... usw. Dann", "am 24.12. Dann" - else it goes on
    bare = nxt.strip(_WORD_EDGES)
    if bare.lower() in _MONTHS or bare[:1].islower() or bare[:1].isdigit():
        return False  # "bis 3. Mai.", "2. oder 3."
    return True


def split_stream(buffer: str, *, final: bool) -> tuple[list[str], str]:
    """The sentences in `buffer` that are complete, and the rest (not yet a sentence).

    With `final` the rest is a sentence too: the stream has ended. Feeding a text in pieces and
    keeping the rest gives the same sentences as splitting the whole text at once, because a
    sentence is only let go when what follows its end mark is known: a mark at the very end of the
    buffer may still grow ("3." into "3.5", "Ja." into "Ja...", a closing quote after it), and a
    number waits for the word after it.
    """
    sentences: list[str] = []
    start = 0
    for match in _END.finditer(buffer):
        if match.start() < start:
            continue
        if match.group(0).startswith("\n"):
            piece = buffer[start : match.start()].strip()
            if piece:
                sentences.append(piece)
            start = match.end()
            continue
        marks, end = match.group(1), match.end()
        if end == len(buffer) and not final:
            break  # the mark may not be complete yet
        if _MARKS_THAT_ALWAYS_END.search(marks):
            ends: bool | None = True
        else:
            ends = _period_ends_sentence(buffer, start, match.start(), end, final=final)
        if ends is None:
            if not final:
                break  # wait for the next word
            ends = True
        if ends:
            sentences.append(buffer[start:end].strip())
            start = end
    rest = buffer[start:]
    if final:
        if rest.strip():
            sentences.append(rest.strip())
        return sentences, ""
    return sentences, rest.lstrip()


def split_sentences(text: str, *, min_chars: int = 4) -> list[str]:
    """`text` as sentences (see `split_stream`), with very short fragments merged into their
    predecessor so a lone "Ok." does not become a chunk of its own with an audible gap after it."""
    pieces, _ = split_stream(text, final=True)
    merged: list[str] = []
    for piece in pieces:
        if merged and len(merged[-1]) < min_chars:
            merged[-1] = f"{merged[-1]} {piece}"
        else:
            merged.append(piece)
    if len(merged) > 1 and len(_TRAILING_PUNCT.sub("", merged[-1])) < min_chars:
        last = merged.pop()
        merged[-1] = f"{merged[-1]} {last}"
    return merged
