"""Where the orchestrator asks the home gate: the owner's own words, never a satellite's, a
follow-up's, words of unknown origin or words the recogniser hardly trusts."""

from __future__ import annotations

from typing import Any

import pytest

from nox.core.orchestrator import VOICE_CHANNEL
from nox.home.install import install
from tests.unit.fakes import make_orchestrator as make


class Gate:
    def __init__(self) -> None:
        self.asked: list[tuple[str, str, str]] = []

    async def handle(self, text: str, language: str, conversation: str) -> str | None:
        self.asked.append((text, language, conversation))
        return "Licht aus." if text == "Licht aus" else None


@pytest.mark.parametrize("channel", [VOICE_CHANNEL, "chat:dashboard:1"])
async def test_a_home_command_is_answered_without_a_model(channel: str) -> None:
    orch, _bus, router, _speaker, _turns = make()
    orch.home_gate = gate = Gate()
    await orch.start()

    turn = await orch.handle_text("Licht aus", language="de", channel=channel, speak=False)

    assert turn.response == "Licht aus." and turn.fast_path == "home"
    assert router.requests == []
    assert gate.asked == [("Licht aus", "de", turn.conversation)]
    await orch.stop()


async def test_what_the_gate_leaves_goes_to_the_model() -> None:
    orch, _bus, router, _speaker, _turns = make()
    orch.home_gate = Gate()
    await orch.start()
    await orch.handle_text("Erzähl mir etwas", channel=VOICE_CHANNEL, speak=False)
    assert len(router.requests) == 1
    await orch.stop()


@pytest.mark.parametrize(
    "kw",
    [
        {"channel": "voice:node:kitchen"},
        {"channel": VOICE_CHANNEL, "follow_up": True},
        {"channel": "chat:dashboard:1", "untrusted": True},
        {"channel": VOICE_CHANNEL, "unsure": True},
    ],
)
async def test_words_that_may_not_be_the_owners_or_were_heard_unsurely_never_reach_it(
    kw: dict[str, Any],
) -> None:
    orch, _bus, router, _speaker, _turns = make()
    orch.home_gate = gate = Gate()
    await orch.start()
    await orch.handle_text("Licht aus", speak=False, **kw)
    assert gate.asked == [] and len(router.requests) == 1
    await orch.stop()


def test_the_extension_gives_the_orchestrator_the_gate() -> None:
    from types import SimpleNamespace

    from nox.core.config import HomeConfig
    from nox.home.gate import HomeGate
    from nox.ipc.dispatch import RequestRegistry

    orchestrator = SimpleNamespace(home_gate=None)
    core = SimpleNamespace(
        config=SimpleNamespace(home=HomeConfig()),
        tool_executor=SimpleNamespace(),
        tool_registry=SimpleNamespace(get=lambda _name: None),
        registry=RequestRegistry(),
        security=SimpleNamespace(secrets=None, egress=None),
        state=SimpleNamespace(get=lambda _path: "companion"),
        orchestrator=orchestrator,
    )
    install(core)
    assert isinstance(orchestrator.home_gate, HomeGate)
