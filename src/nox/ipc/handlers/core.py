"""The core's own IPC requests: state, mode, privacy, kill switch, voice, chat, pet and workers.

Both halves of a request live here - the payload model and the handler that receives it - so a
reader sees the whole contract in one place, the way the settings area already did it.
`register_core_handlers(core)` is called once during boot, before the hub accepts connections.

Two boundaries are enforced in this module rather than left to the caller:

* **A security change carries the PIN.** `privacy.set` can weaken protection, and
  `security.pin_required_for_security_changes` says a configured PIN must authorise that. Only a
  relaxing change is gated: switching *to* a stricter privacy mode, or turning a capture device
  *off*, never asks for a PIN, because nobody may be prevented from making Nox safer.
* **A worker may only register the service it was spawned as.** The core spawns a worker with a
  one-time token issued to the client id `worker:<service>`, so the id the connection
  authenticated as decides which service it may claim - not the service name in its own payload.
"""

from __future__ import annotations

import asyncio
import contextlib
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, Field, StrictBool

from nox.core.config.assistant import WhisperModel
from nox.core.config.speech import voice_section_for_worker
from nox.core.events import E, Event, HealthStatus
from nox.core.health_reasons import provider_reason_code, shown_plugin_id
from nox.core.logging import get_logger
from nox.core.modes import DEFAULT_PROFILE as MODE_DEFAULT_PROFILE
from nox.core.modes import PROFILE_FOR_MODE as MODE_PROFILES
from nox.core.modes import (
    ModeSwitchError,
    guard_for,
    profile_for,
    refusal_sentence,
    switch_mode,
)
from nox.core.state import Mode, PrivacyMode, SystemLevel
from nox.data.backup import BackupError
from nox.data.recovery import record_history_cleared
from nox.ipc import pet_view
from nox.ipc.dispatch import EmptyPayload, RequestContext
from nox.ipc.errors import ERR_PERMISSION, ERR_UNAVAILABLE, ERR_VALIDATION, IpcError
from nox.ipc.roles import (
    CONFIRMING_ROLES,
    DEVICE_ROLE,
    LOCAL_UI_ROLES,
    UI_ROLES,
    is_owner_role,
)
from nox.memory.capture import turn_origin
from nox.private.install import PrivateRuntime
from nox.security.access import Allow, Approval
from nox.security.audit import HistoryRefusedError
from nox.security.constants import RESUME_ROLES, USER_KILL_ORIGINS
from nox.security.gate import PinRequiredError, relaxes_privacy
from nox.security.model import Decision, Risk
from nox.security.privacy import (
    CAPTURE_KINDS,
    PrivacyNotSavedError,
    privacy_state_for_workers,
)
from nox.security.secrets import TrivialPinError
from nox.settings.layers import UserConfigError
from nox.settings.pin_removal import SWITCHED_OFF_PATHS, save_switched_off
from nox.stream.guard import ON_AIR_PATH
from nox.stream.outgoing import core_on_air
from nox.voice.engine_status import HearingState, SpeechState

if TYPE_CHECKING:
    from nox.app import NoxCore

log = get_logger(__name__)

__all__ = [
    "PROFILE_FOR_MODE",
    "PUBLIC_STATE_ROOTS",
    "ChatSend",
    "CoreHandlers",
    "FunkenTopRequest",
    "ModeSet",
    "PermissionReply",
    "PetInteract",
    "PrivacySet",
    "SecurityKill",
    "SecurityPanic",
    "SecurityPinSet",
    "SecurityResume",
    "StateGet",
    "VoiceMute",
    "VoicePtt",
    "WorkerHeartbeat",
    "WorkerReady",
    "WorkerRegister",
    "register_core_handlers",
]

#: The state subtrees a pet renderer or a plugin may read. Everything else - conversations,
#: memory, stream data - is outside what either of them needs to do its job.
PUBLIC_STATE_ROOTS: tuple[str, ...] = ("assistant", "privacy", "system")

#: Assistant mode -> the permission profile it selects.
# The mode -> profile table lives with the switch itself (`nox.core.modes`); re-exported here for
# the callers that read it from the handlers.
PROFILE_FOR_MODE = MODE_PROFILES
DEFAULT_PROFILE = MODE_DEFAULT_PROFILE


# ---- payload models -----------------------------------------------------------------------------

#: Longest chat message, in characters: it goes into the model's context and the stored history.
CHAT_TEXT_MAX = 16_000


class StateGet(BaseModel):
    path: str | None = None


class ModeSet(BaseModel):
    mode: Mode
    #: Needed only when the mode allows more than the current and the configured profile.
    pin: str | None = Field(default=None, max_length=128)


class PrivacySet(BaseModel):
    mode: PrivacyMode | None = None
    microphone: bool | None = None
    screen: bool | None = None
    camera: bool | None = None
    confirmed: bool = False
    #: Required only for a change that relaxes privacy, and only while a PIN is configured.
    pin: str | None = None


