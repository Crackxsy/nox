"""Where a sentence ends - the one rule the orchestrator and the engines share.

Every cut is a pause and a falling voice, so "am 9. Mai", "z. B.", "Dr. Meier" and "ca. 5" must
stay in one piece, while a real sentence end must still be one. Streamed text is held to the same
rule: the sentences that come out of a text fed in pieces are the ones that come out of the text
whole.
"""

from __future__ import annotations

import time

import pytest

from nox.core.orchestrator import Orchestrator
from nox.voice.tts.sentences import split_sentences, split_stream


def whole(text: str) -> list[str]:
    return split_stream(text, final=True)[0]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # dates and ordinals
        (
            "Wir treffen uns am 9. Mai um fünf. Danach gehen wir.",
            ["Wir treffen uns am 9. Mai um fünf.", "Danach gehen wir."],
        ),
        ("Am 22.11. um fünf Uhr. Dann nicht.", ["Am 22.11. um fünf Uhr.", "Dann nicht."]),
        (
            "Es war der 3. Oktober 1989. Ein Freitag.",
            ["Es war der 3. Oktober 1989.", "Ein Freitag."],
        ),
        ("Das ist der 3. Versuch. Weiter.", ["Das ist der 3. Versuch.", "Weiter."]),
        (
            "Ich komme 9. Mai wieder. Dann gehe ich.",
            ["Ich komme 9. Mai wieder.", "Dann gehe ich."],
        ),
        # a number that does end a sentence
        ("Ich bin 25. Dann gehe ich.", ["Ich bin 25.", "Dann gehe ich."]),
        (
            "Es war im Jahr 2026. Danach kam das Ende.",
            ["Es war im Jahr 2026.", "Danach kam das Ende."],
        ),
        # abbreviations
        (
            "Das ist z. B. ein Test. Dr. Meier kommt ca. 5 Minuten später.",
            ["Das ist z. B. ein Test.", "Dr. Meier kommt ca. 5 Minuten später."],
        ),
        ("Also z.B. morgen. Prof. Lang auch.", ["Also z.B. morgen.", "Prof. Lang auch."]),
        (
            "Das gilt u. a. für Äpfel. Und für Birnen.",
            ["Das gilt u. a. für Äpfel.", "Und für Birnen."],
        ),
        # decimals and thousands
        ("Es kostet 3.5 Euro. Oder 1.500 Euro.", ["Es kostet 3.5 Euro.", "Oder 1.500 Euro."]),
        ("Es kostet 3,50 Euro. Teuer.", ["Es kostet 3,50 Euro.", "Teuer."]),
        # list markers
        (
            "Schritt 1. Öffne die Tür. Schritt 2. Geh hinaus.",
            ["Schritt 1. Öffne die Tür.", "Schritt 2. Geh hinaus."],
        ),
        ("1. Äpfel\n2. Birnen\n- Nüsse", ["1. Äpfel", "2. Birnen", "- Nüsse"]),
        # quotes and brackets stay with their sentence
        ('Er sagte: "Hallo." Dann ging er.', ['Er sagte: "Hallo."', "Dann ging er."]),
        ("Er fragte: »Wirklich?« Sie nickte.", ["Er fragte: »Wirklich?«", "Sie nickte."]),
        ("Das war gut (sehr gut.) Weiter.", ["Das war gut (sehr gut.)", "Weiter."]),
        # marks that always end a sentence
        ("Wirklich?! Ja... Na gut!", ["Wirklich?!", "Ja...", "Na gut!"]),
        ("Hallo! Ich bin Nox. Wie geht es dir?", ["Hallo!", "Ich bin Nox.", "Wie geht es dir?"]),
        # line breaks
        ("Erster Satz\n\nZweiter Satz  ", ["Erster Satz", "Zweiter Satz"]),
        # initials
        ("Ich traf J. Meier gestern. Er war nett.", ["Ich traf J. Meier gestern.", "Er war nett."]),
        # the month after the number carries the sentence's own full stop
        (
            "Wir sehen uns bis 3. Mai. Dann gehen wir.",
            ["Wir sehen uns bis 3. Mai.", "Dann gehen wir."],
        ),
        ("Das gilt seit 1. Juni! Wirklich.", ["Das gilt seit 1. Juni!", "Wirklich."]),
        # more abbreviations
        ("Rund 3 Mio. Menschen leben dort.", ["Rund 3 Mio. Menschen leben dort."]),
        ("Es kostet 2 Mrd. Euro.", ["Es kostet 2 Mrd. Euro."]),
        ("Nimm bspw. Äpfel dazu.", ["Nimm bspw. Äpfel dazu."]),
        ("Das kostet 5 Euro zzgl. Versand.", ["Das kostet 5 Euro zzgl. Versand."]),
        ("Frau Lang, geb. Kurz, kommt.", ["Frau Lang, geb. Kurz, kommt."]),
        # an abbreviation or a date that ends the sentence, told by the word after it
        ("Er hat 3 Mio. Dann ist er reich.", ["Er hat 3 Mio.", "Dann ist er reich."]),
        ("Äpfel, Birnen usw. Dann Nüsse.", ["Äpfel, Birnen usw.", "Dann Nüsse."]),
        ("Äpfel, Birnen usw. sind gut.", ["Äpfel, Birnen usw. sind gut."]),
        (
            "Wir sehen uns am 24.12. Dann feiern wir.",
            ["Wir sehen uns am 24.12.", "Dann feiern wir."],
        ),
        ("Ich komme am 4. Er bleibt hier.", ["Ich komme am 4.", "Er bleibt hier."]),
        ("Er kommt am 24.12. Heiligabend also.", ["Er kommt am 24.12. Heiligabend also."]),
        ("Nimm die 2. und 3. Zeile. Fertig.", ["Nimm die 2. und 3. Zeile.", "Fertig."]),
        ("", []),
        ("   \n ", []),
    ],
)
def test_sentences_end_where_a_sentence_ends(text: str, expected: list[str]) -> None:
    assert whole(text) == expected


