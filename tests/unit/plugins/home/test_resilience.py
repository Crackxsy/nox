"""Privacy switches, scene contents, unreachable devices, large houses and busy event streams."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
import websockets
from nox_plugin_home.ws_client import HomeAssistantClient

from nox.core.state import PrivacyMode

from .conftest import FakeClient
from .fake_ha_server import (
    VALID_TOKEN,
    FakeHomeAssistant,
    default_registries,
    default_states,
    wait_until,
)
from .test_tools import _plugin

pytestmark = pytest.mark.timeout(30)


def _states_with(entity_id: str, **changes: Any) -> Any:
    def respond(_frame: dict[str, Any]) -> list[dict[str, Any]]:
        rows = default_states()
        for row in rows:
            if row["entity_id"] == entity_id:
                row["state"] = changes.get("state", row["state"])
                row["attributes"] = {**row["attributes"], **changes.get("attributes", {})}
        return rows

    return respond


def _forwarded(client: FakeClient) -> list[dict[str, Any]]:
    return [payload for name, payload in client.events if name == "home.state_changed"]


async def test_no_call_reaches_home_assistant_after_switching_to_private(
    ha_server: FakeHomeAssistant, fake_client: FakeClient, home_config: Path
) -> None:
    api, plugin = await _plugin(ha_server, fake_client, home_config)
    try:
        api.privacy.set(PrivacyMode.PRIVATE)
        result = await api.tools.call("home.light", {"entity_ids": ["light.wz_decke"], "on": False})
        listed = await api.tools.call("home.list", {})
        state = await api.tools.call("home.state", {"entity_id": "light.wz_decke"})
        assert result["ok"] is False and "privacy" in result["reason"]
        assert listed["ok"] is False and listed["entities"] == []
        assert state["ok"] is False and state["entity"] is None
        assert ha_server.service_calls == []
    finally:
        await plugin.stop()


async def test_switching_to_offline_drops_the_session_and_coming_back_reconnects(
    ha_server: FakeHomeAssistant, fake_client: FakeClient, home_config: Path
) -> None:
    api, plugin = await _plugin(ha_server, fake_client, home_config)
    try:
        api.privacy.set(PrivacyMode.OFFLINE)
        await fake_client.fire("privacy.mode_changed", {"mode": "offline"})
        await wait_until(lambda: not ha_server._clients and not plugin.client.authenticated)
        await asyncio.sleep(0.5)
        assert not ha_server._clients
        api.privacy.set(PrivacyMode.BALANCED)
        await fake_client.fire("privacy.mode_changed", {"mode": "balanced"})
        await wait_until(lambda: plugin.client.authenticated)
    finally:
        await plugin.stop()


@pytest.mark.parametrize(
    "member", ["lock.haustuer", "cover.garage", "alarm_control_panel.haus", "script.gute_nacht"]
)
async def test_a_scene_that_holds_a_forbidden_entity_is_refused(
    ha_server: FakeHomeAssistant, fake_client: FakeClient, home_config: Path, member: str
) -> None:
    ha_server.set_response(
        "get_states",
        _states_with("scene.kino", attributes={"entity_id": ["light.wz_decke", member]}),
    )
    api, plugin = await _plugin(ha_server, fake_client, home_config)
    try:
        result = await api.tools.call("home.scene", {"entity_id": "scene.kino"})
        assert result["ok"] is False and result["refused"] is True
        assert ha_server.service_calls == []
    finally:
        await plugin.stop()


async def test_a_scene_behind_a_nested_scene_is_refused_too(
    ha_server: FakeHomeAssistant, fake_client: FakeClient, home_config: Path
) -> None:
    def respond(_frame: dict[str, Any]) -> list[dict[str, Any]]:
        rows = default_states()
        for row in rows:
            if row["entity_id"] == "scene.kino":
                row["attributes"]["entity_id"] = ["scene.inner"]
        rows.append(
            {
                "entity_id": "scene.inner",
                "state": "unknown",
                "attributes": {"entity_id": ["lock.haustuer", "scene.kino"]},
            }
        )
        return rows

    ha_server.set_response("get_states", respond)
    api, plugin = await _plugin(ha_server, fake_client, home_config)
    try:
        result = await api.tools.call("home.scene", {"entity_id": "scene.kino"})
        assert result["ok"] is False and ha_server.service_calls == []
    finally:
        await plugin.stop()


async def test_a_harmless_scene_still_runs(
    ha_server: FakeHomeAssistant, fake_client: FakeClient, home_config: Path
) -> None:
    ha_server.set_response(
        "get_states", _states_with("scene.kino", attributes={"entity_id": ["light.wz_decke"]})
    )
    api, plugin = await _plugin(ha_server, fake_client, home_config)
    try:
        assert (await api.tools.call("home.scene", {"entity_id": "scene.kino"}))["ok"] is True
    finally:
        await plugin.stop()


async def test_an_unavailable_device_is_not_reported_as_switched(
    ha_server: FakeHomeAssistant, fake_client: FakeClient, home_config: Path
) -> None:
    ha_server.set_response("get_states", _states_with("light.wz_decke", state="unavailable"))
    api, plugin = await _plugin(ha_server, fake_client, home_config)
    try:
        alone = await api.tools.call("home.light", {"entity_ids": ["light.wz_decke"], "on": True})
        assert alone["ok"] is False and "not reachable" in alone["reason"]
        assert ha_server.service_calls == []
        both = await api.tools.call(
            "home.light", {"entity_ids": ["light.wz_decke", "light.wz_steh"], "on": True}
        )
        assert both["ok"] is True and both["entity_ids"] == ["light.wz_steh"]
        assert both["unavailable"] == ["light.wz_decke"]
    finally:
        await plugin.stop()


async def test_a_house_larger_than_one_mebibyte_still_connects(
    ha_server: FakeHomeAssistant, fake_client: FakeClient, home_config: Path
) -> None:
    def respond(_frame: dict[str, Any]) -> list[dict[str, Any]]:
        filler = {"entity_id": "sensor.filler", "state": "1", "attributes": {"blob": "x" * 2**21}}
        return [*default_states(), filler]

    ha_server.set_response("get_states", respond)
    api, plugin = await _plugin(ha_server, fake_client, home_config)
    try:
        assert (await api.tools.call("home.list", {}))["ok"] is True
    finally:
        await plugin.stop()


async def test_the_first_change_is_forwarded_before_any_tool_call(
    ha_server: FakeHomeAssistant, fake_client: FakeClient, home_config: Path
) -> None:
    _api, plugin = await _plugin(ha_server, fake_client, home_config)
    try:
        await asyncio.sleep(0.3)
        await ha_server.broadcast_state_changed("light.wz_decke", "off")
        await wait_until(lambda: bool(_forwarded(fake_client)), timeout=3.0)
    finally:
        await plugin.stop()


async def test_the_last_state_of_every_device_arrives_despite_the_limit(
    ha_server: FakeHomeAssistant, fake_client: FakeClient, home_config: Path
) -> None:
    api, plugin = await _plugin(ha_server, fake_client, home_config, max_state_events_per_s=5.0)
    try:
        await api.tools.call("home.list", {})
        for index in range(40):
            await ha_server.broadcast_state_changed("light.wz_decke", f"v{index}")
        await ha_server.broadcast_state_changed("light.wz_steh", "on")

        def latest() -> dict[str, str]:
            return {p["entity_id"]: p["state"] for p in _forwarded(fake_client)}

        await wait_until(
            lambda: (
                latest().get("light.wz_decke") == "v39" and latest().get("light.wz_steh") == "on"
            )
        )
        assert len(_forwarded(fake_client)) < 20
    finally:
        await plugin.stop()


@pytest.mark.parametrize(
    "marker", [{"hidden_by": "user"}, {"disabled_by": "user"}, {"entity_category": "diagnostic"}]
)
async def test_hidden_and_diagnostic_entities_are_left_alone(
    ha_server: FakeHomeAssistant, fake_client: FakeClient, home_config: Path, marker: dict[str, str]
) -> None:
    rows = default_registries()["config/entity_registry/list"]
    for row in rows:
        if row["entity_id"] == "switch.kaffee":
            row.update(marker)
    ha_server.set_response("config/entity_registry/list", rows)
    api, plugin = await _plugin(ha_server, fake_client, home_config)
    try:
        listed = await api.tools.call("home.list", {})
        assert "switch.kaffee" not in [e["entity_id"] for e in listed["entities"]]
        result = await api.tools.call("home.switch", {"entity_ids": ["switch.kaffee"], "on": True})
        assert result["ok"] is False and ha_server.service_calls == []
    finally:
        await plugin.stop()


async def test_a_target_temperature_is_held_inside_the_thermostat_limits(
    ha_server: FakeHomeAssistant, fake_client: FakeClient, home_config: Path
) -> None:
    ha_server.set_response(
        "get_states",
        _states_with("climate.bad", attributes={"min_temp": 15, "max_temp": 25}),
    )
    api, plugin = await _plugin(ha_server, fake_client, home_config)
    try:
        result = await api.tools.call(
            "home.climate", {"entity_ids": ["climate.bad"], "temperature_c": 30}
        )
        assert result["ok"] is True and result["temperature_c"] == 25
        assert ha_server.service_calls[-1]["service_data"] == {"temperature": 25}
    finally:
        await plugin.stop()


@pytest.mark.parametrize("member", ["light.kueche", "light.nowhere"])
async def test_a_scene_reaching_outside_the_allowed_rooms_is_refused(
    ha_server: FakeHomeAssistant, fake_client: FakeClient, home_config: Path, member: str
) -> None:
    ha_server.set_response(
        "get_states",
        _states_with("scene.kino", attributes={"entity_id": ["light.wz_decke", member]}),
    )
    api, plugin = await _plugin(ha_server, fake_client, home_config, areas_allowed=["Wohnzimmer"])
    try:
        result = await api.tools.call("home.scene", {"entity_id": "scene.kino"})
        assert result["ok"] is False and ha_server.service_calls == []
    finally:
        await plugin.stop()


async def test_a_scene_inside_the_allowed_rooms_runs(
    ha_server: FakeHomeAssistant, fake_client: FakeClient, home_config: Path
) -> None:
    ha_server.set_response(
        "get_states",
        _states_with("scene.kino", attributes={"entity_id": ["light.wz_decke", "light.wz_steh"]}),
    )
    api, plugin = await _plugin(ha_server, fake_client, home_config, areas_allowed=["Wohnzimmer"])
    try:
        assert (await api.tools.call("home.scene", {"entity_id": "scene.kino"}))["ok"] is True
    finally:
        await plugin.stop()


@pytest.mark.parametrize("stage", ["opening", "authenticating"])
async def test_a_block_that_arrives_while_connecting_opens_no_session(
    ha_server: FakeHomeAssistant, stage: str
) -> None:
    blocked = False
    token_asked = False

    def authorize() -> None:
        if blocked:
            raise PermissionError("blocked")

    def connector(url: str) -> Any:
        real = websockets.connect(url)

        class Opening:
            async def __aenter__(self) -> Any:
                nonlocal blocked
                ws = await real.__aenter__()
                if stage == "opening":
                    blocked = True
                    await client.drop()
                return ws

            async def __aexit__(self, *exc: Any) -> None:
                await real.__aexit__(*exc)

        return Opening()

    async def token() -> str:
        nonlocal blocked, token_asked
        token_asked = True
        if stage == "authenticating":
            blocked = True
            await client.drop()
        return VALID_TOKEN

    client = HomeAssistantClient(
        ha_server.url,
        token_provider=token,
        on_event=lambda *_: None,
        connector=connector,
        authorize=authorize,
        min_backoff_s=0.05,
        max_backoff_s=0.1,
    )
    seen: list[bool] = []
    client._on_connected = lambda: _record(seen)
    client.start()
    try:
        await asyncio.sleep(0.5)
        assert seen == [] and not client.authenticated
        assert token_asked is (stage == "authenticating")
    finally:
        await client.stop()


async def _record(seen: list[bool]) -> None:
    seen.append(True)
