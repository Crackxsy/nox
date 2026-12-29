"""Where the orchestrator asks the music gate: local words, never a room's satellite."""

from __future__ import annotations

from tests.unit.fakes import make_orchestrator as make


class Gate:
    def __init__(self) -> None:
        self.asked: list[tuple[str, str, str]] = []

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
