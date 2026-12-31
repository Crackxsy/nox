"""The checks before a cloud call take time (`claude auth status`, starting a process). A privacy
switch that comes on meanwhile still counts: it is asked again right before starting and sending."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

import pytest

from nox.ai.config import AiConfig, ClaudeCodeConfig
from nox.ai.errors import CloudWithheldError, NoProviderAvailableError, NoProviderCause
from nox.ai.providers import claude_session
from nox.ai.providers.claude_code import ClaudeCodeProvider
from nox.ai.router import DefaultRouter
from nox.hands.senses import ClaudeVision, CloudRefusedError
from nox.skills import builder as builder_module
from nox.skills.builder import BuildRequest, ClaudeCodeSkillBuilder

from .conftest import FakeBus, make_request
from .test_claude_billing import provider as cli_provider
from .test_claude_billing import seen

SESSION_CLI = Path(__file__).parent / "fake_claude.py"
BLOCKED = "cloud blocked by privacy mode private"


class Privacy:
    def __init__(self) -> None:
        self.private = False

    def gate(self, _request: object = None) -> str:
        return BLOCKED if self.private else ""


def switch_during_the_login_check(
    p: ClaudeCodeProvider, privacy: Privacy, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def check() -> str:
        privacy.private = True
        return ""

    monkeypatch.setattr(p, "billing_refusal", check)


@pytest.mark.parametrize("during", ["login", "spawn"])
async def test_a_one_shot_call_is_not_sent_after_a_privacy_switch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, during: str
) -> None:
    privacy, p = Privacy(), cli_provider(tmp_path)
    p.set_cloud_gate(privacy.gate)
    if during == "login":
        switch_during_the_login_check(p, privacy, monkeypatch)
    else:
        spawn = p._spawn

        async def slow_spawn(args: list[str]) -> Any:
            proc = await spawn(args)
            privacy.private = True
            return proc

        monkeypatch.setattr(p, "_spawn", slow_spawn)

    with pytest.raises(CloudWithheldError, match="privacy mode"):
        await p.complete(make_request())

    assert seen(tmp_path) == []


def session_provider(tmp_path: Path, log: Path) -> ClaudeCodeProvider:
    import os

    return ClaudeCodeProvider(
        ClaudeCodeConfig(),
        env={**os.environ, "FAKE_LOG": str(log)},
        command_override=[sys.executable, str(SESSION_CLI)],
        workdir=tmp_path / "claude",
    )


def messages_sent(log: Path) -> list[str]:
    if not log.exists():
        return []
    entries = [json.loads(line) for line in log.read_text("utf-8").splitlines()]
    return [e["in"]["message"]["content"] for e in entries if e.get("in", {}).get("type") == "user"]


@pytest.mark.parametrize("during", ["login", "set_model"])
async def test_a_conversation_turn_is_not_sent_after_a_privacy_switch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, during: str
) -> None:
    monkeypatch.setenv("FAKE_LOG", str(tmp_path / "log"))
    privacy, p = Privacy(), session_provider(tmp_path, tmp_path / "log")
    p.conversation._also_inherit = frozenset({"FAKE_LOG"})
    p.set_cloud_gate(privacy.gate)
    if during == "login":
        switch_during_the_login_check(p, privacy, monkeypatch)
    else:
        original = claude_session.ClaudeSession.set_model

        async def set_model(session: claude_session.ClaudeSession, model: str) -> None:
            await original(session, model)
            privacy.private = True

        monkeypatch.setattr(claude_session.ClaudeSession, "set_model", set_model)
    request = make_request("Geheim", metadata={"session_id": "c"})
    try:
        with pytest.raises(CloudWithheldError):
            [c async for c in p.stream(request)]
        assert messages_sent(tmp_path / "log") == []

        monkeypatch.undo()
        privacy.private = False
        text = "".join([c.delta async for c in p.stream(request)])
        assert text == "Hallo Welt."  # the session is still good
    finally:
        await p.conversation.close()


async def test_the_router_hands_the_provider_the_live_decision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    allowed = {"cloud": True}
    p = cli_provider(tmp_path)
    router = DefaultRouter(
        [p], FakeBus(), AiConfig().router, cloud_allowed=lambda: allowed["cloud"]
    )

    async def check() -> str:
        allowed["cloud"] = False
        return ""

    monkeypatch.setattr(p, "billing_refusal", check)

    with pytest.raises(NoProviderAvailableError) as told:
        await router.complete(make_request())
    with pytest.raises(NoProviderAvailableError):
        allowed["cloud"] = True
        [c async for c in router.stream(make_request())]

    assert told.value.cause is NoProviderCause.PRIVACY and seen(tmp_path) == []

    monkeypatch.undo()  # a switch back: Claude is not shut out for having been withheld
    allowed["cloud"] = True
    assert (await router.complete(make_request())).text == "Echo fertig"


FAKE_CLI = r"""
import json, os, sys
if sys.argv[1:3] == ["auth", "status"]:
    print(json.dumps({"loggedIn": True, "authMethod": "claude.ai"})); sys.exit(0)
data = sys.stdin.read()
if data:
    open(os.environ["FAKE_SEEN"], "a").write("sent\n")
print(json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": "ok"}))
"""


@pytest.fixture
def cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    script = tmp_path / "cli.py"
    script.write_text(FAKE_CLI, encoding="utf-8")
    monkeypatch.setenv("FAKE_SEEN", str(tmp_path / "seen"))
    return [sys.executable, str(script)]


@pytest.mark.parametrize("during", ["login", "spawn"])
async def test_a_picture_is_not_sent_after_a_privacy_switch(
    cli: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, during: str
) -> None:
    privacy = Privacy()
    spawn = asyncio.create_subprocess_exec

    async def check() -> str:
        privacy.private = privacy.private or during == "login"
        return ""

    async def slow_spawn(*args: Any, **kwargs: Any) -> Any:
        proc = await spawn(*args, **kwargs)
        privacy.private = True
        return proc

    if during == "spawn":
        monkeypatch.setattr(asyncio, "create_subprocess_exec", slow_spawn)
    vision = ClaudeVision(lambda: list(cli), refusal=check)

    with pytest.raises(CloudRefusedError, match="privacy"):
        await vision.describe(b"png", "Was?", lambda: privacy.gate() or None)

    assert not (tmp_path / "seen").exists()


@pytest.mark.parametrize("during", ["login", "spawn"])
async def test_a_skill_build_does_not_start_after_a_privacy_switch(
    cli: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, during: str
) -> None:
    privacy = Privacy()
    builder = ClaudeCodeSkillBuilder(
        command="claude", allows_cloud=lambda: not privacy.private, max_turns=1, timeout_s=30
    )
    monkeypatch.setattr(builder, "_argv", lambda: list(cli))
    monkeypatch.setattr(builder, "_executable", lambda: cli[0])
    check = builder_module.login_refusal
    spawn = asyncio.create_subprocess_exec

    async def slow_check(*args: Any, **kwargs: Any) -> Any:
        answer = await check(*args, **kwargs)
        privacy.private = True
        return answer

    async def slow_spawn(*args: Any, **kwargs: Any) -> Any:
        proc = await spawn(*args, **kwargs)
        if "auth" not in args:
            privacy.private = True
        return proc

    if during == "login":
        monkeypatch.setattr(builder_module, "login_refusal", slow_check)
    else:
        monkeypatch.setattr(asyncio, "create_subprocess_exec", slow_spawn)

    outcome = await builder.build(BuildRequest("weather", "Wetter", tmp_path / "work"))

    assert not outcome.ok and "privacy" in outcome.message
    assert not (tmp_path / "seen").exists()
