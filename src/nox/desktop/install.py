"""`install(core)`: wires the desktop tools onto a started core.

Returns `None`: nothing to shut down, and nothing to stop polling - every tool here reads the
machine when it is called rather than keeping a picture of it.

Which processes count as "the game" is resolved per call from `sensors.game.process_names`, the same
list the game sensor watches. Reading the config rather than the sensor's state is deliberate: the
answer is then current even if the sensor is off, and the boundary that keeps Nox's hands off the
game must not depend on another component being alive.

Off Windows the tools are not registered at all. A window tool that always answers "nothing found"
would be worse than an honest gap, and the capability catalogue already has a word for that.
"""

from __future__ import annotations

import os
import sys
import uuid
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
from nox.desktop.game_guard import GameGuard
from nox.desktop.process_probe import is_nox_process, nox_pids
from nox.desktop.tools import register_desktop_tools
from nox.desktop.win32 import RealWindowProbe
from nox.ipc.dispatch import EmptyPayload, RequestContext
from nox.ipc.roles import LOCAL_UI_ROLES
from nox.security._events import publish_nowait
from nox.security.access import InputLock
from nox.security.model import Risk, TemporaryGrant
from nox.tools.registry import ToolRegistry

log = get_logger(__name__)

__all__ = ["ANTI_CHEAT_PROCESSES", "install"]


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


def _install_computer_use(core: CoreLike) -> ComputerUse:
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
    computer = _install_computer_use(core)
    privacy = getattr(core.security, "privacy", None)
    register_desktop_tools(
        core.tool_registry,
        probe,
        lambda: _game_pids(core),
        input_guard=computer,
        # The zones the user configured; the shipped ones without a privacy service.
        zone_of=privacy.match_zone if privacy is not None else None,
    )
    log.info("desktop.installed")
    return None
