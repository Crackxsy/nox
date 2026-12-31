"""Fictional window titles: what the shipped zones catch, and what they leave alone."""

from __future__ import annotations

from nox.security.privacy import BUILTIN_ZONES, PrivacyService

SENSITIVE = (
    "Online-Banking - Musterbank - Firefox",
    "Sparkasse Beispielstadt - Umsätze",
    "PayPal: Zahlung senden",
    "DKB - Meine Konten",
    "PostFinance E-Finance",
    "1822direkt - Login",
    "Targo Finanzportal - fyrst.de",
    "Mein ELSTER - Formulare",
    "Finanzamt Musterstadt - Bescheid",
    "Raiffeisen Kundenportal",
    "bunq - Accounts",
    "Patientenportal Praxis Beispiel",
    "Meine Krankenkasse - Postfach",
    "Elektronische Patientenakte",
    "Doctolib - Termine bei Dr. Beispiel",
    "Laborbefund Muster.pdf",
    "Rezept und Diagnose - Praxisportal",
    "Psychotherapie - Videosprechstunde",
    "KeePass - Tresor.kdbx",
    "Posteingang - Beispiel Mail",
    "Steuererklärung 2030.ods",
    "Diagnose vom 3. Mai - Editor",
    "Meine Diagnose.docx - Word",
    "Arztdiagnose.pdf",
    "Diagnose.pdf - Betrachter",
    "Gespeicherte Passwörter - Browser",
    "Einstellungen - Passwoerter",
    "Kennwort ändern",
    "Meine Kennwörter.txt - Editor",
    "Kennwoerter - Tabelle",
    "Anmeldeinformationsverwaltung",
    "Schlüsselbundverwaltung",
    "Kontoauszug März 2030.pdf",
    "Kontoauszüge - Archiv",
    "Kontoumsätze - Beispielkonto",
    "SEPA-Überweisung ausfüllen",
    "Postausgang - Beispiel Mail",
    "Entgeltabrechnung 2030-03.pdf",
    "Gehaltsnachweis.pdf",
    "Lohnzettel März",
    "Krankmeldung Vorlage.odt",
    "Krankschreibung.pdf - Betrachter",
    "Diagnosen 2030.ods",
    "Liste der Diagnosen - Editor",
    "Meine Diagnosen - Editor",
    "Diagnosen von Alex.docx - Word",
    "Diagnosen 2026.pdf - Editor",
    "Diagnosen 2026.pdf \u2013 Editor",
    "Diagnosen \u2013 Editor",
    "Diagnosen \u2014 Word",
    "Diagnosen Alex \u2013 Editor",
)
HARMLESS = (
    "Kennzeichen beantragen",
    "Überstunden März.ods",
    "Netzwerkdiagnosen.pdf - Betrachter",
    "Schlüsseldienst Beispielstadt",
    "Rezept: Apfelkuchen - Kochforum",
    "main.py - Editor",
    "Urlaubsfotos 2030",
    "Wetter Beispielstadt",
    "Rocket League",
    "Elsterglanz - Vogelkunde",
    "Patience - Kartenspiel",
    "Projektplan.xlsx",
    "Windows-Netzwerkdiagnose",
    "Windows-Speicherdiagnose",
    "Netzwerkdiagnose.pdf - Betrachter",
    "diagnose.py - Editor",
    "selbstdiagnose.log - Editor",
)


def _zone_of(title: str) -> str | None:
    return PrivacyService(zones=sorted(BUILTIN_ZONES)).match_zone(title, "firefox.exe")


def test_every_sensitive_title_is_zoned() -> None:
    assert [title for title in SENSITIVE if _zone_of(title) is None] == []


def test_no_harmless_title_is_zoned() -> None:
    assert [title for title in HARMLESS if _zone_of(title) is not None] == []
