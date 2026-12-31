"""What a call of each tool does to data: does it leave the machine, does it stay, is it a picture
or sound of the user's surroundings.

The privacy rules (`nox.security.permissions`) read these facts from the permission request. A tool
says them itself (`ToolSpec.network`, `persists_content`, `captures`) or has a row here, which
covers Nox's own tools and the plugins it ships with. The table is core code: a plugin never states
its own effects. What nobody states counts as the stricter answer: the call uses the network, and
unless it only reads, it keeps what it is given.

A new tool needs a row; `tests/integration/test_capabilities.py` lists the ones without.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from nox.security.model import CaptureKind

__all__ = ["TOOL_EFFECTS", "ToolEffects"]


@dataclass(frozen=True, slots=True)
class ToolEffects:
    #: The call sends data off this machine and the user's own devices.
    network: bool | Callable[[dict[str, Any]], bool] = False
    #: Words of the conversation are stored where they outlast it.
    persists_content: bool = False
    captures: CaptureKind = ""


_LOCAL = ToolEffects()
_KEEPS = ToolEffects(persists_content=True)
_ONLINE = ToolEffects(network=True)
_ONLINE_KEEPS = ToolEffects(network=True, persists_content=True)
_SCREEN = ToolEffects(captures="screen")

TOOL_EFFECTS: Mapping[str, ToolEffects] = {
    "app.open": _LOCAL,
    "web.open": _ONLINE,  # the user's browser asks the site
    # The calendar feeds are fetched through the network policy; a call sends nothing of its own.
    **dict.fromkeys(("calendar.today", "calendar.upcoming"), _LOCAL),
    **dict.fromkeys(("capabilities.check", "capabilities.list"), _LOCAL),
    **dict.fromkeys(("captures.delete", "captures.list"), _LOCAL),
    **dict.fromkeys(("clip.export", "clip.list", "clip.trim"), _LOCAL),
    "clip.tag": _KEEPS,
    **dict.fromkeys(
        (
            "computer.keys",
            "computer.pointer",
            "computer.session_end",
            "computer.session_start",
            "desktop.process_stop",
            "desktop.processes",
            "desktop.type_text",
            "desktop.window_close",
            "desktop.window_focus",
            "desktop.window_minimize",
            "desktop.window_restore",
            "desktop.windows",
        ),
        _LOCAL,
    ),
    "consent.grant": _KEEPS,
    "extend.propose": _ONLINE_KEEPS,  # an online coding session writes the change
    "extend.status": _LOCAL,
    **dict.fromkeys(("file.delete", "file.list", "file.move", "file.read", "file.roots"), _LOCAL),
    **dict.fromkeys(("file.open", "file.search"), _LOCAL),
    "file.write": _KEEPS,
    "health.read": _LOCAL,
    **dict.fromkeys(("media.control", "media.now_playing"), _LOCAL),
    "memory.search": _LOCAL,
    "memory.write": _KEEPS,
    "notify.show": _LOCAL,
    **dict.fromkeys(("package.install", "package.remove"), _ONLINE),
    **dict.fromkeys(("plans.propose", "plans.start"), _KEEPS),
    **dict.fromkeys(("plans.status", "plans.waiting"), _LOCAL),
    "pm.story.create": _KEEPS,
    **dict.fromkeys(
        (
            "pm.epic.list",
            "pm.focus.today",
            "pm.project.list",
            "pm.story.get",
            "pm.story.list",
            "pm.story.update_status",
        ),
        _LOCAL,
    ),
    # A step or program the user configured; every tool a preset calls is checked on its own.
    **dict.fromkeys(("presets.activate", "presets.list", "presets.run_action"), _LOCAL),
    **dict.fromkeys(("proactive.notification.dismiss", "proactive.status.read"), _LOCAL),
    "reminder.set": _KEEPS,
    **dict.fromkeys(("reminder.cancel", "reminder.list"), _LOCAL),
    "sensors.status.read": _LOCAL,
    "shell.run": ToolEffects(network=lambda payload: bool(payload.get("egress"))),
    "skill.learn": _ONLINE_KEEPS,  # an online coding session builds the skill
    "skill.remove": _LOCAL,
    "state.read": _LOCAL,
    **dict.fromkeys(("stream.audio_track.setup", "stream.overlay.setup"), _LOCAL),
    "system.info": _LOCAL,
    "time.now": _LOCAL,
    "vault.append_inbox": _KEEPS,
    "vault.read": _LOCAL,
    "view.show": _LOCAL,
    "voice.say": _LOCAL,
    "watch.create": _KEEPS,
    **dict.fromkeys(("watch.delete", "watch.list"), _LOCAL),
    **dict.fromkeys(("web.fetch", "web.search"), _ONLINE),
    **dict.fromkeys(
        ("browser.click", "browser.open", "browser.read", "browser.submit", "browser.type"),
        _ONLINE,
    ),
    "browser.screenshot": ToolEffects(network=True, captures="screen"),
    **dict.fromkeys(("browserdata.delete", "browserdata.size"), _LOCAL),
    "camera.snapshot": ToolEffects(captures="camera"),
    "mic.record_long": ToolEffects(captures="microphone"),
    "screen.capture": _SCREEN,
    # Looks at an image it is given, and decides itself where that image may go.
    "vision.describe": _LOCAL,
    # -- plugins that ship with Nox --
    # The session is an online coding assistant that writes what it is told into a workspace.
    **dict.fromkeys(("coding.review.request", "coding.session.start"), _ONLINE_KEEPS),
    **dict.fromkeys(("coding.session.status.read", "coding.session.stop"), _LOCAL),
    "creative.artifact.inspect": _LOCAL,
    "creative.screenshot.analyze": _SCREEN,
    **dict.fromkeys(
        (
            "home.automation.trigger",
            "home.climate",
            "home.cover",
            "home.light",
            "home.list",
            "home.media",
            "home.scene",
            "home.script",
            "home.state",
            "home.status.read",
            "home.switch",
        ),
        _LOCAL,  # the user's own Home Assistant
    ),
    **dict.fromkeys(
        (
            "obs.audio_track.setup",
            "obs.overlay.setup",
            "obs.preflight.check",
            "obs.privacy_scene.activate",
            "obs.replay_buffer.save",
            "obs.replay_buffer.status.read",
            "obs.request",
            "obs.scene.switch",
            "obs.scenes.list",
            "obs.status.read",
        ),
        _LOCAL,
    ),
    "obs.screenshot": _SCREEN,
    **dict.fromkeys(("rl.calibrate", "rl.vision.enable"), _SCREEN),
    **dict.fromkeys(
        ("rl.replay.list", "rl.replay.summary", "rl.status.read", "rl.vision.status.read"), _LOCAL
    ),
    **dict.fromkeys(
        ("telegram.send", "telegram.status.read", "twitch.chat.send", "twitch.chat.status.read"),
        _ONLINE,
    ),
}
