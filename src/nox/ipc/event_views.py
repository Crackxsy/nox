"""What an event says to a client that is not the person at the computer Nox runs on.

The hub hands every client the events its role may see (`nox.ipc.server`). A few carry a
component's own words: why a plugin stopped (a manifest error with its path, an exception), why a
language model failed (a version, a model name, an exception text). The shell and the dashboard on
this computer get them as they are (`nox.ipc.roles.is_owner_role`); every other role - a paired
device, a plugin, a worker - gets the same event with those words replaced by a fixed code
(`nox.core.health_reasons`) or left out, and a plugin's folder name in the shape `/health` shows.
The pet and the overlay have their own, narrower views (`nox.ipc.pet_view`).

Decided here, in the core, for every client at once: a page that hides a field is no protection
when the field is on the wire.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from nox.core.events import E, HealthStatus
from nox.core.health_reasons import provider_reason_code, shown_plugin_id

__all__ = ["FREE_TEXT_EVENTS", "without_own_words"]

_PLUGIN_EVENTS = frozenset({E.PLUGIN_STARTED, E.PLUGIN_STOPPED, E.PLUGIN_FAILED})
#: The events this module rewrites; every other event reaches every client unchanged.
FREE_TEXT_EVENTS: frozenset[str] = _PLUGIN_EVENTS | {E.AI_REQUEST_FAILED, E.AI_PROVIDER_CHANGED}


#: The fields that carry a component's own words.
_FREE_TEXT_FIELDS = ("reason", "error")


def _code(text: Any) -> str:
    return provider_reason_code(HealthStatus.UNAVAILABLE, str(text or ""))


def without_own_words(name: str, payload: Mapping[str, Any]) -> dict[str, Any] | None:
    """`payload` for a client that is not the owner, or `None` when it goes out unchanged.

    Every free-text field (`reason`, `error`) of these events is rewritten wherever it appears,
    not only where today's publisher puts it: a field added later is covered too.
    """
    if name not in FREE_TEXT_EVENTS:
        return None
    shown = dict(payload)
    if name in _PLUGIN_EVENTS:
        # The plugin's own text; a device's page shows nothing rather than a raw code, and
        # `plugin.status` says what state the plugin is in.
        if "plugin_id" in shown:
            shown["plugin_id"] = shown_plugin_id(str(shown["plugin_id"]))
        for field in _FREE_TEXT_FIELDS:
            if field in shown:
                shown[field] = ""
        return shown
    for field in _FREE_TEXT_FIELDS:
        if field in shown:
            shown[field] = _code(shown[field])
    return shown
