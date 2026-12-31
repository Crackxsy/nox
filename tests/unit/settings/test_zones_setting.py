"""`privacy.zones` in the settings: adding is free, taking one away needs the PIN."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
import yaml

from nox.core.config import NoxConfig
from nox.security.gate import SecurityChangeGate
from nox.security.secrets import InMemorySecretStore, PinManager
from nox.settings.editor import ConfigEditor
from nox.settings.schema import LIVE_APPLY_PATHS, describe

PIN = "first-111"


def _editor(config: NoxConfig, defaults: Path, user: Path) -> ConfigEditor:
    pin = PinManager(InMemorySecretStore(), prefer_argon2=False)
    pin.set_pin(PIN)
    return ConfigEditor(
        config=config,
        defaults_path=defaults,
        user_config_path=user,
        gate=SecurityChangeGate(pin, required=True),
    )


# Plain sync helpers: file IO inside an async test is flagged (ASYNC240).
def _write(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data), encoding="utf-8")


def _exists(path: Path) -> bool:
    return path.exists()


def _read(path: Path) -> Any:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _zones(path: Path) -> Any:
    return yaml.safe_load(path.read_text(encoding="utf-8"))["privacy"]["zones"]


def test_the_zones_are_a_live_setting_that_offers_the_shipped_ones(config: NoxConfig) -> None:
    spec = describe("privacy.zones", config)

    assert spec.type == "list[str]"
    assert "banking" in (spec.options or [])
    assert "privacy.zones" in LIVE_APPLY_PATHS


async def test_adding_a_zone_needs_no_pin(
    config: NoxConfig, defaults_path: Path, user_config: Path
) -> None:
    editor = _editor(config, defaults_path, user_config)
    wanted = [*config.privacy.zones, "Tagebuch"]

    result = await editor.apply({"privacy.zones": wanted}, by="dashboard")

    assert result["ok"] is True
    assert _zones(user_config) == wanted


@pytest.mark.parametrize(
    "value",
    [[], ["banking"], "banking", None, {"banking": True}, ["Banking"]],
)
async def test_taking_a_zone_away_needs_the_pin(
    config: NoxConfig, defaults_path: Path, user_config: Path, value: Any
) -> None:
    editor = _editor(config, defaults_path, user_config)

    with pytest.raises(PermissionError):
        await editor.apply({"privacy.zones": value}, by="dashboard")

    assert not _exists(user_config)


async def test_a_zone_that_is_only_in_the_file_is_kept_too(
    config: NoxConfig, defaults_path: Path, user_config: Path
) -> None:
    _write(user_config, {"privacy": {"zones": [*config.privacy.zones, "Tagebuch"]}})
    editor = _editor(config, defaults_path, user_config)

    with pytest.raises(PermissionError):
        await editor.apply({"privacy.zones": list(config.privacy.zones)}, by="dashboard")


async def test_an_addition_does_not_carry_another_security_change_past_the_pin(
    config: NoxConfig, defaults_path: Path, user_config: Path
) -> None:
    editor = _editor(config, defaults_path, user_config)

    with pytest.raises(PermissionError):
        await editor.apply(
            {
                "privacy.zones": [*config.privacy.zones, "Tagebuch"],
                "privacy.capture.camera": True,
            },
            by="dashboard",
        )


async def test_with_the_pin_a_zone_can_be_taken_away(
    config: NoxConfig, defaults_path: Path, user_config: Path
) -> None:
    editor = _editor(config, defaults_path, user_config)

    result = await editor.apply({"privacy.zones": ["banking"]}, by="dashboard", pin=PIN)

    assert result["ok"] is True
    assert _zones(user_config) == ["banking"]


# ---- changes at the same time (one user.yaml) ---------------------------------------------------

PARALLEL: dict[str, Any] = {
    "identity.name": "Mila",
    "identity.user_display_name": "Alex",
    "identity.ui_language": "en",
    "voice.stt.wake_word": "Luna",
    "voice.stt.listening_mode": "ptt_only",
    "voice.tts.rate": 1.1,
    "voice.tts.volume": 0.5,
    "voice.tts.steps": 6,
    "voice.patience.learn": False,
    "voice.patience.adjust_ms": 100,
    "voice.feedback.sounds": False,
    "voice.feedback.waiting_after_s": 3.0,
    "voice.feedback.silent_receipt": False,
    "pet.greeting_enabled": False,
    "pet.subtitles": False,
    "stream.twitch.channel": "beispielkanal",
    "stream.twitch.relevance_cooldown_s": 9.0,
    "stream.twitch.schedule_text": "freitags",
    "home.host": "ha.example",
    "home.port": 8124,
}


async def test_twenty_changes_at_once_all_end_up_in_the_file(
    config: NoxConfig, defaults_path: Path, user_config: Path
) -> None:
    editor = ConfigEditor(config=config, defaults_path=defaults_path, user_config_path=user_config)

    results = await asyncio.gather(
        *(editor.apply({path: value}, by="dashboard") for path, value in PARALLEL.items())
    )

    assert [r["errors"] for r in results] == [{}] * len(PARALLEL)
    written = _read(user_config)
    for path, value in PARALLEL.items():
        node = written
        for part in path.split("."):
            node = node[part]
        assert node == value, path
