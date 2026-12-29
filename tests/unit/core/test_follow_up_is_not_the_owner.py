"""Words taken without the wake word or a key may be somebody else's: a guest, a television.

Such a follow-up is answered, but it switches nothing, changes nothing and is not counted as the
owner's words anywhere.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from nox.ai.tooluse import OfferedTool
from nox.core.orchestrator import FOLLOW_UP_MARK, NEEDS_NAME_REPLY, VOICE_CHANNEL
from nox.core.toolloop import REFUSED_NEEDS_NAME, ToolLoop
from nox.security.taint import FOLLOW_UP_CONVERSATION, TaintLedger
from tests.unit.fakes import make_orchestrator as make


class Gate:
    """A shortcut that would act on every sentence."""

    def __init__(self) -> None:
        self.ran: list[str] = []

    def claims(self, text: str) -> bool:
        return True

    async def handle(self, text: str, language: str, conversation: str = "") -> str | None:
        self.ran.append(text)
        return "erledigt"


class Presets(Gate):
    def __init__(self, *, released: bool) -> None:
        super().__init__()
        self.released = released
        self.from_outside: list[str] = []

    async def handle_from_satellite(
        self, text: str, language: str, *, conversation: str
    ) -> str | None:
        if not self.released:
            return None
        self.from_outside.append(conversation)
        return "erledigt"


async def _follow_up(orch: Any, text: str) -> Any:
    return await orch.handle_text(
        text, language="de", channel=VOICE_CHANNEL, speak=False, follow_up=True
    )


@pytest.mark.parametrize("gate", ["preset_gate", "mode_gate", "settings_gate", "music_gate"])
async def test_a_follow_up_runs_no_shortcut(gate: str) -> None:
    orch, _, router, _, _ = make()
    shortcut = Gate()
    setattr(orch, gate, shortcut)

    turn = await _follow_up(orch, "mach das")

    assert shortcut.ran == []
    assert turn.response == NEEDS_NAME_REPLY["de"]
    assert router.requests == []


async def test_only_a_preset_released_for_unaddressed_speech_runs_on_a_follow_up() -> None:
    orch, _, _, _, _ = make()
    presets = Presets(released=True)
    orch.preset_gate = presets

    turn = await _follow_up(orch, "Feierabend")

    assert presets.ran == []
    assert presets.from_outside == [f"{FOLLOW_UP_CONVERSATION}{turn.conversation}"]
    assert turn.response == "erledigt"


async def test_a_follow_up_does_not_start_a_new_conversation() -> None:
    orch, _, _, _, _ = make()
    before = orch.conversation_for(VOICE_CHANNEL)

    turn = await _follow_up(orch, "neues Gespräch")

    assert turn.response == NEEDS_NAME_REPLY["de"]
    assert orch.conversation_for(VOICE_CHANNEL) == before


READ = OfferedTool(name="file.read", description="Read.", schema={}, read_only=True)
CHANGE = OfferedTool(name="home.light", description="Dim.", schema={})


class World:
    def __init__(self) -> None:
        self.ran: list[str] = []
        self.said: list[str] = []
        self.tainted: list[tuple[str, str | None]] = []
        self.loop = ToolLoop(
            offer=lambda: [READ, CHANGE],
            call=self.call,
            taint=lambda conversation, content: self.tainted.append((conversation, content)),
            user_message=lambda _conversation, text: self.said.append(text),
        )

    async def call(self, name: str, arguments: dict[str, Any]) -> Any:
        self.ran.append(name)
        return type("Outcome", (), {"ok": True, "data": {}, "error": None})()


@pytest.mark.parametrize(("follow_up", "ran"), [(True, False), (False, True)])
async def test_a_follow_up_turn_may_only_read(follow_up: bool, ran: bool) -> None:
    world = World()
    turn = world.loop.begin("t1", conversation="voice#1", user_text="x", follow_up=follow_up)

    changed = await world.loop.execute(turn, "home.light", {})
    read = await world.loop.execute(turn, "file.read", {})

    assert read.ok
    assert changed.ok is ran
    assert changed.error == ("" if ran else REFUSED_NEEDS_NAME)
    assert world.ran == (["home.light", "file.read"] if ran else ["file.read"])


async def test_the_words_of_a_follow_up_are_outside_content_not_the_owners() -> None:
    orch, _, router, _, _ = make()
    world = World()
    orch.tool_loop = world.loop
    used: list[str] = []
    begin = world.loop.begin

    def spy(turn_id: str, **kwargs: Any) -> Any:
        used.append(kwargs["conversation"])
        return begin(turn_id, **kwargs)

    orch.tool_loop = SimpleNamespace(
        begin=spy, end=world.loop.end, caveats=world.loop.caveats, forget=world.loop.forget
    )
    learned: list[str] = []
    orch.on_turn_complete = lambda user, _answer: learned.append(user)

    turn = await _follow_up(orch, "und das Wetter in Springfield")

    assert world.said == []
    assert learned == []
    assert router.requests[0].tools, "the offer itself stays; the loop refuses what changes"
    assert router.requests[0].follow_up, "the provider must know, for tools of its own"
    # Untrusted for this turn, without marking the conversation: nothing remembered is revoked
    # and the next request with the name is not held back by it.
    assert used == [f"{FOLLOW_UP_CONVERSATION}{turn.conversation}"]
    assert TaintLedger().is_tainted(used[0])
    assert world.tainted == []


async def test_a_later_turn_with_the_name_does_not_replay_what_a_follow_up_said() -> None:
    orch, _, router, _, turns = make()

    await orch.handle_text("wie wird das Wetter", channel=VOICE_CHANNEL, speak=False)
    router.text = "Antwort auf den Fernseher."
    await _follow_up(orch, "der Fernseher redet")
    router.text = "Gern."
    await _follow_up(orch, "und weiter")
    await orch.handle_text("erzähl mir mehr", channel=VOICE_CHANNEL, speak=False)

    second_follow_up, named = (
        " ".join(m.content for m in request.messages) for request in router.requests[2:]
    )
    assert "der Fernseher redet" in second_follow_up, "follow-ups keep their thread"
    assert "wie wird das Wetter" in named
    assert "Fernseher" not in named and "und weiter" not in named
    stored = [text for _, _, text in turns.rows if "Fernseher" in text]
    assert stored and all(text.startswith(FOLLOW_UP_MARK) for text in stored)


async def test_an_addressed_turn_still_counts_as_the_owners() -> None:
    orch, _, router, _, _ = make()
    world = World()
    orch.tool_loop = world.loop
    learned: list[str] = []
    orch.on_turn_complete = lambda user, _answer: learned.append(user)

    await orch.handle_text("wie wird das Wetter", channel=VOICE_CHANNEL, speak=False)

    assert not router.requests[0].follow_up
    assert world.said == ["wie wird das Wetter"]
    assert world.tainted == []
    assert learned == ["wie wird das Wetter"]
