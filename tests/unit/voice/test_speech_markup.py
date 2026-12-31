"""Markup, links, code and emojis are not read out (BEF-sprache-V053)."""

from __future__ import annotations

import time

import pytest

from nox.voice.base import TtsRequest
from nox.voice.tts.normalize import normalize_for_speech, strip_markup
from tests.unit.fakes import make_orchestrator
from tests.unit.voice.conftest import FakeAudioInput, FakeAudioOutput, FakeTts
from tests.unit.voice.test_pipeline import make_pipeline

CORPUS = [
    "**Wichtig:** Der *Zug* faehrt um acht.",
    "# Einkaufsliste",
    "- Milch",
    "* Brot",
    "+ Eier",
    "- [ ] Blumen giessen",
    "> Das steht in der Notiz.",
    "Der Befehl `dir` zeigt den Ordner.",
    "Mehr steht auf https://example.org/seite?x=1.",
    "Schau bei [der Wetterseite](https://example.org/wetter) nach.",
    "![ein Bild](bild.png)",
    "| Tag | Uhrzeit |",
    "|-----|:-------:|",
    "---",
    "~~alt~~ neu",
    "__fett__ und _kursiv_",
    "Super \U0001f600\U0001f44d\U0001f3fd ✅ fertig!",
    "**Ungepaart am Satzanfang.",
    "Ende der Liste.**",
    "Die Datei mein_langer_name liegt <https://example.org>.",
    "```python\nprint('hallo')\n```",
    "Von Berlin → Musterstadt.",
]

FORBIDDEN = set("*#`|[]<>~_→\U0001f600\U0001f44d\U0001f3fd✅")


@pytest.mark.parametrize("text", CORPUS)
def test_no_markup_is_spoken(text: str) -> None:
    spoken = normalize_for_speech(text, "de")
    assert not FORBIDDEN & set(spoken), spoken
    assert "http" not in spoken and "example.org" not in spoken
    assert "print(" not in spoken


def test_the_words_stay() -> None:
    assert normalize_for_speech("**Wichtig:** Der *Zug* faehrt.", "de") == (
        "Wichtig: Der Zug faehrt."
    )
    assert normalize_for_speech("Siehe [die Seite](https://example.org).", "de") == (
        "Siehe die Seite."
    )
    assert normalize_for_speech("Mehr auf www.example.org.", "de") == "Mehr auf ein Link."
    assert normalize_for_speech("More at https://example.org/a.", "en") == "More at a link."
    assert "Code" in normalize_for_speech("So:\n```\nx = 1\n```", "de")
    assert normalize_for_speech("- Milch\n- Brot", "de") == "Milch\nBrot"


@pytest.mark.parametrize(
    "text",
    [
        "Heute sind es -5 Grad.",
        "Das kostet 3 bis 4 Stunden, ungefähr.",
        "Er sagte: „Komm um 9“ (vielleicht später) – ok?",
        "C# ist eine Sprache.",
    ],
)
def test_ordinary_sentences_are_left_alone(text: str) -> None:
    assert strip_markup(text, "de") == text


@pytest.mark.parametrize(
    "text",
    [
        "[" * 100_000,
        "*a " * 33_000,
        "_a " * 33_000,
        "www." + "." * 100_000,
        "http://" * 14_000,
        "-" * 100_000 + "5",
        "|" + "- " * 50_000 + "x",
        "```" * 30_000,
        " " * 100_000 + "*",
        "x\n" + " " * 100_000 + "\n* y",
    ],
    ids=[
        "brackets",
        "stars",
        "underscores",
        "dots",
        "urls",
        "rule",
        "table",
        "fences",
        "spaces",
        "blank-lines",
    ],
)
def test_long_awkward_markup_is_handled_quickly(text: str) -> None:
    started = time.perf_counter()
    strip_markup(text, "de")
    assert time.perf_counter() - started < 10.0


def test_a_lone_star_between_numbers_is_said_as_a_word() -> None:
    assert strip_markup("Das ist 3 * 4.", "de") == "Das ist 3 mal 4."


async def test_a_sentence_of_nothing_but_markup_is_not_synthesised(
    audio_in: FakeAudioInput, audio_out: FakeAudioOutput
) -> None:
    tts = FakeTts()
    p, rec, _ = make_pipeline(audio_in, audio_out, tts=tts)
    await p.start()
    await p.say(TtsRequest(utterance_id="turn:1", text="\U0001f600 ---"))
    await p.stop()
    assert tts.requests == []
    assert "tts.finished" in rec.names()


async def test_a_code_block_streamed_line_by_line_is_announced_not_read() -> None:
    orch, _, router, speaker, _ = make_orchestrator()
    router.text = (
        "So geht es. ```python\nfor x in range(3):\n    print(x)\n```\nDanach ist es fertig."
    )
    await orch.start()
    turn = await orch.handle_text("Zeig mir bitte eine Schleife")
    await orch.stop()

    said = " ".join(request.text for request in speaker.said)
    assert "print" not in said and "range" not in said and "```" not in said
    assert said.count("Code") == 1
    assert "So geht es." in said and "Danach ist es fertig." in said
    assert "print(x)" in turn.response  # the chat still shows it


@pytest.mark.parametrize(
    ("text", "language", "spoken"),
    [
        ("Nachts sind es < 5 Grad.", "de", "Nachts sind es kleiner als fünf Grad."),
        ("> 100 Euro kostet das.", "de", "größer als einhundert Euro kostet das."),
        ("Es gilt x >= 3 und y <= 4.", "de", "Es gilt x mindestens drei und y höchstens vier."),
        ("Rechne 2*3*4 aus.", "de", "Rechne zwei mal drei mal vier aus."),
        ("Das sind 2 ** 10 Byte.", "de", "Das sind zwei hoch zehn Byte."),
        ("It is < 5 and x >= 3.", "en", "It is less than 5 and x at least 3."),
        ("2*3*4", "en", "2 times 3 times 4"),
    ],
)
def test_comparisons_and_sums_keep_their_meaning(text: str, language: str, spoken: str) -> None:
    said = normalize_for_speech(text, language)
    if language == "de":  # which form the number takes is the normaliser's business
        assert said == normalize_for_speech(spoken, "de")
    else:
        assert said == spoken


@pytest.mark.parametrize(
    "text",
    ["Gib 10 **15 Minuten** dazu.", "Seite 5 *3 Zeilen* lang.", "Ab 8 **1 Stunde** frei."],
)
def test_emphasis_that_starts_with_a_number_is_no_sum(text: str) -> None:
    assert normalize_for_speech(text, "de") == normalize_for_speech(text.replace("*", ""), "de")
