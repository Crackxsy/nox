"""Text as it is said: written-out numbers, dates, times, units and abbreviations (German first).

Two tables, because the rule is "when in doubt, leave it": what is written out, one case per
rule, and what must stay exactly as it was. Then two properties over many combinations: a full
stop that ends a sentence is never removed, and the rewritten text has as many sentences as the
original - no sentence end lost, no pause added in the middle of one.
"""

from __future__ import annotations

import time

import pytest

from nox.voice.tts.normalize import german_cardinal, german_ordinal, normalize_for_speech
from nox.voice.tts.sentences import split_sentences


@pytest.mark.parametrize(
    ("number", "words"),
    [
        (0, "null"),
        (1, "eins"),
        (7, "sieben"),
        (11, "elf"),
        (16, "sechzehn"),
        (17, "siebzehn"),
        (21, "einundzwanzig"),
        (30, "dreißig"),
        (99, "neunundneunzig"),
        (100, "einhundert"),
        (101, "einhunderteins"),
        (999, "neunhundertneunundneunzig"),
        (1000, "eintausend"),
        (1500, "eintausendfünfhundert"),
        (2026, "zweitausendsechsundzwanzig"),
        (21000, "einundzwanzigtausend"),
        (100000, "einhunderttausend"),
        (1000000, "eine Million"),
        (2500000, "zwei Millionen fünfhunderttausend"),
        (-4, "minus vier"),
    ],
)
def test_cardinal_numbers(number: int, words: str) -> None:
    assert german_cardinal(number) == words


def test_one_is_ein_in_front_of_a_noun() -> None:
    assert german_cardinal(1, ein=True) == "ein"
    assert german_cardinal(101, ein=True) == "einhundertein"
    assert german_cardinal(21, ein=True) == "einundzwanzig"


@pytest.mark.parametrize(
    ("number", "nominative", "dative"),
    [
        (1, "erste", "ersten"),
        (2, "zweite", "zweiten"),
        (3, "dritte", "dritten"),
        (7, "siebte", "siebten"),
        (8, "achte", "achten"),
        (9, "neunte", "neunten"),
        (12, "zwölfte", "zwölften"),
        (19, "neunzehnte", "neunzehnten"),
        (20, "zwanzigste", "zwanzigsten"),
        (22, "zweiundzwanzigste", "zweiundzwanzigsten"),
        (31, "einunddreißigste", "einunddreißigsten"),
    ],
)
def test_ordinal_numbers(number: int, nominative: str, dative: str) -> None:
    assert german_ordinal(number) == nominative
    assert german_ordinal(number, dative=True) == dative


# ---- written out ------------------------------------------------------------------------------

