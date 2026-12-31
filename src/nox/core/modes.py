"""Switching the assistant mode, and the security profile that belongs to it, in one place.

A mode is what Nox is doing (`stream`, `coding`, ...); the profile is what it is allowed to do while
doing it - which hosts it may reach, which plugins may run. They must change together. There used
to be two switches: the dashboard's changed both, a preset's changed only the mode, so a preset that
switched to `stream` left the companion profile in force and Twitch and OBS could never start.
Every caller - the dashboard, presets, a spoken "lass uns streamen" - goes through
:func:`switch_mode` now.

A switch is all or nothing: without the profile there is no new mode, and a failed switch never
allows more than before it. Where it was meant to close something - back to the everyday or the
configured profile - Nox falls back to the configured one or to `offline`, but only to one that
allows nothing the profile before did not; otherwise that profile stays. And where a PIN is in
force, a switch that would allow more than both the current and the configured profile needs it,
whoever asks - a voice command or a preset cannot enter a PIN, so they are refused. The shipped
everyday modes stay free on the default setup while its profiles are unedited
(`_EVERYDAY_FROM_DEFAULT`).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Callable, Coroutine, Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Protocol

from nox.core.events import E, Event
from nox.core.logging import get_logger
from nox.core.state import Mode
from nox.security.model import SEALING_PROFILES

log = get_logger(__name__)

__all__ = [
    "DEFAULT_PROFILE",
    "PROFILE_FOR_MODE",
    "ModeGuard",
    "ModePinRequiredError",
    "ModeSealedError",
    "ModeSwitchError",
    "close_after_failed_switch",
    "guard_for",
    "profile_for",
    "refusal_sentence",
    "resume_profile",
    "switch_mode",
    "unseals",
    "unvouched",
]

#: The profile each mode runs under. A mode not listed here runs under `DEFAULT_PROFILE`.
PROFILE_FOR_MODE: dict[Mode, str] = {
    Mode.CODING: "coding",
    Mode.STREAM: "stream",
    Mode.RESEARCH: "research",
    Mode.WORK: "work",
}
DEFAULT_PROFILE = "companion"
#: The last fallback when a switch that was meant to close something fails.
STRICTEST_PROFILE = "offline"

#: The one exception to "allows more needs the PIN": with the shipped default (`companion`)
#: configured, these profiles may differ in hosts, calendar feeds and rules without it - they are
#: the everyday modes Nox ships. Cloud, memory, screenshots, folders and tools are still compared.
#: It holds only while the active, the configured and the target profile are as shipped.
_EVERYDAY_FROM_DEFAULT = frozenset({*PROFILE_FOR_MODE.values(), "rocket_league"})

#: `_digest` of every profile in `config/profiles`; a test fails when a file and this differ.
SHIPPED_DIGESTS: dict[str, str] = {
    "coding": "70c1588110e770b36346d539dd858515fcddce1bac2aa3712622f37001119e45",
    "companion": "16ab56d72aaa9234b53eff3d4a366726d568951c72d58743cf2ce1b443565007",
    "offline": "3e45d1d2ec14dd20cc89d6e313a5d81efcf0e649155836899469fe7c43802f68",
    "research": "05163359602579887e99e5e38a3fa73da1391fcf3de5c120b68cb8f5b4cb429b",
    "rocket_league": "70c27c3f5655fdd866094572dfe18181b410c75afe60548bee06ae8b7366128f",
    "stream": "7c93165b8c56814298db6b9177a1d7b4d9e41dec60b08159b3cf65f700edf5ca",
    "work": "be5adebe081d7abffc819160eda77920d9ccbf589cdd41a19ba186e9caf1a013",
}

_STRENGTH = {"allow": 0, "confirm": 1, "deny": 2}

#: Announcements under way; held here so a cancelled caller does not lose them.
_announcing: set[asyncio.Task[None]] = set()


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
    """The switch did not happen. The mode is as before; so is the profile, unless Nox could
    fall back to one that allows nothing it did not (`fallback`)."""

    fallback = ""


class ModePinRequiredError(ModeSwitchError):
    """The switch would loosen a restriction and needs the security PIN."""


class ModeSealedError(ModeSwitchError):
    """A switch the person did not ask for would reopen the cloud or the memory."""


#: Set while the words being acted on may not be the person's own (`unvouched`).
_UNVOUCHED: ContextVar[bool] = ContextVar("nox_mode_words_unvouched", default=False)


@contextmanager
def unvouched(active: bool) -> Iterator[None]:
    """While `active`, no switch counts as the person's own, whatever the caller says."""
    token = _UNVOUCHED.set(active)
    try:
        yield
    finally:
        _UNVOUCHED.reset(token)


