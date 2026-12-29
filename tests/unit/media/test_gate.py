"""The spoken gate: it calls the tools, says what happened, and marks what it read."""

from __future__ import annotations

from typing import Any

import pytest

from nox.media.intent import MusicGate
from nox.security.taint import current_conversation
from nox.tools.executor import ERR_PERMISSION_DENIED, ToolResult


class Tools:
    def __init__(self, *answers: dict[str, Any], routed: bool = False) -> None:
        self.answers = list(answers)
        self.routed = routed
        self.calls: list[tuple[str, dict[str, Any], str]] = []
        self.marked: list[tuple[str, str]] = []

    async def execute(self, name: str, arguments: dict[str, Any]) -> ToolResult:
        self.calls.append((name, arguments, current_conversation()))
        data = self.answers.pop(0) if self.answers else {"ok": True}
        # As the executor answers: a failure the tool reports as data is a failed call.
        failed = data.get("ok") is False or ("ok" not in data and bool(data.get("error")))
        error = "tool.error" if failed else None
        return ToolResult(ok=not failed, data=data, error=error, decision="allow")

    def gate(self) -> MusicGate:
        return MusicGate(
            execute=self.execute,
            routed=lambda: self.routed,
            mark=lambda conversation, text: self.marked.append((conversation, text)),
        )


async def test_a_command_runs_in_the_conversation_and_is_answered_in_its_language() -> None:
    tools = Tools({"ok": True}, {"ok": True, "volume": 40})

    assert await tools.gate().handle("Pausiere die Musik", "de", "voice#1") == "Pausiert."
    assert await tools.gate().handle("volume 40", "en", "chat#1") == "Volume 40 percent."

    assert tools.calls == [
        ("media.control", {"action": "pause"}, "voice#1"),
        ("media.control", {"action": "volume", "level": 40}, "chat#1"),
    ]
    assert current_conversation() == ""
    assert tools.marked == []


async def test_an_ordinary_sentence_calls_nothing() -> None:
    tools = Tools()

    assert await tools.gate().handle("Erzähl mir was über Jazz", "de", "chat#1") is None
    assert tools.calls == []


async def test_no_player_is_said_for_a_clear_command_and_left_to_the_model_for_a_single_word() -> (
    None
):
    nothing = {"ok": False, "error": "no_player"}

    said = await Tools(nothing).gate().handle("Nächstes Lied", "de", "chat#1")

    assert said is not None and "Player" in said
    assert await Tools(nothing).gate().handle("Pause", "de", "chat#1") is None


async def test_a_denied_call_is_said() -> None:
    async def denied(_name: str, _arguments: dict[str, Any]) -> ToolResult:
        return ToolResult(ok=False, error=ERR_PERMISSION_DENIED)

    gate = MusicGate(execute=denied, routed=lambda: False, mark=lambda _c, _t: None)

    assert await gate.handle("play the music", "en", "chat#1") == "I'm not allowed to do that."


async def test_with_paired_devices_a_local_command_means_this_computer() -> None:
    tools = Tools(routed=True)

    await tools.gate().handle("Pause", "de", "voice#1")

    assert tools.calls[0][1] == {"action": "pause", "device": "core"}


async def test_from_a_paired_browser_the_router_picks_the_device() -> None:
    tools = Tools(routed=True)

    await tools.gate().handle("Pause", "de", "chat:device:phone#1")

    assert tools.calls[0][1] == {"action": "pause"}


async def test_from_a_browser_with_no_other_device_it_is_this_computer() -> None:
    tools = Tools({"error": "needs_device", "candidates": ["core"]}, {"ok": True}, routed=True)

    assert await tools.gate().handle("Pause", "de", "chat:device:phone#1") == "Pausiert."
    assert tools.calls[1][1] == {"action": "pause", "device": "core"}


async def test_an_open_choice_of_device_goes_to_the_model() -> None:
    tools = Tools({"error": "needs_device", "candidates": ["core", "Laptop"]}, routed=True)

    assert await tools.gate().handle("Pause", "de", "chat:device:phone#1") is None
    assert len(tools.calls) == 1


async def test_what_is_playing_is_told_and_taints_the_conversation() -> None:
    tools = Tools(
        {"ok": True, "status": "playing", "title": "Paper Boats", "artist": "The Invented"}
    )

    said = await tools.gate().handle("Was läuft gerade?", "de", "voice#1")

    assert said == "Gerade läuft „Paper Boats“ von The Invented."
    assert tools.calls == [("media.now_playing", {}, "voice#1")]
    assert tools.marked == [("voice#1", "Paper Boats The Invented")]


async def test_paused_nothing_hidden_and_untitled() -> None:
    async def ask(answer: dict[str, Any], text: str = "what's playing") -> str | None:
        return await Tools(answer).gate().handle(text, "en", "chat#1")

    paused = {"ok": True, "status": "paused", "title": "Paper Boats", "artist": ""}
    assert await ask(paused) == "Paused: “Paper Boats”."
    assert await ask({"ok": True, "status": "none"}) == "Nothing is playing right now."
    hidden = {"ok": True, "status": "playing", "hidden": True}
    assert await ask(hidden) == "I don't name titles right now."
    untitled = {"ok": True, "status": "playing", "title": "", "artist": ""}
    assert await ask(untitled) == "Something is playing, but the player names no title."
    # "was läuft" alone is also small talk: with nothing playing the model answers it.
    assert (
        await Tools({"ok": True, "status": "none"}).gate().handle("Was läuft?", "de", "c") is None
    )


@pytest.mark.parametrize("word", ["Lauter", "Leiser", "louder", "stumm", "mute"])
@pytest.mark.parametrize("status", ["none", "paused", "stopped"])
async def test_a_bare_volume_word_changes_nothing_while_nothing_plays(
    word: str, status: str
) -> None:
    tools = Tools({"ok": True, "status": status})

    assert await tools.gate().handle(word, "de", "voice#1") is None
    assert [name for name, _, _ in tools.calls] == ["media.now_playing"]


@pytest.mark.parametrize(("word", "action"), [("Lauter", "louder"), ("Leiser", "quieter")])
async def test_a_bare_volume_word_turns_the_volume_while_something_plays(
    word: str, action: str
) -> None:
    tools = Tools({"ok": True, "status": "playing"}, {"ok": True})

    assert await tools.gate().handle(word, "de", "voice#1") is not None
    assert tools.calls[1][:2] == ("media.control", {"action": action})


@pytest.mark.parametrize("word", ["stumm", "mute"])
async def test_a_bare_stumm_pauses_the_music_and_leaves_nox_audible(word: str) -> None:
    tools = Tools({"ok": True, "status": "playing"}, {"ok": True})

    assert await tools.gate().handle(word, "de", "voice#1") == "Pausiert."
    assert tools.calls[1][:2] == ("media.control", {"action": "pause"})


async def test_a_bare_volume_word_for_another_device_is_left_to_the_model() -> None:
    tools = Tools(routed=True)

    assert await tools.gate().handle("Lauter", "de", "chat:device:phone#1") is None
    assert tools.calls == []


async def test_paused_is_never_said_when_nothing_was_paused() -> None:
    nothing = {"ok": False, "error": "nothing_playing"}

    said = await Tools(nothing).gate().handle("Pausiere die Musik", "de", "chat#1")

    assert said == "Gerade läuft nichts, was ich pausieren könnte."
    assert await Tools(nothing).gate().handle("Pause", "de", "chat#1") is None
