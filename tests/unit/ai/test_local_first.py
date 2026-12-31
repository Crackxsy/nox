"""Everyday turns go to the local model; Claude gets the hard ones and the ones asked for by name."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from nox.ai.base import AiRequest, AiRole
from nox.ai.config import AiConfig, load_ai_config
from nox.ai.escalation import EscalationPolicy
from nox.ai.providers.rules import RulesProvider
from nox.ai.router import DefaultRouter
from nox.core.boot.greeting import greeting_text
from nox.core.config import NoxConfig
from nox.core.events import HealthChanged, HealthStatus

from .conftest import FakeBus, FakeProvider, make_request

REPO = Path(__file__).resolve().parents[3]


class Recording(FakeProvider):
    """A fake that keeps the requests it was asked."""

    def __init__(self, pid: str, **kw: object) -> None:
        super().__init__(pid, **kw)  # type: ignore[arg-type]
        self.requests: list[AiRequest] = []

    async def stream(self, request: AiRequest):  # type: ignore[no-untyped-def]
        self.requests.append(request)
        async for chunk in super().stream(request):
            yield chunk


def shipped_router(local: FakeProvider, cloud: FakeProvider, **cfg: object) -> DefaultRouter:
    config = load_ai_config(REPO / "config" / "defaults.yaml").router.model_copy(update=cfg)
    return DefaultRouter([RulesProvider(), local, cloud], FakeBus(), config)


async def answer(router: DefaultRouter, request: AiRequest) -> str:
    return "".join([chunk.delta async for chunk in router.stream(request)])


@pytest.mark.parametrize(
    "router_config",
    [
        AiConfig().router,
        load_ai_config(REPO / "config" / "defaults.yaml").router,
    ],
    ids=["built-in", "shipped"],
)
def test_the_local_model_comes_first_and_claude_first_only_for_hard_turns(router_config) -> None:  # type: ignore[no-untyped-def]
    assert router_config.chain_for(AiRole.CHAT) == ["ollama", "claude_code", "rules"]
    assert router_config.chain_for(AiRole.BACKGROUND) == ["ollama", "claude_code", "rules"]
    assert router_config.chain_for(AiRole.REASON) == ["claude_code", "ollama", "rules"]
    assert router_config.chain_for(AiRole.CODE) == ["claude_code"]


def test_the_core_configuration_ships_the_same_order() -> None:
    assert NoxConfig().ai.router.fallback_chain == ["ollama", "claude_code", "rules"]
    assert NoxConfig().ai.providers.claude_code.allow_paid_usage is False


async def test_an_everyday_turn_never_reaches_the_cloud() -> None:
    local = Recording("ollama", text="lokal")
    cloud = Recording("claude_code", local=False, text="cloud")

    assert await answer(shipped_router(local, cloud), make_request()) == "lokal"
    assert cloud.requests == []


@pytest.mark.parametrize(
    "local",
    [
        lambda: Recording("ollama", status=HealthStatus.UNAVAILABLE),
        lambda: Recording("ollama", error=RuntimeError("down")),
        lambda: Recording("ollama", delay_s=30.0),
    ],
    ids=["absent", "failing", "hanging"],
)
async def test_without_an_answering_local_model_claude_answers_and_is_told_why(local) -> None:  # type: ignore[no-untyped-def]
    cloud = Recording("claude_code", local=False, text="cloud")
    router = shipped_router(local(), cloud, first_chunk_timeout_s=0.2)

    assert await answer(router, make_request(timeout_s=3.0)) == "cloud"
    assert cloud.requests[0].metadata["cloud_reason"] == "chat:local_unavailable"


async def test_the_reason_of_an_escalation_travels_to_the_cloud_call() -> None:
    cloud = Recording("claude_code", local=False, text="cloud")
    router = shipped_router(Recording("ollama"), cloud)
    request = make_request(role=AiRole.REASON, metadata={"escalation": "asked_claude"})

    await answer(router, request)

    assert cloud.requests[0].metadata["cloud_reason"] == "reason:asked_claude"


async def test_a_chain_the_user_set_cloud_first_is_kept_and_named() -> None:
    cloud = Recording("claude_code", local=False, text="cloud")
    router = shipped_router(
        Recording("ollama"), cloud, fallback_chain=["claude_code", "ollama", "rules"]
    )

    assert await answer(router, make_request()) == "cloud"
    assert cloud.requests[0].metadata["cloud_reason"] == "chat:configured_first"


async def test_privacy_still_keeps_the_cloud_out_when_the_local_model_fails() -> None:
    cloud = Recording("claude_code", local=False, text="cloud")
    router = shipped_router(Recording("ollama", error=RuntimeError("down")), cloud)

    await answer(router, make_request(privacy_mode="private"))

    assert cloud.requests == []


@pytest.mark.parametrize(
    "text",
    [
        "Frag Claude, wie spät es in Tokio ist",
        "frag mal bitte Claude nach einem Rezept",
        "Ask Claude about this",
        "nimm Claude dafür",
    ],
)
def test_asking_for_claude_by_name_takes_the_reasoning_chain(text: str) -> None:
    decision = EscalationPolicy().decide(text, relevance=1.0)
    assert (decision.role, decision.reason) == (AiRole.REASON, "asked_claude")


@pytest.mark.parametrize("text", ["Frag nicht Claude", "Wer war Claude Monet?", "frag Klaus"])
def test_merely_naming_claude_is_not_asking_it(text: str) -> None:
    assert EscalationPolicy().decide(text, relevance=1.0).role is AiRole.CHAT


def _health(status: HealthStatus, component: str, reason: str) -> HealthChanged:
    return HealthChanged(component=component, status=status, reason=reason)


def test_the_greeting_says_that_claude_stands_in_for_the_local_model() -> None:
    health = {
        "ai.ollama": _health(HealthStatus.UNAVAILABLE, "ai.ollama", "unreachable"),
        "ai.claude_code": _health(HealthStatus.AVAILABLE, "ai.claude_code", "ok"),
    }
    text = greeting_text("de", health, ["ollama", "claude_code", "rules"])
    assert "Claude" in text and "Abo" in text and "einfacher" not in text


def test_the_greeting_says_that_a_paid_login_is_not_used() -> None:
    health = {
        "ai.ollama": _health(HealthStatus.UNAVAILABLE, "ai.ollama", "unreachable"),
        "ai.claude_code": _health(
            HealthStatus.UNAVAILABLE, "ai.claude_code", "paid_login_blocked"
        ),
        "ai.rules": _health(HealthStatus.AVAILABLE, "ai.rules", "ok"),
    }
    text = greeting_text("de", health, ["ollama", "claude_code", "rules"])
    assert "kostet" in text.lower()