def test_a_text_without_an_end_mark_is_one_sentence() -> None:
    assert whole("Ein Satz ohne Punkt") == ["Ein Satz ohne Punkt"]


# ---- streaming --------------------------------------------------------------------------------


def test_what_is_complete_comes_out_and_the_rest_stays() -> None:
    assert split_stream("Hallo. Wie geht", final=False) == (["Hallo."], "Wie geht")
    assert split_stream("Hallo. Wie geht", final=True) == (["Hallo.", "Wie geht"], "")
    assert split_stream("Hallo. ", final=False) == (["Hallo."], "")  # the white space decides it
    assert split_stream("Hallo.", final=False) == ([], "Hallo.")  # a mark at the end may grow


def test_a_number_with_a_full_stop_waits_for_the_next_word() -> None:
    """ "am 9." is a date or a sentence end: it is not said until the next word is known."""
    assert split_stream("Wir treffen uns am 9.", final=False) == ([], "Wir treffen uns am 9.")
    assert split_stream("Wir treffen uns am 9. ", final=False) == ([], "Wir treffen uns am 9. ")
    assert split_stream("Wir treffen uns am 9. Mai", final=False) == (
        [],
        "Wir treffen uns am 9. Mai",
    )
    assert split_stream("Ich bin 25. Dann", final=False) == (
        [],
        "Ich bin 25. Dann",
    )  # may be "Dann"
    assert split_stream("Ich bin 25. Dann ", final=False) == (["Ich bin 25."], "Dann ")


def test_when_the_stream_ends_the_held_back_text_is_said() -> None:
    assert split_stream("Wir treffen uns am 9.", final=True) == (["Wir treffen uns am 9."], "")


def test_a_decimal_that_is_still_arriving_is_not_cut() -> None:
    assert split_stream("Es kostet 3.", final=False) == ([], "Es kostet 3.")
    assert split_stream("Es kostet 3.5 Euro. ", final=False) == (["Es kostet 3.5 Euro."], "")


