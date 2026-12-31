"""A smoke or water sensor that goes off is passed on at once, whatever the event limit holds
back, and one that is already off the hook when Nox connects is passed on too."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from nox.core.state import PrivacyMode

from .conftest import FakeClient
from .fake_ha_server import FakeHomeAssistant, default_registries, default_states, wait_until
from .test_tools import _plugin

pytestmark = pytest.mark.timeout(30)

WATER = "binary_sensor.wasser"


def _house(state: str) -> Any:
    def respond(_frame: dict[str, Any]) -> list[dict[str, Any]]:
        attributes = {"friendly_name": "Wassermelder", "device_class": "moisture"}
        return [*default_states(), {"entity_id": WATER, "state": state, "attributes": attributes}]

    return respond


def _fit(server: FakeHomeAssistant, state: str) -> None:
    server.set_response("get_states", _house(state))
    rows = default_registries()["config/entity_registry/list"]
    server.set_response(
        "config/entity_registry/list", [*rows, {"entity_id": WATER, "area_id": "kueche"}]
    )


def _alarms(client: FakeClient) -> list[dict[str, Any]]:
    return [p for n, p in client.events if n == "home.state_changed" and p["entity_id"] == WATER]


async def test_a_sensor_going_off_is_not_held_back_by_the_event_limit(
    ha_server: FakeHomeAssistant, fake_client: FakeClient, home_config: Path
) -> None:
    _fit(ha_server, "off")
    api, plugin = await _plugin(ha_server, fake_client, home_config, max_state_events_per_s=0.5)
    try:
        await api.tools.call("home.list", {})
        for index in range(10):
            await ha_server.broadcast_state_changed("light.wz_decke", f"v{index}")
        await ha_server.broadcast_state_changed(WATER, "on", {"device_class": "moisture"})
        await wait_until(lambda: bool(_alarms(fake_client)), timeout=1.0)
        assert _alarms(fake_client)[0]["state"] == "on"
        assert _alarms(fake_client)[0]["area"] == "Küche"
    finally:
        await plugin.stop()


async def test_a_sensor_already_going_off_is_passed_on_at_connect(
    ha_server: FakeHomeAssistant, fake_client: FakeClient, home_config: Path
) -> None:
    _fit(ha_server, "on")
    _api, plugin = await _plugin(ha_server, fake_client, home_config)
    try:
        await wait_until(lambda: bool(_alarms(fake_client)), timeout=3.0)
    finally:
        await plugin.stop()


async def test_a_quiet_sensor_is_not_reported_at_connect(
    ha_server: FakeHomeAssistant, fake_client: FakeClient, home_config: Path
) -> None:
    _fit(ha_server, "off")
    api, plugin = await _plugin(ha_server, fake_client, home_config)
    try:
        await api.tools.call("home.list", {})
        await asyncio.sleep(0.2)
        assert _alarms(fake_client) == []
    finally:
        await plugin.stop()


async def test_private_mode_forwards_no_alarm(
    ha_server: FakeHomeAssistant, fake_client: FakeClient, home_config: Path
) -> None:
    _fit(ha_server, "off")
    api, plugin = await _plugin(ha_server, fake_client, home_config)
    try:
        await api.tools.call("home.list", {})
        api.privacy.set(PrivacyMode.PRIVATE)
        await ha_server.broadcast_state_changed(WATER, "on", {"device_class": "moisture"})
        await asyncio.sleep(0.2)
        assert _alarms(fake_client) == []
    finally:
        await plugin.stop()


async def test_the_start_and_the_end_of_an_alarm_are_marked_and_never_held_back(
    ha_server: FakeHomeAssistant, fake_client: FakeClient, home_config: Path
) -> None:
    _fit(ha_server, "off")
    api, plugin = await _plugin(ha_server, fake_client, home_config, max_state_events_per_s=0.5)
    wet = {"device_class": "moisture"}
    try:
        await api.tools.call("home.list", {})
        await ha_server.broadcast_state_changed(WATER, "on", wet, old_state="off")
        await wait_until(lambda: len(_alarms(fake_client)) == 1, timeout=1.0)
        for index in range(10):
            await ha_server.broadcast_state_changed("light.wz_decke", f"v{index}")
        await ha_server.broadcast_state_changed(WATER, "off", wet, old_state="on")
        await ha_server.broadcast_state_changed(WATER, "on", wet, old_state="off")
        await wait_until(lambda: len(_alarms(fake_client)) == 3, timeout=1.0)
        assert [(a["state"], a.get("raised", False)) for a in _alarms(fake_client)] == [
            ("on", True),
            ("off", False),
            ("on", True),
        ]
    finally:
        await plugin.stop()
