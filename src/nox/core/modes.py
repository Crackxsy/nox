"""Switching the assistant mode, and the security profile that belongs to it, in one place.

A mode is what Nox is doing (`stream`, `coding`, ...); the profile is what it is allowed to do while
doing it - which hosts it may reach, which plugins may run. They must change together. There used
to be two switches: the dashboard's changed both, a preset's changed only the mode, so a preset that
switched to `stream` left the companion profile in force and Twitch and OBS could never start.
Every caller - the dashboard, presets, a spoken "lass uns streamen" - goes through
:func:`switch_mode` now.

A switch is all or nothing: without the profile there is no new mode. And where a PIN is in force,
a switch that would allow more than both the current and the configured profile needs it, whoever
asks - a voice command or a preset cannot enter a PIN, so they are refused. On the default setup
no mode switch is affected.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from nox.core.events import E, Event
from nox.core.logging import get_logger
from nox.core.state import Mode

log = get_logger(__name__)

__all__ = [
    "DEFAULT_PROFILE",
    "PROFILE_FOR_MODE",
    "ModeGuard",
    "ModePinRequiredError",
    "ModeSwitchError",
    "guard_for",
    "profile_for",
    "refusal_sentence",
    "switch_mode",
]

#: The profile each mode runs under. A mode not listed here runs under `DEFAULT_PROFILE`.
PROFILE_FOR_MODE: dict[Mode, str] = {
    Mode.CODING: "coding",
    Mode.STREAM: "stream",
    Mode.RESEARCH: "research",
}
DEFAULT_PROFILE = "companion"


class _State(Protocol):
    def get(self, path: str) -> Any: ...
    async def update(self, path: str, value: Any, *, reason: str) -> Any: ...


class _Engine(Protocol):
    def set_profile(self, profile_id: str, *, by: str) -> None: ...
    def active_profile(self) -> Any: ...


class _Bus(Protocol):
    async def publish(self, event: Event) -> None: ...


def profile_for(mode: Mode) -> str:
    return PROFILE_FOR_MODE.get(mode, DEFAULT_PROFILE)


class ModeSwitchError(ValueError):
    """The switch did not happen; mode and profile are as before."""


class ModePinRequiredError(ModeSwitchError):
    """The switch would loosen a restriction and needs the security PIN."""


class _Profile(Protocol):
    id: str
    cloud_allowed: bool
    memory_writes_allowed: bool
    screenshots_to_cloud: bool
    filesystem_roots: list[str]
    tools_allowed: list[str]


def _widens(current: _Profile, target: _Profile) -> bool:
    """Whether `target` allows cloud, memory, screenshots, folders or tools that `current` does not.

    An empty folder or tool list inherits the global one, so it is the widest.
    """
    switches = (
        (current.cloud_allowed, target.cloud_allowed),
        (current.memory_writes_allowed, target.memory_writes_allowed),
        (current.screenshots_to_cloud, target.screenshots_to_cloud),
    )
    if any(new and not old for old, new in switches):
        return True
    lists: tuple[tuple[Sequence[str], Sequence[str]], ...] = (
        (current.filesystem_roots, target.filesystem_roots),
        (current.tools_allowed, target.tools_allowed),
    )
    return any(old and (not new or not set(new) <= set(old)) for old, new in lists)


@dataclass(frozen=True, slots=True)
class ModeGuard:
    """What decides whether a mode switch needs the PIN."""

    profile: Callable[[str], _Profile]
    #: The id of the configured profile (`security.profile`).
    baseline: Callable[[], str]
    pin_required: Callable[[], bool]

    def needs_pin(self, engine: _Engine, mode: Mode) -> bool:
        if not self.pin_required():
            return False
        current: _Profile = engine.active_profile()
        try:
            target = self.profile(profile_for(mode))
        except (KeyError, ValueError, OSError) as exc:
            raise ModeSwitchError(f"profile {profile_for(mode)!r} cannot be loaded") from exc
        if target.id == current.id or not _widens(current, target):
            return False
        try:
            baseline = self.profile(self.baseline())
        except (KeyError, ValueError, OSError):
            return True  # an unreadable configured profile grants nothing
        return _widens(baseline, target)


def guard_for(security: Any, config: Any) -> ModeGuard:
    """The guard of a running core (`core.security`, `core.config`)."""
    return ModeGuard(
        profile=lambda profile_id: security.profiles.get(profile_id),
        baseline=lambda: str(config.security.profile),
        pin_required=lambda: bool(security.gate.is_required()),
    )


def refusal_sentence(error: ModeSwitchError, language: str) -> str:
    """What the person is told when a switch did not happen."""
    german = not language.lower().startswith("en")
    if isinstance(error, ModePinRequiredError):
        return (
            "Dieser Moduswechsel erlaubt mehr und braucht die Sicherheits-PIN. "
            "Wechsle den Modus im Dashboard."
            if german
            else "This mode allows more and needs the security PIN. Switch it in the dashboard."
        )
    return (
        "Der Modus wurde nicht gewechselt: das Sicherheitsprofil lässt sich nicht laden."
        if german
        else "The mode was not changed: its security profile could not be loaded."
    )


async def switch_mode(
    state: _State,
    engine: _Engine,
    bus: _Bus,
    mode: Mode,
    *,
    by: str,
    guard: ModeGuard,
    authorised: bool = False,
) -> str:
    """Set the mode and its profile, then announce it; returns the profile actually in force.

    The profile is set before the announcement, because the announcement is what the plugin
    manager reacts to: it starts the plugins the new profile allows and stops the rest, reading
    the profile at that moment. The returned id is what the engine reports, not what was asked
    for.

    Raises `ModeSwitchError`, with nothing changed, when the profile cannot be loaded, and
    `ModePinRequiredError` when `guard` asks for the PIN and the caller has not verified it
    (`authorised`).
    """
    profile = profile_for(mode)
    if not authorised and guard.needs_pin(engine, mode):
        log.warning("security.mode_switch_needs_pin", mode=mode.value, by=by)
        raise ModePinRequiredError(f"switching to {mode.value} needs the security PIN")
    previous = str(state.get("assistant.mode"))
    try:
        engine.set_profile(profile, by=by)
    except (KeyError, ValueError, OSError) as exc:
        log.error("security.profile_switch_failed", profile=profile, error=str(exc))
        raise ModeSwitchError(f"profile {profile!r} cannot be loaded") from exc
    await state.update("assistant.mode", mode.value, reason=f"mode switch by {by}")
    await bus.publish(
        Event(
            name=E.SYSTEM_MODE_CHANGED,
            payload={"previous": previous, "current": mode.value, "reason": by},
        )
    )
    return str(engine.active_profile().id)
