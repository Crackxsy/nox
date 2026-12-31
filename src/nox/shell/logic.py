"""Pure shell logic (no Qt): tray tint, hotkey mapping, permission replies, kill path, shell model.

Implements the shell responsibilities from the Process Model and IPC Model request catalogue:
`privacy.set`, `voice.mute`, `voice.ptt`, `security.kill`, `security.permission.reply`.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field

from nox.core.state import PrivacyMode, SystemLevel

# Hotkey combos as written in config ("ctrl+alt+space"). Modifier aliases normalised here.
_MODIFIER_ALIASES: dict[str, str] = {
    "control": "ctrl",
    "ctl": "ctrl",
    "strg": "ctrl",
    "option": "alt",
    "win": "cmd",
    "super": "cmd",
    "windows": "cmd",
    "return": "enter",
    "esc": "escape",
}

DEFAULT_HOTKEYS: dict[str, str] = {
    "ptt": "ctrl+alt+space",
    "mute": "ctrl+alt+m",
    "privacy": "ctrl+alt+p",
    "kill": "ctrl+alt+shift+k",
    "toggle_pet": "ctrl+alt+n",
}


class HotkeyAction(StrEnum):
    PTT = "ptt"
    MUTE = "mute"
    PRIVACY = "privacy"
    KILL = "kill"
    TOGGLE_PET = "toggle_pet"


class TrayTint(StrEnum):
    """Visual tray state. Ordered by priority; the shell maps each to a colour and tooltip."""

    OFFLINE = "offline"  # core not reachable
    SAFE_MODE = "safe_mode"  # kill switch engaged
    CONTROLLING = "controlling"  # Nox uses mouse and keyboard, here or on a paired PC
    CAPTURING = "capturing"  # any of mic/camera/screen active
    CLOUD = "cloud"  # cloud request in flight, no local capture
    MUTED = "muted"
    PRIVATE = "private"  # privacy mode private/offline, no capture
    NORMAL = "normal"


TRAY_COLOURS: dict[TrayTint, str] = {
    TrayTint.OFFLINE: "#6b6b76",
    TrayTint.SAFE_MODE: "#e05a5a",
    TrayTint.CONTROLLING: "#ffb454",
    TrayTint.CAPTURING: "#e0a23a",
    TrayTint.CLOUD: "#4ea1e0",
    TrayTint.MUTED: "#9a9aa8",
    TrayTint.PRIVATE: "#5fb37a",
    TrayTint.NORMAL: "#8b7cf6",
}


class CaptureFlags(BaseModel):
    microphone: bool = False
    camera: bool = False
    screen: bool = False
    cloud: bool = False

    @property
    def any_local(self) -> bool:
        return self.microphone or self.camera or self.screen


class ShellModel(BaseModel):
    """What the shell knows about the core. Updated only from IPC events and ping results."""

    connected: bool = False
    system_level: SystemLevel = SystemLevel.RUNNING
    privacy_mode: PrivacyMode = PrivacyMode.BALANCED
    previous_normal_privacy: PrivacyMode = PrivacyMode.BALANCED
    capture: CaptureFlags = Field(default_factory=CaptureFlags)
    muted: bool = False
    pet_visible: bool = True
    click_through: bool = False
    #: The paired PCs Nox controls mouse and keyboard on right now (node ids).
    node_control: list[str] = Field(default_factory=list)
    #: The same for this PC.
    own_control: bool = False
    #: "speak", "hear", "both" or "" - what the voice health line says is missing.
    voice_problem: str = ""

    def apply_event(self, name: str, payload: dict[str, Any]) -> set[str]:
        """Apply an IPC event; return the set of changed field names."""
        before = self.model_dump()
        if name == "privacy.capture_changed":
            self.capture = CaptureFlags.model_validate(payload)
        elif name == "privacy.mode_changed":
            self.set_privacy(PrivacyMode(payload["current"]))
        elif name == "voice.muted":
            self.muted = bool(payload.get("muted", True))
        elif name == "security.kill_switch":
            self.system_level = SystemLevel.SAFE_MODE
        elif name == "system.started":
            self.system_level = SystemLevel.RUNNING
        elif name == "system.stopping":
            self.system_level = SystemLevel.STOPPING
        elif name == "state.changed":
            self._apply_state_change(payload)
        elif name == "desktop.computer_use":
            self._apply_node_control(payload)
        elif name == "desktop.computer.status":
            if isinstance(payload.get("active"), bool):
                self.own_control = payload["active"]
        elif name == "node.computer.status":
            sessions = payload.get("sessions")
            self.node_control = sorted(
                {
                    str(s["device_id"])
                    for s in (sessions if isinstance(sessions, list) else [])
                    if isinstance(s, dict) and s.get("active") is True and s.get("device_id")
                }
            )
        after = self.model_dump()
        return {k for k in after if after[k] != before[k]}

    def _apply_node_control(self, payload: dict[str, Any]) -> None:
        """A session started or ended: on a paired PC, or (no device id) on this one."""
        device_id = payload.get("device_id")
        if not isinstance(device_id, str) or not device_id:
            self.own_control = payload.get("active") is True
            return
        rest = [d for d in self.node_control if d != device_id]
        self.node_control = sorted([*rest, device_id]) if payload.get("active") is True else rest

    def _apply_state_change(self, payload: dict[str, Any]) -> None:
        path = str(payload.get("path", ""))
        new = payload.get("new")
        if path == "assistant.muted":
            self.muted = bool(new)
        elif path == "privacy.mode" and isinstance(new, str):
            self.set_privacy(PrivacyMode(new))
        elif path == "system.level" and isinstance(new, str):
            self.system_level = SystemLevel(new)
        elif path.startswith("privacy.") and path.split(".")[1] in CaptureFlags.model_fields:
            setattr(self.capture, path.split(".")[1], bool(new))

    def set_privacy(self, mode: PrivacyMode) -> None:
        if self.privacy_mode in (PrivacyMode.FULL, PrivacyMode.BALANCED):
            self.previous_normal_privacy = self.privacy_mode
        self.privacy_mode = mode

    @property
    def controlling(self) -> bool:
        """Nox uses mouse and keyboard somewhere right now."""
        return self.own_control or bool(self.node_control)

    def set_connected(self, connected: bool) -> bool:
        """Return True when the value changed."""
        changed = connected != self.connected
        self.connected = connected
        if not connected:
            # Never claim capture is running when nobody can tell us.
            self.capture = CaptureFlags()
        return changed


def tray_tint(model: ShellModel) -> TrayTint:
    if not model.connected:
        return TrayTint.OFFLINE
    if model.system_level == SystemLevel.SAFE_MODE:
        return TrayTint.SAFE_MODE
    if model.controlling:
        return TrayTint.CONTROLLING
    if model.capture.any_local:
        return TrayTint.CAPTURING
    if model.capture.cloud:
        return TrayTint.CLOUD
    if model.muted:
        return TrayTint.MUTED
    if model.privacy_mode in (PrivacyMode.PRIVATE, PrivacyMode.OFFLINE):
        return TrayTint.PRIVATE
    return TrayTint.NORMAL


def tray_tooltip(model: ShellModel, language: str = "de") -> str:
    de = language.startswith("de")
    stopped = "GESTOPPT: Rechtsklick → „Fortsetzen“" if de else "STOPPED: right-click → Resume"
    if not model.connected:
        text = "Nox – Kern nicht erreichbar" if de else "Nox – core unreachable"
        return f"{text} | {stopped}" if model.system_level == SystemLevel.SAFE_MODE else text
    parts = [f"Nox – {model.privacy_mode.value}"]
    if model.system_level == SystemLevel.SAFE_MODE:
        parts.append(stopped)
    if model.controlling:
        parts.append("steuert Maus und Tastatur" if de else "controlling mouse and keyboard")
    caps = [n for n in ("microphone", "camera", "screen", "cloud") if getattr(model.capture, n)]
    if caps:
        parts.append(("Aufnahme: " if de else "capture: ") + ", ".join(caps))
    if model.muted:
        parts.append("stumm" if de else "muted")
    if model.voice_problem:
        short = _VOICE_PROBLEM_SHORT[model.voice_problem]
        parts.append(short[0] if de else short[1])
    return " | ".join(parts)


#: The core's `voice` health codes the shell reacts to (`nox.voice.engine_status`; the shell does
#: not import the voice package).
WORKER_DOWN = "worker_not_running"
_CANNOT_BOTH = frozenset({"cannot_speak_or_hear", WORKER_DOWN})
_CANNOT_SPEAK = frozenset({"cannot_speak"})
_CANNOT_HEAR = frozenset(
    {
        "cannot_hear",
        "speech_model_missing",
        "speech_model_unsupported",
        "speech_model_unverified",
        "speech_model_corrupt",
    }
)

_VOICE_PROBLEM_SHORT = {
    "speak": ("kann nicht sprechen", "cannot speak"),
    "hear": ("kann nicht hören", "cannot hear"),
    "both": ("Sprache aus", "voice not working"),
}

_VOICE_PROBLEM_TEXT = {
    "speak": (
        "Ich kann gerade nicht sprechen: keine Stimme geladen. Antworten stehen im Dashboard. "
        "Abhilfe: „nox voice setup“, dann Nox neu starten.",
        "I cannot speak right now: no voice is loaded. Answers are in the dashboard. "
        "Fix: run `nox voice setup`, then restart Nox.",
    ),
    "hear": (
        "Ich kann gerade nicht hören: die Spracherkennung ist nicht geladen. "
        "Schreib mir im Dashboard. Details: „nox doctor“.",
        "I cannot hear right now: speech recognition is not loaded. "
        "Type to me in the dashboard. Details: `nox doctor`.",
    ),
    "both": (
        "Ich kann gerade weder sprechen noch hören. Schreib mir im Dashboard. "
        "Details: „nox doctor“.",
        "I can neither speak nor hear right now. Type to me in the dashboard. "
        "Details: `nox doctor`.",
    ),
}


def voice_problem(reason: str) -> str:
    """The `voice` health code -> "speak", "hear", "both" or "" (nothing to tell the user)."""
    if reason in _CANNOT_BOTH:
        return "both"
    if reason in _CANNOT_SPEAK:
        return "speak"
    if reason in _CANNOT_HEAR:
        return "hear"
    return ""


def voice_problem_text(problem: str, language: str = "de") -> str:
    text = _VOICE_PROBLEM_TEXT[problem]
    return text[0] if language.startswith("de") else text[1]


def parse_hotkey(combo: str) -> frozenset[str]:
    """'Ctrl+Alt+Space' -> frozenset({'ctrl', 'alt', 'space'}). Raises ValueError when empty."""
    keys: set[str] = set()
    for raw in combo.replace(" ", "").lower().split("+"):
        if not raw:
            continue
        keys.add(_MODIFIER_ALIASES.get(raw, raw))
    if not keys:
        raise ValueError(f"empty hotkey combo: {combo!r}")
    return frozenset(keys)


def hotkey_map(config: dict[str, Any] | None = None) -> dict[frozenset[str], HotkeyAction]:
    """Build combo -> action from the config tree.

    Sources: voice.stt.push_to_talk_hotkey, supervisor.kill_switch_hotkey, optional
    shell.hotkeys.*; everything else falls back to DEFAULT_HOTKEYS.
    """
    cfg = config or {}
    combos = dict(DEFAULT_HOTKEYS)
    ptt = cfg.get("voice", {}).get("stt", {}).get("push_to_talk_hotkey")
    if ptt:
        combos["ptt"] = str(ptt)
    kill = cfg.get("supervisor", {}).get("kill_switch_hotkey")
    if kill:
        combos["kill"] = str(kill)
    for key, value in cfg.get("shell", {}).get("hotkeys", {}).items():
        if key in combos and value:
            combos[key] = str(value)
    mapping: dict[frozenset[str], HotkeyAction] = {}
    for action_name, combo in combos.items():
        parsed = parse_hotkey(combo)
        if parsed in mapping:
            raise ValueError(
                f"hotkey conflict: {combo!r} bound to {mapping[parsed]} and {action_name}"
            )
        mapping[parsed] = HotkeyAction(action_name)
    return mapping


#: Risk levels whose confirmation is never remembered (the core refuses to, too - see
#: `nox.security.permissions.NEVER_REMEMBERED`); the dialog does not offer the checkbox for them.
NEVER_REMEMBERED_RISKS: frozenset[str] = frozenset({"high", "critical"})


def rememberable(request: dict[str, Any]) -> bool:
    """Whether "remember for this session" may apply to this PermissionRequested payload."""
    return str(request.get("risk", "")).lower() not in NEVER_REMEMBERED_RISKS


_SATELLITE_LINE = {
    "de": "Vom Lautsprecher-Mikrofon {name}: in einen Raum gesprochen – nicht unbedingt von dir.",
    "en": "From the speaker microphone {name}: spoken into a room – not necessarily by you.",
}


def permission_device(request: dict[str, Any]) -> tuple[str, str]:
    """(device name, target) of a PermissionRequested payload. The device comes only from the
    core's own fields (`device_id` and `device_name`, set by its router) - never out of the target
    text, which is what the tool says and may look like anything. The target is returned as sent."""
    target = request.get("target")
    target = target if isinstance(target, str) else ""
    device_id, name = request.get("device_id"), request.get("device_name")
    if not isinstance(device_id, str) or not device_id.strip() or not isinstance(name, str):
        return "", target
    return name.strip()[:64], target


def voice_satellite_line(request: dict[str, Any], language: str = "de") -> str:
    """The dialog's line for a question that came from a node's voice satellite, or ""."""
    name = request.get("voice_satellite")
    if not isinstance(name, str) or not name.strip():
        return ""
    text = _SATELLITE_LINE["de" if language.startswith("de") else "en"]
    return text.format(name=name.strip()[:64])


_CONTROL_LINE = {
    "de": "Ist die Bildschirmaufnahme eingeschaltet, vergleicht Nox vor und nach jedem Schritt "
    "den ersten Bildschirm, ohne die Bilder zu speichern oder zu senden.",
    "en": "With screen capture switched on, Nox compares the first screen before and after each "
    "step, without storing or sending the pictures.",
}


def screen_check_line(request: dict[str, Any], language: str = "de") -> str:
    """The dialog's line for a computer-use session here: what Nox looks at while it runs."""
    if (request.get("tool"), request.get("action")) != ("computer", "session_start"):
        return ""
    if permission_device(request)[0]:
        return ""  # another computer's screen is not compared
    return _CONTROL_LINE["de" if language.startswith("de") else "en"]


