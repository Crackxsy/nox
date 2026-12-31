"""Claude is used on the subscription only, unless the user switched paid use on. The CLI here is a
fake; no model and no network is asked."""

from __future__ import annotations

import asyncio
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

from nox.ai.billing import PAID_ENV, CostKind, cost_kind, without_paid_env
from nox.ai.config import ClaudeCodeConfig
from nox.ai.errors import ProviderLimitedError, ProviderUnavailableError
from nox.ai.providers.claude_code import ClaudeCodeProvider
from nox.core.events import HealthStatus

from .conftest import make_request

NOW = datetime(2026, 3, 10, 12, 0, tzinfo=UTC)

SUBSCRIPTION = {"loggedIn": True, "authMethod": "claude.ai", "apiProvider": "firstParty"}
API_KEY = {
    "loggedIn": True,
    "authMethod": "api_key",
    "apiProvider": "firstParty",
    "apiKeySource": "ANTHROPIC_API_KEY",
}

FAKE_CLI = r"""
import json, os, sys, time
args = sys.argv[1:]
calls = os.environ.get("FAKE_CALLS")
if calls:
    with open(calls, "a") as fh:
        fh.write(" ".join(args[:2]) + "\n")
if "--version" in args:
    print("9.9.9 (fake)"); sys.exit(0)
if args[:2] == ["auth", "status"]:
    time.sleep(float(os.environ.get("FAKE_AUTH_DELAY", "0")))
    print(os.environ["FAKE_AUTH"]); sys.exit(0)
prompt = sys.stdin.read()
if os.environ.get("FAKE_SEEN"):
    with open(os.environ["FAKE_SEEN"], "a") as fh:
        fh.write(json.dumps({"env": sorted(os.environ), "args": args}) + "\n")
def emit(obj):
    sys.stdout.write(json.dumps(obj) + "\n"); sys.stdout.flush()
emit({"type": "system", "subtype": "init", "model": "fake-model", "session_id": "s",
      "apiKeySource": os.environ.get("FAKE_KEY_SOURCE", "none")})
mode = os.environ.get("FAKE_MODE", "ok")
if mode in ("overage", "overage_late"):
    event = {"type": "rate_limit_event", "rate_limit_info": {
             "status": "allowed", "rateLimitType": "five_hour", "isUsingOverage": True,
             "resetsAt": 1773151200}}
if mode == "overage":
    emit(event); time.sleep(0.2)
for piece in ["Echo", " fertig"]:
    emit({"type": "stream_event", "event": {"type": "content_block_delta",
          "delta": {"type": "text_delta", "text": piece}}})
    if mode == "overage_late":
        emit(event)
    if mode == "hang":
        time.sleep(30)
emit({"type": "result", "subtype": "success", "is_error": False, "result": "Echo fertig",
      "usage": {"input_tokens": 3, "output_tokens": 2}})
"""


def provider(
    tmp_path: Path, env: dict[str, str] | None = None, **cfg: object
) -> ClaudeCodeProvider:
    import os

    script = tmp_path / "cli.py"
    script.write_text(FAKE_CLI, encoding="utf-8")
    full = {
        **os.environ,
        "FAKE_AUTH": json.dumps(SUBSCRIPTION),
        "FAKE_CALLS": str(tmp_path / "calls"),
        "FAKE_SEEN": str(tmp_path / "seen"),
        **(env or {}),
    }
    return ClaudeCodeProvider(
        ClaudeCodeConfig(**cfg),  # type: ignore[arg-type]
        env=full,
        command_override=[sys.executable, str(script)],
        now=lambda: NOW,
    )


def seen(tmp_path: Path) -> list[dict[str, list[str]]]:
    path = tmp_path / "seen"
    return (
        [json.loads(line) for line in path.read_text("utf-8").splitlines()] if path.exists() else []
    )


@pytest.mark.parametrize(
    ("status", "kind"),
    [
        (SUBSCRIPTION, CostKind.SUBSCRIPTION),
        ({"loggedIn": True, "authMethod": "oauth_token"}, CostKind.SUBSCRIPTION),
        (API_KEY, CostKind.API),
        ({"authMethod": "third_party", "apiProvider": "bedrock"}, CostKind.API),
        ({"authMethod": "console"}, CostKind.API),
        ({"authMethod": "claude.ai", "apiKeySource": "apiKeyHelper"}, CostKind.API),
        ({"loggedIn": True}, CostKind.UNKNOWN),
    ],
)
def test_only_the_subscription_counts_as_free_of_extra_cost(
    status: dict[str, object], kind: CostKind
) -> None:
    assert cost_kind(status) is kind


