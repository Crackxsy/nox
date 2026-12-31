"""The user's own entries in `privacy.zones`: a program name or a word of a window title."""

from __future__ import annotations

import pytest

from nox.core.config.security import PrivacyConfig
from nox.security.privacy import PrivacyService
from tests.unit.fakes import FakeBus


def _service(*zones: str, bus: FakeBus | None = None) -> PrivacyService:
    return PrivacyService.from_config(PrivacyConfig(zones=list(zones)), bus=bus)


def test_an_own_entry_zones_the_program_the_title_and_the_folder() -> None:
    privacy = _service("Tagebuch")

    assert privacy.match_zone("", "tagebuch.exe") == "own"
    assert privacy.match_zone("Mein TAGEBUCH - Editor", "editor.exe") == "own"
    assert privacy.path_zone("/x/Tagebuch/a.txt") == "own"
    assert privacy.match_zone("Kochbuch", "editor.exe") is None


def test_an_own_entry_is_read_literally_not_as_a_pattern() -> None:
    privacy = _service("a*[1]?")

    assert privacy.match_zone("xx a*[1]? yy", "") == "own"
    assert privacy.match_zone("abc1d", "") is None


@pytest.mark.parametrize("empty", ["", "   "])
def test_an_empty_entry_zones_nothing(empty: str) -> None:
    privacy = _service(empty)

    assert privacy.match_zone("Editor", "editor.exe") is None
    assert privacy.path_zone("/x/a.txt") is None


def test_a_shipped_id_still_means_the_shipped_zone() -> None:
    privacy = _service(" Banking ")

    assert privacy.match_zone("PayPal - Konto", "") == "banking"


async def test_new_zones_apply_to_the_window_that_is_in_front_now() -> None:
    bus = FakeBus()
    privacy = _service("banking", bus=bus)
    assert await privacy.observe_foreground("Mein Tagebuch", "editor.exe") is None

    await privacy.set_zones(["banking", "Tagebuch"], by="dashboard")
    assert privacy.active_zone == "own"
    assert not privacy.allows_capture("screen")

    await privacy.set_zones(["banking"], by="dashboard")
    assert privacy.active_zone is None
    # Neither the entry nor the title goes on the bus.
    assert "Tagebuch" not in repr(bus.published)


@pytest.mark.parametrize(
    "entry",
    [
        "/opt/beispiel/Tagebuch.exe",
        "Programme\\Beispiel\\Tagebuch.exe",
        '"\\\\server\\apps\\Tagebuch.exe"',
    ],
)
def test_a_full_path_zones_the_program_by_its_file_name(entry: str) -> None:
    privacy = _service(entry)

    assert privacy.match_zone("", "tagebuch.exe") == "own"
    assert privacy.match_zone("Kochbuch", "editor.exe") is None
    assert privacy.path_zone(entry.strip('"')) == "own"


def test_a_folder_path_still_protects_its_files() -> None:
    privacy = _service("/daten/Heimlich/")

    assert privacy.path_zone("/daten/heimlich/brief.txt") == "own"
    assert privacy.path_zone("/daten/offen/brief.txt") is None
    assert privacy.match_zone("Heimlich", "explorer.exe") == "own"


@pytest.mark.parametrize("entry", ["TCP/IP", "/"])
def test_a_slash_alone_does_not_make_everything_protected(entry: str) -> None:
    assert _service(entry).match_zone("IP-Adresse - Editor", "editor.exe") is None
