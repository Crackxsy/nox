"""Setting up and answering by voice - in a real core, where both have to be wired up."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
import yaml

from nox.app import DEFAULTS_PATH, NoxCore
from nox.core.orchestrator import VOICE_CHANNEL
from tests.integration.test_capabilities import _config


@pytest.fixture
async def core(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    user_config = tmp_path / "user.yaml"
    user_config.write_text(yaml.safe_dump({}), encoding="utf-8")
    monkeypatch.setenv("NOX_USER_CONFIG", str(user_config))
    monkeypatch.setenv("NOX_CONFIG_DEFAULTS", str(DEFAULTS_PATH))
    instance = NoxCore(_config(tmp_path), voice=False)
    await asyncio.wait_for(instance.start(), timeout=120)
    try:
        yield instance
    finally:
        await asyncio.wait_for(instance.stop(), timeout=30)


async def test_the_core_wires_the_setup_and_the_spoken_answers(core: NoxCore) -> None:
    assert core.orchestrator is not None
    assert core.orchestrator.spoken_confirmation is not None

    async def say(text: str) -> str:
        assert core.orchestrator is not None
        turn = await core.orchestrator.handle_text(
            text, language="de", speak=False, channel=VOICE_CHANNEL
        )
        return turn.response

    assert "Wie soll ich dich nennen?" in await say("Nox, richte dich ein")
    await say("Nox, ich heiße Kim")
    await say("Nox, ja")
    assert core.config.identity.user_display_name == "Kim"
    assert not core._offers_setup()
