"""The spoken switch: which words count, and from where."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from nox.core.orchestrator import VOICE_CHANNEL, Orchestrator
from nox.ipc.dispatch import RequestRegistry
from nox.ipc.handlers.core import CoreHandlers, PrivacySet
from nox.private.install import install
from nox.private.phrases import match_private_command, mentions_private_mode
from tests.unit.fakes import FakeBus, FakeRouter, FakeSpeaker, FakeState, FakeTurns
from tests.unit.private.test_private_sinks import World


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
        "Privatmodus einschalten",
        "Nox, Privatmodus anschalten",
        "Schalte den Privatmodus ein",
        "Schalte bitte den Privatmodus an",
        "Aktiviere den Privatmodus",
        "Nox, turn on private mode",
        "Turn private mode on",
        "Switch to private mode",
        "Privat-Modus einschalten",
        "Schalte den privaten Modus ein",
        "Nox, privater Modus an",
    ],
)
def test_on_in_a_sentence(text: str) -> None:
    assert match_private_command(text) is True


@pytest.mark.parametrize(
    "text",
    [
        "Privatmodus ausschalten",
        "Nox, Privatmodus abschalten",
        "Schalte den Privatmodus aus",
        "Beende den Privatmodus",
        "Nox, turn off private mode",
        "Turn private mode off",
        "Leave private mode",
        "Privat-Modus ausschalten",
        "Beende den privaten Modus",
    ],
)
def test_off_in_a_sentence(text: str) -> None:
    assert match_private_command(text) is False


@pytest.mark.parametrize(
    "text",
    [
        "Nox, ist der Privatmodus an?",
        "Schalte bitte nicht in den private mode",
        "Wie funktioniert der Privatmodus",
        "Kannst du den Privatmodus für mich einschalten",
        "Ist der Privat-Modus gerade an",
        "Was bringt mir der private Modus",
    ],
)
def test_naming_it_without_a_command_is_noticed(text: str) -> None:
    assert match_private_command(text) is None
    assert mentions_private_mode(text) is True


@pytest.mark.parametrize(
    "text",
    [
        "Das ist privat",
        "Nox",
        "privat aus Versehen",
        "Zeig das private model",
        "Privatmodusbereich",
    ],
)
def test_unrelated_words_are_not_noticed(text: str) -> None:
    assert mentions_private_mode(text) is False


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

    async def command(text: str, _language: str, _named: bool) -> str | None:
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


@pytest.mark.parametrize("language", ["de", "en"])
async def test_a_sentence_that_only_names_the_mode_switches_nothing_and_asks_no_model(
    tmp_path: Path, language: str
) -> None:
    world = World(tmp_path)
    try:
        runtime = install(
            SimpleNamespace(
                security=world.security,
                orchestrator=world.orchestrator,
                state=world.state,
                registry=RequestRegistry(),
                config=SimpleNamespace(identity=SimpleNamespace(ui_language=language)),
            )
        )
        assert runtime.reset is not None
        await runtime.reset

        turn = await world.orchestrator.handle_text(
            "Kannst du den Privatmodus für mich einschalten", speak=False, channel=VOICE_CHANNEL
        )

        assert world.session.active is False
        assert world.router.requests == [], "no model was asked, cloud or local"
        assert "Nox, privat" in turn.response or "Nox, private mode" in turn.response
    finally:
        world.close()


@pytest.mark.parametrize("level", ["balanced", "full"])
async def test_choosing_a_cloud_level_in_the_dashboard_ends_private_mode(
    tmp_path: Path, level: str
) -> None:
    """The level menu and the hotkey ask for BALANCED while private mode holds Nox at PRIVATE:
    that must not be a silent no-op."""
    world = World(tmp_path)
    try:
        registry = RequestRegistry()
        core = SimpleNamespace(
            security=world.security,
            orchestrator=world.orchestrator,
            state=world.state,
            registry=registry,
            config=SimpleNamespace(identity=SimpleNamespace(ui_language="en")),
        )
        runtime = install(core)
        assert runtime.reset is not None
        await runtime.reset
        core.extensions = {"private": runtime}
        await world.on()
        assert world.security.privacy.mode.value == "private"

        handlers = CoreHandlers(core)  # type: ignore[arg-type]
        await handlers.privacy_set(
            SimpleNamespace(role="dashboard"),  # type: ignore[arg-type]
            PrivacySet(mode=level, confirmed=True),  # type: ignore[arg-type]
        )

        assert world.session.active is False
        assert world.security.privacy.mode.value == level
        assert world.state.get("privacy.mode") == level
    finally:
        world.close()


@pytest.mark.parametrize(
    ("before", "text", "follow_up", "after"),
    [
        (True, "private mode off", True, True),
        (True, "private mode off", False, False),
        (False, "private mode on", True, False),
        (False, "private mode on", False, True),
    ],
)
async def test_a_follow_up_without_the_name_switches_nothing(
    tmp_path: Path, before: bool, text: str, follow_up: bool, after: bool
) -> None:
    world = World(tmp_path)
    try:
        runtime = install(
            SimpleNamespace(
                security=world.security,
                orchestrator=world.orchestrator,
                state=world.state,
                registry=RequestRegistry(),
                config=SimpleNamespace(identity=SimpleNamespace(ui_language="en")),
            )
        )
        assert runtime.reset is not None
        await runtime.reset
        if before:
            await world.on()

        await world.orchestrator.handle_text(
            text, speak=False, channel=VOICE_CHANNEL, follow_up=follow_up
        )

        assert world.security.privacy.private_session is after
        assert world.router.requests == []
    finally:
        world.close()
