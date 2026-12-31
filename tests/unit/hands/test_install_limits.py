"""The two limits `nox.hands.install` keeps while Nox runs: the Home Assistant host stays refused
after it moves to another address, and the weaker sandbox is accepted only until its date."""

from __future__ import annotations

import asyncio
import ipaddress
import threading
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from nox.ai.config import OllamaConfig
from nox.core.config import HomeConfig
from nox.core.config.hands import HandsConfig
from nox.hands import install as hands
from nox.sandbox.netguard import BlockedAddress
from tests.unit.fakes import wait_until

TODAY = date(2031, 3, 10)
# Literals only: nothing here connects or looks anything up.
FIRST, SECOND = "93.184.215.14", "1.1.1.1"


def _config(**hand: Any) -> Any:
    return SimpleNamespace(
        hands=HandsConfig(web_enabled=False, browser_enabled=False, senses_enabled=False, **hand),
        home=HomeConfig(host="home.example.org"),
        warnings=[],
    )


@pytest.fixture
def lookup(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The address the Home Assistant name currently has; assign `[0]` to move it."""
    current = [FIRST]

    def resolve(_host: str, _port: int) -> list[Any]:
        if not current[0]:
            raise OSError("no such host")
        return [ipaddress.ip_address(current[0])]

    monkeypatch.setattr(hands, "resolve_all", resolve)
    return current


def _refused(guard: Any, address: str) -> bool:
    try:
        guard.check_addresses("other.example.org", [ipaddress.ip_address(address)])
    except BlockedAddress:
        return True
    return False


def test_a_new_home_assistant_address_is_refused_too(
    lookup: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(hands, "HA_LOOKUP_TTL_S", 0.0)
    guard = hands._net_guard(_config())
    assert _refused(guard, FIRST) and not _refused(guard, SECOND)
    lookup[0] = SECOND
    assert _refused(guard, SECOND)
    assert _refused(guard, FIRST), "an address it had stays refused"
    lookup[0] = ""
    assert _refused(guard, SECOND), "a failed lookup forgets nothing"


class _NoRetention:
    def __init__(self, *_args: Any) -> None:
        pass

    def start(self) -> None:
        pass

    def close(self) -> None:
        pass


def _factory(monkeypatch: pytest.MonkeyPatch, config: Any) -> tuple[Any, list[dict[str, Any]], Any]:
    built: list[dict[str, Any]] = []
    captured: list[Any] = []
    checks: list[Any] = []

    def make(**kwargs: Any) -> object:
        built.append(kwargs)
        return object()

    monkeypatch.setattr(hands, "make_sandbox", make)
    monkeypatch.setattr(
        hands, "register_shell_tools", lambda _r, factory, _s: captured.append(factory)
    )
    monkeypatch.setattr(hands, "CaptureRetention", _NoRetention)
    monkeypatch.setattr(hands, "trusted_folder", lambda _p: Path("."))
    config.paths = SimpleNamespace(runtime_dir=".")
    core = SimpleNamespace(
        config=config,
        tool_registry=object(),
        security=None,
        db=None,
        health=SimpleNamespace(add_check=checks.append),
    )
    hands.install(core)
    return captured[0], built, checks


def test_the_sandbox_follows_the_address(
    lookup: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(hands, "HA_LOOKUP_TTL_S", 0.0)
    factory, built, _checks = _factory(monkeypatch, _config())
    first = factory()
    assert factory() is first
    lookup[0] = SECOND
    assert factory() is not first
    assert built[-1]["home_assistant_ips"] == {FIRST, SECOND}


async def test_the_weak_sandbox_ends_with_its_date(
    lookup: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    today = [TODAY]
    monkeypatch.setattr(hands, "_today", lambda: today[0])
    monkeypatch.setattr("nox.core.config.hands._today", lambda: today[0])
    config = _config(accept_weak_sandbox=True, accept_weak_sandbox_until=str(TODAY))
    factory, built, checks = _factory(monkeypatch, config)
    factory()
    assert built[-1]["accept_weak"] is True
    check = next(c for c in checks if c.name == "sandbox")
    status, _reason = await check.probe()
    assert status.value == "limited", "the weaker mode is visible while it runs"
    today[0] = TODAY + timedelta(days=1)
    factory()
    assert built[-1]["accept_weak"] is False


@pytest.mark.parametrize(
    "until", ["", str(TODAY - timedelta(days=1)), str(TODAY + timedelta(days=8))]
)
def test_the_weak_sandbox_needs_a_near_date(monkeypatch: pytest.MonkeyPatch, until: str) -> None:
    monkeypatch.setattr("nox.core.config.hands._today", lambda: TODAY)
    config = HandsConfig(accept_weak_sandbox=True, accept_weak_sandbox_until=until)
    # Off for every reader of the plain switch as well (MCP servers read it).
    assert config.accept_weak_sandbox is False
    assert "accept_weak_sandbox_until" in config.weak_sandbox_notice()


def test_a_date_written_without_quotes_counts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("nox.core.config.hands._today", lambda: TODAY)
    config = HandsConfig(accept_weak_sandbox=True, accept_weak_sandbox_until=TODAY)  # type: ignore[arg-type]
    assert config.accept_weak_sandbox is True


def test_a_date_that_is_none_is_rejected() -> None:
    with pytest.raises(ValueError, match="accept_weak_sandbox_until"):
        HandsConfig(accept_weak_sandbox_until="soon")


def test_without_the_weak_sandbox_nothing_is_said() -> None:
    assert HandsConfig().weak_sandbox_notice() == ""


async def test_the_address_is_looked_up_beside_the_event_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A name server that is slow to answer must not hold up everything else Nox does."""
    looked_up_on: list[int] = []
    current = [FIRST]

    def resolve(_host: str, _port: int) -> list[Any]:
        looked_up_on.append(threading.get_ident())
        return [ipaddress.ip_address(current[0])]

    monkeypatch.setattr(hands, "resolve_all", resolve)
    monkeypatch.setattr(hands, "HA_LOOKUP_TTL_S", 0.01)
    monkeypatch.setattr(hands, "CaptureRetention", _NoRetention)
    monkeypatch.setattr(hands, "trusted_folder", lambda _p: Path("."))
    monkeypatch.setattr(hands, "make_sandbox", lambda **_k: object())
    seen: list[Any] = []
    monkeypatch.setattr(hands, "register_shell_tools", lambda _r, factory, _s: seen.append(factory))
    config = _config()
    config.paths = SimpleNamespace(runtime_dir=".")
    core = SimpleNamespace(config=config, tool_registry=object(), security=None, db=None)
    runtime = hands.install(core)
    try:
        at_start = len(looked_up_on)
        current[0] = SECOND
        await wait_until(lambda: len(looked_up_on) > at_start, what="the next look-up")
        await asyncio.sleep(0.05)
        seen[0]()  # asks for the addresses, on the loop
        assert threading.get_ident() not in looked_up_on[at_start:]
    finally:
        await runtime.stop()
    after = len(looked_up_on)
    await asyncio.sleep(0.05)
    assert len(looked_up_on) == after, "stopped with the extension"


@pytest.mark.parametrize("game_running", [True, False])
def test_local_vision_leaves_the_graphics_memory_to_a_running_game(
    tmp_path: Path, game_running: bool
) -> None:
    ollama = OllamaConfig(gpu_allowed_modes=["companion", "work"])
    core = SimpleNamespace(
        config=SimpleNamespace(
            ai=SimpleNamespace(providers=SimpleNamespace(ollama=ollama)),
            hands=SimpleNamespace(vision_model=""),
        ),
        security=SimpleNamespace(egress=SimpleNamespace(client=lambda **_kwargs: None)),
        # The mode stays "work" while a game runs (`nox.rl.services`).
        state=SimpleNamespace(state=SimpleNamespace(assistant=SimpleNamespace(mode="work"))),
        ai_providers=[
            SimpleNamespace(info=SimpleNamespace(id="ollama"), game_running=game_running)
        ],
        bus=None,
    )

    senses = hands._build_senses(core, tmp_path, tmp_path, privacy=None)  # noqa: SLF001

    vision = cast("Any", senses.local_vision).__self__
    assert vision._gpu_allowed() is not game_running  # noqa: SLF001


@pytest.mark.parametrize(("left", "says"), [(0, "available"), (2, "limited")])
async def test_left_behind_work_folders_show_on_the_health_page(
    lookup: list[str], monkeypatch: pytest.MonkeyPatch, left: int, says: str
) -> None:
    monkeypatch.setattr(hands.leftovers, "sweep", lambda: left)
    _factory_, _built, checks = _factory(monkeypatch, _config())

    status, _reason = await next(c for c in checks if c.name == "sandbox.leftovers").probe()

    assert status.value == says
