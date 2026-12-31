"""What an event says to a client that is not the person at the computer Nox runs on.

The shell and the dashboard on this computer get every event as it was published
(`nox.ipc.roles.is_owner_role`). Every other role - a paired device, a plugin, a worker - gets an
allow-list, event by event and field by field: an event that is not named here is not sent to it,
and a field that is not named is left out. An event carries a component's own words (why something
failed, where a file lies), and a new field or a new publisher must not reach a phone or a plugin
just because nobody thought of it.

A named field is a *code* unless said otherwise: a number, a flag, or a short word without spaces
and separators (an id, a state, a mode); any other text in it goes out empty. Free text is named
on its own, for the one role that shows or needs it. Reasons a page words for the user are
replaced by the fixed codes of `nox.core.health_reasons`.

The pet and the overlay have their own, narrower views (`nox.ipc.pet_view`).

Decided here, in the core, for every client at once: a page that hides a field is no protection
when the field is on the wire.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from typing import Any

from nox.core.events import E, HealthStatus
from nox.core.health_reasons import (
    DETAIL_IN_LOG,
    cut_paths,
    is_reason_code,
    is_shown_component,
    provider_reason_code,
    shown_plugin_id,
)
from nox.ipc.pet_view import public_state_path
from nox.ipc.roles import DEVICE_ROLE

__all__ = ["view"]

Rule = Callable[[Any], Any]
Rules = Mapping[str, Rule]

#: An id, a state, a mode, a timestamp, a dotted name: never a sentence and never a path.
_TOKEN = re.compile(r"[A-Za-z0-9_.:+#-]{0,64}")


def _scalar(value: Any) -> Any:
    if value is None or isinstance(value, bool | int | float):
        return value
    return value if isinstance(value, str) and _TOKEN.fullmatch(value) else ""


def _code(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {
            k: _scalar(v) for k, v in value.items() if isinstance(k, str) and _TOKEN.fullmatch(k)
        }
    if isinstance(value, list | tuple):
        return [v for v in map(_scalar, value) if v != ""]
    return _scalar(value)


def _text(value: Any) -> Any:
    """As published: only for a role that shows or needs exactly this."""
    return value


def _sentence(value: Any) -> str:
    """A sentence Nox wrote for the user, without the folders of any path in it."""
    return cut_paths(value) if isinstance(value, str) else ""


def _blank(_value: Any) -> str:
    return ""


def _component(value: Any) -> str:
    return value if isinstance(value, str) and is_shown_component(value) else ""


def _health_reason(value: Any) -> str:
    return value if isinstance(value, str) and is_reason_code(value) else DETAIL_IN_LOG


def _provider_reason(value: Any) -> str:
    return provider_reason_code(HealthStatus.UNAVAILABLE, str(value or ""))


def _plugin_id(value: Any) -> str:
    return shown_plugin_id(str(value))


def _items(*names: str) -> Rule:
    """A list of records, each reduced to the named code fields."""

    def rule(value: Any) -> list[dict[str, Any]]:
        if not isinstance(value, list | tuple):
            return []
        return [
            {k: _scalar(v) for k, v in item.items() if k in names}
            for item in value
            if isinstance(item, Mapping)
        ]

    return rule


_HEALTH: Rules = {"component": _component, "status": _code, "reason": _health_reason}


def _components(value: Any) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        return {}
    return {
        name: {k: _HEALTH[k](v) for k, v in entry.items() if k in _HEALTH}
        for name, entry in value.items()
        if _component(name) and isinstance(entry, Mapping)
    }


def _fields(codes: str = "", /, **rules: Rule) -> Rules:
    return {**{name: _code for name in codes.split()}, **rules}


_PLUGIN_LIFECYCLE = _fields("version", plugin_id=_plugin_id, reason=_blank)
_CONNECTION = _fields("backoff_s")

#: Every event a role that is not the owner may be sent, with the fields all of them get.
#: An event missing here is not sent to any of them.
_ANYONE: Mapping[str, Rules] = {
    E.SYSTEM_STARTED: _fields("session_id resumed"),
    E.SYSTEM_STOPPING: _fields(),
    E.SYSTEM_HEALTH_CHANGED: _HEALTH,
    E.SYSTEM_MODE_CHANGED: _fields("previous current layers reason game_running"),
    E.SYSTEM_HANDLER_FAILED: _fields("event"),
    E.STATE_CHANGED: _fields("path old new version"),
    E.HEALTH_REPORT: _fields("generated_at", components=_components),
    E.VOICE_INPUT_STARTED: _fields("forced"),
    E.VOICE_INPUT_STOPPED: _fields("duration_ms dropped"),
    E.VOICE_TRANSCRIPT_PARTIAL: _fields("language"),
    E.VOICE_TRANSCRIPT_READY: _fields(
        "language confidence addressed_to_nox duration_ms latency_ms"
    ),
    E.VOICE_PTT_PRESSED: _fields(),
    E.VOICE_PTT_RELEASED: _fields(),
    E.VOICE_MUTED: _fields("muted"),
    E.VOICE_KILL_PHRASE: _fields("by language"),
    E.VOICE_STOP_PHRASE: _fields("language"),
    E.VOICE_STT_FAILED: _fields("language failures"),
    E.VOICE_CAPTURE_NOTICE: _fields("notice"),
    E.TTS_STARTED: _fields("utterance_id channel engine"),
    E.TTS_CHUNK: _fields("utterance_id chars"),
    E.TTS_LEVEL: _fields("utterance_id channel level device"),
    E.TTS_FINISHED: _fields("utterance_id ok channel"),
    E.TTS_INTERRUPTED: _fields("utterance_id channel"),
    E.AI_REQUEST_STARTED: _fields("request_id provider role mode"),
    E.AI_RESPONSE_CHUNK: _fields("request_id"),
    E.AI_RESPONSE_READY: _fields("request_id provider latency_ms tokens_in tokens_out degraded"),
    E.AI_REQUEST_FAILED: _fields("request_id provider fallback_to", error=_provider_reason),
    E.AI_REQUEST_CANCELLED: _fields("request_id provider"),
    E.AI_PROVIDER_CHANGED: _fields("request_id previous current", reason=_provider_reason),
    E.AI_PROVIDER_LIMITED: _fields("provider kind until estimated fallback"),
    E.AI_TURN_FAILED: _fields("cause language until estimated"),
    # Why the figure rests and what it holds (`rest`, `quiet`, `posture`) are for the pet alone.
    E.PET_STATE_CHANGED: _fields("functional mood expression intensity"),
    E.PET_INTERACTION: _fields("type x y"),
    E.PRIVACY_MODE_CHANGED: _fields("previous current by seq epoch"),
    E.PRIVACY_CAPTURE_CHANGED: _fields("microphone camera screen cloud seq epoch"),
    E.PRIVACY_ZONE_CHANGED: _fields("active zone"),
    E.SECURITY_KILL_SWITCH: _fields("by panic"),
    E.SECURITY_PANIC: _fields("by hide_pet"),
    E.SECURITY_PERMISSION_REQUESTED: _fields(
        "request_id tool action mode risk expires_at remember_ttl_s detail_truncated detail_masked"
    ),
    E.SECURITY_PERMISSION_DECIDED: _fields("request_id decision rule_id by"),
    E.SECURITY_AUDIT: _fields("seq decision result task_id prev_hash hash"),
    E.SECURITY_PROFILE_SWITCH_FAILED: _fields("target active closed"),
    E.PLUGIN_STARTED: _PLUGIN_LIFECYCLE,
    E.PLUGIN_STOPPED: _PLUGIN_LIFECYCLE,
    E.PLUGIN_FAILED: _PLUGIN_LIFECYCLE,
    E.MEMORY_CREATED: _fields("id type importance source"),
    E.MEMORY_DELETED: _fields("id"),
    E.MEMORY_INDEX_UPDATED: _fields("chunks"),
    E.SESSION_STARTED: _fields("session_id"),
    E.SESSION_ENDED: _fields("session_id"),
    E.IPC_CLIENT_CONNECTED: _fields("client_id role"),
    E.IPC_CLIENT_DISCONNECTED: _fields("client_id role code"),
    E.STREAM_STARTED: _fields("session_id mode obs_connected twitch_connected"),
    E.STREAM_ENDED: _fields("session_id duration_s ended_reason"),
    E.STREAM_MODE_CHANGED: _fields("previous current by"),
    E.STREAM_PREFLIGHT_RESULT: _fields("session_id overall", items=_items("name", "status")),
    E.STREAM_VIEWER_SEEN: _fields("viewer_id first_time"),
    E.STREAM_FUNKEN_AWARDED: _fields("viewer_id delta reason units balance_after"),
    E.STREAM_FUNKEN_CHANGED: _fields("viewer_id delta reason balance_after source tier"),
    E.STREAM_MINIGAME_STARTED: _fields("session_id game_id participants"),
    E.STREAM_MINIGAME_ENDED: _fields("session_id game_id participants"),
    E.OBS_CONNECTED: _CONNECTION,
    E.OBS_DISCONNECTED: _CONNECTION,
    E.OBS_AUTH_FAILED: _fields(),
    E.OBS_PRIVACY_SCENE_CHECKED: _fields("missing panic_failed"),
    E.OBS_SCENE_CHANGED: _fields("by"),
    E.OBS_HEALTH_CHANGED: _fields("mic_level_ok camera_ok render_lag_pct dropped_frames_pct"),
    E.OBS_CRASH_DETECTED: _fields("detected_at"),
    E.OBS_AUTO_RESTARTED: _fields("attempt succeeded"),
    E.OBS_RECORDING_CHANGED: _fields("recording by"),
    E.TWITCH_CONNECTED: _CONNECTION,
    E.TWITCH_DISCONNECTED: _CONNECTION,
    E.TWITCH_RESYNCED: _fields("messages_recovered messages_lost_estimate gap_s"),
    E.TWITCH_CHAT_MESSAGE: _fields("chat_event_id viewer_id channel relevance addressed_to_nox"),
    E.TWITCH_COMMAND_INVOKED: _fields("chat_event_id viewer_id command args"),
    E.TWITCH_EVENT: _fields("chat_event_id kind viewer_id priority"),
    E.TWITCH_CHAT_MOOD_CHANGED: _fields("category window score"),
    E.TWITCH_MODERATION_ACTION: _fields("chat_event_id viewer_id stage decision hard_list_hit"),
    E.TWITCH_AUTH_CHANGED: _fields("state login"),
    E.GAME_EVENT: _fields(),
    E.GAME_DETECTED: _fields("game detected_at"),
    E.GAME_ENDED: _fields("game duration_s"),
    E.REMOTE_MESSAGE: _fields("channel update_id"),
    E.REMOTE_PAIRING_STARTED: _fields("pairing_id expires_at"),
    E.REMOTE_PAIRED: _fields("device_id channel"),
    E.REMOTE_REVOKED: _fields("device_id"),
    E.REMOTE_COMMAND: _fields("channel device_id command allowed"),
    E.REMOTE_NOTIFICATION_SENT: _fields("event sent"),
    E.RL_MATCH_STARTED: _fields("match_id started_at"),
    E.RL_MATCH_ENDED: _fields("match_id duration_s result"),
    E.RL_EVENT: _fields("match_id kind source confidence"),
    E.RL_REPLAY_PARSED: _fields("replay_id parse_status matched_match_id parser_version"),
    E.RL_CALLOUT: _fields("match_id clip_id rule_id latency_ms"),
    E.RL_VISION_DETECTIONS: _fields(
        "match_id backend",
        detections=_items("entity", "confidence", "x", "y", "w", "h", "team"),
    ),
    E.RL_VISION_DISABLED: _fields("automatic"),
    E.RL_VISION_ANALYSIS: _fields(
        "match_id frames_analyzed ball_side_ratio avg_self_car_ball_distance"
    ),
    E.CLIP_REQUESTED: _fields("trigger_kind source origin_event_id session_id tags"),
    E.CLIP_SAVED: _fields("clip_id trigger_kind source duration_s tags"),
    E.CLIP_FAILED: _fields("trigger_kind source"),
    E.CLIP_EXPORTED: _fields("clip_id"),
    E.SENSOR_FOREGROUND_CHANGED: _fields("process ts"),
    E.SENSOR_PROCESS_STARTED: _fields("process pid"),
    E.SENSOR_PROCESS_ENDED: _fields("process pid duration_s"),
    E.CREATIVE_APP_DETECTED: _fields("app"),
    E.CREATIVE_APP_LEFT: _fields("app"),
    E.CREATIVE_NOTE_WRITTEN: _fields("project"),
    E.CREATIVE_SCREENSHOT_REQUESTED: _fields("corr app"),
    E.CREATIVE_SCREENSHOT_RESULT: _fields("corr status"),
    E.PM_ITEM_CHANGED: _fields("id kind status epic_id project_id"),
    E.PM_FOCUS_CHANGED: _fields(items=_items("id", "kind", "status", "priority")),
    E.CODING_SESSION_STARTED: _fields("session_id story_id project_id"),
    E.CODING_SESSION_PROGRESS: _fields("session_id stage tool_name"),
    E.CODING_SESSION_ENDED: _fields("session_id outcome repair_attempts"),
    E.CODING_SESSION_FAILED: _fields("session_id repair_attempts"),
    E.PROACTIVE_NOTIFICATION: _fields("id kind priority channel spoken announced"),
    E.PROACTIVE_SUPPRESSED: _fields("kind priority reason"),
    E.SETTINGS_CHANGED: _fields("paths"),
    E.VIEW_SHOWN: _fields("id kind"),
    "desktop.computer_use": _fields("active stop device_id saturated stale"),
    "home.connected": _fields("ha_version"),
    "home.disconnected": _CONNECTION,
    "home.state_changed": _fields("entity_id state"),
    "task.started": _fields("id kind"),
    "task.finished": _fields("id kind"),
    "task.failed": _fields("id kind"),
    "telegram.connected": _CONNECTION,
    "telegram.disconnected": _CONNECTION,
}

#: What a paired device gets on top: it is the user's own dashboard, so it answers prompts (and
#: has to see what it allows), shows the chat of the stream, the notifications and the house.
_DEVICE: Mapping[str, Rules] = {
    E.SECURITY_PERMISSION_REQUESTED: _fields(
        agent=_text,
        tool=_text,
        action=_text,
        target=_text,
        detail=_text,
        voice_satellite=_text,
        device_id=_text,
        device_name=_text,
    ),
    E.SECURITY_AUDIT: _fields(actor=_text, tool=_text, action=_text, target=_sentence),
    E.TWITCH_CHAT_MESSAGE: _fields(text=_text),
    E.OBS_SCENE_CHANGED: _fields(previous_scene=_text, current_scene=_text),
    E.PROACTIVE_NOTIFICATION: _fields(text=_sentence),
    E.REMOTE_PAIRED: _fields(name=_text),
    "desktop.computer_use": _fields(device=_text),
    "home.state_changed": _fields(state=_text, attributes=_text, area=_text),
}

#: What any plugin that may listen gets on top (`nox.ipc.server.REDACTED_FROM` says which may).
_PLUGIN: Mapping[str, Rules] = {
    E.TWITCH_CHAT_MESSAGE: _fields(text=_text),
}

#: What one bundled plugin needs to do its work, by the id its token is bound to.
_BUNDLED: Mapping[str, Mapping[str, Rules]] = {
    "creative": {
        # Which creative app is in front is told from the process and its window title.
        E.SENSOR_FOREGROUND_CHANGED: _fields(process=_text, title=_text),
        # Its screenshot tool answers with where the picture lies, or why there is none.
        E.CREATIVE_SCREENSHOT_RESULT: _fields(reason=_text, path=_text),
    },
}


def view(
    role: str, name: str, payload: Mapping[str, Any], *, plugin_id: str = ""
) -> dict[str, Any] | None:
    """`payload` of event `name` for a client that is not the owner, or `None` when it is sent
    nothing at all. `plugin_id`: the plugin whose token this client holds, or ""."""
    rules = _ANYONE.get(name)
    if rules is None:
        return None
    if role == DEVICE_ROLE:
        rules = {**rules, **_DEVICE.get(name, {})}
    elif role == "plugin":
        rules = {**rules, **_PLUGIN.get(name, {}), **_BUNDLED.get(plugin_id, {}).get(name, {})}
    shown = {k: rules[k](v) for k, v in payload.items() if k in rules}
    if name == E.STATE_CHANGED and not public_state_path(str(payload.get("path", ""))):
        # The values outside the public roots, and the words inside them, stay on this computer.
        shown.pop("old", None)
        shown.pop("new", None)
    return shown
