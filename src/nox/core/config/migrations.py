"""Versions of the user configuration, and the steps from one to the next.

A file says which version it was written for with `schema_version`; a file without it is version 1.
When a setting is renamed, moved or changes its meaning, raise `CONFIG_SCHEMA_VERSION` and add the
step from the old number here. A step changes the mapping in place - it also runs on the
comment-preserving document `nox.settings.layers` writes, so comments survive - and it must do no
harm to a file that already uses the new names (a hand-written file may have no version at all).

The loader migrates in memory only and never rewrites the file. The file is rewritten only when
Nox saves a setting anyway, after a copy of it was kept.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, MutableMapping
from dataclasses import dataclass
from typing import Any

__all__ = [
    "CONFIG_MIGRATIONS",
    "CONFIG_SCHEMA_VERSION",
    "VERSION_KEY",
    "MigrationResult",
    "migrate_layer",
]

VERSION_KEY = "schema_version"
CONFIG_SCHEMA_VERSION = 2

ConfigMigration = Callable[[MutableMapping[str, Any]], None]


def _local_model_first(data: MutableMapping[str, Any]) -> None:
    """1 -> 2: the onboarding wrote Claude ahead of the local model, an order nobody was asked
    about. Only its own three settings together count; an order set on the settings page or by
    hand stands alone and stays."""
    ai = data.get("ai")
    if not isinstance(ai, MutableMapping):
        return
    router, providers = ai.get("router"), ai.get("providers")
    if not isinstance(router, MutableMapping) or not isinstance(providers, Mapping):
        return
    claude = providers.get("claude_code")
    chain = router.get("fallback_chain")
    if (
        router.get("default_reasoner") == "claude_code"
        and isinstance(chain, list)
        and list(chain) == ["claude_code", "ollama", "rules"]
        and isinstance(claude, Mapping)
        and claude.get("enabled") is True
    ):
        router["fallback_chain"] = ["ollama", "claude_code", "rules"]


#: `version -> the step that turns it into version + 1`. One entry per version below the current.
CONFIG_MIGRATIONS: Mapping[int, ConfigMigration] = {1: _local_model_first}


@dataclass(frozen=True, slots=True)
class MigrationResult:
    #: The version the file was written for (1 when it does not say).
    found: int = 1
    migrated: bool = False
    #: Empty, or what the user should know.
    problem: str = ""


def migrate_layer(
    data: MutableMapping[str, Any],
    *,
    migrations: Mapping[int, ConfigMigration] | None = None,
    current: int | None = None,
) -> MigrationResult:
    """Bring `data` up to the current version, in place.

    Afterwards `schema_version` is either absent or the current version, so a version number can
    never make the rest of a file fail validation.
    """
    steps = CONFIG_MIGRATIONS if migrations is None else migrations
    target = CONFIG_SCHEMA_VERSION if current is None else current
    if VERSION_KEY not in data:
        found = 1
    else:
        value = data[VERSION_KEY]
        if not isinstance(value, int) or isinstance(value, bool) or value < 1:
            del data[VERSION_KEY]
            return MigrationResult(
                problem=f"{VERSION_KEY}: not a version number, the file is read as version 1"
            )
        found = int(value)
    if found > target:
        del data[VERSION_KEY]
        return MigrationResult(
            found=found,
            problem=(
                f"{VERSION_KEY}: the file was written for version {found}, this Nox knows "
                f"version {target}; settings it does not know are ignored"
            ),
        )
    if found == target:
        return MigrationResult(found=found)
    for version in range(found, target):
        steps[version](data)
    data[VERSION_KEY] = target
    return MigrationResult(found=found, migrated=True)
