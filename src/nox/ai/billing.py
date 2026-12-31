"""Whether a call to Claude is covered by the subscription or costs money on top of it.

Claude Code takes an API key or a cloud provider from the environment over the subscription login,
and bills a Console account per request. Unless the user switched paid use on
(`ai.providers.claude_code.allow_paid_usage`), Nox hands the CLI no such variable and uses it only
when `claude auth status` reports the subscription. What cannot be told counts as paid.
"""

from __future__ import annotations

import asyncio
import json
import sys
from collections.abc import Mapping, Sequence
from enum import StrEnum
from typing import TYPE_CHECKING, Protocol

from nox.util.proc import kill_with_children

if TYPE_CHECKING:
    from nox.ai.providers.claude_stream import StreamItem

__all__ = [
    "BILLED",
    "PAID_BLOCKED",
    "PAID_ENV",
    "UNVERIFIED",
    "BilledError",
    "CostKind",
    "SpendGuard",
    "billed_by",
    "check_login",
    "cost_kind",
    "is_paid_key_source",
    "login_refusal",
    "without_paid_env",
]

#: Variables that make Claude Code use something that is billed per request.
PAID_ENV = frozenset(
    {
        "ANTHROPIC_API_KEY",
        "ANTHROPIC_AUTH_TOKEN",
        "ANTHROPIC_BASE_URL",
        "ANTHROPIC_BEDROCK_BASE_URL",
        "ANTHROPIC_VERTEX_BASE_URL",
        "ANTHROPIC_FOUNDRY_API_KEY",
        "ANTHROPIC_FOUNDRY_BASE_URL",
        "ANTHROPIC_FOUNDRY_RESOURCE",
        "ANTHROPIC_CUSTOM_HEADERS",
        "CLAUDE_CODE_USE_BEDROCK",
        "CLAUDE_CODE_USE_VERTEX",
        "CLAUDE_CODE_USE_FOUNDRY",
        "AWS_BEARER_TOKEN_BEDROCK",
    }
)

#: Why a login is not used; `nox.core.health_reasons` turns the first words into its codes.
PAID_BLOCKED = (
    "paid login blocked: a paid account or API key, not used while "
    "ai.providers.claude_code.allow_paid_usage is off"
)
UNVERIFIED = (
    "login not verified: cannot tell whether it is the subscription, so it is not used "
    "(it could cost money)"
)

_SUBSCRIPTION_LOGINS = frozenset({"claude.ai", "oauth_token"})
#: `apiKeySource` values that mean no API key.
_NO_KEY = frozenset({"", "none", "oauth"})


class CostKind(StrEnum):
    SUBSCRIPTION = "subscription"
    API = "api"
    EXTRA_USAGE = "extra_usage"
    UNKNOWN = "unknown"


#: Why a running call was ended.
BILLED = {
    CostKind.EXTRA_USAGE: (
        "stopped: the plan is used up and going on would be billed as extra usage"
    ),
    CostKind.API: "stopped: an API key is in use, the run would be billed",
}


class BilledError(RuntimeError):
    """A call was ended because going on would have been billed."""

    def __init__(self, cost: CostKind, resets_at: float | None = None) -> None:
        super().__init__(BILLED[cost])
        self.cost = cost
        self.resets_at = resets_at


class SpendGuard(Protocol):
    """What all ways to Claude share: whether a call may be started now, and who is told when one
    ran into billing. The chat provider is it, as it holds the plan limit."""

    def spend_refusal(self) -> str: ...

    def note_billed(self, cost: CostKind, resets_at: float | None) -> None: ...


def billed_by(item: StreamItem, *, allow_paid: bool) -> CostKind | None:
    """The one rule for a line of the CLI's stream: what it would be billed as, or None while the
    call is free of extra cost (or paid use is switched on)."""
    if allow_paid:
        return None
    if item.overage:
        return CostKind.EXTRA_USAGE
    if item.kind == "init" and is_paid_key_source(item.api_key_source):
        return CostKind.API
    return None


def without_paid_env(env: Mapping[str, str]) -> dict[str, str]:
    return {key: value for key, value in env.items() if key.upper() not in PAID_ENV}


def is_paid_key_source(source: str) -> bool:
    return source.strip().lower() not in _NO_KEY


def cost_kind(status: Mapping[str, object]) -> CostKind:
    """What a request on the login `claude auth status` reports would cost."""
    method = status.get("authMethod")
    if not isinstance(method, str) or not method:
        return CostKind.UNKNOWN
    if (
        method in _SUBSCRIPTION_LOGINS
        and status.get("apiProvider", "firstParty") == "firstParty"
        and not is_paid_key_source(str(status.get("apiKeySource") or ""))
    ):
        return CostKind.SUBSCRIPTION
    return CostKind.API


async def check_login(
    executable: Sequence[str], *, env: Mapping[str, str], timeout_s: float = 15.0
) -> CostKind:
    """`claude auth status` (local, no model call). The process is gone when this returns, also
    after a timeout or a cancellation."""
    try:
        proc = await asyncio.create_subprocess_exec(
            *executable,
            "auth",
            "status",
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env=dict(env),
            creationflags=0x08000000 if _WINDOWS else 0,
        )
    except OSError:
        return CostKind.UNKNOWN
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout_s)
        status = json.loads(out.decode("utf-8", "replace"))
    except (TimeoutError, ValueError):
        return CostKind.UNKNOWN
    finally:
        if proc.returncode is None:
            kill_with_children(proc)
    return cost_kind(status) if isinstance(status, dict) else CostKind.UNKNOWN


async def login_refusal(
    executable: Sequence[str], *, env: Mapping[str, str], allow_paid: bool
) -> tuple[CostKind, str]:
    """(what a call would cost, why it may not be made: "" when it may). For the callers that
    start the CLI themselves."""
    kind = await check_login(executable, env=env)
    if allow_paid or kind is CostKind.SUBSCRIPTION:
        return kind, ""
    return kind, UNVERIFIED if kind is CostKind.UNKNOWN else PAID_BLOCKED


_WINDOWS = sys.platform == "win32"