class _Rule(Protocol):
    agent: str
    tool: str
    action: str
    mode: str
    risk: str
    target: str
    device: str

    @property
    def decision(self) -> str: ...


class _Profile(Protocol):
    id: str
    cloud_allowed: bool
    memory_writes_allowed: bool
    screenshots_to_cloud: bool
    calendar_feeds: bool
    egress_allowlist: list[str]
    loopback_allowlist: list[str]
    filesystem_roots: list[str]
    tools_allowed: list[str]

    @property
    def rules(self) -> Sequence[_Rule]: ...

    def model_dump(self, *, mode: str) -> dict[str, Any]: ...


def _digest(profile: _Profile) -> str:
    content = json.dumps(profile.model_dump(mode="json"), sort_keys=True)
    return hashlib.sha256(content.encode()).hexdigest()


def _as_shipped(*profiles: _Profile) -> bool:
    return all(SHIPPED_DIGESTS.get(profile.id) == _digest(profile) for profile in profiles)


def _widens_permissions(current: _Profile, target: _Profile) -> bool:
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


def _hosts(entries: Sequence[str]) -> set[str]:
    return {entry.strip().lower() for entry in entries}


def _egress(profile: _Profile, global_egress: Sequence[str]) -> set[str]:
    """The remote hosts in force, as `EgressGuard` picks them; entries are compared as written."""
    own = profile.egress_allowlist or not profile.cloud_allowed
    hosts = _hosts(profile.egress_allowlist if own else global_egress)
    return set() if "none" in hosts else hosts


def _widens_rules(current: Sequence[_Rule], target: Sequence[_Rule]) -> bool:
    """A new `allow`, or a `deny`/`confirm` of `current` that is gone, weaker or overtaken.

    The first matching rule decides, so a weaker rule newly placed in front counts too.
    """

    def signature(rule: _Rule) -> tuple[str, ...]:
        match = (rule.agent, rule.tool, rule.action, rule.mode, rule.risk, rule.target)
        return (*match, rule.device, str(rule.decision))

    old = [signature(rule) for rule in current]
    new = [signature(rule) for rule in target]
    if any(rule[-1] == "allow" and rule not in old for rule in new):
        return True
    for index, rule in enumerate(old):
        strength = _STRENGTH[rule[-1]]
        if not strength:
            continue
        kept = next(
            (
                position
                for position, other in enumerate(new)
                if other[:-1] == rule[:-1] and _STRENGTH[other[-1]] >= strength
            ),
            None,
        )
        if kept is None:
            return True
        ahead = set(old[:index])
        if any(_STRENGTH[other[-1]] < strength and other not in ahead for other in new[:kept]):
            return True
    return False


@dataclass(frozen=True, slots=True)
class ModeGuard:
    """What decides whether a mode switch needs the PIN."""

    profile: Callable[[str], _Profile]
    #: The id of the configured profile (`security.profile`).
    baseline: Callable[[], str]
    pin_required: Callable[[], bool]
    #: The global allow-lists (`security.egress_allowlist`, `security.loopback_allowlist`).
    egress: Callable[[], Sequence[str]]
    loopback: Callable[[], Sequence[str]]

    def needs_pin(self, engine: _Engine, profile_id: str) -> bool:
        if not self.pin_required():
            return False
        current: _Profile = engine.active_profile()
        try:
            target = self.profile(profile_id)
        except (KeyError, ValueError, OSError) as exc:
            raise ModeSwitchError(f"profile {profile_id!r} cannot be loaded") from exc
        if target.id == current.id or not self._widens(current, target):
            return False
        try:
            baseline = self.profile(self.baseline())
        except (KeyError, ValueError, OSError):
            return True  # an unreadable configured profile grants nothing
        if target.id == baseline.id:
            return False
        everyday = baseline.id == DEFAULT_PROFILE and target.id in _EVERYDAY_FROM_DEFAULT
        if everyday and _as_shipped(current, baseline, target):
            return _widens_permissions(baseline, target)
        return self._widens(baseline, target)

    def allows_more(self, than: _Profile, profile_id: str) -> bool:
        """Whether `profile_id` allows anything `than` does not, PIN in force or not. A profile
        that cannot be loaded or compared counts as allowing more."""
        try:
            return self._widens(than, self.profile(profile_id))
        except Exception as exc:  # noqa: BLE001 - when in doubt it does
            log.warning(
                "security.profile_not_comparable", profile=profile_id, error=type(exc).__name__
            )
            return True

    def _widens(self, current: _Profile, target: _Profile) -> bool:
        """Whether `target` allows anything `current` does not; when in doubt it does."""
        if _widens_permissions(current, target):
            return True
        if target.calendar_feeds and target.cloud_allowed:
            if not (current.calendar_feeds and current.cloud_allowed):
                return True
        egress = self.egress()
        if not _egress(target, egress) <= _egress(current, egress):
            return True
        known = _hosts(current.loopback_allowlist) | _hosts(self.loopback())
        if not _hosts(target.loopback_allowlist) <= known:
            return True
        return _widens_rules(current.rules, target.rules)


