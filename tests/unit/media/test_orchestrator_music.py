"""Where the orchestrator asks the music gate: local words, never a room's satellite."""

from __future__ import annotations

from typing import Any

import pytest

from nox.core.orchestrator import NEEDS_NAME_REPLY, VOICE_CHANNEL
from nox.media.intent import MusicGate
from nox.tools.executor import ToolResult
from tests.unit.fakes import make_orchestrator as make


class Gate:
    def __init__(self) -> None:
        self.asked: list[tuple[str, str, str]] = []

    def claims(self, text: str) -> bool:
        return text == "Pause"

    async def handle(self, text: str, language: str, conversation: str) -> str | None:
        self.asked.append((text, language, conversation))
        return "Pausiert." if text == "Pause" else None


async def test_a_playback_command_is_answered_without_a_model() -> None:
    orch, _bus, router, speaker, _turns = make()
    orch.music_gate = gate = Gate()
    await orch.start()

    turn = await orch.handle_text("Pause", language="de", channel="voice")

    assert turn.response == "Pausiert." and turn.fast_path == "music"
    assert router.requests == []
    assert gate.asked == [("Pause", "de", turn.conversation)]
    assert [s.text for s in speaker.said] == ["Pausiert."]
    await orch.stop()


async def test_a_voice_satellite_never_reaches_it() -> None:
    orch, _bus, router, _speaker, _turns = make()
    orch.music_gate = gate = Gate()
    await orch.start()

    await orch.handle_text("Pause", channel="voice:node:kitchen")

    assert gate.asked == [] and len(router.requests) == 1
    await orch.stop()


@pytest.mark.parametrize("text", ["Pause", "Leiser", "Nächstes Lied", "Was läuft gerade?"])
async def test_a_follow_up_runs_no_playback_command_and_asks_for_the_name(text: str) -> None:
    orch, _bus, router, _speaker, _turns = make()
    called: list[str] = []

    async def execute(name: str, _arguments: dict[str, Any]) -> ToolResult:
        called.append(name)
        return ToolResult(ok=True, data={"ok": True, "status": "playing"})

    orch.music_gate = MusicGate(execute=execute, routed=lambda: False, mark=lambda _c, _t: None)
    await orch.start()

    turn = await orch.handle_text(
        text, language="de", channel=VOICE_CHANNEL, speak=False, follow_up=True
    )

    assert called == [] and router.requests == []
    assert turn.response == NEEDS_NAME_REPLY["de"]
    await orch.stop()
