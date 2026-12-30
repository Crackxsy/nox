"""`security.panic` -> the configured privacy scene, without the normal `confirm` step: the
handler talks to the OBS client directly, never through `api.tools.call`/the
permission engine."""

from __future__ import annotations

import asyncio

import pytest
from nox_plugin_obs import create

from .conftest import FakeClient, make_api

pytestmark = pytest.mark.timeout(30)


async def _wait_connected(plugin, timeout: float = 5.0) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        if plugin.client.identified:
            return
        await asyncio.sleep(0.02)
    raise AssertionError("plugin never connected to the fake OBS server")


async def _wait_checked(client, timeout: float = 5.0) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        if any(name == "obs.privacy_scene_checked" for name, _ in client.events):
            return
        await asyncio.sleep(0.02)
    raise AssertionError("the privacy scene was never reported")


async def test_panic_switches_to_the_privacy_scene_without_confirmation(
    obs_server, fake_client: FakeClient
) -> None:
    api = make_api(fake_client, port=obs_server.port)
    plugin = create(api)
    await plugin.start()
    try:
        await _wait_connected(plugin)
        await fake_client.fire("security.panic", {"by": "hotkey", "reason": "test"})
        await asyncio.sleep(0.1)
        assert obs_server.requests[-1] == (
            "SetCurrentProgramScene",
            {"sceneName": "Technical Problems"},
        )
    finally:
        await plugin.stop()


async def test_panic_never_touches_stream_stop_or_recording_delete(
    obs_server, fake_client: FakeClient
) -> None:
    api = make_api(fake_client, port=obs_server.port)
    plugin = create(api)
    await plugin.start()
    try:
        await _wait_connected(plugin)
        await fake_client.fire("security.panic", {"by": "hotkey", "reason": "test"})
        await asyncio.sleep(0.1)
        assert all(name != "StopStream" for name, _ in obs_server.requests)
        assert all(
            "Record" not in name or name == "GetRecordStatus" for name, _ in obs_server.requests
        )
    finally:
        await plugin.stop()


async def test_panic_without_a_configured_privacy_scene_only_logs(
    obs_server, fake_client: FakeClient
) -> None:
    api = make_api(fake_client, port=obs_server.port, privacy_scene="")
    plugin = create(api)
    await plugin.start()
    try:
        await _wait_connected(plugin)
        await fake_client.fire("security.panic", {"by": "hotkey", "reason": "test"})
        await asyncio.sleep(0.1)
        assert all(name != "SetCurrentProgramScene" for name, _ in obs_server.requests)
    finally:
        await plugin.stop()


async def test_panic_survives_obs_being_unreachable(fake_client: FakeClient) -> None:
    """If OBS is unreachable, panic does not attempt to stop the stream and does not
    raise - it only reports the failure (here: a log call, asserted not to blow up the handler)."""
    api = make_api(fake_client, port=1)  # nothing listens on port 1
    plugin = create(api)
    await plugin.start()
    try:
        await fake_client.fire("security.panic", {"by": "hotkey", "reason": "test"})
        await asyncio.sleep(0.1)  # must not raise
    finally:
        await plugin.stop()


def _checked(client: FakeClient) -> list[dict[str, object]]:
    return [p for name, p in client.events if name == "obs.privacy_scene_checked"]


async def test_a_missing_privacy_scene_is_reported_on_connect(
    obs_server, fake_client: FakeClient
) -> None:
    api = make_api(fake_client, port=obs_server.port, privacy_scene="Nowhere")
    plugin = create(api)
    await plugin.start()
    try:
        await _wait_connected(plugin)
        await _wait_checked(fake_client)
        assert _checked(fake_client)[0] == {
            "scene": "Nowhere",
            "missing": True,
            "panic_failed": False,
        }
    finally:
        await plugin.stop()


@pytest.mark.parametrize("scene", ["", "Nowhere"])
async def test_a_panic_that_cannot_switch_the_scene_is_reported(
    obs_server, fake_client: FakeClient, scene: str
) -> None:
    # as OBS answers a switch to a scene it does not have
    obs_server.set_response("SetCurrentProgramScene", ValueError("no source of that name"))
    api = make_api(fake_client, port=obs_server.port, privacy_scene=scene)
    plugin = create(api)
    await plugin.start()
    try:
        await _wait_connected(plugin)
        await fake_client.fire("security.panic", {"by": "hotkey", "reason": "test"})
        assert _checked(fake_client)[-1] == {
            "scene": scene,
            "missing": True,
            "panic_failed": True,
        }
    finally:
        await plugin.stop()


async def test_a_successful_panic_reports_no_failure(obs_server, fake_client: FakeClient) -> None:
    api = make_api(fake_client, port=obs_server.port)
    plugin = create(api)
    await plugin.start()
    try:
        await _wait_connected(plugin)
        await _wait_checked(fake_client)
        await fake_client.fire("security.panic", {"by": "hotkey", "reason": "test"})
        assert [p["panic_failed"] for p in _checked(fake_client)] == [False]
    finally:
        await plugin.stop()


async def test_a_panic_while_obs_is_unreachable_is_reported(fake_client: FakeClient) -> None:
    api = make_api(fake_client, port=1)  # nothing listens on port 1
    plugin = create(api)
    await plugin.start()
    try:
        await fake_client.fire("security.panic", {"by": "hotkey", "reason": "test"})
        assert _checked(fake_client)[-1]["panic_failed"] is True
    finally:
        await plugin.stop()
