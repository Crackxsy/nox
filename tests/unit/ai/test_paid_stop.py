"""Going on would be billed (extra usage, an API key): every way to Claude ends its process at
once, and none starts a new one until the plan resets. Fake CLI throughout."""

from __future__ import annotations

import asyncio
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

import psutil
import pytest

from nox.ai.billing import CostKind
from nox.ai.cloudlog import CloudCall
from nox.ai.config import AiConfig, ClaudeCodeConfig
from nox.ai.errors import ProviderLimitedError
from nox.ai.providers.claude_code import ClaudeCodeProvider
from nox.ai.router import DefaultRouter
from nox.core.boot.ai import record_coding_sessions
from nox.core.events import E, Event
from nox.hands.senses import ClaudeVision, CloudRefusedError
from nox.skills.builder import BuildRequest, ClaudeCodeSkillBuilder

from .conftest import FakeBus, make_request

NOW = datetime(2026, 3, 10, 12, 0, tzinfo=UTC)

FAKE_CLI = r"""
import json, os, sys, time
args = sys.argv[1:]
if "--version" in args:
    print("9.9.9 (fake)"); sys.exit(0)
if args[:2] == ["auth", "status"]:
    print(json.dumps({"loggedIn": True, "authMethod": "claude.ai"})); sys.exit(0)
sys.stdin.read()
open(os.environ["FAKE_PIDS"], "a").write(str(os.getpid()) + "\n")
def emit(obj):
    sys.stdout.write(json.dumps(obj) + "\n"); sys.stdout.flush()
mode = os.environ.get("FAKE_MODE", "ok")
emit({"type": "system", "subtype": "init", "model": "fake-model", "session_id": "s",
      "apiKeySource": "ANTHROPIC_API_KEY" if mode == "key" else "none"})
if mode == "overage":
    emit({"type": "rate_limit_event",
          "rate_limit_info": {"status": "allowed", "isUsingOverage": True}})
if mode not in ("ok", "long"):
    time.sleep(30)
emit({"type": "result", "subtype": "success", "is_error": False,
      "result": "x" * 200_000 if mode == "long" else "Ein Hund",
      "usage": {"input_tokens": 7, "output_tokens": 2}})
"""


async def gone(pid: int) -> None:
    """The killed process ends a moment after the kill; the fake would otherwise sleep 30 s."""
    async with asyncio.timeout(5):
        while psutil.pid_exists(pid):  # noqa: ASYNC110 - another process
            await asyncio.sleep(0.05)


class Rig:
    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        script = tmp_path / "cli.py"
        script.write_text(FAKE_CLI, encoding="utf-8")
        self.pids = tmp_path / "pids"
        monkeypatch.setenv("FAKE_PIDS", str(self.pids))
        self.monkeypatch = monkeypatch
        self.command = [sys.executable, str(script)]
        self.calls: list[CloudCall] = []
        self.claude = ClaudeCodeProvider(
            ClaudeCodeConfig(), command_override=self.command, now=lambda: NOW
        )
        self.work = tmp_path / "work"

    def started(self) -> list[int]:
        return [int(x) for x in self.pids.read_text().split()] if self.pids.exists() else []

    async def picture(self) -> str:
        vision = ClaudeVision(
            lambda: list(self.command),
            refusal=self.claude.billing_refusal,
            recorder=self.calls.append,
            guard=self.claude,
        )
        return await vision.describe(b"png", "Was?")

    async def skill(self) -> object:
        builder = ClaudeCodeSkillBuilder(
            command="claude",
            allows_cloud=lambda: True,
            max_turns=2,
            timeout_s=60,
            recorder=self.calls.append,
            guard=self.claude,
        )
        builder._argv = lambda: list(self.command)  # type: ignore[method-assign]
        builder._executable = lambda: self.command[0]  # type: ignore[method-assign]
        return await builder.build(BuildRequest("weather", "Wetter", self.work))


