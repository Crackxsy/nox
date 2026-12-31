"""The user's own privacy zones, sent to a node before anything is typed or clicked there.

The shipped zones are built into every node; what the user added in `privacy.zones` is known only
here. It is sent right before each call that types or clicks, so a zone added a moment ago holds,
and a node that does not take it (an older version, no answer) gets no input at all. A node only
ever adds to what it was told.
"""

from __future__ import annotations

from nox.core.config import NoxConfig
from nox.core.logging import get_logger
from nox.mcp.client import McpClientError
from nox.node.hub.listener import NodeSession
from nox.security.privacy import BUILTIN_ZONES

log = get_logger(__name__)

__all__ = ["own_zones", "send_zones"]


def own_zones(config: NoxConfig) -> list[str]:
    """The entries of `privacy.zones` that are not the id of a shipped zone."""
    entries = (entry.strip() for entry in config.privacy.zones)
    return [entry for entry in entries if entry and entry.lower() not in BUILTIN_ZONES]


async def send_zones(config: NoxConfig, session: NodeSession) -> bool:
    """Whether the node now holds every zone of the user; True without asking when there is none."""
    zones = own_zones(config)
    if not zones:
        return True
    try:
        answer = await session.client.request("nox/zones", {"add": zones}, timeout_s=5)
    except (TimeoutError, McpClientError) as exc:
        log.warning("node.zones_failed", device_id=session.device_id, error=type(exc).__name__)
        return False
    return answer.get("ok") is True
