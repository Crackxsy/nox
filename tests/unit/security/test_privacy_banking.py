"""The built-in banking zone, entry by entry."""

from __future__ import annotations

import pytest

from nox.security.privacy import PrivacyService


@pytest.mark.parametrize(
    "title",
    [
        "Banking - ing.de - Firefox",
        "DKB - Meine Konten",
        "Meine Karte | Klarna",
        "Santander Online",
        "revolut.com - Chrome",
        "wise.com - Chrome",
        "Scalable Capital - Portfolio",
        "flatex next",
        "Smartbroker+ Kundenbereich",
        "justTRADE Web",
        "Bitpanda - Portfolio",
        "Coinbase - Home",
        "Binance Spot",
        "StarMoney 14",
        "SFirm Kontoübersicht",
        "Ihre Kreditkarte - Umsätze",
        "American Express - Login",
    ],
)
def test_a_bank_or_broker_window_title_is_zoned(title: str) -> None:
    privacy = PrivacyService(zones=["banking"])
    assert privacy.match_zone(title, "firefox.exe") == "banking"


@pytest.mark.parametrize(
    "process",
    [
        "StarMoney.exe",
        "SFirm.exe",
        "Banking4.exe",
        "Hibiscus.exe",
        "TradeRepublic.exe",
        "Revolut.exe",
    ],
)
def test_a_banking_program_is_zoned_whatever_its_title_says(process: str) -> None:
    privacy = PrivacyService(zones=["banking"])
    assert privacy.match_zone("Übersicht", process) == "banking"
