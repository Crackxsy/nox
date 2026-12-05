"""The spoken switch: which words count, and from where."""

from __future__ import annotations

import pytest

from nox.core.orchestrator import VOICE_CHANNEL, Orchestrator
from nox.private.phrases import match_private_command
from tests.unit.fakes import FakeBus, FakeRouter, FakeSpeaker, FakeState, FakeTurns


class Allowed:
    def allows_memory_write(self) -> bool:
        return True


@pytest.mark.parametrize(
    "text", ["Nox, privat", "Nox, privat.", "Privatmodus an", "Hey Nox, private mode", "go private"]
)
def test_on(text: str) -> None:
    assert match_private_command(text) is True


@pytest.mark.parametrize(
    "text", ["Nox, privat aus", "Privatmodus aus.", "Nox private mode off", "stop private mode"]
)
def test_off(text: str) -> None:
    assert match_private_command(text) is False


@pytest.mark.parametrize(
    "text",
    [
        "Das ist privat",
        "Nox, ist der Privatmodus an?",
        "Sag ihm, er soll Nox privat sagen",
        "Schalte bitte nicht in den private mode",
        "privat aus Versehen",
        "Nox",
    ],
)
def test_conversation_never_switches(text: str) -> None:
    assert match_private_command(text) is None


@pytest.mark.parametrize(
    "channel", ["chat", "chat:client-1", "remote:phone-1", "voice:node:kitchen", "stream"]
)
async def test_only_the_local_microphone_reaches_the_switch(channel: str) -> None:
    asked: list[str] = []

    async def command(text: str, _language: str) -> str | None:
        asked.append(text)
        return "ok"

    bus = FakeBus()
    orchestrator = Orchestrator(
        bus=bus,
        state=FakeState(),
        router=FakeRouter(bus),
        speaker=FakeSpeaker(),
        turns=FakeTurns(),
        memory_policy=Allowed(),
        system_prompt=lambda: "You are Nox.",
    )
    orchestrator.private_command = command

    await orchestrator.handle_text("Nox, privat", speak=False, channel=channel)
    assert asked == []

    turn = await orchestrator.handle_text("Nox, privat", speak=False, channel=VOICE_CHANNEL)
    assert asked == ["Nox, privat"]
    assert turn.response == "ok"
