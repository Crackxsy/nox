"""Private mode is local only: while it is on nothing goes to a cloud provider or off the machine.

It is not a second rule next to the privacy mode PRIVATE: the privacy service reports PRIVATE while
the switch is on, and the router, the network policy and the tools follow that. All text is made up.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from nox.ai.base import AiRole
from nox.ai.config import RouterConfig
from nox.ai.errors import NoProviderAvailableError, NoProviderCause
from nox.ai.router import DefaultRouter
from nox.core.events import E, HealthStatus
from nox.core.state import PrivacyMode
from nox.security.model import Decision, PermissionRequest, Risk
from nox.security.privacy import PrivacyService
from tests.unit.ai.conftest import FakeBus as AiBus
from tests.unit.ai.conftest import FakeProvider, make_request
from tests.unit.fakes import FakeBus
from tests.unit.private.test_private_sinks import World


@pytest.fixture
def bus() -> AiBus:
    return AiBus()


@pytest.mark.parametrize("level", [PrivacyMode.FULL, PrivacyMode.BALANCED])
async def test_the_mode_in_force_is_private_while_the_switch_is_on(level: PrivacyMode) -> None:
    privacy = PrivacyService(mode=level)
    assert privacy.allows_cloud() is True

    await privacy.set_private_session(True, by="dashboard")

    assert privacy.mode is PrivacyMode.PRIVATE
    assert privacy.configured_mode is level
    assert privacy.allows_cloud() is False
    assert privacy.state.mode is PrivacyMode.PRIVATE
    assert privacy.snapshot().mode is PrivacyMode.PRIVATE

    await privacy.set_private_session(False, by="dashboard")

    assert privacy.mode is level
    assert privacy.allows_cloud() is True


async def test_offline_stays_offline_and_the_chosen_level_survives_a_change() -> None:
    offline = PrivacyService(mode=PrivacyMode.OFFLINE)
    await offline.set_private_session(True, by="dashboard")
    assert offline.mode is PrivacyMode.OFFLINE

    privacy = PrivacyService(mode=PrivacyMode.BALANCED)
    await privacy.set_private_session(True, by="dashboard")
    await privacy.set_mode(PrivacyMode.PRIVATE, by="dashboard")
    await privacy.set_private_session(False, by="dashboard")
    assert privacy.mode is PrivacyMode.PRIVATE, "a level chosen meanwhile is kept"


async def test_the_switch_is_announced_like_any_privacy_change() -> None:
    bus = FakeBus()
    privacy = PrivacyService(mode=PrivacyMode.BALANCED, bus=bus)  # type: ignore[arg-type]

    assert await privacy.set_private_session(True, by="dashboard") is True
    assert await privacy.set_private_session(True, by="dashboard") is False

    changed = bus.of(E.PRIVACY_MODE_CHANGED)
    assert len(changed) == 1, "a repeated request announces nothing"
    assert (changed[0].payload["previous"], changed[0].payload["current"]) == (
        "balanced",
        "private",
    )
    assert bus.of(E.PRIVACY_CAPTURE_CHANGED)[-1].payload["cloud"] is False


def _router(bus: AiBus, privacy: PrivacyService, *providers: FakeProvider) -> DefaultRouter:
    return DefaultRouter(
        list(providers),
        bus,
        RouterConfig(fallback_chain=[p.pid for p in providers]),
        cloud_allowed=privacy.allows_cloud,
    )


@pytest.mark.parametrize("request_mode", ["balanced", "private"])
async def test_no_cloud_model_is_called_and_a_local_one_answers(
    bus: AiBus, request_mode: str
) -> None:
    privacy = PrivacyService(mode=PrivacyMode.BALANCED)
    await privacy.set_private_session(True, by="dashboard")
    cloud = FakeProvider("claude_code", local=False, text="cloud")
    local = FakeProvider("ollama", text="local")
    router = _router(bus, privacy, cloud, local)

    # "balanced" is a request built from state that has not caught up yet: the router's own
    # live check still keeps the cloud out.
    response = await router.complete(make_request(privacy_mode=request_mode))

    assert response.provider == "ollama"
    assert cloud.complete_calls == 0 and cloud.stream_calls == 0


@pytest.mark.parametrize("request_mode", ["balanced", "private"])
async def test_without_a_local_provider_nox_says_so_and_never_falls_back_to_the_cloud(
    bus: AiBus, request_mode: str
) -> None:
    privacy = PrivacyService(mode=PrivacyMode.BALANCED)
    await privacy.set_private_session(True, by="dashboard")
    cloud = FakeProvider("claude_code", local=False, text="cloud")
    down = FakeProvider("ollama", status=HealthStatus.UNAVAILABLE)
    router = _router(bus, privacy, cloud, down)

    with pytest.raises(NoProviderAvailableError) as raised:
        await router.complete(make_request(privacy_mode=request_mode))
    with pytest.raises(NoProviderAvailableError):
        async for _ in router.stream(make_request(privacy_mode=request_mode, request_id="r2")):
            pass

    assert raised.value.cause is NoProviderCause.PRIVACY
    assert cloud.complete_calls == 0 and cloud.stream_calls == 0


async def test_a_local_provider_that_fails_is_not_replaced_by_the_cloud(bus: AiBus) -> None:
    privacy = PrivacyService(mode=PrivacyMode.BALANCED)
    await privacy.set_private_session(True, by="dashboard")
    cloud = FakeProvider("claude_code", local=False)
    broken = FakeProvider("ollama", error=RuntimeError("down"))
    router = _router(bus, privacy, cloud, broken)

    with pytest.raises(NoProviderAvailableError):
        await router.complete(make_request(privacy_mode="private", role=AiRole.CHAT))

    assert cloud.complete_calls == 0


async def test_the_cloud_is_back_when_the_switch_is_off(bus: AiBus) -> None:
    privacy = PrivacyService(mode=PrivacyMode.BALANCED)
    await privacy.set_private_session(True, by="dashboard")
    await privacy.set_private_session(False, by="dashboard")
    cloud = FakeProvider("claude_code", local=False, text="cloud")
    router = _router(bus, privacy, cloud, FakeProvider("ollama"))

    response = await router.complete(make_request(privacy_mode="balanced"))

    assert response.provider == "claude_code"


async def test_the_state_the_router_reads_follows_the_switch(tmp_path: Path) -> None:
    world = World(tmp_path)
    try:
        await world.on()
        assert world.state.get("privacy.mode") == "private"
        await world.off()
        assert world.state.get("privacy.mode") == "balanced"
    finally:
        world.close()


async def test_no_request_leaves_the_machine_and_no_cloud_tool_runs(tmp_path: Path) -> None:
    world = World(tmp_path)
    try:
        await world.on()
        denied = world.security.egress.check("api.example.com", 443, method="POST")
        assert denied.allowed is False
        assert denied.rule_id == "privacy.private"

        request = PermissionRequest(
            agent="companion",
            tool="web.search",
            action="search",
            mode="companion",
            risk=Risk.LOW,
            network=True,
        )
        result = world.security.engine.preview(request)
        assert result.decision is Decision.DENY
        assert result.rule_id == "privacy.private.cloud"
    finally:
        world.close()


class _SwitchesPrivateModeOn(FakeProvider):
    """A local provider that fails, and private mode comes on while it is being asked."""

    def __init__(self, privacy: PrivacyService) -> None:
        super().__init__("ollama", error=RuntimeError("down"))
        self._privacy = privacy

    async def complete(self, request):  # type: ignore[no-untyped-def]
        await self._privacy.set_private_session(True, by="dashboard")
        return await super().complete(request)

    async def stream(self, request):  # type: ignore[no-untyped-def]
        await self._privacy.set_private_session(True, by="dashboard")
        async for chunk in super().stream(request):
            yield chunk


@pytest.mark.parametrize("streaming", [False, True])
async def test_a_switch_during_the_request_keeps_the_fallback_out_of_the_cloud(
    bus: AiBus, streaming: bool
) -> None:
    privacy = PrivacyService(mode=PrivacyMode.BALANCED)
    first = _SwitchesPrivateModeOn(privacy)
    cloud = FakeProvider("claude_code", local=False, text="cloud")
    router = _router(bus, privacy, first, cloud)

    with pytest.raises(NoProviderAvailableError) as raised:
        if streaming:
            async for _ in router.stream(make_request(privacy_mode="balanced")):
                pass
        else:
            await router.complete(make_request(privacy_mode="balanced"))

    assert privacy.private_session is True
    assert raised.value.cause is NoProviderCause.PRIVACY
    assert cloud.complete_calls == 0 and cloud.stream_calls == 0
