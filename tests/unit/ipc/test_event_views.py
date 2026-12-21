"""`plugin.*` and `ai.*` events through the hub: the owner keeps the words, nobody else gets them.

The paired device is covered over the real network listener (`tests/integration/test_lan.py`);
here the same hub hands the shell and the dashboard the event as it was published, and the
rewriting itself is pinned for every event it touches. All texts are made up.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

import pytest

from nox.core.events import E, Event
from nox.core.health_reasons import shown_plugin_id
from nox.ipc.event_views import FREE_TEXT_EVENTS, without_own_words
from nox.ipc.protocol import NAME_SUBSCRIBE, Kind
from nox.ipc.tokens import TokenStore
from tests.unit.ipc.conftest import RawClient, SimpleBus, authed

RawFactory = Callable[..., Awaitable[RawClient]]

OWN_WORDS = "OSError: 'C:\\Users\\example\\Unterlagen\\plugin.yaml' model example-model:3b"
HOMEMADE = "Plugin von Beispielnutzer"


@pytest.mark.parametrize("role", ["shell", "dashboard"])
async def test_the_owner_gets_the_event_as_published(
    raw: RawFactory, tokens: TokenStore, bus: SimpleBus, role: str
) -> None:
    client = await authed(raw, tokens, role, f"{role}:1")
    reply = await client.request(NAME_SUBSCRIBE, {"patterns": ["plugin.*", "ai.*"]})
    assert reply.kind is Kind.RESPONSE
    lifecycle = {"plugin_id": HOMEMADE, "version": "1", "reason": OWN_WORDS}
    await bus.publish(Event(name=E.PLUGIN_FAILED, payload=lifecycle))
    env = await client.recv_named(E.PLUGIN_FAILED)
    assert env.payload == lifecycle


def test_every_free_text_field_is_replaced_for_everyone_else() -> None:
    plugin = without_own_words(
        E.PLUGIN_FAILED, {"plugin_id": HOMEMADE, "version": "1", "reason": OWN_WORDS}
    )
    assert plugin == {"plugin_id": shown_plugin_id(HOMEMADE), "version": "1", "reason": ""}
    failed = without_own_words(
        E.AI_REQUEST_FAILED, {"provider": "ollama", "error": f"timed out: {OWN_WORDS}"}
    )
    assert failed == {"provider": "ollama", "error": "unreachable"}
    changed = without_own_words(E.AI_PROVIDER_CHANGED, {"current": "rules", "reason": OWN_WORDS})
    assert changed is not None and changed["reason"] == "provider_unavailable"
    assert without_own_words(E.SYSTEM_STARTED, {"x": OWN_WORDS}) is None
    assert {E.PLUGIN_STARTED, E.PLUGIN_STOPPED, E.PLUGIN_FAILED} <= FREE_TEXT_EVENTS
    for name in FREE_TEXT_EVENTS:
        shown = without_own_words(name, {"plugin_id": HOMEMADE, "reason": OWN_WORDS, "error": ""})
        assert shown is not None and "example" not in str(shown), name