class SecurityKill(BaseModel):
    reason: str = ""
    origin: str = "ui"


class SecurityPanic(BaseModel):
    origin: str = "ui"


class SecurityPinSet(BaseModel):
    """`security.pin.set`: set, change or (with an empty `new_pin`) remove the security PIN."""

    #: The PIN in force now; needed as soon as there is one.
    current_pin: str = Field(default="", max_length=128)
    new_pin: str = Field(default="", max_length=128)


class SecurityResume(BaseModel):
    pin: str | None = None


class DataBackupsDelete(BaseModel):
    """`data.backups.delete`: every backup and every database set aside."""

    pin: str = Field(default="", max_length=128)


class DataHistoryDelete(BaseModel):
    """`data.history.delete`: the security log (not conversations or memory)."""

    pin: str = Field(default="", max_length=128)
    #: Delete the backups too: they still hold the history until they expire.
    backups: StrictBool = False


class PermissionReply(BaseModel):
    grant_id: str
    decision: Decision
    remember: bool = False
    #: Needed from a paired device to allow anything at high or critical risk.
    pin: str | None = Field(default=None, max_length=128)


class VoicePtt(BaseModel):
    pressed: bool


class VoiceMute(BaseModel):
    #: Strict: "false", 0 or "no" are not booleans - never quietly read as one (the calm rule of
    #: `nox.security.access.calm_call` depends on it).
    muted: StrictBool


class ChatSend(BaseModel):
    text: str = Field(max_length=CHAT_TEXT_MAX)
    session_id: str | None = Field(default=None, max_length=128)
    speak: bool = True
    language: str | None = Field(default=None, max_length=35)


class PetInteract(BaseModel):
    type: str = "click"
    x: float | None = None
    y: float | None = None


class WorkerRegister(BaseModel):
    service: str
    capabilities: list[str] = []
    pid: int


class WorkerReady(BaseModel):
    service: str
    #: Voice worker only: which engines loaded (`nox.voice.engine_status`), and the configured
    #: speech model when it did not.
    speech: SpeechState = "ok"
    hearing: HearingState = "ok"
    stt_model: WhisperModel | Literal[""] = ""


class WorkerHeartbeat(BaseModel):
    load: float = 0.0
    status: str = "running"
    #: The voice worker's microphone state (`available`, `limited` or `unavailable`) and why. Empty
    #: from every worker that has no microphone and from a voice worker that is not capturing yet.
    capture: str = ""
    capture_reason: str = ""
    #: A note about the input side that is not a failure, for the voice health line.
    capture_hint: str = ""
    #: The voice worker's 95th-percentile silence between two sentences of one answer (ms) and how
    #: many gaps that is over; absent until a long enough answer was spoken.
    speech_gap_p95_ms: float | None = None
    speech_gaps: int = 0


class FunkenTopRequest(BaseModel):
    limit: int = 10


def _capture_for_worker(core: NoxCore) -> dict[str, Any]:
    """What `privacy.capture_changed` would say right now (`seq` included); everything off
    without the privacy service, so a worker never takes a missing answer for permission."""
    security = getattr(core, "security", None)
    capture: dict[str, Any] = privacy_state_for_workers(getattr(security, "privacy", None))[
        "capture"
    ]
    return capture


def _muted(core: NoxCore) -> bool:
    """A worker starts unmuted, also one that is started again while Nox is muted."""
    state = getattr(core, "state", None)
    return state is not None and bool(state.get("assistant.muted"))


def _capture_in_force(core: NoxCore, snapshot: dict[str, Any]) -> None:
    """The state tree does not follow the capture switches (only their events do), so a snapshot
    takes them from the privacy service: a page that loads says what is allowed now."""
    privacy = getattr(getattr(core, "security", None), "privacy", None)
    if privacy is None:
        return
    allows = getattr(privacy, "allows_capture", None)
    if allows is None:
        return
    for kind in CAPTURE_KINDS:
        snapshot["privacy"][kind] = allows(kind)
    # Despite its name the pages read this as the events' `cloud`: allowed, not in flight.
    snapshot["privacy"]["cloud_request_active"] = privacy.allows_cloud()


# ---- what a paired device sees -------------------------------------------------------------------


def _provider_for_device(card: dict[str, Any]) -> dict[str, Any]:
    """A provider card with its reason as a code (`nox.core.health_reasons`), for a device."""
    try:
        status = HealthStatus(str(card.get("status", "")))
    except ValueError:
        status = HealthStatus.UNAVAILABLE
    return {**card, "reason": provider_reason_code(status, str(card.get("reason") or ""))}


