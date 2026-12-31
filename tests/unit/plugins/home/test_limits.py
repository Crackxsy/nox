"""What the user marked: unclassed covers, devices that never go along, relays and rooms.

Home Assistant cannot say that a cover without a class is a blind, that a socket feeds a freezer or
that a "light" is wired to a drive, so each of these is a list the user keeps under `home.*`.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from nox.core.events import HealthStatus

from .conftest import FakeClient, make_api, write_home_settings
from .fake_ha_server import FakeHomeAssistant, default_registries, default_states, wait_until
from .test_tools import _plugin

pytestmark = pytest.mark.timeout(30)


def _house(server: FakeHomeAssistant, *extra: tuple[str, str, dict[str, Any]]) -> None:
    """The default house plus `extra` entities as (entity_id, area_id, attributes)."""
    added = [
        {"entity_id": entity_id, "state": "off", "attributes": attributes}
        for entity_id, _area, attributes in extra
    ]
    ids = {entity_id for entity_id, _area, _attributes in extra}
    states = [row for row in default_states() if row["entity_id"] not in ids]
    server.responses["get_states"] = lambda _d: states + added
    registry = default_registries()["config/entity_registry/list"]
    server.responses["config/entity_registry/list"] = [
        row for row in registry if row["entity_id"] not in ids
    ] + [{"entity_id": entity_id, "area_id": area} for entity_id, area, _attributes in extra]


ROLLO = ("cover.neutral", "wz", {"friendly_name": "Behang"})
ROLLO_GROUP = (
    "cover.gruppe",
    "wz",
    {"friendly_name": "Alle Behaenge", "device_class": "blind", "entity_id": ["cover.neutral"]},
)


# ---- covers without a class ----


@pytest.mark.parametrize("action", ["open", "close"])
async def test_a_cover_without_a_class_is_not_moved_until_released(
    ha_server: FakeHomeAssistant, fake_client: FakeClient, home_config: Path, action: str
) -> None:
    _house(ha_server, ROLLO)
    api, plugin = await _plugin(ha_server, fake_client, home_config)
    try:
        result = await api.tools.call(
            "home.cover", {"entity_ids": ["cover.neutral"], "action": action}
        )
        assert result["ok"] is False and result["refused"] is True, result
        assert "home.blind_covers" in result["reason"]
        assert ha_server.service_calls == []
    finally:
        await plugin.stop()


async def test_a_released_cover_without_a_class_is_moved(
    ha_server: FakeHomeAssistant, fake_client: FakeClient, home_config: Path
) -> None:
    _house(ha_server, ROLLO, ROLLO_GROUP)
    api, plugin = await _plugin(ha_server, fake_client, home_config, blind_covers=["cover.neutral"])
    try:
        for entity_id in ("cover.neutral", "cover.gruppe"):
            result = await api.tools.call(
                "home.cover", {"entity_ids": [entity_id], "action": "close"}
            )
            assert result["ok"] is True, result
    finally:
        await plugin.stop()


async def test_a_group_holding_an_unreleased_cover_is_not_moved(
    ha_server: FakeHomeAssistant, fake_client: FakeClient, home_config: Path
) -> None:
    _house(ha_server, ROLLO, ROLLO_GROUP)
    api, plugin = await _plugin(ha_server, fake_client, home_config)
    try:
        result = await api.tools.call(
            "home.cover", {"entity_ids": ["cover.gruppe"], "action": "open"}
        )
        assert result["ok"] is False and result["refused"] is True, result
        assert ha_server.service_calls == []
    finally:
        await plugin.stop()


async def test_a_stop_reaches_covers_without_a_class_too(
    ha_server: FakeHomeAssistant, fake_client: FakeClient, home_config: Path
) -> None:
    """Stopping moves nothing, so it is not held back by what nobody has said about a cover."""
    classed = ("cover.wohnen", "wz", {"friendly_name": "Rollo", "device_class": "blind"})
    _house(ha_server, ROLLO, ROLLO_GROUP, classed)
    api, plugin = await _plugin(ha_server, fake_client, home_config)
    try:
        for ids in (["cover.wohnen", "cover.neutral"], ["cover.neutral"], ["cover.gruppe"]):
            result = await api.tools.call("home.cover", {"entity_ids": ids, "action": "stop"})
            assert result["ok"] is True and result["entity_ids"] == ids, result
        assert len(ha_server.service_calls) == 3
    finally:
        await plugin.stop()


async def test_a_release_opens_no_gate(
    ha_server: FakeHomeAssistant, fake_client: FakeClient, home_config: Path
) -> None:
    api, plugin = await _plugin(ha_server, fake_client, home_config, blind_covers=["cover.garage"])
    try:
        result = await api.tools.call(
            "home.cover", {"entity_ids": ["cover.garage"], "action": "open"}
        )
        assert result["ok"] is False and ha_server.service_calls == []
    finally:
        await plugin.stop()


# ---- never together with others ----

FRIDGE = ("switch.kuehlschrank", "kueche", {"friendly_name": "Vorrat", "device_class": "outlet"})


async def test_a_protected_socket_stays_on_when_several_are_switched(
    ha_server: FakeHomeAssistant, fake_client: FakeClient, home_config: Path
) -> None:
    _house(ha_server, FRIDGE)
    api, plugin = await _plugin(
        ha_server, fake_client, home_config, never_bulk=["switch.kuehlschrank"]
    )
    try:
        result = await api.tools.call(
            "home.switch", {"entity_ids": ["switch.kaffee", "switch.kuehlschrank"], "on": False}
        )
        assert result["ok"] is True and result["kept"] == ["switch.kuehlschrank"], result
        assert ha_server.service_calls[-1]["target"] == {"entity_id": ["switch.kaffee"]}
        listed = await api.tools.call("home.list", {})
        assert listed["never_bulk"] == ["switch.kuehlschrank"]
    finally:
        await plugin.stop()


async def test_a_protected_socket_is_switched_when_named_alone(
    ha_server: FakeHomeAssistant, fake_client: FakeClient, home_config: Path
) -> None:
    _house(ha_server, FRIDGE)
    api, plugin = await _plugin(
        ha_server, fake_client, home_config, never_bulk=["switch.kuehlschrank"]
    )
    try:
        result = await api.tools.call(
            "home.switch", {"entity_ids": ["switch.kuehlschrank"], "on": False}
        )
        assert result["ok"] is True, result
    finally:
        await plugin.stop()


async def test_only_protected_devices_together_switch_nothing(
    ha_server: FakeHomeAssistant, fake_client: FakeClient, home_config: Path
) -> None:
    _house(ha_server, FRIDGE)
    api, plugin = await _plugin(
        ha_server,
        fake_client,
        home_config,
        never_bulk=["switch.kuehlschrank", "switch.kaffee"],
    )
    try:
        result = await api.tools.call(
            "home.switch", {"entity_ids": ["switch.kaffee", "switch.kuehlschrank"], "on": False}
        )
        assert result["ok"] is False and "home.never_bulk" in result["reason"], result
        assert ha_server.service_calls == []
    finally:
        await plugin.stop()


@pytest.mark.parametrize("setting", ["never_bulk", "relays"])
async def test_a_scene_does_not_take_a_marked_device_along(
    ha_server: FakeHomeAssistant, fake_client: FakeClient, home_config: Path, setting: str
) -> None:
    _house(
        ha_server,
        FRIDGE,
        ("scene.alles", "kueche", {"entity_id": ["switch.kaffee", "switch.kuehlschrank"]}),
    )
    api, plugin = await _plugin(
        ha_server, fake_client, home_config, **{setting: ["switch.kuehlschrank"]}
    )
    try:
        result = await api.tools.call("home.scene", {"entity_id": "scene.alles"})
        assert result["ok"] is False and result["refused"] is True, result
        assert f"home.{setting}" in result["reason"]
        assert ha_server.service_calls == []
    finally:
        await plugin.stop()


# ---- relays that look like lights ----

RELAY = ("light.relais", "wz", {"friendly_name": "Relais 3"})


async def test_a_marked_relay_is_switched_only_through_the_tool_that_asks(
    ha_server: FakeHomeAssistant, fake_client: FakeClient, home_config: Path
) -> None:
    _house(ha_server, RELAY)
    api, plugin = await _plugin(ha_server, fake_client, home_config, relays=["light.relais"])
    try:
        light = await api.tools.call(
            "home.light", {"entity_ids": ["light.wz_decke", "light.relais"], "on": True}
        )
        assert light["ok"] is False and "home.switch" in light["reason"], light
        assert ha_server.service_calls == []
        switched = await api.tools.call("home.switch", {"entity_ids": ["light.relais"], "on": True})
        assert switched["ok"] is True, switched
        call = ha_server.service_calls[-1]
        assert (call["domain"], call["service"]) == ("homeassistant", "turn_on")
        assert (await api.tools.call("home.list", {}))["relays"] == ["light.relais"]
    finally:
        await plugin.stop()


async def test_a_marked_relay_that_names_a_gate_stays_shut(
    ha_server: FakeHomeAssistant, fake_client: FakeClient, home_config: Path
) -> None:
    _house(ha_server, ("light.relais", "wz", {"friendly_name": "Hoftor"}))
    api, plugin = await _plugin(ha_server, fake_client, home_config, relays=["light.relais"])
    try:
        result = await api.tools.call("home.switch", {"entity_ids": ["light.relais"], "on": True})
        assert result["ok"] is False and ha_server.service_calls == []
    finally:
        await plugin.stop()


async def test_an_unmarked_light_is_still_no_switch(
    ha_server: FakeHomeAssistant, fake_client: FakeClient, home_config: Path
) -> None:
    api, plugin = await _plugin(ha_server, fake_client, home_config)
    try:
        result = await api.tools.call("home.switch", {"entity_ids": ["light.wz_decke"], "on": True})
        assert result["ok"] is False and ha_server.service_calls == []
    finally:
        await plugin.stop()


# ---- the room limit ----

ROOMLESS = (
    ("scene.feierabend", "", {"friendly_name": "Feierabend", "entity_id": ["light.wz_decke"]}),
    ("scene.fern", "", {"friendly_name": "Fern", "entity_id": ["light.kueche"]}),
)


async def test_the_list_and_single_reads_show_only_allowed_rooms(
    ha_server: FakeHomeAssistant, fake_client: FakeClient, home_config: Path
) -> None:
    _house(ha_server, *ROOMLESS)
    api, plugin = await _plugin(ha_server, fake_client, home_config, areas_allowed=["Wohnzimmer"])
    try:
        listed = await api.tools.call("home.list", {})
        assert {row["area"] for row in listed["entities"]} == {"Wohnzimmer"}
        assert listed["areas"] == ["Wohnzimmer"]
        for entity_id in ("light.kueche", "scene.feierabend"):
            state = await api.tools.call("home.state", {"entity_id": entity_id})
            assert state["ok"] is False and state["entity"] is None, state
            assert "Küche" not in state["reason"]
        blocked = await api.tools.call("home.light", {"entity_ids": ["light.kueche"], "on": True})
        assert "Küche" not in blocked["reason"]
    finally:
        await plugin.stop()


async def test_a_change_in_another_room_is_not_forwarded(
    ha_server: FakeHomeAssistant, fake_client: FakeClient, home_config: Path
) -> None:
    api, plugin = await _plugin(ha_server, fake_client, home_config, areas_allowed=["Wohnzimmer"])
    try:
        await api.tools.call("home.list", {})
        await ha_server.broadcast_state_changed("light.kueche", "off")
        await ha_server.broadcast_state_changed("light.wz_steh", "on")

        def forwarded() -> list[str]:
            return [
                p["entity_id"] for name, p in fake_client.events if name == "home.state_changed"
            ]

        await wait_until(lambda: "light.wz_steh" in forwarded())
        assert "light.kueche" not in forwarded()
    finally:
        await plugin.stop()


async def test_a_released_scene_without_a_room_runs_and_keeps_the_room_limit(
    ha_server: FakeHomeAssistant, fake_client: FakeClient, home_config: Path
) -> None:
    _house(ha_server, *ROOMLESS)
    api, plugin = await _plugin(
        ha_server,
        fake_client,
        home_config,
        areas_allowed=["Wohnzimmer"],
        roomless_allowed=["scene.feierabend", "scene.fern", "light.kueche"],
    )
    try:
        ok = await api.tools.call("home.scene", {"entity_id": "scene.feierabend"})
        assert ok["ok"] is True, ok
        # A release is for what has no room; its members stay inside the limit.
        for tool, arguments in (
            ("home.scene", {"entity_id": "scene.fern"}),
            ("home.light", {"entity_ids": ["light.kueche"], "on": True}),
        ):
            assert (await api.tools.call(tool, arguments))["ok"] is False
        listed = await api.tools.call("home.list", {})
        assert "scene.feierabend" in {row["entity_id"] for row in listed["entities"]}
    finally:
        await plugin.stop()


async def test_a_release_without_a_room_needs_readable_rooms(
    fake_client: FakeClient, home_config: Path
) -> None:
    server = FakeHomeAssistant(admin=False)
    await server.start()
    try:
        api, plugin = await _plugin(
            server,
            fake_client,
            home_config,
            areas_allowed=["Wohnzimmer"],
            roomless_allowed=["light.kueche"],
        )
        try:
            result = await api.tools.call(
                "home.light", {"entity_ids": ["light.kueche"], "on": True}
            )
            assert result["ok"] is False and server.service_calls == []
        finally:
            await plugin.stop()
    finally:
        await server.stop()


# ---- a list that cannot be read ----


@pytest.mark.parametrize("key", ["never_bulk", "relays"])
@pytest.mark.parametrize("value", [5, ["switch.kaffee, switch.kuehlschrank"]])
async def test_an_unreadable_list_stops_lights_and_commands_for_many(
    ha_server: FakeHomeAssistant,
    fake_client: FakeClient,
    home_config: Path,
    key: str,
    value: object,
) -> None:
    _house(ha_server, FRIDGE, ("scene.gruppe", "wz", {"entity_id": ["light.wz_decke"]}))
    api, plugin = await _plugin(ha_server, fake_client, home_config, **{key: value})
    try:
        for tool, arguments in (
            ("home.light", {"entity_ids": ["light.wz_decke"], "on": False}),
            ("home.switch", {"entity_ids": ["switch.kaffee", "switch.kuehlschrank"], "on": False}),
            ("home.scene", {"entity_id": "scene.gruppe"}),
        ):
            result = await api.tools.call(tool, arguments)
            assert result["ok"] is False and "cannot be read" in result["reason"], result
        assert ha_server.service_calls == []
        single = await api.tools.call("home.switch", {"entity_ids": ["switch.kaffee"], "on": True})
        assert single["ok"] is True, single
    finally:
        await plugin.stop()


# ---- clear text ----


async def test_health_warns_when_the_token_would_travel_unencrypted(
    fake_client: FakeClient, home_config: Path
) -> None:
    from nox_plugin_home import create

    # Never started: nothing is dialled, only what health says about the configured address.
    write_home_settings(home_config, host="homeassistant.local", port=8123)
    api = make_api(fake_client, port=8123)
    _status, reason = await create(api).health()
    assert "unencrypted" in reason


async def test_a_connected_session_in_clear_text_is_only_limited(
    ha_server: FakeHomeAssistant,
    fake_client: FakeClient,
    home_config: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import nox_plugin_home.plugin as module

    api, plugin = await _plugin(ha_server, fake_client, home_config)
    try:
        await api.tools.call("home.list", {})
        monkeypatch.setattr(module, "cleartext_warning", lambda _s: "sent unencrypted")
        status, reason = await plugin.health()
        assert status is HealthStatus.LIMITED and "unencrypted" in reason
    finally:
        await plugin.stop()
