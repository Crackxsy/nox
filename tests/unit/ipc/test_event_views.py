"""Events through the hub: the owner gets them as published, everyone else field by field.

`nox.ipc.event_views` is an allow-list: a role that is not the person at this computer receives
only the fields named for it, and nothing of an event that is not named at all. The generic test
below walks every event name the catalogue knows, puts made-up words and a made-up path into every
field, and pins the few places such text may still arrive. A new event or field is closed until it
is named there and here. The paired device is also covered over the real network listener
(`tests/integration/test_lan.py`).
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from typing import Any

import pytest

from nox.core.events import PAYLOAD_MODELS, E, Event
from nox.core.health_reasons import shown_plugin_id
from nox.ipc import event_views, pet_view
from nox.ipc.protocol import NAME_SUBSCRIBE, Kind
from nox.ipc.tokens import TokenStore
from tests.unit.ipc.conftest import RawClient, SimpleBus, authed

RawFactory = Callable[..., Awaitable[RawClient]]

OWN_WORDS = "OSError: 'C:\\Users\\example\\Unterlagen\\plugin.yaml' model example-model:3b"
HOMEMADE = "Plugin von Beispielnutzer"

#: Everyone who is not the owner and gets the field view (the pet and the overlay have theirs).
OTHERS = ("device", "plugin", "worker", "supervisor", "remote", "core")

#: Names published besides the `E` catalogue.
EXTRA_NAMES = (
    "desktop.computer_use",
    "home.connected",
    "home.disconnected",
    "home.state_changed",
    "task.started",
    "task.finished",
    "task.failed",
    "telegram.connected",
    "telegram.disconnected",
)
ALL_NAMES = sorted(
    {v for k, v in vars(E).items() if not k.startswith("_") and isinstance(v, str)}
    | set(EXTRA_NAMES)
)
#: Events no role but the desktop pet (or the two pages) is ever sent.
NOT_FOR_OTHERS = {E.SUBTITLE_SHOWN, E.SUBTITLE_CLEARED}

#: Fields publishers use that have no model, plus one nobody knows yet.
ANY_FIELDS = (
    "reason error detail path file_path export_path workspace files summary title window_title "
    "text message name label state status target command args process app project payload header "
    "result attributes area agent device scene current_scene previous_scene coaching_summary "
    "summary_short components items detections tags backend zone component plugin_id version "
    "brand_new_field"
).split()

#: Where made-up free text may still arrive, and why: the role shows or needs exactly this.
CONTENT: dict[tuple[str, str], set[str]] = {
    # A paired device is the user's own dashboard: it answers prompts, shows the stream chat,
    # the notifications, the house, and which paired device or PC is meant.
    ("device", E.SECURITY_PERMISSION_REQUESTED): {
        "agent",
        "tool",
        "action",
        "target",
        "detail",
        "voice_satellite",
        "device_id",
        "device_name",
    },
    ("device", E.SECURITY_AUDIT): {"actor", "tool", "action", "target"},
    ("device", E.TWITCH_CHAT_MESSAGE): {"text"},
    ("device", E.OBS_SCENE_CHANGED): {"previous_scene", "current_scene"},
    ("device", E.PROACTIVE_NOTIFICATION): {"text"},
    ("device", E.REMOTE_PAIRED): {"name"},
    ("device", "desktop.computer_use"): {"device"},
    ("device", "home.state_changed"): {"state", "attributes", "area"},
    # A plugin may read the public chat.
    ("plugin", E.TWITCH_CHAT_MESSAGE): {"text"},
}
#: The bundled plugin that watches creative apps, and what its tool answers with.
CREATIVE_CONTENT: dict[str, set[str]] = {
    E.SENSOR_FOREGROUND_CHANGED: {"process", "title"},
    E.CREATIVE_SCREENSHOT_RESULT: {"reason", "path"},
}

#: Made up: a sentence with a path, so it is no id and no code.
MARKER = "Geheimwort"
SECRET = f"{MARKER}: C:\\Users\\Mila Beispiel\\Kunden\\plan.txt ging nicht"
PATH_MARKER = "Kunden"


def _payload(name: str) -> dict[str, Any]:
    model = PAYLOAD_MODELS.get(name)
    fields = set(model.model_fields) if model is not None else set()
    return {field: SECRET for field in fields | set(ANY_FIELDS)}


def _shapes(name: str) -> list[dict[str, Any]]:
    """The made-up text as a string, in a list, in a dict and in a list of dicts."""
    flat = _payload(name)
    nested = {k: {SECRET: SECRET, "x": SECRET} for k in flat}
    listed = {k: [SECRET, {"reason": SECRET, "name": SECRET, "detail": SECRET}] for k in flat}
    return [flat, nested, listed, {k: {"c": {"reason": SECRET}} for k in flat}]


def _leaking(shown: dict[str, Any] | None) -> set[str]:
    return {
        field
        for field, value in (shown or {}).items()
        if MARKER in json.dumps(value, default=str) or PATH_MARKER in json.dumps(value, default=str)
    }


@pytest.mark.parametrize("name", ALL_NAMES)
def test_every_event_keeps_own_words_from_everyone_else(name: str) -> None:
    for role in OTHERS:
        allowed = CONTENT.get((role, name), set())
        for payload in _shapes(name):
            shown = event_views.view(role, name, payload)
            assert _leaking(shown) <= allowed, (role, name, shown)
            assert shown is None or "brand_new_field" not in shown, (role, name)
    for payload in _shapes(name):
        shown = event_views.view("plugin", name, payload, plugin_id="creative")
        allowed = CONTENT.get(("plugin", name), set()) | CREATIVE_CONTENT.get(name, set())
        assert _leaking(shown) <= allowed, (name, shown)


@pytest.mark.parametrize("name", ALL_NAMES)
def test_every_catalogued_event_is_decided(name: str) -> None:
    """A new name is closed until someone decides: this turns red and asks for the decision."""
    shown = event_views.view("device", name, {})
    assert (shown is None) == (name in NOT_FOR_OTHERS), name


@pytest.mark.parametrize("role", OTHERS)
def test_an_unknown_event_is_not_sent(role: str) -> None:
    assert event_views.view(role, "beispielnutzer.done", {"ok": True, "text": SECRET}) is None


@pytest.mark.parametrize("name", ALL_NAMES)
def test_the_pet_and_the_overlay_get_no_own_words_either(name: str) -> None:
    for role in ("pet", "overlay"):
        for field in ("reason", "error", "detail", "path", "file_path", "brand_new_field"):
            shown = pet_view.view(role, name, {field: SECRET})
            assert not _leaking(shown), (role, name, shown)


def test_a_field_added_to_a_pet_event_is_not_sent_to_the_pet() -> None:
    shown = pet_view.view(
        "pet", E.PET_STATE_CHANGED, {"functional": "idle", "rest": "quiet_hours", "why": SECRET}
    )
    assert shown == {"functional": "idle", "rest": "quiet_hours"}


#: The reported leaks, one by one.
REPORTED = (
    (E.VOICE_CAPTURE_NOTICE, "reason"),
    (E.CLIP_FAILED, "reason"),
    (E.CLIP_SAVED, "file_path"),
    (E.CLIP_EXPORTED, "export_path"),
    (E.CREATIVE_SCREENSHOT_RESULT, "path"),
    (E.CREATIVE_SCREENSHOT_RESULT, "reason"),
    (E.MEMORY_INDEX_UPDATED, "path"),
    (E.CODING_SESSION_FAILED, "reason"),
    (E.CODING_SESSION_FAILED, "detail"),
    (E.OBS_DISCONNECTED, "reason"),
    (E.TWITCH_CONNECTED, "reason"),
    (E.TWITCH_DISCONNECTED, "reason"),
)


@pytest.mark.parametrize(("name", "field"), REPORTED)
@pytest.mark.parametrize("role", ["device", "plugin", "worker"])
def test_the_reported_fields_do_not_arrive(role: str, name: str, field: str) -> None:
    # Even a single word (a file name, a user name) does not go out.
    shown = event_views.view(role, name, {field: "beispielnutzer.txt"})
    assert shown is None or field not in shown


#: What each role reads to do its work, as it is published: none of it may go missing.
NEEDED: tuple[tuple[str, str, str, dict[str, Any]], ...] = (
    (
        "device",
        "",
        E.SECURITY_PERMISSION_REQUESTED,
        {
            "request_id": "r1",
            "agent": "companion",
            "tool": "files.write",
            "action": "write",
            "risk": "medium",
            "target": "C:\\Users\\example\\notes.txt",
            "detail": "write notes.txt",
            "detail_truncated": False,
            "detail_masked": False,
            "expires_at": "2026-01-02T10:00:00+00:00",
            "remember_ttl_s": 600.0,
            "voice_satellite": "Küche oben",
            "device_id": "core",
            "device_name": "Rechner im Büro",
        },
    ),
    (
        "device",
        "",
        E.SECURITY_PERMISSION_DECIDED,
        {"request_id": "r1", "decision": "deny", "rule_id": "confirm.timeout", "by": "policy"},
    ),
    (
        "device",
        "",
        E.SYSTEM_HEALTH_CHANGED,
        {"component": "plugin.#0a1b2c3d", "status": "limited", "reason": "disk_low"},
    ),
    (
        "device",
        "",
        E.PROACTIVE_NOTIFICATION,
        {
            "kind": "urgent",
            "priority": "resources",
            "text": "Die Platte ist fast voll.",
            "channel": "toast",
            "spoken": False,
            "announced": False,
        },
    ),
    (
        "device",
        "",
        "home.state_changed",
        {
            "entity_id": "light.wohnzimmer",
            "state": "on",
            "attributes": {"friendly_name": "Licht im Wohnzimmer", "brightness": 80},
            "area": "Wohnzimmer unten",
        },
    ),
    ("device", "", "home.connected", {"ha_version": "2026.1.0"}),
    (
        "device",
        "",
        "desktop.computer_use",
        {
            "active": True,
            "stop": "ctrl+alt+shift+k",
            "device": "Arbeits PC",
            "device_id": "a" * 32,
            "saturated": False,
        },
    ),
    ("device", "", E.REMOTE_PAIRED, {"device_id": "d1", "name": "Mein Handy", "channel": "lan"}),
    (
        "device",
        "",
        E.CLIP_SAVED,
        {
            "clip_id": "c1",
            "source": "manual",
            "trigger_kind": "rl.goal",
            "duration_s": 30.0,
            "tags": ["user_marker"],
        },
    ),
    (
        "device",
        "",
        E.STATE_CHANGED,
        {"path": "privacy.microphone", "old": False, "new": True, "version": 3},
    ),
    (
        "device",
        "",
        E.SETTINGS_CHANGED,
        {"paths": ["voice.tts.engine", "pet.variant"]},
    ),
    (
        "worker",
        "",
        E.PRIVACY_CAPTURE_CHANGED,
        {
            "microphone": True,
            "camera": False,
            "screen": False,
            "cloud": False,
            "seq": 4,
            "epoch": "9f0c" * 8,
        },
    ),
    (
        "plugin",
        "rl",
        E.PRIVACY_MODE_CHANGED,
        {"previous": "balanced", "current": "private", "by": "user", "seq": 5, "epoch": "9f0c"},
    ),
    (
        "worker",
        "",
        E.SYSTEM_MODE_CHANGED,
        {"previous": "companion", "current": "rocket_league", "game_running": True},
    ),
    ("worker", "", E.SECURITY_KILL_SWITCH, {"by": "hotkey"}),
    ("plugin", "rl", E.PRIVACY_ZONE_CHANGED, {"active": True, "zone": "banking"}),
    ("plugin", "clips", E.RL_EVENT, {"match_id": 1, "kind": "goal", "source": "hud"}),
    ("plugin", "clips", E.TWITCH_CHAT_MOOD_CHANGED, {"category": "hype", "score": 0.9}),
    ("plugin", "clips", E.TWITCH_COMMAND_INVOKED, {"chat_event_id": 7, "command": "clip"}),
    ("plugin", "clips", E.STREAM_STARTED, {"session_id": "s-1", "mode": "live"}),
    (
        "plugin",
        "creative",
        E.SENSOR_FOREGROUND_CHANGED,
        {"process": "Example Painter.exe", "title": "Bild ohne Namen - Example Painter"},
    ),
    (
        "plugin",
        "creative",
        E.CREATIVE_SCREENSHOT_RESULT,
        {
            "corr": "0f3a",
            "status": "captured",
            "reason": "",
            "path": "C:\\Users\\example\\nox\\shot 1.png",
        },
    ),
)


@pytest.mark.parametrize(("role", "plugin_id", "name", "payload"), NEEDED)
def test_a_role_keeps_what_it_needs(
    role: str, plugin_id: str, name: str, payload: dict[str, Any]
) -> None:
    assert event_views.view(role, name, payload, plugin_id=plugin_id) == payload


def test_the_window_title_is_for_the_creative_plugin_alone() -> None:
    seen = event_views.view(
        "plugin", E.SENSOR_FOREGROUND_CHANGED, {"title": SECRET}, plugin_id="home"
    )
    assert seen == {}


def test_codes_replace_a_components_own_words() -> None:
    plugin = event_views.view(
        "device", E.PLUGIN_FAILED, {"plugin_id": HOMEMADE, "version": "1", "reason": OWN_WORDS}
    )
    assert plugin == {"plugin_id": shown_plugin_id(HOMEMADE), "version": "1", "reason": ""}
    failed = event_views.view(
        "device", E.AI_REQUEST_FAILED, {"provider": "ollama", "error": f"timed out: {OWN_WORDS}"}
    )
    assert failed == {"provider": "ollama", "error": "unreachable"}
    changed = event_views.view(
        "device", E.AI_PROVIDER_CHANGED, {"current": "rules", "reason": OWN_WORDS}
    )
    assert changed == {"current": "rules", "reason": "provider_unavailable"}
    health = event_views.view(
        "device",
        E.HEALTH_REPORT,
        {
            "components": {
                "db": {"component": "db", "status": "limited", "reason": OWN_WORDS},
                OWN_WORDS: {"component": OWN_WORDS, "status": "limited", "reason": "ok"},
            }
        },
    )
    assert health == {
        "components": {"db": {"component": "db", "status": "limited", "reason": "detail_in_log"}}
    }


def test_a_notification_keeps_its_sentence_but_not_the_folders() -> None:
    shown = event_views.view(
        "device",
        E.PROACTIVE_NOTIFICATION,
        {"text": "Fertig: C:\\Users\\example\\Unterlagen\\bericht.pdf liegt bereit."},
    )
    assert shown == {"text": "Fertig: [path]/bericht.pdf liegt bereit."}


def test_state_values_outside_the_public_paths_are_left_out() -> None:
    for path in ("user.window_title", "assistant.current_task", "brand.new"):
        shown = event_views.view(
            "device", E.STATE_CHANGED, {"path": path, "old": "a", "new": "b", "version": 1}
        )
        assert shown == {"path": path, "version": 1}


# ---- through the hub --------------------------------------------------------------------------


@pytest.mark.parametrize("role", ["shell", "dashboard"])
async def test_the_owner_gets_the_event_as_published(
    raw: RawFactory, tokens: TokenStore, bus: SimpleBus, role: str
) -> None:
    client = await authed(raw, tokens, role, f"{role}:1")
    reply = await client.request(NAME_SUBSCRIBE, {"patterns": ["plugin.*", "clip.*"]})
    assert reply.kind is Kind.RESPONSE
    lifecycle = {"plugin_id": HOMEMADE, "version": "1", "reason": OWN_WORDS}
    await bus.publish(Event(name=E.PLUGIN_FAILED, payload=lifecycle))
    assert (await client.recv_named(E.PLUGIN_FAILED)).payload == lifecycle
    saved = {"clip_id": "c1", "file_path": SECRET, "brand_new_field": OWN_WORDS}
    await bus.publish(Event(name=E.CLIP_SAVED, payload=saved))
    assert (await client.recv_named(E.CLIP_SAVED)).payload == saved


async def test_a_worker_gets_the_fields_and_no_unknown_event(
    raw: RawFactory, tokens: TokenStore, bus: SimpleBus
) -> None:
    token = tokens.issue_worker_token("worker:stt")
    client = await raw("worker", "worker:stt")
    assert (await client.auth(token)).kind is Kind.RESPONSE
    reply = await client.request(NAME_SUBSCRIBE, {"patterns": ["clip.*", "custom.*"]})
    assert reply.kind is Kind.RESPONSE
    await bus.publish(Event(name="custom.done", payload={"text": SECRET}))
    await bus.publish(Event(name=E.CLIP_SAVED, payload={"clip_id": "c1", "file_path": SECRET}))
    seen = await client.recv_named(E.CLIP_SAVED)
    assert seen.payload == {"clip_id": "c1"}
