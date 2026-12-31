"""Words that may not be the user's own take no shortcut (a routine, a mode, a setting, music),
and a stop also ends what outlives the turn, like a computer-use session."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from nox.core.events import E, Event
from nox.core.orchestrator import VOICE_CHANNEL
from nox.node.hub.install.routes import install_node_routes
from tests.unit.fakes import make_orchestrator, wait_until
from tests.unit.node.support import FakeRegistry
from tests.unit.node.support_wiring import fake_services


class Shortcut:
    """Every kind of shortcut at once: it answers whatever it is asked."""

    def __init__(self) -> None:
        self.asked: list[str] = []

    def claims(self, text: str) -> bool:
        return True

    async def handle(self, text: str, language: str, conversation: str = "") -> str:
        self.asked.append(text)
        return "Erledigt."

    async def handle_from_satellite(self, text: str, language: str, **_: Any) -> str:
        self.asked.append(text)
        return "Erledigt."


@pytest.mark.parametrize("kind", ["preset_gate", "mode_gate", "settings_gate", "music_gate"])
@pytest.mark.parametrize("channel", [VOICE_CHANNEL, "chat:dashboard:1", "voice:node:kitchen"])
async def test_untrusted_words_take_no_shortcut(kind: str, channel: str) -> None:
    orch, _bus, router, _speaker, _turns = make_orchestrator()
    gate = Shortcut()
    setattr(orch, kind, gate)
    await orch.start()

    turn = await orch.handle_text("Feierabend", channel=channel, untrusted=True, speak=False)

    assert gate.asked == [] and not turn.fast_path and len(router.requests) == 1
    await orch.stop()


def hooked() -> tuple[Any, Any, list[str]]:
    orch, bus, *_ = make_orchestrator()
    ended: list[str] = []
    orch.add_user_stop_hook("session", lambda: ended.append("ended"))
    return orch, bus, ended


@pytest.mark.parametrize("phrase", ["Stopp", "Nox, abbrechen"])
@pytest.mark.parametrize("channel", [VOICE_CHANNEL, "chat:dashboard:1", "remote:phone"])
async def test_a_stop_ends_what_outlives_the_turn(phrase: str, channel: str) -> None:
    orch, _, ended = hooked()
    await orch.start()

    await orch.handle_text(phrase, channel=channel, speak=False)

    assert ended == ["ended"]
    await orch.stop()


async def test_the_stop_phrase_the_worker_heard_ends_it_between_two_turns() -> None:
    orch, bus, ended = hooked()
    await orch.start()

    await bus.publish(Event(name=E.VOICE_STOP_PHRASE, payload={}, source="voice"))

    await wait_until(lambda: ended == ["ended"], what="the hook did not run")
    await orch.stop()


def test_the_node_wiring_hands_its_sessions_to_the_stop() -> None:
    hooks: dict[str, Any] = {}
    orchestrator = SimpleNamespace(
        add_fact_source=lambda _name, _source: None, add_user_stop_hook=hooks.__setitem__
    )
    core = fake_services(orchestrator=orchestrator)

    control = install_node_routes(core, FakeRegistry([]), None)  # type: ignore[arg-type]

    assert hooks == {"nodes": control.stop_sessions}


async def test_a_satellite_that_stops_nothing_leaves_it_running() -> None:
    orch, _, ended = hooked()
    await orch.start()

    await orch.handle_text("Stopp", channel="voice:node:kitchen", barge_in=False, speak=False)

    assert ended == []
    await orch.stop()


async def test_a_hook_that_fails_does_not_keep_the_others_from_running() -> None:
    orch, _, ended = hooked()

    def broken() -> None:
        raise RuntimeError("broken")

    orch.add_user_stop_hook("broken", broken)
    orch.add_user_stop_hook("after", lambda: ended.append("after"))
    await orch.start()

    turn = await orch.handle_text("Stopp", speak=False)

    assert turn.fast_path == "stop" and ended == ["ended", "after"]
    await orch.stop()
