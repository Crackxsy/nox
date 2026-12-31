"""Short commands leave alone what the user marked, and warn about clear text."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from nox.app import PROFILES_DIR
from nox.core.config import HomeConfig
from nox.home.intent import IntentMatch, IntentSnapshot, resolve_intent
from nox.home.probe import cleartext_warning, probe_home_assistant
from nox.security.model import Decision, PermissionRequest, Risk
from nox.security.permissions import rule_matches
from nox.security.profiles import load_profile


def _row(entity_id: str, name: str, area: str, **attributes: Any) -> dict[str, Any]:
    return {"entity_id": entity_id, "name": name, "area": area, "attributes": attributes}


def _snapshot(**marks: list[str]) -> IntentSnapshot:
    rows = [
        _row("switch.kaffee", "Kaffeemaschine", "Küche", device_class="outlet"),
        _row("switch.vorrat", "Vorrat", "Küche", device_class="outlet"),
        _row("light.decke", "Deckenlampe", "Flur"),
        _row("light.relais", "Relais drei", "Flur"),
    ]
    return IntentSnapshot.from_payload({"entities": rows, **marks})


@pytest.mark.parametrize(
    "text", ["alle Steckdosen aus", "Steckdosen in der Küche aus", "schalte die Steckdosen aus"]
)
def test_a_command_for_many_leaves_the_protected_socket_on(text: str) -> None:
    intent = resolve_intent(text, _snapshot(never_bulk=["switch.vorrat"]))
    assert isinstance(intent, IntentMatch), intent
    assert intent.entity_ids == ("switch.kaffee",)


def test_the_protected_socket_answers_to_its_own_name() -> None:
    intent = resolve_intent("Vorrat aus", _snapshot(never_bulk=["switch.vorrat"]))
    assert isinstance(intent, IntentMatch) and intent.entity_ids == ("switch.vorrat",)


def test_nothing_but_protected_sockets_is_left_to_the_model() -> None:
    snapshot = _snapshot(never_bulk=["switch.vorrat", "switch.kaffee"])
    assert resolve_intent("alle Steckdosen aus", snapshot) is None


@pytest.mark.parametrize("text", ["Relais drei an", "Licht im Flur an"])
def test_a_short_command_never_moves_a_marked_relay(text: str) -> None:
    assert resolve_intent(text, _snapshot(relays=["light.relais"])) is None


def test_all_lights_leaves_the_marked_relay_out() -> None:
    intent = resolve_intent("alle Lichter aus", _snapshot(relays=["light.relais"]))
    assert isinstance(intent, IntentMatch) and intent.entity_ids == ("light.decke",)


def test_a_release_for_short_commands_does_not_unmark_a_relay() -> None:
    snapshot = IntentSnapshot.from_payload(
        {"entities": [_row("light.relais", "Relais drei", "Flur")], "relays": ["light.relais"]},
        released=["light.relais"],
    )
    assert resolve_intent("Relais drei an", snapshot) is None


@pytest.mark.parametrize("key", ["never_bulk", "relays"])
@pytest.mark.parametrize("text", ["alle Steckdosen aus", "alle Lichter aus", "Deckenlampe aus"])
def test_no_short_command_guesses_around_an_unreadable_list(key: str, text: str) -> None:
    assert resolve_intent(text, _snapshot(**{key: ["(setting unreadable: all)"]})) is None


# ---- clear text ----------------------------------------------------------------------------------


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "::1"])
def test_http_on_this_machine_needs_no_warning(host: str) -> None:
    assert cleartext_warning(HomeConfig(host=host)) == ""


@pytest.mark.parametrize("host", ["homeassistant.local", "192.168.0.20", "127.example.org"])
def test_http_to_another_machine_is_warned_about_and_tls_is_not(host: str) -> None:
    assert "unencrypted" in cleartext_warning(HomeConfig(host=host, cleartext_host=host))
    assert cleartext_warning(HomeConfig(host=host)) == ""
    assert cleartext_warning(HomeConfig(host=host, tls=True)) == ""


def _factory(status: int) -> Any:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json={"version": "2026.9.0"})

    def build(**kwargs: object) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(handler), **kwargs)  # type: ignore[arg-type]

    return build


@pytest.mark.parametrize(("status", "code"), [(200, "ok"), (401, "unauthorized")])
async def test_the_connection_test_carries_the_warning(status: int, code: str) -> None:
    settings = HomeConfig(host="homeassistant.local", cleartext_host="homeassistant.local")
    result = await probe_home_assistant(settings, "test-token", _factory(status))
    assert result.code == code
    assert "unencrypted" in result.as_dict()["warning"]
    if result.ok:
        assert "unencrypted" in result.detail


async def test_no_token_sent_means_no_warning() -> None:
    result = await probe_home_assistant(HomeConfig(host="homeassistant.local"), None, _factory(200))
    assert result.as_dict()["warning"] == ""


# ---- what the companion profile asks about -------------------------------------------------------


@pytest.mark.parametrize(
    ("action", "decision"),
    [
        ("switch", Decision.CONFIRM),
        # Why a marked relay is not switched with `home.light`: that one is not asked about.
        ("light", Decision.ALLOW),
    ],
)
def test_the_tool_a_relay_goes_through_is_asked_about(action: str, decision: Decision) -> None:
    request = PermissionRequest(
        agent="companion",
        tool="home",
        action=action,
        mode="companion",
        risk=Risk.MEDIUM,
        target="light.relais",
    )
    rules = load_profile(PROFILES_DIR / "companion.yaml").rules
    assert next(rule for rule in rules if rule_matches(rule, request)).decision is decision
