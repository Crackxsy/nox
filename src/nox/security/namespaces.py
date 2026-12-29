"""Which events a plugin may publish: one rule for its manifest and for the hub."""

from __future__ import annotations

__all__ = ["CORE_NAMESPACES", "SHARED_EMIT_NAMESPACES", "plugin_may_emit"]

#: Namespaces besides its own id that a plugin may publish into.
SHARED_EMIT_NAMESPACES: frozenset[str] = frozenset({"clip", "game", "remote", "stream"})

#: Namespaces the core speaks for. No plugin takes one as its id.
CORE_NAMESPACES: frozenset[str] = frozenset(
    """
    ai assistant audio calendar camera capabilities chat computer config consent day desktop
    extend file health ipc lan llm mcp memory mic mode node notify noxos permission personality
    pet plugin plugins pm presets privacy proactive reminder screen secrets security sensor
    sensors session settings shell skill skills state stt subtitle supervisor system time tts
    vault view views vision voice wake watch web worker
    """.split()
)


def plugin_may_emit(plugin_id: str, name: str) -> bool:
    """True when `name` is in the plugin's own namespace or in a shared one."""
    namespace = name.split(".", 1)[0]
    if namespace in CORE_NAMESPACES:
        return False
    return namespace == plugin_id or namespace in SHARED_EMIT_NAMESPACES
