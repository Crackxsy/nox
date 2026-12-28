"""Loading the four configuration layers: defaults -> user -> profile -> runtime overrides.

Every layer is deep-merged onto the previous one (dicts recursively, lists and scalars replaced).
A user or profile layer is applied one setting at a time: what is unknown or invalid is left out
and reported as a `ConfigWarning`, everything else applies, and a setting that guards something
falls back to its strictest value (`nox.core.config.tolerant`). A file that cannot be read at all
makes every guard strict. So a typo in a hand-edited file costs that one setting, never the rest,
and never opens anything up. Nothing here writes to a file. Older files are migrated in memory
(`nox.core.config.migrations`). Runtime overrides live only in memory, and an invalid one raises
`ConfigError`: that is a programming or dashboard input error whose caller has to surface it.

`security.hard_prohibitions` may only ever be extended, never shortened. That check lives in
`SecurityConfig`, so every layer passes through it.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from nox.core.config.migrations import VERSION_KEY, migrate_layer
from nox.core.config.model import NoxConfig
from nox.core.config.tolerant import (
    apply_floors,
    floors_for_unreadable,
    repair_layer,
    tighten,
)
from nox.core.config.types import ConfigError, ConfigWarning

__all__ = [
    "deep_merge",
    "format_validation_error",
    "load_config",
    "profile_path",
    "read_yaml_layer",
]


def deep_merge(base: dict[str, Any], overlay: dict[str, Any]) -> dict[str, Any]:
    """Return a new dict: nested dicts merged recursively, everything else replaced by `overlay`."""
    result: dict[str, Any] = dict(base)
    for key, value in overlay.items():
        current = result.get(key)
        if isinstance(current, dict) and isinstance(value, dict):
            result[key] = deep_merge(current, value)
        else:
            result[key] = value
    return result


def format_validation_error(exc: ValidationError) -> str:
    """One line per error with its dotted config path, e.g. `ipc.port: Input should be ...`."""
    lines = []
    for err in exc.errors():
        location = ".".join(str(part) for part in err["loc"]) or "<root>"
        lines.append(f"{location}: {err['msg']}")
    return "; ".join(lines)


def read_yaml_layer(path: Path) -> dict[str, Any]:
    """Parse one YAML layer.

    Raises `ConfigError` for a file that cannot be read, does not parse, or is not a mapping.
    """
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(f"cannot read {path}: {exc}") from exc
    except UnicodeDecodeError as exc:
        raise ConfigError(f"{path} is not saved as UTF-8: {exc.reason}") from exc
    try:
        data = yaml.safe_load(text)
    except (yaml.YAMLError, ValueError) as exc:  # ValueError: an impossible date, say
        raise ConfigError(f"invalid YAML in {path}: {exc}") from exc
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ConfigError(f"{path}: top level must be a mapping")
    return data


def profile_path(profile_id: str, defaults_path: Path, user_path: Path | None) -> Path | None:
    """Locate `<id>.yaml`. A user profile, next to `user.yaml`, shadows the shipped one."""
    candidates: list[Path] = []
    if user_path is not None:
        candidates.append(user_path.parent / "profiles" / f"{profile_id}.yaml")
    candidates.append(defaults_path.parent / "profiles" / f"{profile_id}.yaml")
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


class _Layers:
    """The merged mapping, the strict values forced so far, and the warnings collected."""

    def __init__(self, merged: dict[str, Any], model: NoxConfig) -> None:
        self.merged = merged
        self.model = model
        self.floors: dict[str, Any] = {}
        self.warnings: list[ConfigWarning] = []

    def apply(self, layer: str, source: Path, data: dict[str, Any]) -> None:
        """Merge one layer, leaving out - and reporting - what does not validate."""
        migration = migrate_layer(data)
        if migration.problem:
            self.warn(layer, str(source), migration.problem)
        data.pop(VERSION_KEY, None)  # consumed: it says how to read the file, nothing else
        repair = repair_layer(self.merged, data, NoxConfig.model_validate, self.floors)
        for problem in repair.problems:
            self.warn(layer, str(source), problem.message, key=problem.key, kind=problem.kind)
        if repair.dropped:
            self.warn(layer, str(source), "the file could not be applied", kind="unreadable")
        tighten(repair.floors, repair.data, earlier=self.floors)
        self.merged = deep_merge(self.merged, repair.data)
        self.floors = repair.floors

    def unreadable(self, layer: str, source: Path, reason: str) -> None:
        self.floors = floors_for_unreadable(self.merged, self.floors)
        self.warn(
            layer,
            str(source),
            f"{reason} - the file is not used, and every protective setting is at its "
            "strictest until it is fixed",
            kind="unreadable",
        )

    def warn(self, layer: str, source: str, message: str, *, key: str = "", kind: str = "") -> None:
        self.warnings.append(
            ConfigWarning(layer=layer, source=source, message=message, key=key, kind=kind)
        )

    def finish(self) -> None:
        """Set the strict values over all file layers and validate the result."""
        self.merged = apply_floors(self.merged, self.floors)
        try:
            self.model = NoxConfig.model_validate(self.merged)
        except ValidationError as exc:  # a strict value that does not fit is a bug: be loud
            raise ConfigError(f"configuration invalid: {format_validation_error(exc)}") from exc


def load_config(
    defaults_path: Path,
    user_path: Path | None = None,
    profile_id: str | None = None,
    overrides: Mapping[str, Any] | None = None,
) -> NoxConfig:
    """Load and merge the four layers; see the module docstring for the fallback rules.

    Warnings about what was left out are available on the returned config as `.warnings`.
    """
    try:
        defaults = read_yaml_layer(defaults_path)
        layers = _Layers(defaults, NoxConfig.model_validate(defaults))
    except ConfigError:
        raise
    except ValidationError as exc:
        raise ConfigError(
            f"defaults invalid ({defaults_path}): {format_validation_error(exc)}"
        ) from exc

    if user_path is not None:
        if user_path.is_file():
            try:
                data = read_yaml_layer(user_path)
            except ConfigError as exc:
                layers.unreadable("user", user_path, str(exc))
            else:
                layers.apply("user", user_path, data)
        else:
            layers.warn("user", str(user_path), "file not found, using defaults")

    applied_profile: str | None = None
    if profile_id:
        path = profile_path(profile_id, defaults_path, user_path)
        if path is None:
            layers.warn("profile", profile_id, "profile file not found")
        else:
            try:
                data = read_yaml_layer(path)
            except ConfigError as exc:
                layers.unreadable("profile", path, str(exc))
            else:
                layers.apply("profile", path, data)
                applied_profile = profile_id

    layers.finish()

    if overrides:
        candidate = deep_merge(layers.merged, dict(overrides))
        try:
            layers.model = NoxConfig.model_validate(candidate)
        except ValidationError as exc:
            raise ConfigError(f"runtime override invalid: {format_validation_error(exc)}") from exc
        layers.merged = candidate

    return NoxConfig.loaded(
        layers.model,
        warnings=layers.warnings,
        profile_id=applied_profile,
        fallbacks=frozenset(layers.floors),
    )