def guard_for(security: Any, config: Any) -> ModeGuard:
    """The guard of a running core (`core.security`, `core.config`)."""
    return ModeGuard(
        profile=lambda profile_id: security.profiles.get(profile_id),
        baseline=lambda: str(config.security.profile),
        pin_required=lambda: bool(security.gate.is_required()),
        egress=lambda: list(config.security.egress_allowlist),
        loopback=lambda: list(config.security.loopback_allowlist),
    )


def refusal_sentence(error: ModeSwitchError, language: str) -> str:
    """What the person is told when a switch did not happen."""
    german = not language.lower().startswith("en")
    if isinstance(error, ModeSealedError):
        return (
            "Aus dem Arbeits- oder Offline-Profil wechsle ich nur, wenn du es selbst sagst "
            "oder im Dashboard wählst."
            if german
            else "I only leave the work or offline profile when you say so yourself or pick it "
            "in the dashboard."
        )
    if error.fallback:
        return (
            "Der Modus wurde nicht gewechselt: das Sicherheitsprofil lässt sich nicht "
            f"anwenden. Vorsorglich gilt jetzt das Profil {error.fallback}."
            if german
            else "The mode was not changed: its security profile could not be applied. "
            f"To be safe, the profile {error.fallback} is now in force."
        )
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


def _apply(engine: _Engine, profile_id: str, *, by: str) -> bool:
    """Set `profile_id`, whatever it raises; whether it is in force afterwards."""
    try:
        engine.set_profile(profile_id, by=by)
    except Exception as exc:  # noqa: BLE001 - also an audit entry that could not be written
        log.error("security.profile_switch_failed", profile=profile_id, error=str(exc))
    return str(engine.active_profile().id) == profile_id


def close_after_failed_switch(
    engine: _Engine, *, before: _Profile, target: str, guard: ModeGuard, by: str
) -> bool:
    """After a switch from `before` to `target` failed; whether another profile is now in force
    that allows nothing `before` did not.

    Only such a profile is applied, or stays (`ModeGuard.allows_more`): the target where it was
    applied before the failure, else - where the switch was meant to close something, to the
    everyday or the configured profile - the configured profile, then the strictest one. In
    every other case `before` is kept.
    """
    baseline = guard.baseline()
    closing = target != before.id and target in (DEFAULT_PROFILE, baseline)
    active = str(engine.active_profile().id)
    if active != before.id:  # applied, and only then did something fail
        if closing and not guard.allows_more(before, active):
            return True
        if _apply(engine, before.id, by=by):
            return False
    elif not closing or before.id == baseline:
        return False
    return any(
        _apply(engine, candidate, by=by)
        for candidate in (baseline, STRICTEST_PROFILE)
        if candidate != before.id and not guard.allows_more(before, candidate)
    )


def unseals(engine: _Engine, guard: ModeGuard, profile_id: str) -> bool:
    """Whether `profile_id` would reopen the cloud or the memory the profile in force has closed
    (`SEALING_PROFILES`). Only the person does that, never a switch Nox makes by itself. A
    profile that cannot be loaded counts as reopening."""
    active = engine.active_profile()
    if active.id not in SEALING_PROFILES:
        return False
    try:
        target = guard.profile(profile_id)
    except Exception as exc:  # noqa: BLE001 - when in doubt it does
        log.warning("security.profile_not_comparable", profile=profile_id, error=type(exc).__name__)
        return True
    if target.id not in SEALING_PROFILES:
        return True
    return (target.cloud_allowed and not active.cloud_allowed) or (
        target.memory_writes_allowed and not active.memory_writes_allowed
    )


