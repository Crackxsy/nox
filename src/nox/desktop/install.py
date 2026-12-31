"""`install(core)`: wires the desktop tools onto a started core.

Returns `None`: nothing to shut down, and nothing to stop polling - every tool here reads the
machine when it is called rather than keeping a picture of it.

Which processes count as "the game" is resolved per call from `sensors.game.process_names`, the same
list the game sensor watches. Reading the config rather than the sensor's state is deliberate: the
answer is then current even if the sensor is off, and the boundary that keeps Nox's hands off the
game must not depend on another component being alive.

The pictures that check whether a step of screen control had an effect are taken here
(`screen_look`), under the rules of `screen.capture` and never written down or sent anywhere.

Off Windows the tools are not registered at all. A window tool that always answers "nothing found"
would be worse than an honest gap, and the capability catalogue already has a word for that.
"""

from __future__ import annotations

import asyncio
import os
import sys
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

import psutil

from nox.core.config import NoxConfig
from nox.core.extension import ExtensionRuntime
from nox.core.logging import get_logger
from nox.desktop.anticheat import ANTI_CHEAT_PROCESSES
from nox.desktop.computer_tools import register_computer_tools
from nox.desktop.computer_use import (
    ComputerUse,
    DryRunSender,
    Win32Sender,
    hotkey_down,
    stop_hotkey_vks,
)
from nox.desktop.effect import Frame, Look, Looks, LookUnavailable, StepCheck, Steps
from nox.desktop.game_guard import GameGuard
from nox.desktop.process_probe import is_nox_process, nox_pids
from nox.desktop.tools import register_desktop_tools
from nox.desktop.win32 import RealWindowProbe
from nox.ipc.dispatch import EmptyPayload, RequestContext
from nox.ipc.roles import LOCAL_UI_ROLES
from nox.security._events import publish_nowait
from nox.security.access import InputLock
from nox.security.model import Decision, Risk, TemporaryGrant
from nox.tools.registry import ToolRegistry
from nox.tools.requests import build_request

log = get_logger(__name__)

__all__ = ["ANTI_CHEAT_PROCESSES", "install", "notice_visible", "screen_look", "screen_looks"]


class CoreLike(Protocol):
    """The subset of `NoxCore` this module needs (structural, so a test needs no real core)."""

    config: NoxConfig
    tool_registry: ToolRegistry
    security: Any
    bus: Any


def _game_pids(core: CoreLike) -> set[int]:
    """Process ids of anything on the watched-game list that is running right now."""
    watched = {name.lower() for name in core.config.sensors.game.process_names}
    if not watched:
        return set()
    pids: set[int] = set()
    for process in psutil.process_iter(["pid", "name"]):
        try:
            if str(process.info.get("name") or "").lower() in watched:
                pids.add(int(process.info["pid"]))
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return pids


#: Set by the benchmark world: computer use runs every guard but sends nothing.
DRY_RUN_ENV = "NOX_COMPUTER_USE_DRY_RUN"

#: Anti-cheat processes, services and drivers live in `nox.desktop.anticheat`.


def _is_nox_on_screen(title: str, process: str) -> bool:
    """Nox's own windows - the figure moves and the notice appears, which is no step's effect."""
    return title.strip() == "Nox" or process.lower().startswith("nox")


def _capture_refusal(core: CoreLike) -> str | None:
    """Why `screen.capture` could not take a picture now, or None."""
    from nox.hands.senses import screen_refusal  # noqa: PLC0415

    privacy = getattr(core.security, "privacy", None)
    if privacy is None:
        return "without the privacy service no picture is taken"
    refusal = screen_refusal(privacy)
    if refusal is not None:
        return refusal
    spec = core.tool_registry.get("screen.capture")
    if spec is None:
        return "screen capture is not set up here"
    state = getattr(core, "state", None)
    mode = "" if state is None else str(state.get("assistant.mode"))
    request = build_request(spec, {}, agent="companion", mode=mode, target="screen")
    if core.security.engine.preview(request).decision is Decision.DENY:
        return "the active profile does not allow screen captures"
    return None


def screen_look(core: CoreLike) -> Look:
    """A picture of the primary monitor for checking a step, in memory only. The rules are those
    of `screen.capture`, asked again for every picture, and none is taken while a game runs or
    owns the screen; privacy zones and Nox's own windows are blanked, and the capture indicator
    shows that a picture is taken."""
    guard = GameGuard(watched=lambda: core.config.sensors.game.process_names)

    async def indicate(active: bool) -> None:
        if core.bus is None:
            return
        from nox.core.events import E, Event  # noqa: PLC0415
        from nox.hands.install import capture_indicator_state  # noqa: PLC0415

        shown = capture_indicator_state(core.security.privacy, "screen", active)
        await core.bus.publish(Event(name=E.PRIVACY_CAPTURE_CHANGED, payload=shown.model_dump()))

    async def look() -> Frame:
        from nox.hands import senses  # noqa: PLC0415

        refusal = _capture_refusal(core)
        if guard.running() or guard.in_front():
            refusal = "a game is running or something owns the screen"
        if refusal is not None:
            raise LookUnavailable(refusal)
        privacy = core.security.privacy

        def hidden(title: str, process: str) -> str | None:
            if _is_nox_on_screen(title, process):
                return "nox"
            zone: str | None = privacy.match_zone(title, process)
            return zone

        await indicate(True)
        try:
            rgb, size, share = await asyncio.to_thread(senses.grab_primary, hidden)
        except senses.CaptureUnavailable as exc:
            raise LookUnavailable(str(exc)) from exc
        finally:
            await indicate(False)
        return Frame(rgb, size[0], size[1], share)

    return look