WRITTEN_OUT = [
    # dates
    (
        "Heute ist der 22.11.2026.",
        "Heute ist der zweiundzwanzigste November zweitausendsechsundzwanzig.",
    ),
    ("Am 22.11. um neun.", "Am zweiundzwanzigsten November um neun."),
    ("Bis zum 1.1.2030 gilt es.", "Bis zum ersten Januar zweitausenddreißig gilt es."),
    ("Es war der 3. Oktober 1989.", "Es war der dritte Oktober neunzehnhundertneunundachtzig."),
    ("Wir treffen uns am 9. Mai.", "Wir treffen uns am neunten Mai."),
    ("Ab dem 15. März.", "Ab dem fünfzehnten März."),
    ("Den 4. Juli feiern wir.", "Den vierten Juli feiern wir."),
    ("Am 3.5. um zehn.", "Am dritten Mai um zehn."),
    # a date without a year that also ends the sentence: the stop stays
    (
        "Wir sehen uns am 24.12. Dann feiern wir.",
        "Wir sehen uns am vierundzwanzigsten Dezember. Dann feiern wir.",
    ),
    ("Wir sehen uns am 24.12.", "Wir sehen uns am vierundzwanzigsten Dezember."),
    # ordinals whose ending is certain
    ("Der 3. Versuch klappt.", "Der dritte Versuch klappt."),
    ("Gut. Der 2. Teil folgt.", "Gut. Der zweite Teil folgt."),
    ("Am 4. komme ich.", "Am vierten komme ich."),
    ("Das ist im 21. Jahrhundert so.", "Das ist im einundzwanzigsten Jahrhundert so."),
    ("Beim 2. Mal ging es.", "Beim zweiten Mal ging es."),
    ("Das ist das 3. Mal.", "Das ist das dritte Mal."),
    ("Ich komme am 4. Dann gehe ich.", "Ich komme am vierten. Dann gehe ich."),
    ("Ich komme am 4.", "Ich komme am vierten."),
    # times, with "Uhr" or a word that makes them one
    ("Um 14:30 Uhr geht es los.", "Um vierzehn Uhr dreißig geht es los."),
    ("Um 9:05 ist es soweit.", "Um neun Uhr fünf ist es soweit."),
    ("Um 18:00 Uhr.", "Um achtzehn Uhr."),
    ("Beginn 1:00 Uhr.", "Beginn ein Uhr."),
    # money
    ("Das kostet 1.500 Euro.", "Das kostet eintausendfünfhundert Euro."),
    ("Das kostet 3,50 €.", "Das kostet drei Euro fünfzig."),
    ("Nur 1 Euro.", "Nur ein Euro."),
    ("Es sind 20$ pro Monat.", "Es sind zwanzig Dollar pro Monat."),
    ("Ein Konto mit -3,50 €.", "Ein Konto mit minus drei Euro fünfzig."),
    ("Es waren 2000 Euro.", "Es waren zweitausend Euro."),
    # units, also with a decimal comma and a sign
    ("Es sind 3,5 km bis dorthin.", "Es sind drei Komma fünf Kilometer bis dorthin."),
    ("Draußen sind -2,5 °C.", "Draußen sind minus zwei Komma fünf Grad Celsius."),
    ("Nimm 1,5 kg Mehl.", "Nimm eins Komma fünf Kilogramm Mehl."),
    ("Es sind −3 °C.", "Es sind minus drei Grad Celsius."),
    ("Es sind 4 °C draußen.", "Es sind vier Grad Celsius draußen."),
    ("Zu 50 % fertig.", "Zu fünfzig Prozent fertig."),
    ("Mit 5 km/h.", "Mit fünf Kilometer pro Stunde."),
    ("Er wiegt 80 kg.", "Er wiegt achtzig Kilogramm."),
    ("Genau 1 km.", "Genau ein Kilometer."),
    ("Es hat 16 GB Speicher.", "Es hat sechzehn Gigabyte Speicher."),
    # decimals and plain numbers, the minus spoken
    ("Pi ist 3,14.", "Pi ist drei Komma eins vier."),
    ("Es sind 0,5 Liter.", "Es sind null Komma fünf Liter."),
    ("Es sind -5 draußen.", "Es sind minus fünf draußen."),
    ("Das sind -5.", "Das sind minus fünf."),
    ("Es sind 5 Minuten.", "Es sind fünf Minuten."),
    ("Windows 11 läuft.", "Windows elf läuft."),
    # abbreviations
    ("Das ist z. B. ein Test.", "Das ist zum Beispiel ein Test."),
    ("Das ist z.B. ein Test.", "Das ist zum Beispiel ein Test."),
    ("Das heißt d. h. es geht.", "Das heißt das heißt es geht."),
    ("Dr. Meier kommt ca. 5 Minuten später.", "Doktor Meier kommt circa fünf Minuten später."),
    ("Prof. Lang und Hr. Kurz.", "Professor Lang und Hr. Kurz."),
    ("Äpfel, Birnen usw. sind gut.", "Äpfel, Birnen und so weiter sind gut."),
    ("Äpfel, Birnen usw. Dann Nüsse.", "Äpfel, Birnen und so weiter. Dann Nüsse."),
    ("Siehe Nr. 5.", "Siehe Nummer fünf."),
    ("Rund 3 Mio. Menschen.", "Rund drei Millionen Menschen."),
    ("Es sind ca.", "Es sind circa."),
    # symbols
    ("Tee & Kaffee", "Tee und Kaffee"),
]


@pytest.mark.parametrize(("text", "said"), WRITTEN_OUT)
def test_german_text_is_written_out(text: str, said: str) -> None:
    assert normalize_for_speech(text, "de") == said


# ---- left exactly as it was -------------------------------------------------------------------

UNCHANGED = [
    "Hallo, ich bin Nox.",
    "",
    # telephone and account numbers, codes
    "Ruf 0170 1234567 an.",
    "Ruf +49 170 1234567 an.",
    "Ruf 030 123 45 an.",  # the last short group is protected only by the one before it
    "Konto 12 345 67",
    "IBAN DE89 3704 0044 0532 0130 00",
    "Rufnummer 0815 bitte.",
    "Das sind 12345678901 Stück.",
    "Postleitzahl 12345 bitte.",
    "Ticket #42 ist offen.",
    "H2O und mp3 und A4.",
    # ratios, scores, ranges, versions, addresses
    "Das Format ist 16:9.",
    "Es steht 2:1.",
    "Das Verhältnis 10:15 passt.",
    "Warte 5-10 Minuten.",
    "Warte 5 - 10 Minuten.",
    "Zwischen 10 -15 Grad.",
    "Ein 3x4 Raum.",
    "Die Version 2026-11-22 bleibt.",
    "Version 1.2.3 ist neu.",
    "Die IP ist 192.168.0.1 heute.",
    "Abschnitt 2.3. erklärt das.",
    "Im Test 3.5. war es.",
    # percent glued to a word, a year as a plain number
    "Das ist 100%ig sicher.",
    "Er ist 1999 geboren.",
    "Das war 2026 so.",
    # an ordinal, a list marker or a sentence end: not certain enough
    "Er ist der 3. in der Liste.",
    "Er ist der 3.",
    "Die 3. Runde beginnt.",
    "Wir sehen die 2. Folge.",
    "Der Bus kommt am 24.12. Heiligabend ist schön.",
    "1. Äpfel\n2. Birnen",
    # not abbreviations
    "Andr. und Lkw. bleiben",
]


