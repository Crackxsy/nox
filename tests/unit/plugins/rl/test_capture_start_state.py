"""The Rocket League plugin grabs no frame before the core has said the screen is allowed.

`privacy.capture_changed` is only published when something changes. A plugin that started while
screen capture was already off (configuration, panic, safe mode, a privacy zone) never saw that
event, and its gate used to start open. Now the gate starts closed and follows the worker's
`PrivacyView`, which the core fills on `plugin.register` and keeps in order afterwards.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

import pytest

from nox.plugins.api import PluginApi, PrivacyView
from nox.plugins.manifest import load_manifest

RL_DIR = Path(__file__).resolve().parents[4] / "plugins" / "rl"

ALLOWED = {"microphone": True, "camera": False, "screen": True, "cloud": True}
FORBIDDEN = {"microphone": True, "camera": False, "screen": False, "cloud": True}


class FakeClient:
    def __init__(self) -> None:
        self.handlers: list[tuple[str, Any]] = []

    async def request(
        self, name: str, payload: Mapping[str, Any] | None = None, *, timeout: float | None = None
    ) -> dict[str, Any]:
        return {}

    async def send_event(
        self, name: str, payload: Mapping[str, Any] | None = None, *, corr: str | None = None
    ) -> None:
        return None

    def on(self, name_glob: str, handler: Any) -> Any:
        entry = (name_glob, handler)
        self.handlers.append(entry)
        return lambda: self.handlers.remove(entry)


@pytest.fixture
def plugin_api(tmp_path: Path) -> Iterator[PluginApi]:
    manifest = load_manifest(RL_DIR / "manifest.yaml", expected_id="rl")
    config = dict(manifest.config)
    config.update(
        {
            # A process name no machine runs, so detection never starts a capture loop here.
            "detection": {"poll_interval_s": 60.0, "process_names": ["nox-test-no-such-game.exe"]},
            "replay_folder": str(tmp_path / "replays"),
            "calibration_state_path": str(tmp_path / "calibration.json"),
        }
    )
    yield PluginApi(manifest=manifest, client=FakeClient(), config=config, privacy=PrivacyView())


async def _started(api: PluginApi) -> Any:
    from nox_plugin_rl import RlPlugin

    plugin = RlPlugin(api)
    await plugin.start()
    return plugin


async def test_the_screen_stays_closed_until_the_core_has_answered(plugin_api: PluginApi) -> None:
    plugin = await _started(plugin_api)
    try:
        assert plugin._capture_allowed is False
    finally:
        await plugin.stop()


async def test_a_screen_switched_off_before_the_start_is_never_captured(
    plugin_api: PluginApi,
) -> None:
    plugin_api.privacy.apply_registration({"privacy_mode": "balanced", "capture": FORBIDDEN})
    plugin = await _started(plugin_api)
    try:
        assert plugin._capture_allowed is False
    finally:
        await plugin.stop()


async def test_the_registration_state_opens_the_screen_and_later_changes_follow(
    plugin_api: PluginApi,
) -> None:
    plugin = await _started(plugin_api)
    try:
        plugin_api.privacy.apply_registration(
            {"privacy_mode": "balanced", "capture": {**ALLOWED, "seq": 5}}
        )
        assert plugin._capture_allowed is True

        # An older event that overtook the reply cannot change it ...
        plugin_api.privacy.apply_capture_event({**FORBIDDEN, "seq": 4})
        assert plugin._capture_allowed is True
        # ... a newer one does.
        plugin_api.privacy.apply_capture_event({**FORBIDDEN, "seq": 6})
        assert plugin._capture_allowed is False
        plugin_api.privacy.apply_capture_event({**ALLOWED, "seq": 5})
        assert plugin._capture_allowed is False
    finally:
        await plugin.stop()


async def test_a_lost_connection_closes_the_screen(plugin_api: PluginApi) -> None:
    plugin_api.privacy.apply_registration({"privacy_mode": "balanced", "capture": ALLOWED})
    plugin = await _started(plugin_api)
    try:
        assert plugin._capture_allowed is True
        plugin_api.privacy.close()
        assert plugin._capture_allowed is False
    finally:
        await plugin.stop()


# ---- calibration goes through the same gate --------------------------------------------------


async def test_calibration_takes_no_screenshot_while_the_screen_is_not_allowed(
    plugin_api: PluginApi, tmp_path: Path
) -> None:
    from nox_plugin_rl.plugin import EmptyInput

    plugin_api.privacy.apply_registration({"privacy_mode": "balanced", "capture": FORBIDDEN})
    plugin = await _started(plugin_api)
    grabbed: list[int] = []

    def capture() -> Any:
        grabbed.append(1)
        raise AssertionError("no frame may be grabbed while the gate is closed")

    plugin._capture_fn = capture
    try:
        result = await plugin.calibrate_tool(EmptyInput())
    finally:
        await plugin.stop()
    assert result["calibrated"] is False
    assert result["error"] == "capture.not_allowed"
    assert grabbed == []
    assert not (tmp_path / "calibration_screenshot.png").exists()
    assert not (tmp_path / "calibration.json").exists()


async def test_calibration_captures_once_the_screen_is_allowed(plugin_api: PluginApi) -> None:
    import numpy as np
    from nox_plugin_rl.plugin import EmptyInput

    plugin_api.privacy.apply_registration({"privacy_mode": "balanced", "capture": ALLOWED})
    plugin = await _started(plugin_api)
    grabbed: list[int] = []

    def capture() -> Any:
        grabbed.append(1)
        return np.zeros((72, 128, 3), dtype=np.uint8)

    plugin._capture_fn = capture
    try:
        result = await plugin.calibrate_tool(EmptyInput())
    finally:
        await plugin.stop()
    assert grabbed == [1]
    assert "error" not in result
