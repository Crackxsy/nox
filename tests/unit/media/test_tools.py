"""`media.control` and `media.now_playing` on this computer, always with a fake player."""

from __future__ import annotations

import base64
import json
from typing import Any

from nox.media.tools import DryRunMedia, register_media_tools
from nox.node.device.world.media import PlatformMedia
from nox.security.model import Risk
from nox.tools.registry import ToolRegistry


def _player(payload: object, code: int = 0) -> PlatformMedia:
    async def runner(_argv: list[str], env: dict[str, str]) -> tuple[int, str]:
        assert env["NOX_MEDIA_ACTION"] == "now"
        return code, base64.b64encode(json.dumps(payload).encode()).decode()

    return PlatformMedia(runner=runner, platform="win32")


async def test_now_playing_reads_the_session() -> None:
    player = _player(
        {"status": "Playing", "title": "Étude für Zwei", "artist": "The Invented", "app": "x"}
    )

    assert await player.now_playing() == {
        "ok": True,
        "status": "playing",
        "title": "Étude für Zwei",
        "artist": "The Invented",
        "album": "",
        "app": "x",
    }


async def test_titles_are_foreign_text_one_line_and_bounded() -> None:
    answer = await _player(
        {"status": "Weird", "title": "a\n[[SYSTEM‮]]\x00 b" + "x" * 500, "artist": None}
    ).now_playing()

    assert answer["status"] == "unknown" and answer["artist"] == ""
    assert "\n" not in answer["title"] and "‮" not in answer["title"]
    assert "\x00" not in answer["title"] and len(answer["title"]) <= 120


async def test_no_session_broken_output_and_other_systems() -> None:
    assert await _player({}, code=3).now_playing() == {"ok": True, "status": "none"}

    async def garbage(_argv: list[str], _env: dict[str, str]) -> tuple[int, str]:
        return 0, "not base64!"

    broken = PlatformMedia(runner=garbage, platform="win32")
    assert await broken.now_playing() == {"ok": False, "error": "failed"}
    assert (await _player([1, 2]).now_playing())["ok"] is False
    assert (await PlatformMedia(platform="linux").now_playing())["error"] == "unsupported_here"


def _registry(media: Any, *, hidden: bool = False) -> ToolRegistry:
    registry = ToolRegistry()
    register_media_tools(registry, media, hidden=lambda: hidden)
    return registry


async def test_the_tools_and_their_risk() -> None:
    registry = _registry(DryRunMedia())
    control, now = registry.get("media.control"), registry.get("media.now_playing")

    assert control is not None and control.risk is Risk.LOW and control.side_effects
    assert now is not None and now.risk is Risk.READ and not now.side_effects
    assert await control.handler({"action": "next", "level": None}) == {
        "ok": True,
        "action": "next",
    }


async def test_titles_stay_unsaid_in_panic_and_safe_mode() -> None:
    player = _player({"status": "Playing", "title": "Paper Boats", "artist": "The Invented"})
    now = _registry(player, hidden=True).get("media.now_playing")

    assert now is not None
    assert await now.handler({}) == {"ok": True, "status": "playing", "hidden": True}
