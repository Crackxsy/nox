"""The `media.control` and `media.now_playing` tools of this computer.

`media.control` takes the same arguments as the one of a paired node, so the node routes
(`nox.node.hub.world_routes`) can put a `device` choice in front of it. `media.now_playing` reads
text that a player or a web page wrote: untrusted, so its result taints the conversation like any
tool result, and in panic and safe mode the titles are left out.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict

from nox.node.wire.arguments import MediaArgs
from nox.security.model import Risk
from nox.tools.registry import ToolRegistry, ToolSpec

__all__ = ["DryRunMedia", "Media", "register_media_tools"]

#: Set by the tests and the benchmark world: nothing is played, paused or turned up.
DRY_RUN_ENV = "NOX_MEDIA_DRY_RUN"


class Media(Protocol):
    async def control(self, action: str, level: int | None) -> dict[str, Any]: ...
    async def now_playing(self) -> dict[str, Any]: ...


class DryRunMedia:
    """Answers like a player and touches nothing. It can only make Nox do less."""

    async def control(self, action: str, level: int | None) -> dict[str, Any]:
        return {"ok": True, "action": action}

    async def now_playing(self) -> dict[str, Any]:
        return {"ok": True, "status": "none"}


class _NoInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


def register_media_tools(
    registry: ToolRegistry, media: Media, *, hidden: Callable[[], bool]
) -> None:
    """`hidden` says whether titles must stay unsaid right now (panic, safe mode)."""

    async def control(payload: dict[str, Any]) -> dict[str, Any]:
        return await media.control(payload["action"], payload.get("level"))

    async def now_playing(_payload: dict[str, Any]) -> dict[str, Any]:
        answer = await media.now_playing()
        if hidden() and "title" in answer:
            return {"ok": True, "status": answer.get("status", "unknown"), "hidden": True}
        return answer

    registry.register(
        ToolSpec(
            name="media.control",
            description="Play, pause, skip, volume.",
            input_model=MediaArgs,
            risk=Risk.LOW,
            handler=control,
        )
    )
    registry.register(
        ToolSpec(
            name="media.now_playing",
            description="What is playing now.",
            input_model=_NoInput,
            risk=Risk.READ,
            handler=now_playing,
            side_effects=False,
        )
    )
