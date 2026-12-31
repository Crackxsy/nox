"""The work profile's promise holds for the conversation itself, not only for tools.

`cloud_allowed: false` and `memory_writes_allowed: false` used to stop cloud and memory *tools*;
the chat still went to the cloud model and was still stored.
"""

from __future__ import annotations

from collections.abc import Callable

import pytest
import yaml

from nox.ai.base import AiRequest, AiResponse
from nox.ai.config import RouterConfig
from nox.ai.errors import NoProviderAvailableError
from nox.ai.router import DefaultRouter
from nox.core.config import NoxConfig
from nox.core.events import E, Event
from nox.security.secrets import InMemorySecretStore
from nox.security.service import SecurityContext
from tests.unit.ai.conftest import FakeBus as AiBus
from tests.unit.ai.conftest import FakeProvider, make_request

from .conftest import DEFAULTS_YAML, PROFILES_DIR, FakeBus


@pytest.fixture
def context(build_security: Callable[..., SecurityContext]) -> SecurityContext:
    config = NoxConfig.model_validate(yaml.safe_load(DEFAULTS_YAML.read_text(encoding="utf-8")))
    return build_security(config, profiles_dir=PROFILES_DIR, secret_store=InMemorySecretStore())


@pytest.mark.parametrize(
    ("profile", "cloud", "memory"),
    [
        ("work", False, False),
        ("offline", False, True),
        ("companion", True, True),
        ("coding", True, True),
        ("stream", True, True),
        ("research", True, True),
        # Unchanged here: what the game profile's `cloud_allowed: false` means for the chat is
        # still the owner's to decide.
        ("rocket_league", True, True),
    ],
)
def test_what_each_profile_closes_for_the_conversation(
    context: SecurityContext, profile: str, cloud: bool, memory: bool
) -> None:
    context.engine.set_profile(profile, by="t")
    assert context.privacy.allows_cloud() is cloud
    assert context.privacy.allows_memory_write() is memory
    assert context.privacy.effective_capture().cloud is cloud


def test_leaving_work_opens_it_again(context: SecurityContext) -> None:
    context.engine.set_profile("work", by="t")
    context.engine.set_profile("companion", by="t")
    assert context.privacy.allows_cloud()
    assert context.privacy.allows_memory_write()


async def test_the_cloud_indicator_is_told_about_the_switch(
    build_security: Callable[..., SecurityContext], bus: FakeBus
) -> None:
    config = NoxConfig.model_validate(yaml.safe_load(DEFAULTS_YAML.read_text(encoding="utf-8")))
    context = build_security(
        config, profiles_dir=PROFILES_DIR, secret_store=InMemorySecretStore(), bus=bus
    )
    switched = Event(name=E.SYSTEM_MODE_CHANGED, payload={"previous": "a", "current": "b"})

    context.engine.set_profile("work", by="t")
    await bus.publish(switched)
    context.engine.set_profile("companion", by="t")
    await bus.publish(switched)
    await bus.publish(switched)  # nothing changed: nothing to say

    said = [e.payload["cloud"] for e in bus.published if e.name == E.PRIVACY_CAPTURE_CHANGED]
    assert said == [False, True]


async def test_a_running_request_never_falls_back_to_the_cloud_after_the_switch(
    context: SecurityContext,
) -> None:
    class SwitchingProvider(FakeProvider):
        async def complete(self, request: AiRequest) -> AiResponse:
            context.engine.set_profile("work", by="t")  # the owner switches mid-request
            raise RuntimeError("local model failed")

    cloud = FakeProvider("claude_code", local=False, text="from the cloud")
    local = SwitchingProvider("ollama")
    router = DefaultRouter(
        [local, cloud],
        AiBus(),
        RouterConfig(fallback_chain=["ollama", "claude_code"]),
        cloud_allowed=context.privacy.allows_cloud,
    )

    with pytest.raises(NoProviderAvailableError):
        await router.complete(make_request())
    assert cloud.complete_calls == 0
