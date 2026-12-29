"""`install(core)`: the media tools of this computer and the spoken playback commands.

Windows only, like the desktop tools: elsewhere nothing is registered here (a paired node still
offers its own `media.control`). Returns None: nothing runs in the background.
"""

from __future__ import annotations

import os
import sys
from typing import Any, Protocol

from nox.core.extension import ExtensionRuntime
from nox.core.logging import get_logger
from nox.core.state import Mode
from nox.media.intent import MusicGate
from nox.media.tools import DRY_RUN_ENV, DryRunMedia, Media, register_media_tools
from nox.node.device.world.media import PlatformMedia
from nox.tools.executor import ToolExecutor, ToolResult
from nox.tools.registry import ToolRegistry

log = get_logger(__name__)

__all__ = ["install"]


class CoreLike(Protocol):
    """The subset of `NoxCore` this module needs (structural, so a test needs no real core)."""

    tool_registry: ToolRegistry
    tool_executor: ToolExecutor
    security: Any
    state: Any
    orchestrator: Any


def _hidden(security: Any) -> bool:
    """Panic or safe mode, or no way to tell: titles stay unsaid."""
    try:
        privacy = security.privacy
        return bool(privacy.panic) or bool(privacy.snapshot().safe_mode)
    except Exception:  # noqa: BLE001 - cannot tell: hide
        return True


def install(core: CoreLike) -> ExtensionRuntime:
    if sys.platform != "win32":
        log.info("media.not_windows", detail="no media tools registered")
        return None
    media: Media = DryRunMedia() if os.environ.get(DRY_RUN_ENV) else PlatformMedia()
    register_media_tools(core.tool_registry, media, hidden=lambda: _hidden(core.security))

    async def execute(name: str, arguments: dict[str, Any]) -> ToolResult:
        mode = str(core.state.get("assistant.mode") or Mode.COMPANION.value)
        return await core.tool_executor.call("companion", name, arguments, mode=mode)

    def routed() -> bool:
        spec = core.tool_registry.get("media.control")
        return spec is not None and "device" in spec.input_model.model_fields

    if core.orchestrator is not None:
        core.orchestrator.music_gate = MusicGate(
            execute=execute, routed=routed, mark=core.security.engine.mark_tainted
        )
    log.info("media.installed")
    return None
