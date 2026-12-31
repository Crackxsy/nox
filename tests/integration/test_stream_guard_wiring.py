"""The stream guard in a real core: the parts only work together if the application wires them."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
import yaml

from nox.app import DEFAULTS_PATH, NoxCore
from nox.voice.base import TtsRequest
from tests.integration.test_capabilities import _config
from tests.integration.test_plans import _as_model, _finished, _request, steps

ADDRESS = "erika@example.org"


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


async def test_on_air_the_speaker_and_the_models_calls_are_screened(
    core: NoxCore, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: list[str] = []

    async def request(_client: str, _method: str, payload: dict[str, Any], **_: Any) -> None:
        sent.append(payload["text"])

    assert core.hub is not None and core.orchestrator is not None
    monkeypatch.setattr(core.hub, "request", request)
    monkeypatch.setattr(core.workers, "client_id", lambda _role: "voice-1")
    say = TtsRequest(utterance_id="t:1", text=f"Schreib an {ADDRESS}")
    screen = core.orchestrator.screen_call
    assert screen is not None and core.orchestrator.screen_spoken is not None

    await core.speaker.say(say)
    core.orchestrator.set_live_source("obs", True)
    await core.speaker.say(say)

    assert sent == [f"Schreib an {ADDRESS}", "Schreib an ausgeblendet"]
    assert screen("twitch.chat.send", {"text": ADDRESS})


async def test_a_plan_step_the_guard_refuses_does_not_run(core: NoxCore) -> None:
    """A model writes a plan's steps, and they reach the executor without the tool loop."""
    assert core.orchestrator is not None
    asked: list[str] = []

    def refuse(name: str, _arguments: Any) -> str | None:
        asked.append(name)
        return "stream_guard: held back"

    core.orchestrator.screen_call = refuse
    proposed = await _as_model(core, "plans.propose", title="Zeit", steps=steps("time.now"))
    approved = await _request(core, "plans.approve", plan=proposed.data["plan"]["id"])
    row = await _finished(core, approved["task"])

    assert asked == ["time.now"]
    assert "stream_guard" in str(row.model_dump())