def test_paid_variables_are_removed_whatever_their_spelling() -> None:
    env = {"Path": "x", "anthropic_api_key": "k", "CLAUDE_CODE_USE_VERTEX": "1"}
    assert without_paid_env(env) == {"Path": "x"}


PAID = {
    name: "x" for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL", "CLAUDE_CODE_USE_BEDROCK")
}


async def test_an_api_key_in_the_environment_never_reaches_the_cli(tmp_path: Path) -> None:
    await provider(tmp_path, PAID).complete(make_request())

    (call,) = seen(tmp_path)
    assert not PAID_ENV.intersection(call["env"])
    assert "--setting-sources" in call["args"]  # no `env` or key helper from the user's settings


async def test_the_session_gets_no_api_key_either(tmp_path: Path) -> None:
    spec = provider(tmp_path, PAID).conversation.spec("S", "balanced", None)
    assert not PAID_ENV.intersection(spec.env or {})


async def test_with_paid_use_switched_on_the_key_is_passed_on(tmp_path: Path) -> None:
    p = provider(tmp_path, {**PAID, "FAKE_AUTH": json.dumps(API_KEY)}, allow_paid_usage=True)
    await p.complete(make_request())

    assert set(PAID) <= set(seen(tmp_path)[0]["env"])
    assert "ANTHROPIC_API_KEY" in (p.conversation.spec("S", "balanced", None).env or {})


@pytest.mark.parametrize(
    ("auth", "word"),
    [(API_KEY, "paid login blocked"), ({"loggedIn": True}, "login not verified")],
    ids=["paid", "unknown"],
)
async def test_a_login_that_could_cost_money_is_not_used(
    tmp_path: Path, auth: dict[str, object], word: str
) -> None:
    p = provider(tmp_path, {"FAKE_AUTH": json.dumps(auth)})

    info = await p.health()
    with pytest.raises(ProviderUnavailableError, match=word):
        await p.complete(make_request())
    with pytest.raises(ProviderUnavailableError, match=word):
        [c async for c in p.stream(make_request(metadata={"session_id": "c"}))]

    assert info.status is HealthStatus.UNAVAILABLE and word in info.reason
    assert seen(tmp_path) == []  # no prompt went anywhere


async def test_a_session_that_reports_an_api_key_is_stopped(tmp_path: Path) -> None:
    p = provider(tmp_path, {"FAKE_KEY_SOURCE": "/login managed key"})
    with pytest.raises(ProviderUnavailableError, match="paid login blocked"):
        await p.complete(make_request())


@pytest.mark.parametrize("mode", ["overage", "overage_late"])
async def test_extra_usage_stops_claude_until_the_window_resets(tmp_path: Path, mode: str) -> None:
    p = provider(tmp_path, {"FAKE_MODE": mode})
    if mode == "overage":
        with pytest.raises(ProviderLimitedError):
            await p.complete(make_request())
    else:
        text = "".join([c.delta async for c in p.stream(make_request())])
        assert text.startswith("Echo") and "fertig" not in text

    limit = p.active_limit()
    assert limit is not None and limit.kind == "overage"


async def test_extra_usage_is_taken_when_switched_on(tmp_path: Path) -> None:
    p = provider(tmp_path, {"FAKE_MODE": "overage"}, allow_paid_usage=True)
    assert (await p.complete(make_request())).text == "Echo fertig"
    assert p.active_limit() is None


async def test_parallel_requests_check_the_login_once(tmp_path: Path) -> None:
    p = provider(tmp_path, {"FAKE_AUTH_DELAY": "0.2"})

    await asyncio.gather(
        p.complete(make_request(request_id="a")), p.complete(make_request(request_id="b"))
    )

    calls = (tmp_path / "calls").read_text("utf-8").splitlines()
    assert calls.count("auth status") == 1


async def test_a_request_cancelled_during_the_check_sends_nothing(tmp_path: Path) -> None:
    p = provider(tmp_path, {"FAKE_AUTH_DELAY": "20"})
    task = asyncio.create_task(p.complete(make_request()))
    await asyncio.sleep(1.0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 10)
    assert seen(tmp_path) == []
