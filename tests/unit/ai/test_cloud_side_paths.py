"""The other ways to Claude - a picture, a self-built skill, a coding session - keep the same two
rules: subscription only unless switched on, and every call is recorded. Fake CLI throughout."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from nox.ai.billing import CostKind
from nox.ai.cloudlog import CloudCall
from nox.ai.config import AiConfig
from nox.core.boot.ai import build_providers, record_coding_sessions
from nox.core.events import E, Event, HealthStatus
from nox.core.health_reasons import provider_reason_code
from nox.hands.senses import ClaudeVision, CloudRefusedError
from nox.skills.builder import BuildRequest, ClaudeCodeSkillBuilder

from .conftest import FakeBus

FAKE = r"""
import json, os, sys
args = sys.argv[1:]
if args[:2] == ["auth", "status"]:
    print(json.dumps({"loggedIn": True, "authMethod": os.environ.get("FAKE_METHOD", "claude.ai")}))
    sys.exit(0)
sys.stdin.read()
with open(os.environ["FAKE_SEEN"], "a") as fh:
    fh.write(("ANTHROPIC_API_KEY" in os.environ and "key" or "nokey") + "\n")
print(json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": "Ein Hund",
                  "usage": {"input_tokens": 7, "output_tokens": 2}}))
"""


@pytest.fixture
def cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    script = tmp_path / "cli.py"
    script.write_text(FAKE, encoding="utf-8")
    monkeypatch.setenv("FAKE_SEEN", str(tmp_path / "seen"))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "made-up")
    return [sys.executable, str(script)]


async def test_a_picture_sent_to_claude_is_recorded(cli: list[str]) -> None:
    calls: list[CloudCall] = []

    async def allowed() -> str:
        return ""

    vision = ClaudeVision(
        lambda: list(cli),
        refusal=allowed,
        recorder=calls.append,
        cost=lambda: CostKind.SUBSCRIPTION,
    )

    assert await vision.describe(b"png", "Was ist das?") == "Ein Hund"

    (call,) = calls
    assert call.reason == "image_without_local_model" and call.outcome == "ok"
    assert call.chars_in > len("Was ist das?") and call.chars_out == len("Ein Hund")
    assert (call.input_units, call.output_units) == (7, 2)


async def test_a_picture_is_not_sent_on_a_paid_login(cli: list[str], tmp_path: Path) -> None:
    async def paid() -> str:
        return "paid login blocked"

    vision = ClaudeVision(lambda: list(cli), refusal=paid)

    with pytest.raises(CloudRefusedError):
        await vision.describe(b"png", "Was ist das?")
    assert not (tmp_path / "seen").exists()


def _builder(cli: list[str], calls: list[CloudCall], **kw: object) -> ClaudeCodeSkillBuilder:
    builder = ClaudeCodeSkillBuilder(
        command="claude",
        allows_cloud=lambda: True,
        max_turns=2,
        timeout_s=30,
        recorder=calls.append,
        **kw,  # type: ignore[arg-type]
    )
    builder._argv = lambda: list(cli)  # type: ignore[method-assign]
    builder._executable = lambda: cli[0]  # type: ignore[method-assign]  # no real CLI needed
    return builder


async def test_building_a_skill_is_recorded_and_gets_no_api_key(
    cli: list[str], tmp_path: Path
) -> None:
    calls: list[CloudCall] = []
    request = BuildRequest(skill_id="weather", intent="Wetter", work_dir=tmp_path / "work")

    outcome = await _builder(cli, calls).build(request)

    assert outcome.ok
    assert (tmp_path / "seen").read_text("utf-8").split() == ["nokey"]
    (call,) = calls
    assert (call.reason, call.cost, call.outcome) == ("skill_build", CostKind.SUBSCRIPTION, "ok")


async def test_a_skill_is_not_built_on_a_paid_login(
    cli: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_METHOD", "console")
    calls: list[CloudCall] = []
    request = BuildRequest(skill_id="weather", intent="Wetter", work_dir=tmp_path / "work")

    outcome = await _builder(cli, calls).build(request)

    assert not outcome.ok and "paid" in outcome.message
    assert calls == [] and not (tmp_path / "seen").exists()


async def test_coding_sessions_are_recorded_when_they_start_and_end() -> None:
    bus, calls = FakeBus(), []
    record_coding_sessions(bus, calls.append)

    await bus.publish(Event(name=E.CODING_SESSION_STARTED, payload={"session_id": "a"}))
    ended = {
        "session_id": "a",
        "outcome": "ended",
        "model": "fake",
        "chars_in": 20,
        "chars_out": 5,
        "input_units": 3,
        "output_units": 2,
    }
    await bus.publish(Event(name=E.CODING_SESSION_ENDED, payload=ended))
    await bus.publish(Event(name=E.CODING_SESSION_ENDED, payload=ended))  # said twice, once kept

    await bus.publish(Event(name=E.CODING_SESSION_STARTED, payload={"session_id": "b"}))
    billed = {"session_id": "b", "reason": "stopped", "cost": "extra_usage"}
    await bus.publish(Event(name=E.CODING_SESSION_FAILED, payload=billed))
    assert calls.pop().cost is CostKind.EXTRA_USAGE  # what it really cost, not what was meant
    calls.pop()

    assert [(c.reason, c.chars_in, c.outcome) for c in calls] == [
        ("coding_session_start", 0, "ok"),
        ("coding_session", 20, "ok"),
    ]


def test_the_core_hands_its_recorder_to_the_provider() -> None:
    calls: list[CloudCall] = []
    providers = build_providers(
        AiConfig(),
        egress=object(),
        status_source=dict,
        recorder=calls.append,  # type: ignore[arg-type]
    )
    claude = next(p for p in providers if p.info.id == "claude_code")
    assert claude.recorder == calls.append  # type: ignore[attr-defined]


def test_health_has_its_own_code_for_a_paid_login() -> None:
    from nox.ai.billing import PAID_BLOCKED, UNVERIFIED

    down = HealthStatus.UNAVAILABLE
    assert provider_reason_code(down, f"2.0; {PAID_BLOCKED}") == "paid_login_blocked"
    assert provider_reason_code(down, f"2.0; {UNVERIFIED}") == "login_unverified"
