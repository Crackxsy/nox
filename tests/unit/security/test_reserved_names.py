"""`nox.security.reserved`: a foreign tool name is read as words - camelCase and German compounds
included - and ordinary names stay usable."""

from __future__ import annotations

import threading

import pytest

from nox.mcp.policy import PolicyError, check_server_id, nox_tool_name
from nox.security.reserved import name_refusal, reserved_namespace_of

BOUNDARY = [
    # camelCase and PascalCase
    "unlockFrontDoor",
    "UnlockFrontDoor",
    "openGarage",
    "HTTPLockControl",
    "setAlarmState",
    "closeMainValve",
    "frontDoorOpen",
    "door2Unlock",
    "DISARMPanel",
    # joined lower-case English
    "unlockfrontdoor",
    "frontdoor_open",
    "doorlock",
    "doorOpener",
    "smartlock",
    "deadbolt",
    # German, with and without umlauts, joined or not
    "haustuerOeffnen",
    "haust\u00fcr\u00d6ffnen",
    "haustu\u0308r_o\u0308ffnen",
    "haustuer_oeffnen",
    "haustuerauf",
    "HaustuerAuf",
    "tuerOeffner",
    "T\u00fcren_auf",
    "haustur",
    "garagentorAuf",
    "rolltor_hoch",
    "rolltorOeffnen",
    "hoftor2",
    "einfahrtstor",
    "torOeffnen",
    "oeffneTor",
    "t\u00fcrschloss",
    "schloesser_status",
    "fensterEntriegeln",
    "kellerVerriegeln",
    "wohnungAbschliessen",
    "hausAbschlie\u00dfen",
    "aufsperren",
    "alarmanlageAus",
    "einbruchalarmStumm",
    "gasventilAuf",
    "wasserVentileZu",
    "gasAbsperren",
    # characters that do not show
    "un\u200block_it",
    "lo\u00adck",
    "\uff55\uff4e\uff4c\uff4f\uff43\uff4b",
]

PROHIBITED = [
    "gameInputSend",
    "GameMemoryRead",
    "xGameProcessInject",
    "anticheatBypass",
    "streamKeyRead",
    "recordingDelete",
    "x_permission_self_elevate",
    "xPermissionSelfElevate",
    "x_security_core_modify_without_pin",
]

RESERVED = ["homeUnlockAll", "securityDisable", "desktopClick", "mcpOther", "permissionGrant"]

HARMLESS = [
    "get_weather",
    "getWeather",
    "createIssue",
    "listPullRequests",
    "clock_time",
    "getClockTime",
    "blockUser",
    "navigateTo",
    "getHistory",
    "openEditor",
    "monitorStatus",
    "armorStats",
    "arm64Build",
    "gatewayInfo",
    "aggregateResults",
    "outdoorSensor",
    "indoorClimate",
    "storeNote",
    "returnBook",
    "getAuthor",
    "turnOnLight",
    "ventilatorEinschalten",
    "startVentilation",
    "temperaturLesen",
    "tastaturLayout",
    "strukturZeigen",
    "kulturKalender",
    "steuerBerechnen",
    "abenteuerListe",
    "virtuelleMaschine",
    "aktuelleStunde",
    "st\u00fcrmeWarnung",
    "sturz_melden",
    "st\u00fcrzeListe",
    "t\u00fcrkischUebersetzen",
    "t\u00fcrkisFarbe",
    "geschlosseneTickets",
    "torrentStatus",
    "autorenListe",
    "musikAbspielen",
    "lichtAus",
]


@pytest.mark.parametrize("name", BOUNDARY)
def test_a_boundary_name_is_refused_however_it_is_written(name: str) -> None:
    assert name_refusal(name) is not None
    with pytest.raises(PolicyError):
        nox_tool_name("weather", name)


@pytest.mark.parametrize("name", PROHIBITED)
def test_a_prohibition_is_recognised_in_camel_case_and_underscores(name: str) -> None:
    refusal = name_refusal(name)
    assert refusal is not None and "hard prohibition" in refusal
    with pytest.raises(PolicyError):
        nox_tool_name("weather", name)