def notice_visible(core: CoreLike) -> bool:
    """Whether the shell, which draws the control notice, is there to draw it."""
    if os.environ.get(DRY_RUN_ENV):
        return True  # nothing is sent, so there is nothing to announce
    missing = object()
    hub: Any = getattr(core, "hub", missing)
    if hub is missing:
        return True  # a stand-in without any IPC server
    return hub is not None and any(client.role == "shell" for client in hub.clients())


def _step_check(core: CoreLike) -> StepCheck | None:
    # A dry run sends nothing and so must not look at the real screen either.
    return None if os.environ.get(DRY_RUN_ENV) else StepCheck(screen_look(core))


def screen_looks(core: CoreLike) -> Looks:
    """ "Looked again" means: the senses described a newer screen picture for the model. Asked
    for late, since the extensions are listed only after all of them are installed."""

    def mark() -> Callable[[], bool]:
        hands = getattr(core, "extensions", {}).get("hands")
        senses = getattr(hands, "senses", None)
        return senses.look_mark() if senses is not None else lambda: False

    return mark


def _install_computer_use(
    core: CoreLike, check: StepCheck | None = None, steps: Steps | None = None
) -> ComputerUse:
    """The second input-synthesis module (`nox.desktop.computer_use`); off until enabled."""
    settings = core.config.desktop.computer_use
    engine = core.security.engine
    privacy = getattr(core.security, "privacy", None)
    # The same fail-closed lock a node uses: processes, anti-cheat services and drivers, the
    # program in front and full-screen state. The list is read on every question, so a game added
    # to it while Nox runs counts at once.
    guard = GameGuard(watched=lambda: core.config.sensors.game.process_names)

    def audit(action: str, target: str, result: str) -> None:
        core.security.audit.append(
            actor="companion",
            tool="computer",
            action=action,
            target=target,
            decision="allow" if result == "ok" else "deny",
            result=result,
        )

    def notice(active: bool, reason: str) -> None:
        publish_nowait(
            core.bus,
            "desktop.computer_use",
            {"active": active, "reason": reason, "stop": settings.stop_hotkey},
            source="desktop",
        )

    computer = ComputerUse(
        enabled=lambda: bool(core.config.desktop.computer_use.enabled),
        game_running=guard.running,
        game_in_foreground=guard.in_front,
        nox_pids=nox_pids,
        sender=lambda: (
            DryRunSender()
            if os.environ.get(DRY_RUN_ENV)
            else Win32Sender(stop_hotkey_vks(core.config.desktop.computer_use.stop_hotkey))
        ),
        audit=audit,
        notice=notice,
        nox_process=is_nox_process,
        confirmation_pending=lambda: bool(engine.pending()),
        lock_cause=guard.cause,
        # The zones the user configured; the shipped ones without a privacy service.
        zone_of=privacy.match_zone if privacy is not None else None,
        # For typing, which has no sender of its own.
        stop_pressed=lambda: hotkey_down(core.config.desktop.computer_use.stop_hotkey),
        stopped=lambda: core.security.killswitch.is_engaged(),
    )
    registry = getattr(core, "registry", None)
    if registry is not None:
        # The core refuses "allow" answers and privileged UI requests while this could click.
        registry.policy.add_condition(InputLock(computer.blocks_confirmation))

        async def status(_ctx: RequestContext, _payload: EmptyPayload) -> dict[str, Any]:
            # For a shell that starts or reconnects while a session is open. Calm by its
            # name (`.status`), so the input lock lets it through.
            return {"active": computer.active}

        registry.register("desktop.computer.status", EmptyPayload, status, roles=LOCAL_UI_ROLES)

    def grant(minutes: int) -> str:
        grant_id = f"computer-{uuid.uuid4().hex[:12]}"
        engine.grant_temporary(
            TemporaryGrant(
                grant_id=grant_id,
                scope="session:computer/*",
                max_risk=Risk.MEDIUM,
                expires_at=datetime.now(UTC) + timedelta(minutes=minutes),
                granted_by="user",
            )
        )
        return grant_id

    end = register_computer_tools(
        core.tool_registry,
        computer,
        lambda: core.config.desktop.computer_use,
        grant=grant,
        revoke=engine.revoke,
        unremember=lambda: engine.revoke_scope("session:computer/session_start"),
        check=check or _step_check(core),
        notice_visible=lambda: notice_visible(core),
        steps=steps,
    )

    async def on_kill() -> None:
        end("kill switch")

    core.security.killswitch.register_stop_hook("desktop.computer_use", on_kill)
    orchestrator = getattr(core, "orchestrator", None)
    if orchestrator is not None:
        # "Stopp" ends the session and takes its grant back, not only the turn that runs.
        orchestrator.add_user_stop_hook("desktop.computer_use", lambda: end("stop"))
    return computer


def install(core: CoreLike) -> ExtensionRuntime:
    if sys.platform != "win32":  # pragma: no cover - the target platform is Windows
        log.info("desktop.not_windows", detail="no desktop tools registered")
        return None
    try:
        probe: Any = RealWindowProbe()
    except RuntimeError as exc:  # pragma: no cover - a Windows without user32
        log.warning("desktop.probe_unavailable", error=str(exc))
        return None

    # Computer use first: typing shares its self-approval lock (`InputGuard`).
    check = _step_check(core)
    # One count of useless steps for computer use and typing.
    steps = Steps(looks=screen_looks(core))
    computer = _install_computer_use(core, check, steps)
    privacy = getattr(core.security, "privacy", None)
    register_desktop_tools(
        core.tool_registry,
        probe,
        lambda: _game_pids(core),
        input_guard=computer,
        # The zones the user configured; the shipped ones without a privacy service.
        zone_of=privacy.match_zone if privacy is not None else None,
        check=check,
        steps=steps,
    )
    log.info("desktop.installed")
    return None
