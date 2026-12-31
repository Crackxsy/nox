"""Saying no to Claude never escalates - not by name, not through a later sentence that would
otherwise count, and not through the fallback when no local model answers."""

from __future__ import annotations

import pytest

from nox.ai.base import AiRole
from nox.ai.config import AiConfig
from nox.ai.errors import NoProviderAvailableError
from nox.ai.escalation import ASKED_CLAUDE, DECLINED_CLAUDE, EscalationPolicy
from nox.ai.router import DefaultRouter

from .conftest import FakeBus, FakeProvider, make_request

LONG = " ".join(["Wort"] * 30)

DECLINED = [
    "Frag Claude nicht",
    "Frag bitte nicht Claude",
    "Frag Claude bitte nicht.",
    "Du sollst Claude nicht fragen",
    "Don't ask Claude",
    "Do not ask Claude about this",
    "Never use Claude for that",
    "Lass Claude aus dem Spiel",
    "Lass Claude da raus",
    "Leave Claude out of this",
    "Beantworte das ohne Claude",
    "Without Claude, please",
    "Kein Claude",
    "Frag Claude nicht. Denk gründlich nach.",
    "Ohne Claude! Think hard about it.",
    f"Lass Claude aus dem Spiel. {LONG}",
    f"Denk nach, aber ohne Claude, {LONG}",
]


@pytest.mark.parametrize("text", DECLINED)
def test_a_no_to_claude_never_escalates(text: str) -> None:
    decision = EscalationPolicy().decide(text, relevance=0.0)
    assert (decision.role, decision.reason) == (AiRole.CHAT, DECLINED_CLAUDE)


@pytest.mark.parametrize(
    "text",
    [
        "Frag Claude",
        "Frag mal bitte Claude, was das ist",
        "Ich weiß es nicht, frag Claude",
        "Frag nicht lange, frag Claude",
        "Ask Claude why it does not start",
        "Frag Claude, warum das nicht geht",
        "Lass das Claude machen",
    ],
)
def test_asking_for_claude_still_works(text: str) -> None:
    assert EscalationPolicy().decide(text, relevance=0.0).reason == ASKED_CLAUDE


async def test_a_declined_turn_does_not_fall_back_to_claude() -> None:
    claude = FakeProvider("claude_code", local=False)
    router = DefaultRouter([claude], FakeBus(), AiConfig().router)
    request = make_request(metadata={"escalation": DECLINED_CLAUDE})

    with pytest.raises(NoProviderAvailableError):
        await router.complete(request)
    with pytest.raises(NoProviderAvailableError):
        [c async for c in router.stream(request)]

    assert claude.complete_calls == claude.stream_calls == 0