def permission_reply(
    request: dict[str, Any], *, allow: bool, remember: bool, pin: str = ""
) -> dict[str, Any]:
    """Payload for `security.permission.reply` from a PermissionRequested payload + decision.
    The PIN goes with an "allow" only (needed while Nox controls a paired PC)."""
    grant_id = request.get("request_id") or request.get("grant_id")
    if not grant_id:
        raise ValueError("permission request without request_id")
    decision = "allow" if allow else "deny"
    reply: dict[str, Any] = {
        "grant_id": str(grant_id),
        "decision": decision,
        "remember": remember and rememberable(request),
    }
    if allow and pin.strip():
        reply["pin"] = pin.strip()
    return reply


def kill_path(model: ShellModel) -> str:
    """'core' when the core answers pings, otherwise 'supervisor' (second path, Process Model)."""
    return "core" if model.connected else "supervisor"


def stop_complete(answer: object) -> bool:
    """Whether the core's answer to `security.kill` reports that everything stopped."""
    report = answer.get("report") if isinstance(answer, dict) else None
    if not isinstance(report, dict):
        return True
    hooks = report.get("hooks") or {}
    return not report.get("partial_failure") and all(state == "ok" for state in hooks.values())


def toggle_privacy(model: ShellModel) -> PrivacyMode:
    """Hotkey semantics: jump to PRIVATE, or back to the last normal mode."""
    if model.privacy_mode in (PrivacyMode.PRIVATE, PrivacyMode.OFFLINE):
        return model.previous_normal_privacy
    return PrivacyMode.PRIVATE


def dashboard_url(http_port: int, token: str, host: str = "127.0.0.1") -> str:
    """Token in the fragment: fragments never reach HTTP access logs or Referer headers."""
    return f"http://{host}:{http_port}/dashboard/#token={token}"


def pet_url(
    http_port: int,
    token: str,
    host: str = "127.0.0.1",
    *,
    overlay: bool = False,
    variant: str = "neutral",
) -> str:
    """Token in the fragment (see dashboard_url); `overlay=1` and `variant=<id>` (from
    `config.pet.variant`) are plain query flags — neither is a secret. `variant="neutral"` (the
    default) is omitted from the URL so existing/neutral setups produce the same URL as before.
    """
    params = []
    if overlay:
        params.append("overlay=1")
    if variant and variant != "neutral":
        params.append(f"variant={variant}")
    query = "?" + "&".join(params) if params else ""
    return f"http://{host}:{http_port}/pet/{query}#token={token}"


def ws_url(ws_port: int, host: str = "127.0.0.1") -> str:
    return f"ws://{host}:{ws_port}/ws"
