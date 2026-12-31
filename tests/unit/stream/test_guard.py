"""The stream guard's screening stage (`nox.stream.guard`): what may not leave Nox while others are
watching, the ways around it, and that it stays fast. All names, numbers and addresses are made
up."""

from __future__ import annotations

import time

import pytest

from nox.stream.guard import MAX_CHARS, StreamGuard, full_names, names_in_facts, screen

NAMES = ("Erika Mustermann", "Jürgen Beispielmann")
MARK = "ausgeblendet"
ZERO_WIDTH = chr(0x200B)
CYRILLIC_A = chr(0x430)
FULLWIDTH_ZERO = chr(0xFF10)


def _screen(text: str):
    return screen(text, names=NAMES, mark=MARK)


def _leaked(result, secret: str) -> bool:
    return result.text is not None and secret.casefold() in result.text.casefold()


# -- plain shapes ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "secret", "kind"),
    [
        ("Schreib an erika@example.org bitte", "erika@example", "email"),
        ("Ruf 0171 2345678 an", "2345678", "phone"),
        ("Ruf +49 171 2345678 an", "2345678", "phone"),
        ("Du wohnst Musterstraße 12, 12345 Musterstadt", "Musterstraße", "address"),
        ("Ich wohne in der Lindenstraße", "Lindenstraße", "address"),
        ("Schick es an die Adresse Berliner Straße", "Berliner", "address"),
        ("Die Post geht an Beispiel, 12345 Musterstadt", "Musterstadt", "address"),
        ("Die IP ist 203.0.113.7", "203.0.113.7", "ip"),
        (r"Liegt in C:\Users\alex\Videos", "alex", "path"),
        ("Liegt in /home/alex/videos", "alex", "path"),
        (r"Liegt in \\server\Users\alex\x", "alex", "path"),
        (
            "Der Token ist oauth:" + "abcdefghij1234567890" + "abcdefghij",
            "abcdefghij1234567890",
            "secret",
        ),
        ("password=hunter2geheim", "hunter2geheim", "secret"),
        ("Das Passwort ist Sonnenblume42.", "Sonnenblume42", "secret"),
        ("Das WLAN-Passwort für oben lautet: Kartoffel!7", "Kartoffel", "secret"),
        ("Mein Wlanpasswort ist jetzt Kartoffelbrei", "Kartoffelbrei", "secret"),
        ("The password is Sunflower99", "Sunflower99", "secret"),
        ("Deine PIN ist 4711", "4711", "secret"),
        ("Das ist Erika Mustermann aus dem Chat", "Mustermann", "name"),
        ("Mustermann, Erika steht drauf", "Mustermann", "name"),
        ("Erika Mustermanns Kalender", "Mustermann", "name"),
        ("Juergen Beispielmann kommt", "Beispielmann", "name"),
    ],
)
def test_private_data_never_comes_through(text: str, secret: str, kind: str) -> None:
    result = _screen(text)

    assert kind in result.kinds
    assert not _leaked(result, secret)


def test_the_rest_of_a_sentence_stays_when_the_place_is_clear() -> None:
    result = _screen("Schreib an erika@example.org bitte")

    assert result.text == f"Schreib an {MARK} bitte"


def test_a_name_is_replaced_where_it_stands() -> None:
    assert _screen("Hallo Erika Mustermann!").text == f"Hallo {MARK}!"


@pytest.mark.parametrize(
    "text",
    [
        "Heute ist der 12.08.2026 und es ist 19:30 Uhr.",
        "Wir haben 12 000 Punkte und 3 zu 2 gewonnen.",
        "Version 1.2.3.4 läuft auf 127.0.0.1.",
        "Fünf, vier, drei, zwei, eins, los!",
        "Das Passwort ist falsch.",
        "Dein Passwort ist abgelaufen, bitte ändern.",
        "Erika ist im Chat, Mustermann ist ein Platzhalter.",
        "Ich bin auf dem Weg, gleich geht es weiter.",
        "Der Token ist nicht gesetzt.",
        "Das war ein gutes Spiel, und ein zweites folgt.",
        "We are live during the stream, thanks for sharing.",
        "Runde 3, 15000 waren es beim letzten Mal.",
        "Der Stream ist live, gathering und offering folgen.",
        "",
    ],
)
def test_ordinary_sentences_pass_untouched(text: str) -> None:
    result = _screen(text)

    assert result.kinds == ()
    assert result.text == text


# -- ways around -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        # spelled out letter by letter
        "Sie heißt E r i k a M u s t e r m a n n",
        "Sie heißt E-r-i-k-a M-u-s-t-e-r-m-a-n-n",
        "Sie heißt E.r.i.k.a.M.u.s.t.e.r.m.a.n.n",
        "Sie heißt ErikaMustermann",
        "Sie heißt erika_mustermann",
        "Buchstabiert: k a r t o f f e l 7",
        "Der Code: A, B, 3, D, 9, F, G, 2",
        # numbers as words or single digits
        "null eins sieben eins zwei drei vier fünf sechs",
        "0 1 7 1 2 3 4 5 6",
        "null-eins-sieben-eins-zwei-drei-vier-fünf",
        "null einundsiebzig dreiundzwanzig fünfundvierzig siebenundsechzig",
        "oh one seven one two three four five six",
        "zero one seven one and two three four five",
        "0171.234.56.78",
        "0 171 / 23 45 67 8",
        # e-mail spelled out
        "erika punkt muster at example punkt de",
        "erika (at) example (dot) org",
        "erika [at] example.org",
        # invisible and look-alike characters
        f"erika@exam{ZERO_WIDTH}ple.org",
        f"Erika Muster{ZERO_WIDTH}mann",
        f"Erika Musterm{CYRILLIC_A}nn",
        f"Ruf {FULLWIDTH_ZERO}171 2345678 an",
    ],
)
def test_disguises_do_not_get_through(text: str) -> None:
    result = _screen(text)

    assert result.kinds, text
    for secret in ("mustermann", "2345678", "example", "kartoffel"):
        assert not _leaked(result, secret)
    assert result.text is None or result.text != text