@pytest.mark.parametrize("size", [1, 2, 3, 5, 7, 13, 50])
@pytest.mark.parametrize(
    "text",
    [
        "Wir treffen uns am 9. Mai um fünf. Danach gehen wir. Dr. Meier kommt ca. 5 Min. später.",
        'Er sagte: "Hallo." Dann ging er. Es war der 3. Oktober 1989. Ich bin 25. Dann wirklich?!',
        "Schritt 1. Öffne die Tür. Es kostet 1.500 Euro, z. B. morgen. Ja... Na gut!\nNoch eine.",
    ],
)
def test_text_fed_in_pieces_gives_the_sentences_of_the_whole_text(text: str, size: int) -> None:
    sentences: list[str] = []
    buffer = ""
    for i in range(0, len(text), size):
        buffer += text[i : i + size]
        done, buffer = split_stream(buffer, final=False)
        sentences += done
    done, _ = split_stream(buffer, final=True)

    assert sentences + done == whole(text)


# ---- the engines and the orchestrator use the same rule ----------------------------------------


def test_the_engines_split_like_the_orchestrator_does() -> None:
    text = "Wir treffen uns am 9. Mai um fünf. Dr. Meier kommt ca. 5 Minuten später. Ja!"

    assert split_sentences(text, min_chars=0) == Orchestrator._split(text, final=True)[0]


def test_the_orchestrator_cuts_a_stream_where_a_sentence_ends() -> None:
    sentences, rest = Orchestrator._split("Am 9. Mai ist es so. Danach", final=False)

    assert sentences == ["Am 9. Mai ist es so."] and rest == "Danach"


def test_short_fragments_still_merge_for_the_engines() -> None:
    assert split_sentences("Ok. Dann machen wir das so. Ja.") == ["Ok. Dann machen wir das so. Ja."]


# ---- the work is linear: a long answer must not stall the event loop ---------------------------


class CountingStr(str):
    """A string that adds up how many characters were cut out of it by slicing."""

    sliced = 0

    def __getitem__(self, key: object) -> str:  # type: ignore[override]
        result = super().__getitem__(key)  # type: ignore[index]
        CountingStr.sliced += len(result)
        return result


def sliced_while_splitting(text: str) -> int:
    CountingStr.sliced = 0
    split_stream(CountingStr(text), final=True)
    return CountingStr.sliced


@pytest.mark.parametrize(
    "piece",
    [
        "Es kostet z. B. 3 Euro. ",  # many sentences
        "z. ",  # many full stops and not one sentence end: the sentence only grows
        "am 3. und ",  # numbers that wait for the next word
    ],
)
def test_the_characters_looked_at_grow_with_the_text_not_with_its_square(piece: str) -> None:
    """A count, not a clock: cutting the whole rest or the whole sentence so far at every mark
    would be tens of millions of characters here."""
    text = piece * (100_000 // len(piece))
    marks = text.count(".")

    assert sliced_while_splitting(text) <= 4 * len(text) + 250 * marks


@pytest.mark.parametrize(
    "text",
    [
        "." * 100_000 + "a",  # one long run of marks: the pattern must not retry from every dot
        "!?" * 50_000 + "a",
        "a" * 100_000,
        " " * 100_000 + "Ende.",
        "1. " * 33_000,
        "Ja. " * 25_000,
        ".)" * 50_000 + "x",
        '."' * 50_000 + "x",
    ],
    # Short names: the default id is the text itself, too long for the test name Windows keeps.
    ids=["dots", "marks", "letters", "spaces", "numbered", "yes", "brackets", "quotes"],
)
def test_a_hundred_thousand_awkward_characters_are_split_quickly(text: str) -> None:
    """A generous ceiling that any machine keeps: a pattern or a loop that is quadratic in the
    text would take minutes here, a linear one a fraction of a second."""
    started = time.perf_counter()

    split_stream(text, final=True)
    split_stream(text, final=False)

    assert time.perf_counter() - started < 5.0