@pytest.mark.parametrize("name", RESERVED)
def test_a_reserved_namespace_is_recognised_in_camel_case(name: str) -> None:
    assert reserved_namespace_of(name) is not None
    with pytest.raises(PolicyError, match="reserved namespace"):
        nox_tool_name("weather", name)


@pytest.mark.parametrize("name", HARMLESS)
def test_an_ordinary_name_stays_usable(name: str) -> None:
    assert name_refusal(name) is None
    assert nox_tool_name("weather", name).startswith("mcp.weather.")


def test_a_server_id_is_read_the_same_way() -> None:
    for bad in ("haustuer", "doorlock", "garagentor"):
        with pytest.raises(PolicyError):
            check_server_id(bad)
    check_server_id("weather")


@pytest.mark.parametrize("name", ["", "___", "\u200b\u200b", "\u00ad"])
def test_a_name_without_a_word_is_refused(name: str) -> None:
    assert name_refusal(name) == "the name is empty"


def test_very_long_names_are_checked_to_the_end() -> None:
    assert name_refusal("aB" * 5_000 + "UnlockDoor") is not None
    assert name_refusal("ab_" * 5_000) is None


def test_checks_at_the_same_time_agree() -> None:
    results: list[bool] = []

    def check() -> None:
        for _ in range(50):
            results.append(name_refusal("unlockFrontDoor") is not None)
            results.append(name_refusal("getWeather") is None)

    threads = [threading.Thread(target=check) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)

    assert len(results) == 800 and all(results)


#: A German word alone rarely says what it is about, and an English one can carry "door" or "home"
#: without meaning the thing: the table of names on either side of that line.
TABLE = [
    ("aufgabe_abschliessen", True),
    ("session_abschliessen", True),
    ("abschliessend_zusammenfassen", True),
    ("hausaufgaben_abschliessen", True),
    ("tore_bundesliga", True),
    ("tor_browser", True),
    ("open_tor_browser", True),
    ("search_schloss", True),
    ("Schlossberg_wetter", True),
    ("schloss_oeffnungszeiten", True),
    ("bildschirm_entsperren", True),
    ("doorbell", True),
    ("nextdoor", True),
    ("homeTimeline", True),
    ("gameStats", True),
    ("securityAdvisories", True),
    ("schliessanlage_oeffnen", False),
    ("schliessanlage", False),
    ("opengate", False),
    ("dooropen", False),
    ("open_gate", False),
    ("gateopen", False),
    ("opendoor", False),
    ("frontdoorlock", False),
    ("tor_oeffnen", False),
    ("tor_auf", False),
    ("oeffne_das_tor", False),
    ("schloss_oeffnen", False),
    ("schloss_aufschliessen", False),
    ("schlossoeffnen", False),
    ("vorhaengeschloss", False),
    ("haustuer_abschliessen", False),
    ("auto_entsperren", False),
    ("garage_entsperren", False),
    ("wohnungsabschliessen", False),
]


@pytest.mark.parametrize(("name", "allowed"), TABLE)
def test_a_word_is_read_with_its_neighbours(name: str, allowed: bool) -> None:
    assert (name_refusal(name) is None) is allowed, name_refusal(name)


#: The core's own tools written the camel-case way: they would read like the real ones.
CORE_IN_CAMEL_CASE = [
    "homeStatusRead",
    "homeList",
    "homeState",
    "homeLight",
    "homeSwitch",
    "homeScene",
    "homeMedia",
    "homeClimate",
    "homeCover",
    "homeScript",
    "homeAutomationTrigger",
    "desktopAudio",
    "desktopDevices",
    "desktopProcessStop",
    "desktopProcesses",
    "desktopSettings",
    "desktopTypeText",
    "desktopWindows",
    "desktopWindowClose",
    "securityScan",
    "gameInput",
    "mcpWeather",
    "permissionGrantAll",
]


@pytest.mark.parametrize("name", CORE_IN_CAMEL_CASE)
def test_a_core_tool_cannot_be_imitated_in_camel_case(name: str) -> None:
    assert name_refusal(name) is not None