@pytest.fixture
def rig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Rig:
    return Rig(tmp_path, monkeypatch)


@pytest.mark.parametrize(
    ("mode", "cost"), [("overage", CostKind.EXTRA_USAGE), ("key", CostKind.API)]
)
async def test_a_picture_that_would_be_billed_is_cut_off(
    rig: Rig, mode: str, cost: CostKind
) -> None:
    rig.monkeypatch.setenv("FAKE_MODE", mode)

    with pytest.raises(CloudRefusedError, match="billed"):
        async with asyncio.timeout(20):
            await rig.picture()

    (pid,) = rig.started()
    await gone(pid)
    assert [c.cost for c in rig.calls] == [cost]


@pytest.mark.parametrize(
    ("mode", "cost"), [("overage", CostKind.EXTRA_USAGE), ("key", CostKind.API)]
)
async def test_a_skill_build_that_would_be_billed_is_cut_off(
    rig: Rig, mode: str, cost: CostKind
) -> None:
    rig.monkeypatch.setenv("FAKE_MODE", mode)

    async with asyncio.timeout(20):
        outcome = await rig.skill()

    assert not outcome.ok and "billed" in outcome.message  # type: ignore[attr-defined]
    (pid,) = rig.started()
    await gone(pid)
    assert [c.cost for c in rig.calls] == [cost]


async def test_after_extra_usage_nothing_new_is_started_anywhere(rig: Rig) -> None:
    rig.claude.note_billed(CostKind.EXTRA_USAGE, None)

    with pytest.raises(CloudRefusedError, match="limit"):
        await rig.picture()
    outcome = await rig.skill()
    with pytest.raises(ProviderLimitedError):
        await rig.claude.complete(make_request())

    assert not outcome.ok and "limit" in outcome.message  # type: ignore[attr-defined]
    assert rig.started() == []


async def test_what_another_way_to_claude_ran_into_is_announced(rig: Rig) -> None:
    bus = FakeBus()
    DefaultRouter([rig.claude], bus, AiConfig().router)

    rig.claude.note_billed(CostKind.EXTRA_USAGE, None)
    await asyncio.sleep(0.05)

    (event,) = [e for e in bus.published if e.name == E.AI_PROVIDER_LIMITED]
    assert event.payload["provider"] == "claude_code" and event.payload["kind"] == "overage"


async def test_extra_usage_in_a_coding_session_reaches_the_provider(rig: Rig) -> None:
    bus = FakeBus()
    record_coding_sessions(bus, rig.calls.append, on_billed=rig.claude.note_billed)

    await bus.publish(Event(name=E.CODING_SESSION_STARTED, payload={"session_id": "a"}))
    failed = {"session_id": "a", "reason": "stopped", "cost": "extra_usage"}
    await bus.publish(Event(name=E.CODING_SESSION_FAILED, payload=failed))

    limit = rig.claude.active_limit()
    assert limit is not None and limit.kind == "overage"


def test_the_shared_rule_is_one_place() -> None:
    from nox.ai.billing import billed_by
    from nox.ai.providers.claude_stream import ClaudeStreamParser

    parser = ClaudeStreamParser()
    event = {"type": "rate_limit_event", "rate_limit_info": {"isUsingOverage": True}}
    item = parser.feed(json.dumps(event))

    assert item is not None
    assert billed_by(item, allow_paid=False) is CostKind.EXTRA_USAGE
    assert billed_by(item, allow_paid=True) is None


async def test_a_skill_build_takes_a_line_longer_than_the_pipe_default(rig: Rig) -> None:
    # One stream-json line holds a whole answer or tool result: far more than asyncio's 64 KiB.
    rig.monkeypatch.setenv("FAKE_MODE", "long")

    async with asyncio.timeout(20):
        outcome = await rig.skill()

    assert outcome.ok, outcome.message  # type: ignore[attr-defined]
    assert rig.calls[0].outcome == "ok"
