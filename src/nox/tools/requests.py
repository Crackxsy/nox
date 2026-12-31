"""One way to turn a tool and its arguments into a `PermissionRequest`.

The executor asks with it before a call runs and the capability report asks with it in advance, so
what the report says is what a call would get.
"""

from __future__ import annotations

from typing import Any

from nox.core.logging import get_logger
from nox.security.model import PermissionRequest, Risk
from nox.tools.effects import TOOL_EFFECTS
from nox.tools.registry import ToolSpec

__all__ = ["build_request", "split_tool_action"]

log = get_logger(__name__)


def split_tool_action(name: str) -> tuple[str, str]:
    """Dotted tool name -> (tool, action) the way `PermissionRequest` expects it: `obs.scene.switch`
    -> ("obs", "scene.switch"); `time.now` -> ("time", "now"); a bare name has no action."""
    tool, _, action = name.partition(".")
    return tool, action


def _uses_network(spec: ToolSpec, payload: dict[str, Any]) -> bool:
    declared = spec.network
    if declared is None:
        known = TOOL_EFFECTS.get(spec.name)
        declared = True if known is None else known.network
    if not callable(declared):
        return declared
    try:
        return bool(declared(payload))
    except Exception as exc:  # noqa: BLE001 - no answer: the stricter one
        log.warning("tools.network_unknown", tool=spec.name, error=type(exc).__name__)
        return True


def build_request(
    spec: ToolSpec,
    payload: dict[str, Any],
    *,
    agent: str,
    mode: str,
    risk: Risk | None = None,
    action: str | None = None,
    rememberable: bool = True,
    **call: Any,
) -> PermissionRequest:
    """The request for `spec` with these arguments. `action`, `risk` and `rememberable` are the
    `CallScope`'s where the tool has one; `call` holds the request's remaining fields."""
    tool, own_action = split_tool_action(spec.name)
    risk = spec.risk if risk is None else risk
    known = TOOL_EFFECTS.get(spec.name)
    persists = spec.persists_content
    if persists is None:
        persists = risk is not Risk.READ if known is None else known.persists_content
    captures = spec.captures or (known.captures if known is not None else "")
    return PermissionRequest(
        agent=agent,
        tool=tool,
        action=own_action if action is None else action,
        mode=mode,
        risk=risk,
        rememberable=spec.rememberable and rememberable,
        network=_uses_network(spec, payload),
        persists_content=persists,
        captures=captures,
        **call,
    )