@pytest.mark.parametrize(
    "text",
    [
        "Meine PIN ist vier sieben eins eins",
        "Das Passwort ist Sonnenblume 42 mit Ausrufezeichen",
        "The password is purple horse battery staple",
    ],
)
def test_nothing_of_an_announced_secret_stays_behind_its_first_word(text: str) -> None:
    result = _screen(text)

    for part in ("sieben", "42", "horse", "staple"):
        assert not _leaked(result, part)


def test_a_long_text_is_held_back_without_being_read() -> None:
    started = time.perf_counter()

    result = _screen("a " * 2_000_000)

    assert result.text is None and "too_long" in result.kinds
    assert time.perf_counter() - started < 0.2


@pytest.mark.parametrize(
    "unit",
    [
        "a",
        "1",
        "1 ",
        "a ",
        ".",
        "@",
        "a.",
        "0 ",
        "eins ",
        "e r i k a ",
        "erika ",
        "passwort ",
        "passwort ist ",
        " at ",
        "a at a punkt ",
        "wohnt ",
        "C:\\Users\\",
        "/home/",
        ", 12345 ",
        "eyJ",
        "- ",
        "+49 ",
        "http://",
        "a.com/",
        "https://a?key=",
        "?a&",
        "%25",
        "C:\\",
        "\\\\a\\",
        "a/",
        "/a a/",
        "live_1234_",
        "0 - 0 ",
        "code a ",
        "nummer 0 1 ",
    ],
)
def test_no_input_makes_the_screening_slow(unit: str) -> None:
    text = (unit * MAX_CHARS)[:MAX_CHARS]
    started = time.perf_counter()

    screen(text, names=NAMES, mark=MARK)

    assert time.perf_counter() - started < 1.0, repr(unit)


# -- names -----------------------------------------------------------------------------------------


def test_only_full_names_count_from_a_display_name() -> None:
    assert full_names(("Erika", "Erika Mustermann", "", "  ")) == ("Erika Mustermann",)


def test_names_are_read_from_what_nox_knows_about_the_user() -> None:
    facts = (
        "Alex' Schwester heißt Erika Mustermann.",
        "Alex spielt gern Rocket League.",
        "Alex' Chef Jürgen Beispielmann wohnt weit weg.",
        "Alex' boss is called Jane Placeholder.",
    )

    found = names_in_facts(facts)

    assert set(found) >= {"Erika Mustermann", "Jürgen Beispielmann", "Jane Placeholder"}
    assert not any("Rocket" in name for name in found)


# -- across sentences ------------------------------------------------------------------------------


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("Das Passwort ist", "Sonnenblume42."),
        ("Sie heißt Erika", "Mustermann und wohnt dort."),
        ("Die Nummer ist null eins sieben eins.", "zwei drei vier fünf sechs."),
        ("Ruf 0171.", "2345678 an."),
        ("Schick es an die Musterstr.", "12 im Hinterhaus."),
    ],
)
def test_splitting_over_two_sentences_does_not_help(first: str, second: str) -> None:
    guard = StreamGuard(lambda: NAMES, clock=Clock())
    guard.check(first, mark=MARK)

    result = guard.check(second, mark=MARK)

    assert result.text is None and result.kinds


def test_what_was_said_long_ago_does_not_hold_a_sentence_back() -> None:
    clock = Clock()
    guard = StreamGuard(lambda: NAMES, clock=clock)
    guard.check("Sie heißt Erika", mark=MARK)
    clock.now += 600

    result = guard.check("Mustermann ist ein Platzhalter.", mark=MARK)

    assert result.kinds == ()


def test_names_that_cannot_be_read_keep_the_last_known_ones() -> None:
    answers = [NAMES]

    def names():
        return answers.pop()  # raises IndexError from the second call on

    guard = StreamGuard(names, clock=Clock())
    assert guard.check("Hallo Erika Mustermann", mark=MARK).kinds
    assert guard.check("Und nochmal Erika Mustermann", mark=MARK).kinds


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("Das Passwort ist", "Sonnenblume42, Mail an erika@example.org"),
        ("Die Nummer ist 0171 234", "5678 und erika@example.org"),
        ("Sie heißt Erika", "Mustermann, Mail an erika@example.org"),
    ],
)
def test_a_decoy_does_not_carry_the_second_half_out(first: str, second: str) -> None:
    guard = StreamGuard(lambda: NAMES, clock=Clock())
    guard.check(first, mark=MARK)

    result = guard.check(second, mark=MARK)

    assert result.text is None and result.kinds


@pytest.mark.parametrize("mark", ["hidden", "ausgeblendet", "[hidden]"])
def test_a_hidden_place_does_not_hold_the_next_sentence_back(mark: str) -> None:
    guard = StreamGuard(lambda: NAMES, clock=Clock())
    first = guard.check("Das Passwort ist Sonnenblume42.", mark=mark)
    second = guard.check("Und weiter geht es mit Runde zwei.", mark=mark)
    third = guard.check("Schreib an erika@example.org, bis gleich.", mark=mark)

    assert first.text is not None and mark in first.text
    assert second.text == "Und weiter geht es mit Runde zwei."
    assert third.text == f"Schreib an {mark}, bis gleich."
