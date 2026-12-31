"""Which settings guard something, and the value each falls back to when it cannot be read.

An ordinary setting that is invalid falls back to the layer below (usually the shipped default).
For a setting that guards something that is not good enough: a default can be more open than what
the user meant. `privacy.mode: ofline` must not end up as `balanced`, which allows cloud models.
So every setting listed in `SAFETY_RULES` falls back to its strictest value instead.

Three kinds of rule:

* **fixed** - one strictest value (a switch turned off, `privacy.mode: offline`),
* **allow list** - only the entries that are valid on their own stay (a shorter list allows less),
* **deny list** - the layer below plus every valid entry the user wrote (a longer list protects
  more).

A new setting that can widen what Nox may do, see or send belongs here;
`tests/unit/core/test_config_tolerant.py` checks that every rule names a real setting and that
every fallback value validates.
"""

from __future__ import annotations

import copy
from collections.abc import Callable, Mapping
from typing import Any

from nox.core.config.features import ENTITY_ID, UNREADABLE_ENTITIES
from nox.core.config.security import feed_host
from nox.core.netloc import NetlocError, split_netloc
from nox.security.hardlist import HARD_PROHIBITIONS

__all__ = ["DENY_LISTS", "MISSING", "SAFETY_RULES", "Rule"]

#: The rules where a longer list protects more: even a misspelled key may add to them.
DENY_LISTS: frozenset[str] = frozenset(
    {
        "privacy.zones",
        "security.hard_prohibitions",
        "security.read_only_hosts",
        "home.never_bulk",
        "home.relays",
    }
)


class _Missing:
    """No value was given (the key is absent, or what was there cannot be used)."""

    def __repr__(self) -> str:
        return "<missing>"


MISSING: Any = _Missing()

#: `(value from the layers below, value the user wrote or MISSING) -> value to use`.
Rule = Callable[[Any, Any], Any]


def _fixed(value: Any) -> Rule:
    def rule(_below: Any, _user: Any) -> Any:
        return copy.deepcopy(value)

    return rule


def _text(item: Any) -> bool:
    return isinstance(item, str) and bool(item.strip())


def _netloc(item: Any) -> bool:
    if not isinstance(item, str):
        return False
    if item.strip().lower() in ("", "none"):
        return True
    try:
        split_netloc(item)
    except NetlocError:
        return False
    return True


def _valid_items(value: Any, valid: Callable[[Any], bool]) -> list[Any]:
    return [item for item in value if valid(item)] if isinstance(value, list) else []


def _allow_list(valid: Callable[[Any], bool], otherwise: list[Any] | None = None) -> Rule:
    def rule(_below: Any, user: Any) -> Any:
        return _valid_items(user, valid) or list(otherwise or [])

    return rule


def _deny_list(valid: Callable[[Any], bool]) -> Rule:
    def rule(below: Any, user: Any) -> Any:
        merged = list(below) if isinstance(below, list) else []
        merged.extend(item for item in _valid_items(user, valid) if item not in merged)
        return merged

    return rule


def _prohibitions(below: Any, user: Any) -> Any:
    listed = _deny_list(_text)(below, user)
    return listed + sorted(HARD_PROHIBITIONS.difference(listed))


def _areas(_below: Any, user: Any) -> Any:
    # An empty list means "every room", so "no room" needs an entry that matches none.
    return _valid_items(user, _text) or ["(setting unreadable: no room)"]


def _marked_entities(below: Any, user: Any) -> Any:
    """A deny list of entity ids. A single text is one entry. What was written and cannot be kept
    leaves `UNREADABLE_ENTITIES` on the list, so that nothing marked is ever taken for unmarked."""
    merged = list(below) if isinstance(below, list) else []
    if user is None:  # the key with nothing under it
        return merged
    items = user if isinstance(user, list) else [user]
    valid = [
        item
        for item in items
        if isinstance(item, str) and ENTITY_ID.fullmatch(item.strip().lower())
    ]
    merged.extend(item for item in valid if item not in merged)
    if len(valid) != len(items) and UNREADABLE_ENTITIES not in merged:
        merged.append(UNREADABLE_ENTITIES)
    return merged


_PROVIDERS = frozenset({"claude_code", "ollama", "rules"})


def _provider_chain(_below: Any, user: Any) -> Any:
    # A typo in a local-only chain must not bring the default chain - and a cloud model - back.
    return _valid_items(user, lambda item: item in _PROVIDERS) or ["rules"]