def resume_profile(engine: _Engine, mode: str) -> None:
    """At the start of a core: a restored mode "work" gets its profile back, else the strictest.

    The profile otherwise starts at the configured one, which would leave the cloud and the memory
    open under a mode that promises neither. No other restored mode changes the profile: that
    could only allow more than the configuration does.
    """
    if mode != Mode.WORK.value:
        return
    profile = profile_for(Mode.WORK)
    if not _apply(engine, profile, by="boot"):
        _apply(engine, STRICTEST_PROFILE, by="boot")


async def _to_the_end(announcement: Coroutine[Any, Any, None]) -> None:
    """The profile is already in force: a caller that is cancelled now must not leave the mode,
    the plugins and the person not knowing."""
    task = asyncio.create_task(announcement)
    _announcing.add(task)
    task.add_done_callback(_announcing.discard)
    await asyncio.shield(task)


def _mode_changed(previous: str, current: str, by: str) -> Event:
    return Event(
        name=E.SYSTEM_MODE_CHANGED,
        payload={"previous": previous, "current": current, "reason": by},
    )


async def _commit(state: _State, bus: _Bus, mode: Mode, previous: str, by: str) -> None:
    await state.update("assistant.mode", mode.value, reason=f"mode switch by {by}")
    await bus.publish(_mode_changed(previous, mode.value, by))


async def _give_up(
    state: _State,
    engine: _Engine,
    bus: _Bus,
    guard: ModeGuard,
    error: ModeSwitchError,
    *,
    before: _Profile,
    target: str,
    by: str,
) -> None:
    """Close what must not stay open, then say that the switch failed. Returns normally."""
    closed = close_after_failed_switch(engine, before=before, target=target, guard=guard, by=by)
    active = str(engine.active_profile().id)
    if closed:
        error.fallback = active
    mode = str(state.get("assistant.mode"))

    async def announce() -> None:
        if active != before.id:  # the plugins follow the profile, so it is announced
            await bus.publish(_mode_changed(mode, mode, by))
        payload = {"target": target, "active": active, "closed": closed}
        await bus.publish(Event(name=E.SECURITY_PROFILE_SWITCH_FAILED, payload=payload))

    await _to_the_end(announce())


async def switch_mode(
    state: _State,
    engine: _Engine,
    bus: _Bus,
    mode: Mode,
    *,
    by: str,
    guard: ModeGuard,
    authorised: bool = False,
    by_person: bool = False,
) -> str:
    """Set the mode and its profile, then announce it; returns the profile actually in force.

    The profile is set before the announcement, because the announcement is what the plugin
    manager reacts to: it starts the plugins the new profile allows and stops the rest, reading
    the profile at that moment. The returned id is what the engine reports, not what was asked
    for.

    Raises `ModeSwitchError` when the profile cannot be applied - mode unchanged, and the profile
    allows nothing it did not before (`close_after_failed_switch`) - and `ModePinRequiredError`,
    with nothing changed, when `guard` asks for the PIN and the caller has not verified it
    (`authorised`).

    `by_person`: the person asked for exactly this, by voice or click. Without it a switch that
    would reopen the cloud or the memory (`unseals`) raises `ModeSealedError`, changing nothing.
    """
    profile = profile_for(mode)
    before: _Profile = engine.active_profile()
    if (not by_person or _UNVOUCHED.get()) and unseals(engine, guard, profile):
        log.info("security.mode_switch_kept_closed", mode=mode.value, by=by)
        raise ModeSealedError(f"only you can leave the {before.id} profile")
    try:
        if not authorised and guard.needs_pin(engine, profile):
            log.warning("security.mode_switch_needs_pin", mode=mode.value, by=by)
            raise ModePinRequiredError(f"switching to {mode.value} needs the security PIN")
        previous = str(state.get("assistant.mode"))
        try:
            engine.set_profile(profile, by=by)
        except Exception as exc:
            log.error("security.profile_switch_failed", profile=profile, error=str(exc))
            raise ModeSwitchError(f"profile {profile!r} cannot be applied") from exc
    except ModePinRequiredError:
        raise
    except ModeSwitchError as error:
        await _give_up(state, engine, bus, guard, error, before=before, target=profile, by=by)
        raise
    await _to_the_end(_commit(state, bus, mode, previous, by))
    return str(engine.active_profile().id)
