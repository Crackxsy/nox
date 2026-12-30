"""A privacy scene OBS does not have is said before anyone needs it."""

from __future__ import annotations

import pytest

from nox.core.events import HealthStatus

from .conftest import FakeClient
from .fake_obs_server import default_scene_list
from .test_tools import _plugin

pytestmark = pytest.mark.timeout(30)


async def test_a_missing_privacy_scene_limits_health_and_fails_preflight(
    obs_server, fake_client: FakeClient
) -> None:
    obs_server.set_response("GetSceneList", lambda _d: default_scene_list(["Start"], "Start"))
    api, plugin = await _plugin(obs_server, fake_client)
    try:
        status, reason = await plugin.health()
        assert status is HealthStatus.LIMITED and "Technical Problems" in reason
        result = await api.tools.call("obs.preflight.check", {})
        by_name = {item["name"]: item for item in result["items"]}
        assert by_name["privacy_scene"]["status"] == "red"
        assert result["overall"] == "red"
    finally:
        await plugin.stop()


async def test_a_present_privacy_scene_keeps_health_available(
    obs_server, fake_client: FakeClient
) -> None:
    obs_server.set_response(
        "GetSceneList", lambda _d: default_scene_list(["Start", "Technical Problems"], "Start")
    )
    _api, plugin = await _plugin(obs_server, fake_client)
    try:
        assert (await plugin.health())[0] is HealthStatus.AVAILABLE
    finally:
        await plugin.stop()


async def test_an_unreadable_scene_list_leaves_the_privacy_scene_unknown(
    obs_server, fake_client: FakeClient
) -> None:
    obs_server.set_response("GetSceneList", RuntimeError("scene list unavailable"))
    _api, plugin = await _plugin(obs_server, fake_client)
    try:
        result = await _api.tools.call("obs.preflight.check", {})
        by_name = {item["name"]: item for item in result["items"]}
        assert by_name["privacy_scene"]["status"] == "unknown"
        assert "privacy_scene" in result["unknown"]
    finally:
        await plugin.stop()
