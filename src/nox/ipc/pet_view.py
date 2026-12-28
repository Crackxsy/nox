"""What the desktop pet and the stream overlay are told: an allow-list, field by field.

Both pages only animate a creature, so they get exactly what the pet reducer
(`ui/pet/src/petState.ts`) reads, and nothing else - no spoken or transcribed text, no private
state, no setting other than the pet's own. Every event not listed is dropped; a listed event
loses every field not named. The stream overlay is stricter still: its credential sits in OBS's
configuration (scene exports, screenshots of the properties dialog), so it gets nothing about
speech meant only for the headphones, and nothing but the privacy mode itself - plus the "AI
voice" label, a fixed text from the configuration that says nothing about the user - while the
privacy mode is PRIVATE or OFFLINE.

The one place words reach a page is the caption (`subtitle.shown`, only when the user asked for
captions): the desktop pet gets it, the stream overlay never does, and neither does the pet while
the privacy mode is PRIVATE (private mode).

Speech has a place: a `tts.*` event with a `device` is a paired node's own speech, played on
that node's speaker. Only an overlay that authenticated with that node's own credential
(`node:<id>`, its overlay relay) receives it - with the `device`, so its `?device=` pet follows
it - and no other overlay and never the core's desktop pet.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from typing import Any

#: The state roots both pages may see (also what `state.get` answers them with).
PUBLIC_STATE_ROOTS: tuple[str, ...] = ("assistant", "privacy", "system")
#: Inside those roots, the paths that carry words, not states: never shown to either page.
HIDDEN_STATE_PATHS: frozenset[str] = frozenset(
    {"assistant.current_task", "assistant.current_thought"}
)

ROLES: frozenset[str] = frozenset({"pet", "overlay"})
_NODE_ID = re.compile(r"^[0-9a-f]{32}$")
#: What `pet.state_changed` says about the user's own day (why the figure rests, whether it is
#: night, a held posture of doubt or asking back), for the desktop pet only: every other role is
#: sent the event without these fields (`without_pet_only`).
PET_ONLY_FIELDS: frozenset[str] = frozenset({"rest", "quiet", "posture"})
#: The stream overlay's own view of the pet events: an allow-list, so a field added to an event
#: later reaches the overlay only when it is named here.
_OVERLAY_PET_FIELDS: Mapping[str, frozenset[str]] = {
    "pet.state_changed": frozenset({"functional", "mood", "expression", "intensity"}),
    "pet.interaction": frozenset({"type"}),
}
#: The same for the desktop pet, which also learns why the figure rests and what it holds.
_PET_FIELDS: Mapping[str, frozenset[str]] = {
    "pet.state_changed": _OVERLAY_PET_FIELDS["pet.state_changed"] | PET_ONLY_FIELDS,
    "pet.interaction": frozenset({"type", "x", "y"}),
}
#: Privacy modes in which the overlay is told nothing but the mode itself.
_QUIET_MODES: frozenset[str] = frozenset({"private", "offline"})

_FIELDS: Mapping[str, frozenset[str]] = {
    "tts.started": frozenset({"utterance_id", "channel"}),
    "tts.finished": frozenset({"utterance_id", "ok", "channel"}),
    "tts.interrupted": frozenset({"utterance_id", "channel"}),
    "privacy.capture_changed": frozenset({"microphone", "camera", "screen", "cloud"}),
    "privacy.mode_changed": frozenset({"current", "previous"}),
    "voice.muted": frozenset({"muted"}),
    "system.stopping": frozenset(),
}


def _pick(payload: Mapping[str, Any], fields: frozenset[str]) -> dict[str, Any]:
    return {k: v for k, v in payload.items() if k in fields}


def without_pet_only(name: str, payload: Mapping[str, Any]) -> dict[str, Any]:
    """`payload` of event `name` as every role but the desktop pet may see it."""
    if name != "pet.state_changed":
        return dict(payload)
    return {k: v for k, v in payload.items() if k not in PET_ONLY_FIELDS}


def public_state_path(path: str) -> bool:
    return path.split(".", 1)[0] in PUBLIC_STATE_ROOTS and not any(
        path == hidden or path.startswith(hidden + ".") for hidden in HIDDEN_STATE_PATHS
    )


#: What the overlay may know while privacy is PRIVATE or OFFLINE: the mode, and the AI-voice
#: disclosure label (a configured constant; the disclosure must not vanish with the privacy mode).
QUIET_STATE_PATHS: frozenset[str] = frozenset({"privacy.mode", "system.ai_voice_label"})


def _quiet(role: str, privacy_mode: str) -> bool:
    return role == "overlay" and privacy_mode in _QUIET_MODES


def public_snapshot(
    snapshot: Mapping[str, Any], role: str = "pet", privacy_mode: str = ""
) -> dict[str, Any]:
    """The `state.get` answer for the pet and the overlay - the same rules as the event view, so
    a page cannot learn by asking what it is not told."""
    if _quiet(role, privacy_mode):
        quiet: dict[str, Any] = {}
        for path in sorted(QUIET_STATE_PATHS):
            root, _, leaf = path.partition(".")
            subtree = snapshot.get(root) or {}
            if root == "privacy" or leaf in subtree:
                quiet.setdefault(root, {})[leaf] = subtree.get(leaf)
        return quiet
    public = {root: dict(snapshot.get(root) or {}) for root in PUBLIC_STATE_ROOTS}
    for hidden in HIDDEN_STATE_PATHS:
        root, _, leaf = hidden.partition(".")
        public.get(root, {}).pop(leaf, None)
    return public


_CAPTION_EVENTS: frozenset[str] = frozenset({"subtitle.shown", "subtitle.cleared"})
#: What a caption event may carry to the desktop pet, and how much of it.
_CAPTION_MAX_CHARS = 400
#: Privacy modes in which the pet is shown no words at all.
_NO_CAPTION_MODES: frozenset[str] = frozenset({"private"})


def _caption(
    role: str, name: str, payload: Mapping[str, Any], privacy_mode: str
) -> dict[str, Any] | None:
    """`subtitle.shown` / `subtitle.cleared` for the desktop pet; nothing for the overlay."""
    if role != "pet":
        return None
    utterance_id = payload.get("utterance_id")
    shown_id = utterance_id if isinstance(utterance_id, str) else ""
    if name == "subtitle.cleared":
        return {"utterance_id": shown_id}
    text = payload.get("text")
    if not isinstance(text, str) or not text.strip() or privacy_mode in _NO_CAPTION_MODES:
        return None
    return {"utterance_id": shown_id, "text": text[:_CAPTION_MAX_CHARS]}


def _device(payload: Mapping[str, Any]) -> str:
    device = payload.get("device")
    return device if isinstance(device, str) and _NODE_ID.fullmatch(device) else ""


def view(
    role: str,
    name: str,
    payload: Mapping[str, Any],
    *,
    privacy_mode: str = "",
    overlay_device: str = "",
) -> dict[str, Any] | None:
    """The payload `role` may receive for event `name`, or None when it gets nothing.
    `overlay_device`: the node whose own overlay credential this overlay used, or ""."""
    if name.startswith("subtitle."):
        return _caption(role, name, payload, privacy_mode) if name in _CAPTION_EVENTS else None
    if name.startswith("tts.") and payload.get("device"):
        device = _device(payload)
        # A node's own speech: only that node's overlay, never the desktop pet.
        if not device or role != "overlay" or overlay_device != device:
            return None
        if _quiet(role, privacy_mode):
            return None
        shown = view("pet", name, {k: v for k, v in payload.items() if k != "device"})
        return None if shown is None else {**shown, "device": device}
    if role == "overlay":
        if _quiet(role, privacy_mode):
            quiet_ok = name == "privacy.mode_changed" or (
                name == "state.changed" and payload.get("path") in QUIET_STATE_PATHS
            )
            if not quiet_ok:
                return None
        if name.startswith("tts.") and payload.get("channel") == "private":
            return None
    if name.startswith("pet."):
        # Allow-lists. Why the figure rests (microphone off, quiet hours) and whether it is night
        # are for the user's own pet. The overlay's credential sits in a scene file, and a stream
        # needs none of it.
        allowed = (_OVERLAY_PET_FIELDS if role == "overlay" else _PET_FIELDS).get(name)
        return None if allowed is None else _pick(payload, allowed)
    if name == "tts.level":
        # How loud, nothing else: not the utterance, not the channel - one number in 0..1.
        level = payload.get("level")
        if not isinstance(level, int | float) or isinstance(level, bool):
            return None
        if not math.isfinite(level):
            return None
        return {"level": round(min(1.0, max(0.0, float(level))), 3)}
    if name == "tts.chunk":
        # The mouth follows how much is said, never what.
        text = payload.get("text")
        chars = len(text) if isinstance(text, str) else int(payload.get("chars", 0) or 0)
        return {"utterance_id": payload.get("utterance_id"), "chars": chars}
    if name == "state.changed":
        path = str(payload.get("path", ""))
        if not public_state_path(path):
            return None
        return _pick(payload, frozenset({"path", "old", "new", "version"}))
    if name == "settings.changed":
        paths = [p for p in payload.get("paths", []) if str(p).startswith("pet.")]
        return {"paths": paths} if paths else None
    fields = _FIELDS.get(name)
    return None if fields is None else _pick(payload, fields)