def _plugin_code(plugins: Any, plugin_id: str) -> str:
    """The health code for one plugin's state (`PluginManager.health_of`), for a paired device."""
    try:
        _status, code = plugins.health_of(plugin_id)
    except Exception:  # noqa: BLE001 - a status list must answer, whatever one plugin does
        return "plugin_unknown"
    return str(code)


# ---- registration -------------------------------------------------------------------------------


def register_core_handlers(core: NoxCore) -> None:
    """Register every core request on `core.registry`."""
    CoreHandlers(core).register()


class CoreHandlers:
    """The handlers, bound to one core. A class, so each handler stays a short method."""

    def __init__(self, core: NoxCore) -> None:
        self._core = core

    def register(self) -> None:
        assert self._core.registry is not None
        reg = self._core.registry.register
        ui = UI_ROLES
        reg("state.get", StateGet, self.state_get, roles=(*ui, "pet", "overlay", "plugin"))
        reg("health.get", EmptyPayload, self.health_get, roles=ui)
        # A mode switch changes which profile - and so which tools - Nox may use: administration.
        reg("mode.set", ModeSet, self.mode_set, roles=LOCAL_UI_ROLES)
        # Changing privacy and resuming after the kill switch are administration; engaging the
        # kill switch or panic mode is for everyone, a paired phone included.
        reg("privacy.set", PrivacySet, self.privacy_set, roles=(*LOCAL_UI_ROLES, "supervisor"))
        reg("security.kill", SecurityKill, self.kill, roles=(*ui, "supervisor"))
        reg("security.panic", SecurityPanic, self.panic, roles=(*ui, "supervisor"))
        reg("security.resume", SecurityResume, self.resume, roles=(*LOCAL_UI_ROLES, "supervisor"))
        # `nox pin` and the dashboard on this computer, never a paired device: whoever sets the
        # PIN decides what it protects.
        reg("security.pin.set", SecurityPinSet, self.pin_set, roles=LOCAL_UI_ROLES)
        # What cannot be undone: on the computer Nox runs on only, and with the PIN.
        reg("data.status", EmptyPayload, self.data_status, roles=LOCAL_UI_ROLES)
        reg(
            "data.backups.delete", DataBackupsDelete, self.data_backups_delete, roles=LOCAL_UI_ROLES
        )
        reg(
            "data.history.delete", DataHistoryDelete, self.data_history_delete, roles=LOCAL_UI_ROLES
        )
        reg(
            "security.permission.reply",
            PermissionReply,
            self.permission_reply,
            roles=CONFIRMING_ROLES,
        )
        reg(
            "security.permission.pending",
            EmptyPayload,
            self.permission_pending,
            roles=CONFIRMING_ROLES,
        )
        reg("voice.ptt", VoicePtt, self.voice_ptt, roles=("shell",))
        reg("voice.mute", VoiceMute, self.voice_mute, roles=ui)
        reg("voice.latency", EmptyPayload, self.voice_latency, roles=LOCAL_UI_ROLES)
        reg("chat.send", ChatSend, self.chat_send, roles=ui)
        reg("ai.providers", EmptyPayload, self.ai_providers, roles=ui)
        reg("pet.interact", PetInteract, self.pet_interact, roles=("pet", "shell"))
        # Worker registration is for spawned workers only; see the module docstring.
        reg("worker.register", WorkerRegister, self.worker_register, roles=("worker",))
        reg("worker.ready", WorkerReady, self.worker_ready, roles=("worker",))
        reg("worker.heartbeat", WorkerHeartbeat, self.worker_heartbeat, roles=("worker", "plugin"))
        reg("plugin.status", EmptyPayload, self.plugin_status, roles=ui)
        reg("stream.session.status", EmptyPayload, self.stream_session_status, roles=ui)
        reg("stream.funken.top", FunkenTopRequest, self.stream_funken_top, roles=ui)

    # ---- state and health ------------------------------------------------------------------------

    async def state_get(self, ctx: RequestContext, p: StateGet) -> dict[str, Any]:
        core = self._core
        assert core.state is not None
        if p.path == ON_AIR_PATH and ctx.role == "plugin":
            # Not part of the state tree: the plugin that talks to others asks before it relaxes.
            return {"path": p.path, "value": core_on_air(core)}
        snapshot = core.state.snapshot()
        _capture_in_force(core, snapshot)
        if ctx.role not in ("pet", "overlay", "plugin"):
            if p.path:
                return {"path": p.path, "value": core.state.get(p.path)}
            return snapshot
        if ctx.role in pet_view.ROLES:
            # The pet and the overlay: the public roots without the paths that carry words.
            mode = core.security.privacy.mode.value if core.security is not None else ""
            shown = pet_view.public_snapshot(snapshot, ctx.role, mode)
            if ctx.role == "pet":
                # A page that loads (or reloads) must know at once why the figure rests, not at
                # the next 30 s tick. Only the desktop pet is told (`pet_view.PET_ONLY_FIELDS`).
                pet = getattr(core, "pet", None)
                if pet is not None:
                    now = pet.snapshot()
                    shown["pet_rest"] = {
                        "rest": now.rest,
                        "quiet": now.quiet,
                        "posture": now.posture,
                    }
            return shown
        public = {root: snapshot[root] for root in PUBLIC_STATE_ROOTS}
        if ctx.role == "plugin" and p.path:
            if p.path.split(".", 1)[0] not in PUBLIC_STATE_ROOTS:
                raise IpcError(ERR_PERMISSION, f"plugins may not read {p.path!r}")
            return {"path": p.path, "value": core.state.get(p.path)}
        return public

    async def health_get(self, _ctx: RequestContext, _p: EmptyPayload) -> dict[str, Any]:
        return self._core.health_json()

    async def ai_providers(self, ctx: RequestContext, _p: EmptyPayload) -> dict[str, Any]:
        providers = await self._core.providers_json()
        if not is_owner_role(ctx.role):
            # A paired device shows the same provider rail, worded from the code: a provider's
            # own reason can carry a version, a model name, a path or an exception text, which
            # stay on the computer Nox runs on.
            providers = [_provider_for_device(card) for card in providers]
        return {"providers": providers}

    # ---- mode and privacy ------------------------------------------------------------------------

    async def mode_set(self, ctx: RequestContext, p: ModeSet) -> dict[str, Any]:
        """Switch the assistant mode and the permission profile that belongs to it.

        Every mode is meant to be one click away; the PIN is asked only when the profile would
        allow more than the current and the configured one (`nox.core.modes`). It reports
        the profile the engine actually ended up on: telling the UI a
        profile changed when it did not is the kind of small lie that costs trust later.
        """
        core = self._core
        assert core.state is not None and core.security is not None and core.bus is not None
        engine = core.security.engine
        guard = guard_for(core.security, core.config)
        try:
            pin_verified = False
            # A check that fails verifies nothing: `switch_mode` asks the guard again, still
            # requires the PIN where it says so, and reports a profile it cannot load.
            with contextlib.suppress(ModeSwitchError):
                if guard.needs_pin(engine, profile_for(p.mode)):
                    try:
                        await core.security.gate.require(p.pin, action="mode.set", by=ctx.role)
                    except PinRequiredError as exc:
                        raise IpcError(ERR_PERMISSION, exc.reason) from exc
                    pin_verified = True
            active = await switch_mode(
                core.state,
                engine,
                core.bus,
                p.mode,
                by=ctx.role,
                guard=guard,
                authorised=pin_verified,
                by_person=True,
            )
        except ModeSwitchError as exc:
            language = core.config.identity.ui_language
            raise IpcError(ERR_UNAVAILABLE, refusal_sentence(exc, language)) from exc
        return {"ok": True, "mode": p.mode.value, "profile": active}

    async def privacy_set(self, ctx: RequestContext, p: PrivacySet) -> dict[str, Any]:
        core = self._core
        assert core.security is not None and core.state is not None
        privacy = core.security.privacy
        await self._authorize_privacy_change(ctx, p)
        if p.mode in (PrivacyMode.FULL, PrivacyMode.BALANCED) and privacy.private_session:
            # Choosing a level that allows the cloud while private mode holds Nox at PRIVATE would
            # change nothing on the surface. It means: end private mode.
            private = core.extensions.get("private")
            if isinstance(private, PrivateRuntime):
                language = core.config.identity.ui_language
                await private.session.set(False, by=ctx.role, language=language)
        if p.mode is not None:
            await privacy.set_mode(p.mode, by=ctx.role, confirmed=p.confirmed)
        if any(value is not None for value in (p.microphone, p.screen, p.camera)):
            await privacy.set_capture(
                microphone=p.microphone, screen=p.screen, camera=p.camera, by=ctx.role
            )
        await core.state.update("privacy.mode", privacy.mode.value, reason="privacy.set")
        try:
            await privacy.flush()  # answered only once the choice survives a restart
        except PrivacyNotSavedError as exc:
            raise IpcError(
                ERR_UNAVAILABLE,
                "The change is in force now but could not be saved. Check privacy.json in the "
                "data folder.",
            ) from exc
        result: dict[str, Any] = privacy.state.model_dump(mode="json")
        return result

    async def _authorize_privacy_change(self, ctx: RequestContext, p: PrivacySet) -> None:
        """Ask for the PIN when the request would give Nox more freedom than it has now."""
        core = self._core
        assert core.security is not None
        gate = core.security.gate
        if not gate.is_required():
            return
        # Against the mode the user chose: private mode lifts when it ends, it is no level to leave.
        current = core.security.privacy.configured_mode
        relaxing = p.mode is not None and relaxes_privacy(current, p.mode)
        enabling = any(value is True for value in (p.microphone, p.screen, p.camera))
        if not relaxing and not enabling:
            return
        try:
            await gate.require(p.pin, action="privacy.set", by=ctx.role)
        except PinRequiredError as exc:
            raise IpcError(ERR_PERMISSION, exc.reason) from exc

    # ---- kill switch -----------------------------------------------------------------------------

    async def kill(self, ctx: RequestContext, p: SecurityKill) -> dict[str, Any]:
        # A UI client may only name a user origin; anything else is clamped to the caller's role,
        # so a client cannot dress its own kill up as a PIN-gated security event.
        assert self._core.security is not None
        origin = p.origin if p.origin in USER_KILL_ORIGINS else ctx.role
        report = await self._core.security.killswitch.engage(origin, p.reason)
        if ctx.role != "shell":  # the shell reads this answer and warns itself
            self._core.report_incomplete_stop(report)
        return {"ok": True, "report": report.model_dump(mode="json")}

    async def panic(self, ctx: RequestContext, p: SecurityPanic) -> dict[str, Any]:
        report = await self._core.panic_report(by=p.origin or ctx.role)
        return {"ok": True, "report": report.model_dump(mode="json")}

    async def resume(self, ctx: RequestContext, p: SecurityResume) -> dict[str, Any]:
        """Leave safe mode.

        Only the user-controlled surfaces may ask: the shell, the dashboard, and the tray or
        hotkey path that reaches the core through the supervisor. The PIN is required after a
        security-path kill - tamper, a broken audit chain, panic; without a PIN configured the
        explicit request is the authorisation, and it is audited as such.
        """
        core = self._core
        assert core.security is not None and core.state is not None and core.bus is not None
        if ctx.role not in RESUME_ROLES:
            raise IpcError(ERR_PERMISSION, f"role {ctx.role!r} may not resume from safe mode")
        killswitch = core.security.killswitch
        pin = core.security.pin
        asked = killswitch.stops  # a stop arriving from here on wins over this resume
        locked = False
        if killswitch.security_path and pin.is_set():
            status = await pin.verify_pin_async(p.pin, by=ctx.role) if p.pin else None
            pin_ok = status is not None and status.ok
            locked = status is not None and status.locked
        else:
            pin_ok = True
        ok = await killswitch.resume(pin_ok=pin_ok, by=ctx.role, since=asked)
        if ok and killswitch.stops == asked:
            await core.state.update("system.level", SystemLevel.RUNNING.value, reason="resume")
        ok = ok and killswitch.stops == asked
        if ok:
            await core.bus.publish(Event(name=E.SYSTEM_STARTED, payload={"resumed": True}))
            core.ensure_voice_worker()
        return {"ok": ok, "reason": "locked"} if locked else {"ok": ok}

    async def pin_set(self, ctx: RequestContext, p: SecurityPinSet) -> dict[str, Any]:
        """The first PIN needs no proof; changing or removing one needs the old one, with the
        same lockout as everywhere else. Removing it switches off what may only be on with one."""
        assert self._core.security is not None
        pin = self._core.security.pin
        if pin.is_set():
            await self._prove_pin(ctx, p.current_pin)
        if not p.new_pin:
            await self._switch_off_without_pin()
            await asyncio.to_thread(pin.clear_pin, by=ctx.role)
            return {"ok": True}
        try:
            await asyncio.to_thread(pin.set_pin, p.new_pin, by=ctx.role)
        except ValueError as exc:
            reason = "too_simple" if isinstance(exc, TrivialPinError) else "too_short"
            raise IpcError(ERR_VALIDATION, str(exc), details={"reason": reason}) from exc
        return {"ok": True}

    async def _prove_pin(self, ctx: RequestContext, value: str) -> None:
        assert self._core.security is not None
        status = await self._core.security.pin.verify_pin_async(value, by=ctx.role)
        if status.not_in_store:  # no entry can be right: say what helps instead
            raise IpcError(ERR_PERMISSION, status.reason, details={"reason": "not_in_store"})
        if not status.ok:
            reason = "locked" if status.locked else "wrong_pin"
            raise IpcError(
                ERR_PERMISSION, "the current PIN is not right", details={"reason": reason}
            )

    async def data_status(self, ctx: RequestContext, p: EmptyPayload) -> dict[str, Any]:
        core = self._core
        assert core.security is not None and core.backups is not None
        backups = core.backups
        kept = await asyncio.to_thread(backups.backups)
        return {
            "backups": len(kept),
            "newest": kept[0].created_at.isoformat() if kept else None,
            "automatic": backups.policy.enabled,
            "held": backups.held() or backups.unreadable(),
            "pin_set": core.security.pin.is_set(),
        }

    async def data_backups_delete(
        self, ctx: RequestContext, p: DataBackupsDelete
    ) -> dict[str, Any]:
        await self._may_delete(ctx, p.pin, backups=True)
        return {"ok": True, "files": await self._delete_backups(ctx)}

    async def data_history_delete(
        self, ctx: RequestContext, p: DataHistoryDelete
    ) -> dict[str, Any]:
        await self._may_delete(ctx, p.pin, backups=p.backups)
        core = self._core
        assert core.security is not None and core.backups is not None
        security, db_path = core.security, core.backups.db_path

        def clear() -> int:
            security.audit.flush()
            if not security.audit_store.verify_chain_detailed().ok:
                raise HistoryRefusedError("the audit chain does not verify")
            # Noted first: without the note a restore would bring the history back.
            record_history_cleared(db_path, datetime.now(UTC))
            return security.audit_store.clear_history(actor=ctx.role)

        try:
            removed = await asyncio.to_thread(clear)
        except HistoryRefusedError as exc:
            raise IpcError(ERR_UNAVAILABLE, str(exc), details={"reason": "audit_broken"}) from exc
        except OSError as exc:
            raise IpcError(
                ERR_UNAVAILABLE,
                "the deletion cannot be noted, so nothing was deleted",
                details={"reason": "not_saved"},
            ) from exc
        files = await self._delete_backups(ctx) if p.backups else 0
        return {"ok": True, "entries": removed, "files": files}

    async def _may_delete(self, ctx: RequestContext, pin: str, *, backups: bool) -> None:
        """A PIN that is set and right, and - for the backups - copies that are not held."""
        core = self._core
        assert core.security is not None and core.backups is not None
        if not core.security.pin.is_set():
            raise IpcError(ERR_PERMISSION, "set a PIN first", details={"reason": "no_pin"})
        await self._prove_pin(ctx, pin)
        if backups and (core.backups.held() or core.backups.unreadable()):
            raise IpcError(
                ERR_UNAVAILABLE,
                "the backups are held until the recovery notice is read",
                details={"reason": "held"},
            )

    async def _delete_backups(self, ctx: RequestContext) -> int:
        core = self._core
        assert core.security is not None and core.backups is not None
        try:
            files = await asyncio.to_thread(core.backups.purge)
        except BackupError as exc:
            self._note_data_action(ctx, "backups.delete", "error")
            raise IpcError(ERR_UNAVAILABLE, str(exc), details={"reason": "not_deleted"}) from exc
        self._note_data_action(ctx, "backups.delete", "ok")
        return files

    def _note_data_action(self, ctx: RequestContext, action: str, result: str) -> None:
        assert self._core.security is not None
        self._core.security.audit.append(
            actor=ctx.role,
            tool="data",
            action=action,
            target="",
            decision="allow",
            result=result,
        )

    async def _switch_off_without_pin(self) -> None:
        """Network access and computer control, saved and in effect at once; the PIN stays if
        they cannot be saved."""
        core = self._core
        try:
            await asyncio.to_thread(save_switched_off)
        except (OSError, UserConfigError) as exc:
            raise IpcError(
                ERR_UNAVAILABLE,
                "the settings cannot be saved, so the PIN stays",
                details={"reason": "not_saved"},
            ) from exc
        core.config.ipc.lan.enabled = False
        core.config.ipc.lan.allow_public_clients = False
        # Read before every input event, so a running session ends here.
        core.config.desktop.computer_use.enabled = False
        # The nodes first: their listener builds on the network listener's certificates.
        nodes = (getattr(core, "extensions", None) or {}).get("node")
        for listener in (nodes, getattr(core, "lan_runtime", None)):
            if listener is not None:
                listener.enabled = False
                await listener.stop()
        if core.bus is not None:
            payload = {"paths": list(SWITCHED_OFF_PATHS)}
            await core.bus.publish(Event(name=E.SETTINGS_CHANGED, payload=payload))

    async def permission_reply(self, ctx: RequestContext, p: PermissionReply) -> dict[str, Any]:
        """The first answer wins. A paired device answers this one request only: its "always" is
        not turned into a lasting grant, so a lost phone cannot widen what Nox may do later. To
        allow anything at high or critical risk it needs the PIN - otherwise a phone could ask Nox
        for something through the chat and then allow it itself (`nox.security.device_pin`). The
        audit trail names the client that answered."""
        core = self._core
        assert core.security is not None and core.registry is not None
        engine = core.security.engine

        def pending_risk() -> Risk | None:
            request = engine.pending_request(p.grant_id)
            return request.risk if request is not None else None

        # While Nox may be the one clicking - synthetic input here, or a session on a paired PC -
        # an "allow" must come from somebody Nox cannot be, and a device needs its PIN for
        # anything risky (`nox.security.access`). A "deny" always counts; a refused "allow"
        # leaves the dialog open.
        verdict = await core.registry.policy.approval(
            ctx.client,
            Approval(allow=p.decision is Decision.ALLOW, pin=p.pin, risk=pending_risk),
        )
        if not isinstance(verdict, Allow):
            # `sub_reason`: the stable code the dashboard words itself.
            answer: dict[str, Any] = {"ok": False, "reason": verdict.reason}
            if verdict.code:
                answer["sub_reason"] = verdict.code
            return answer
        remember = p.remember and ctx.role != DEVICE_ROLE
        ok = engine.reply(p.grant_id, p.decision, remember=remember, by=ctx.client_id or ctx.role)
        return {"ok": ok, "remembered": remember and ok}

    async def permission_pending(self, _ctx: RequestContext, _p: EmptyPayload) -> dict[str, Any]:
        """Questions still open, for a dashboard that (re)connects while one waits."""
        assert self._core.security is not None
        return {
            "pending": [
                r.model_dump(mode="json") for r in self._core.security.engine.pending_requests()
            ]
        }

    # ---- voice, chat, pet ------------------------------------------------------------------------

    async def voice_ptt(self, _ctx: RequestContext, p: VoicePtt) -> dict[str, Any]:
        core = self._core
        assert core.hub is not None
        client_id = core.workers.client_id("voice")
        if client_id is None:
            return {"ok": False, "reason": "voice worker unavailable"}
        await core.hub.request(client_id, "voice.ptt", {"pressed": p.pressed}, timeout=2.0)
        return {"ok": True}

    async def voice_mute(self, _ctx: RequestContext, p: VoiceMute) -> dict[str, Any]:
        core = self._core
        assert core.state is not None and core.bus is not None and core.hub is not None
        await core.state.update("assistant.muted", p.muted, reason="voice.mute")
        client_id = core.workers.client_id("voice")
        if client_id is None:
            await core.bus.publish(Event(name=E.VOICE_MUTED, payload={"muted": p.muted}))
            return {"ok": True, "muted": p.muted}
        try:
            await core.hub.request(client_id, "voice.mute", {"muted": p.muted}, timeout=2.0)
        except IpcError as exc:
            # The state change stands; the worker picks the flag up when it reconnects.
            log.warning("voice.mute_not_delivered", code=exc.code, muted=p.muted)
        return {"ok": True, "muted": p.muted}

    async def voice_latency(self, _ctx: RequestContext, _p: EmptyPayload) -> dict[str, Any]:
        """How long recent voice turns took, from the end of the utterance to the first sound.

        P50/P95 over the last turns, kept by the voice worker (nothing leaves the machine).
        """
        core = self._core
        assert core.hub is not None
        client_id = core.workers.client_id("voice")
        if client_id is None:
            return {"ok": False, "reason": "voice worker unavailable"}
        return await core.hub.request(client_id, "voice.latency", {}, timeout=2.0)

    async def chat_send(self, ctx: RequestContext, p: ChatSend) -> dict[str, Any]:
        assert self._core.orchestrator is not None

        async def on_chunk(delta: str) -> None:
            await ctx.stream({"delta": delta}, False)

        # Each dashboard client is a conversation of its own (history, model context, taint).
        registry = self._core.registry
        assert registry is not None
        # While Nox controls a paired PC, a message from there may have been typed by Nox
        # itself: the conversation then holds unreadable untrusted content, so no lookup in it
        # counts as the user's own (`TaintLedger.user_directed`) and every off-machine call asks
        # (`nox.node.hub.session_access`).
        untrusted = registry.policy.chat_untrusted(ctx.client)
        try:
            with turn_origin("chat"):  # facts learned from it count as the user's own words
                turn = await self._core.orchestrator.handle_text(
                    p.text,
                    language=p.language,
                    speak=p.speak,
                    on_chunk=on_chunk,
                    channel=f"chat:{ctx.client_id}",
                    untrusted=untrusted,
                    local_owner=is_owner_role(ctx.role),
                )
        except asyncio.CancelledError:
            # The turn was ended (stop, or newer input), not this request: the page that waits
            # for it is told so instead of running into its timeout.
            task = asyncio.current_task()
            if task is None or task.cancelling():
                raise
            raise IpcError(
                ERR_UNAVAILABLE, "the answer was stopped", details={"reason": "stopped"}
            ) from None
        return {
            "request_id": turn.request_id,
            "text": turn.response,
            "provider": turn.provider,
            "degraded": turn.degraded,
            "tools_used": list(turn.tools_used),
        }

    async def pet_interact(self, ctx: RequestContext, p: PetInteract) -> dict[str, Any]:
        assert self._core.bus is not None
        await self._core.bus.publish(
            Event(name=E.PET_INTERACTION, payload=p.model_dump(), source=ctx.client_id)
        )
        return {"ok": True}

    # ---- workers ---------------------------------------------------------------------------------

    async def worker_register(self, ctx: RequestContext, p: WorkerRegister) -> dict[str, Any]:
        """Bind a spawned worker's connection to the service it was spawned for.

        Which service that is comes from the client id the connection authenticated as, not from
        the payload: the core issued that id together with a one-time token, so it is the only
        part of this request the core itself decided.
        """
        core = self._core
        assert core.hub is not None and core.health is not None
        expected = f"worker:{p.service}"
        if ctx.client_id != expected:
            log.warning(
                "worker.register_rejected", client=ctx.client_id, service=p.service, role=ctx.role
            )
            raise IpcError(
                ERR_PERMISSION,
                f"client {ctx.client_id!r} was not spawned as the {p.service!r} worker",
            )
        services = (
            {p.service, "voice", "tts", "stt"}
            if p.service in ("voice", "stt", "tts")
            else {p.service}
        )
        core.hub.declare_services(ctx.client_id, services)
        core.workers.attach(p.service, ctx.client_id)
        # `registered` - and with it health AVAILABLE - is set by `worker.ready`, not here: between
        # register and ready the worker is still loading its engines, and health says `limited`.
        log.info("worker.registered", service=p.service, client=ctx.client_id, pid=p.pid)
        core.spawn_task(core.health.run_once())
        # The capture state in force right now. `privacy.capture_changed` only announces changes,
        # so a worker that connects later (always, and again after every reconnect) would not
        # know about a microphone switched off in the configuration, panic, safe mode or a zone.
        # Read last, with no await before the reply is queued, so no change slips in between. The
        # worker may still apply a later event before this reply (the reply resumes a waiting
        # request, events run as tasks); the stamp (epoch, seq) in the state sorts that out.
        return {
            "ok": True,
            "config": voice_section_for_worker(core.config),
            "capture": _capture_for_worker(core),
            "muted": _muted(core),
        }

    async def worker_ready(self, ctx: RequestContext, p: WorkerReady) -> dict[str, Any]:
        core = self._core
        assert core.health is not None
        worker = core.workers.get(p.service)
        if worker is None or worker.client_id != ctx.client_id:
            raise IpcError(ERR_UNAVAILABLE, f"{p.service!r} has not registered on this connection")
        worker.speech, worker.hearing, worker.stt_model = p.speech, p.hearing, p.stt_model
        worker.registered.set()
        log.info("worker.ready", service=p.service, client=ctx.client_id)
        core.spawn_task(core.health.run_once())
        # A mute set while the engines loaded reached no worker: it was not ready yet.
        return {"ok": True, "muted": _muted(core)}

    async def worker_heartbeat(self, ctx: RequestContext, p: WorkerHeartbeat) -> dict[str, Any]:
        core = self._core
        worker = next((w for w in core.workers.all() if w.client_id == ctx.client_id), None)
        if worker is not None:
            core.workers.note_speech_gap(worker, p.speech_gap_p95_ms, p.speech_gaps)
        if worker is not None and core.workers.note_capture(
            worker, p.capture, p.capture_reason, p.capture_hint
        ):
            # The microphone started or stopped working: the voice health tile says so now, not at
            # the next scheduled probe.
            assert core.health is not None
            core.spawn_task(core.health.run_once())
        return {"ok": True}

    # ---- plugins ---------------------------------------------------------------------------------

    async def plugin_status(self, ctx: RequestContext, _p: EmptyPayload) -> dict[str, Any]:
        """What each plugin is doing, and why.

        A plugin the active profile refuses never starts, and it says so during boot - before any
        UI is connected to hear it. Without this request the dashboard can only show an empty
        panel; with it, it can say which plugin is not active in this profile and why.
        """
        plugins = self._core.plugins
        entries = [] if plugins is None else plugins.status()
        owner = is_owner_role(ctx.role)
        return {
            "plugins": [
                {
                    # Its folder name: shown to a device only in the shape `/health` shows.
                    "id": entry.plugin_id if owner else shown_plugin_id(entry.plugin_id),
                    "state": entry.state.value,
                    # The plugin's own words (a manifest error with its path, an exception) for
                    # the computer Nox runs on; a paired device gets the health code instead.
                    "reason": entry.reason if owner else _plugin_code(plugins, entry.plugin_id),
                }
                for entry in entries
            ]
        }

    # ---- stream ----------------------------------------------------------------------------------

    async def stream_session_status(self, _ctx: RequestContext, _p: EmptyPayload) -> dict[str, Any]:
        assert self._core.stream_sessions is not None
        return self._core.stream_sessions.status()

    async def stream_funken_top(self, _ctx: RequestContext, p: FunkenTopRequest) -> dict[str, Any]:
        assert self._core.funken_booking is not None
        return {"viewers": self._core.funken_booking.top(p.limit)}