def _gpu_modes(_below: Any, user: Any) -> Any:
    return _valid_items(user, lambda item: _text(item) and item != "rocket_league")


_OFF = _fixed(False)
_ON = _fixed(True)

SAFETY_RULES: Mapping[str, Rule] = {
    # privacy
    "privacy.mode": _fixed("offline"),
    "privacy.capture.microphone": _OFF,
    "privacy.capture.camera": _OFF,
    "privacy.capture.screen": _OFF,
    "privacy.zones": _deny_list(_text),
    # watching, noticing, speaking up on its own - and starting that by itself
    "sensors.enabled": _OFF,
    "watch.enabled": _OFF,
    "day.enabled": _OFF,
    "proactive.enabled": _OFF,
    "stream.auto_session.enabled": _OFF,
    # how long speech is kept: an unreadable value keeps none - never the default's 7 days, never
    # "forever" (`null`). Turns stored earlier - with or without an expiry - stay until the user
    # decides (`nox.core.boot.transcripts`): this fallback writes nothing new, deletes nothing old.
    "privacy.retention.raw_transcripts_days": _fixed(0),
    "stream.chat.retain_raw_text_days": _fixed(0),
    # permissions and the network
    "security.profile": _fixed("offline"),
    "security.pin_required_for_security_changes": _ON,
    "security.hard_prohibitions": _prohibitions,
    "security.egress_allowlist": _allow_list(_netloc),
    "security.loopback_allowlist": _allow_list(_netloc),
    "security.read_only_hosts": _deny_list(_netloc),
    # read access to calendar hosts in privacy mode full or balanced
    "security.calendar_feed_hosts": _allow_list(lambda item: feed_host(item) is not None),
    "security.audit.enabled": _ON,
    "ipc.host": _fixed("127.0.0.1"),
    "ipc.lan.enabled": _OFF,
    "ipc.lan.allow_public_clients": _OFF,
    "supervisor.control_host": _fixed("127.0.0.1"),
    "remote.enabled": _OFF,
    "remote.chat_enabled": _OFF,
    "remote.notifications.enabled": _OFF,
    "logging.pii_filter": _ON,
    # what Nox can do on this machine
    "hands.shell_enabled": _OFF,
    "hands.packages_enabled": _OFF,
    "hands.web_enabled": _OFF,
    "hands.browser_enabled": _OFF,
    "hands.senses_enabled": _OFF,
    "hands.accept_weak_sandbox": _OFF,
    "hands.windows_appcontainer": _ON,
    "hands.trusted_program_dirs": _allow_list(_text),
    "desktop.computer_use.enabled": _OFF,
    "files.enabled": _OFF,
    "files.roots": _allow_list(_text),
    # Off means there is no delete tool at all.
    "files.delete_to_recycle_bin": _OFF,
    "mcp.enabled": _OFF,
    "mcp.allow_unsandboxed": _OFF,
    "skills.enabled": _OFF,
    "extend.enabled": _OFF,
    "extend.workspace": _fixed(""),
    "presets.enabled": _OFF,
    "plugins.enabled": _allow_list(_text),
    "home.areas_allowed": _areas,
    "home.quick_targets": _allow_list(_text),
    "home.blind_covers": _allow_list(_text),
    "home.roomless_allowed": _allow_list(_text),
    "home.never_bulk": _marked_entities,
    "home.relays": _marked_entities,
    # without a readable last day the weaker sandbox is not accepted
    "hands.accept_weak_sandbox_until": _fixed(""),
    # models, microphone, memory, stream
    "ai.router.default_reasoner": _fixed("rules"),
    "ai.router.fallback_chain": _provider_chain,
    "ai.providers.claude_code.enabled": _OFF,
    "ai.providers.claude_code.allow_paid_usage": _OFF,
    "ai.providers.claude_code.safe_mode": _ON,
    "ai.providers.claude_code.web_search": _OFF,
    "ai.providers.ollama.gpu_allowed_modes": _gpu_modes,
    "voice.stt.listening_mode": _fixed("ptt_only"),
    "voice.stt.kill_phrase_watchdog": _ON,
    "memory.capture_enabled": _OFF,
    "rl.vision.enabled": _OFF,
    "stream.ai_voice_disclosure.enabled": _ON,
}