@pytest.mark.parametrize("text", UNCHANGED)
def test_what_is_not_certain_stays_as_it_was(text: str) -> None:
    assert normalize_for_speech(text, "de") == text


# ---- a sentence end is never removed ----------------------------------------------------------

#: Texts that end in something the rules may rewrite.
ENDINGS = [
    "Es sind ca",
    "Wir sehen uns am 24.12",
    "Das kostet 3 Mio",
    "Das geht und so weiter usw",
    "Es ist um 18:00",
    "Es sind 5 km",
    "Es sind 100 %",
    "Er kommt am 4",
    "Das ist im Jahr 2026",
    "Siehe Nr. 5",
    "Der 3",
    "Pi ist 3,14",
    "Draußen sind -2,5 °C",
    "Es sind -5",
    "Es kostet 3,50 €",
    "Ruf 0170 1234567",
    "Es steht 2:1",
]


@pytest.mark.parametrize("mark", [".", "?", "!"])
@pytest.mark.parametrize("text", ENDINGS)
def test_the_mark_that_ends_the_text_is_still_there(text: str, mark: str) -> None:
    assert normalize_for_speech(text + mark, "de").endswith(mark)


@pytest.mark.parametrize("follower", [" Dann gehen wir.", " Er kommt gleich."])
@pytest.mark.parametrize("mark", [".", "?", "!"])
@pytest.mark.parametrize("text", ENDINGS)
def test_the_rewritten_text_has_as_many_sentences_as_the_original(
    text: str, mark: str, follower: str
) -> None:
    original = text + mark + follower

    said = normalize_for_speech(original, "de")

    assert len(split_sentences(said, min_chars=0)) == len(split_sentences(original, min_chars=0))
    assert said.endswith(follower)


@pytest.mark.parametrize("text", [text for text, _ in WRITTEN_OUT])
def test_writing_out_never_changes_the_number_of_sentences(text: str) -> None:
    said = normalize_for_speech(text, "de")

    assert len(split_sentences(said, min_chars=0)) == len(split_sentences(text, min_chars=0))


# ---- the rest ---------------------------------------------------------------------------------


def test_a_second_pass_changes_nothing() -> None:
    text = "Am 9. Mai um 14:30 Uhr, z. B. 1.500 Euro, 4 °C, 50 %, ca. 3,5 kg, Dr. Meier usw."

    once = normalize_for_speech(text, "de")

    assert normalize_for_speech(once, "de") == once


def test_the_result_has_no_digits_left_where_the_rules_apply() -> None:
    said = normalize_for_speech("Am 22.11.2026 um 14:30 kostet es 1.500 Euro bei 4 °C.", "de")

    assert not any(c.isdigit() for c in said)


@pytest.mark.parametrize(
    ("text", "said"),
    [
        ("Pick one, e.g. this one.", "Pick one, for example this one."),
        ("Dr. Who is 50% done at 20 °C.", "Doctor Who is 50 percent done at 20 degrees Celsius."),
        ("Cats vs. dogs, etc. Then rain.", "Cats versus dogs, et cetera. Then rain."),
        ("Salt & pepper", "Salt and pepper"),
        ("It is 100%ig sure.", "It is 100%ig sure."),
    ],
)
def test_english_gets_abbreviations_and_symbols(text: str, said: str) -> None:
    assert normalize_for_speech(text, "en") == said


def test_another_language_is_left_alone() -> None:
    assert normalize_for_speech("Le 9. mai, 5 km, z. B.", "fr") == "Le 9. mai, 5 km, z. B."


def test_the_language_may_carry_a_region() -> None:
    assert normalize_for_speech("5 Minuten", "de-DE") == "fünf Minuten"


@pytest.mark.parametrize(
    "text",
    [
        "." * 100_000,
        "1." * 50_000,
        "1 " * 50_000,
        "-" * 100_000 + "5",
        "5" * 100_000,
        "1.000" * 20_000,
        "am " * 33_000,
        "am 1." * 20_000,
        "z. B." * 20_000,
        "12:34 " * 16_000,
        " " * 100_000 + "5 km",
    ],
    ids=[
        "dots",
        "numbered-dots",
        "digit-groups",
        "dashes",
        "one-long-number",
        "thousands",
        "cues",
        "ordinals",
        "abbreviations",
        "times",
        "spaces",
    ],
)
def test_a_hundred_thousand_awkward_characters_are_normalised_quickly(text: str) -> None:
    """No pattern may backtrack its way through a long input: a generous ceiling, which a
    quadratic pattern misses by minutes."""
    started = time.perf_counter()

    normalize_for_speech(text, "de")
    normalize_for_speech(text, "en")

    assert time.perf_counter() - started < 10.0
