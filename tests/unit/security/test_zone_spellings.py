"""A zone catches a title or folder however its umlauts arrive: composed, decomposed (NFD, as macOS
and some programs write them) or written out as ae, oe and ue."""

from __future__ import annotations

import unicodedata

import pytest

from nox.desktop.computer_use import zone_among
from nox.security.privacy import BUILTIN_ZONES, PrivacyService, configured_zones

SPELLINGS = (
    "Ueberweisung an Beispiel - Firefox",
    "Kontoauszuege 2030.pdf",
    "Kontoumsaetze - Beispielkonto",
    "Gespeicherte Passwoerter",
    "Meine Kennwoerter.txt - Editor",
    "Schluesselbundverwaltung",
    "UEBERWEISUNG",
    unicodedata.normalize("NFD", "SEPA-Überweisung ausfüllen"),
    unicodedata.normalize("NFD", "Kontoauszüge - Archiv"),
    unicodedata.normalize("NFD", "Gespeicherte Passwörter - Browser"),
    unicodedata.normalize("NFD", "ÜBERWEISUNG"),
)
HARMLESS = (
    "Aktuelle Neuigkeiten - Beispielblatt",
    "Michael - Notizen",
    "Bluetooth und Geraete",
    "Müller Baumarkt - Prospekt",
    "Uebungsblatt Mathe.pdf",
    "Über uns - Gärtnerei Beispiel",
    unicodedata.normalize("NFD", "Frühjahrsblüher - Galerie"),
)


def service(*zones: str) -> PrivacyService:
    return PrivacyService(zones=list(zones) or sorted(BUILTIN_ZONES))


@pytest.mark.parametrize("title", SPELLINGS)
def test_every_spelling_is_zoned(title: str) -> None:
    assert service().match_zone(title, "firefox.exe") is not None
    assert zone_among(BUILTIN_ZONES.values(), title, "firefox.exe") is not None


@pytest.mark.parametrize("title", HARMLESS)
def test_ordinary_titles_stay_free(title: str) -> None:
    assert service().match_zone(title, "firefox.exe") is None
    assert zone_among(BUILTIN_ZONES.values(), title, "firefox.exe") is None


@pytest.mark.parametrize(
    "path",
    [
        "/home/alex/persoenlich/brief.txt",
        unicodedata.normalize("NFD", "/home/alex/persönlich/brief.txt"),
    ],
)
def test_folders_are_zoned_in_every_spelling(path: str) -> None:
    assert service().path_zone(path) is not None


@pytest.mark.parametrize(
    ("entry", "title"),
    [
        ("Müller", "Akte Mueller - Editor"),
        ("Mueller", "Akte Müller - Editor"),
        ("Müller", unicodedata.normalize("NFD", "Akte Müller - Editor")),
        (unicodedata.normalize("NFD", "Müller"), "Akte Müller - Editor"),
        ("M?ller [alt]", "M?ller [alt] - Editor"),
    ],
)
def test_the_owners_own_entries_do_too(entry: str, title: str) -> None:
    assert PrivacyService(zones=configured_zones([entry])).match_zone(title) is not None
