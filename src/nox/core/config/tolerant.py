"""Applying a hand-edited layer one setting at a time.

One unknown or invalid key must not cost the user every other setting. `repair_layer` takes out
exactly what does not validate and says what it took out:

* an **unknown key** is ignored (it stays in the file - nothing here writes),
* an **invalid value** is ignored, so the value of the layer below applies,
* an invalid entry in a list of blocks (an MCP server, a preset) drops that whole entry, never half
  of it,
* a setting that **guards** something (`nox.core.config.safety`) does not fall back to the layer
  below but to its strictest value. That value is returned as a *floor*: the loader applies it
  after every file layer, so a later layer cannot undo it. The same happens when an unknown key
  looks like a misspelling of such a setting (`privacy.mod` for `privacy.mode`).

Messages name keys and rules, not values.
"""

from __future__ import annotations

import copy
import difflib
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import ValidationError

from nox.core.config.safety import DENY_LISTS, MISSING, SAFETY_RULES

__all__ = [
    "Problem",
    "Repair",
    "apply_floors",
    "floors_for_unreadable",
    "repair_layer",
]

ProblemKind = Literal["unknown_key", "invalid_value", "strict_value"]
Path_ = tuple[str | int, ...]
#: Dotted setting path -> the strict value that has to hold after all file layers.
Floors = dict[str, Any]
Validate = Callable[[dict[str, Any]], object]

#: Rounds of "validate, take out what failed". Each round removes at least one thing.
_MAX_ROUNDS = 50
#: How alike an unknown key must be to a guarding setting to count as its misspelling.
_TYPO_CUTOFF = 0.75


@dataclass(frozen=True, slots=True)
class Problem:
    kind: ProblemKind
    #: Dotted path of the setting.
    key: str
    message: str


@dataclass(slots=True)
class Repair:
    #: The layer without what did not validate.
    data: dict[str, Any]
    problems: list[Problem] = field(default_factory=list)
    floors: Floors = field(default_factory=dict)
    #: True when nothing could be attributed and the whole layer had to be left out.
    dropped: bool = False


def _dotted(path: Path_) -> str:
    return ".".join(str(part) for part in path)


def _merge(base: dict[str, Any], overlay: dict[str, Any]) -> dict[str, Any]:
    result = dict(base)
    for key, value in overlay.items():
        current = result.get(key)
        if isinstance(current, dict) and isinstance(value, dict):
            result[key] = _merge(current, value)
        else:
            result[key] = value
    return result


def _lookup(data: Any, dotted: str) -> Any:
    current = data
    for part in dotted.split("."):
        if not isinstance(current, Mapping) or part not in current:
            return MISSING
        current = current[part]
    return current


def _drop_empty_sections(layer: dict[str, Any], below: Mapping[str, Any]) -> None:
    """`privacy:` with every line under it commented out sets nothing; YAML reads it as null."""
    for key in list(layer):
        value, base = layer[key], below.get(key)
        if value is None and isinstance(base, Mapping):
            del layer[key]
        elif isinstance(value, dict) and isinstance(base, Mapping):
            _drop_empty_sections(value, base)


def _locate(data: Any, loc: tuple[Any, ...]) -> Path_:
    """The longest part of an error location that exists in this layer."""
    path: list[str | int] = []
    current = data
    for part in loc:
        in_dict = isinstance(current, dict) and part in current
        in_list = isinstance(current, list) and isinstance(part, int) and 0 <= part < len(current)
        if not (in_dict or in_list):
            break
        path.append(part)
        current = current[part]
    return tuple(path)


def _node(data: Any, path: Path_) -> Any:
    for part in path:
        data = data[part]
    return data


def _affected_rules(path: Path_) -> list[str]:
    """The guarding settings at, above or below `path`."""
    names: list[str] = []
    for part in path:
        if isinstance(part, int):
            break
        names.append(str(part))
    prefix = ".".join(names)
    return [
        rule
        for rule in SAFETY_RULES
        if rule == prefix or rule.startswith(prefix + ".") or prefix.startswith(rule + ".")
    ]


def _misspelled(path: Path_, layer: Mapping[str, Any]) -> str:
    """The guarding setting (or section) an unknown key was probably meant to be, or ''."""
    if any(isinstance(part, int) for part in path):
        return ""
    parent = [str(part) for part in path[:-1]]
    depth = len(parent)
    siblings = {
        parts[depth]
        for parts in (rule.split(".") for rule in SAFETY_RULES)
        if len(parts) > depth and parts[:depth] == parent
    }
    match = difflib.get_close_matches(str(path[-1]), sorted(siblings), n=1, cutoff=_TYPO_CUTOFF)
    if not match:
        return ""
    meant = ".".join([*parent, match[0]])
    # The user also wrote the setting itself: that one counts.
    return meant if _lookup(layer, meant) is MISSING else ""


def _floor(
    rule: str,
    below: Mapping[str, Any],
    user: Any,
    floors: Floors,
    problems: list[Problem],
) -> None:
    base = floors[rule] if rule in floors else _lookup(below, rule)
    floors[rule] = SAFETY_RULES[rule](base, user)
    problems.append(
        Problem(
            "strict_value",
            rule,
            f"{rule}: this setting protects you, so Nox uses its strictest value until the "
            "file is fixed",
        )
    )


def _named_in_message(section: Any, path: Path_, message: str) -> list[Path_]:
    """For a rule about two settings of one section ("b must not be smaller than a"), the keys
    the message names - so the rest of the section survives."""
    if not isinstance(section, dict):
        return []
    return [
        (*path, key)
        for key in section
        if isinstance(key, str) and re.search(rf"\b{re.escape(key)}\b", message)
    ]


def _removals(data: dict[str, Any], exc: ValidationError) -> dict[Path_, tuple[bool, str]]:
    found: dict[Path_, tuple[bool, str]] = {}
    for error in exc.errors():
        loc = tuple(error["loc"])
        path = _locate(data, loc)
        if not path:
            continue
        unknown = error["type"] == "extra_forbidden" and len(path) == len(loc)
        message = str(error["msg"])
        if unknown:
            found.setdefault(path, (True, message))
            continue
        blocks = [i for i, part in enumerate(path) if isinstance(part, int)]
        if blocks:
            # Inside a list: the whole entry goes. Half a server or half a preset is not what
            # the user configured.
            found[path[: blocks[0] + 1]] = (False, f"{_dotted(loc)}: {message}")
            continue
        text = f"{_dotted(loc)}: {message}"
        named: list[Path_] = []
        if error["type"] == "value_error" and len(path) == len(loc):
            named = _named_in_message(_node(data, path), path, message)
        for target in named or [path]:
            found[target] = (False, text)
    return found


def _order(path: Path_) -> tuple[tuple[int, int, str], ...]:
    return tuple((0, part, "") if isinstance(part, int) else (1, 0, str(part)) for part in path)


def repair_layer(
    below: dict[str, Any],
    layer: Mapping[str, Any],
    validate: Validate,
    floors: Floors | None = None,
) -> Repair:
    """Take out of `layer` whatever keeps `below` + `layer` from validating.

    `floors` are the strict values earlier layers already forced; they are not changed in place.
    """
    original = dict(layer)
    repair = Repair(copy.deepcopy(original), floors=dict(floors or {}))
    _drop_empty_sections(repair.data, below)
    for _ in range(_MAX_ROUNDS):
        try:
            validate(_merge(below, repair.data))
        except ValidationError as exc:
            removals = _removals(repair.data, exc)
        else:
            return repair
        if not removals:
            break
        # Backwards, so that removing one list entry does not move the next one to remove.
        for path in sorted(removals, key=_order, reverse=True):
            if any(path[:cut] in removals for cut in range(1, len(path))):
                continue
            unknown, message = removals[path]
            if unknown:
                key = _dotted(path)
                repair.problems.append(
                    Problem("unknown_key", key, f"{key}: unknown setting, ignored")
                )
                meant = _misspelled(path, original)
                if meant:
                    value = _node(repair.data, path)
                    for rule in _affected_rules(tuple(meant.split("."))):
                        # A misspelled entry may add protection, never permission.
                        user = value if rule == meant and rule in DENY_LISTS else MISSING
                        _floor(rule, below, user, repair.floors, repair.problems)
            else:
                key = _dotted(path)
                repair.problems.append(
                    Problem("invalid_value", key, f"{message} - not used ({key})")
                )
                for rule in _affected_rules(path):
                    _floor(rule, below, _lookup(original, rule), repair.floors, repair.problems)
            del _node(repair.data, path[:-1])[path[-1]]
    # Nothing left to attribute: leave the layer out, and be strict about all it tried to guard.
    repair.dropped = True
    repair.data = {}
    for rule in SAFETY_RULES:
        user = _lookup(original, rule)
        if user is not MISSING:
            _floor(rule, below, user, repair.floors, repair.problems)
    return repair


def floors_for_unreadable(below: Mapping[str, Any], floors: Floors | None = None) -> Floors:
    """A file nothing can be read from may have asked for anything: every guard at its strictest.

    Lists keep what the layers below allow when the strictest answer is not known - except that
    nothing is invented that would widen them.
    """
    result = dict(floors or {})
    for rule in SAFETY_RULES:
        if rule in _KEPT_WHEN_UNREADABLE:
            continue
        base = result[rule] if rule in result else _lookup(below, rule)
        result[rule] = SAFETY_RULES[rule](base, MISSING)
    return result


#: Left alone for an unreadable file: forcing them would take away what keeps the local model and
#: the stream disclosure working, without protecting anything - their defaults reach nothing
#: outside this computer.
_KEPT_WHEN_UNREADABLE = frozenset(
    {"security.loopback_allowlist", "ai.providers.ollama.gpu_allowed_modes"}
)


def tighten(floors: Floors, layer: Mapping[str, Any], earlier: Mapping[str, Any]) -> None:
    """A floor an `earlier` file forced must not undo what a later file says more strictly.

    Single values need nothing: their floor is already the strictest there is. A list can still
    get stricter - more entries on a deny list, fewer on an allow list.
    """
    for rule in earlier:
        floor, value = floors.get(rule), _lookup(layer, rule)
        if not isinstance(floor, list) or not isinstance(value, list):
            continue
        if rule in DENY_LISTS:
            floors[rule] = floor + [item for item in value if item not in floor]
        elif value or rule != "home.areas_allowed":  # there, an empty list means every room
            floors[rule] = SAFETY_RULES[rule](None, [item for item in floor if item in value])


def apply_floors(merged: dict[str, Any], floors: Mapping[str, Any]) -> dict[str, Any]:
    """`merged` with every strict value set, whatever a later layer said."""
    result = merged
    for dotted, value in floors.items():
        overlay: Any = copy.deepcopy(value)
        for part in reversed(dotted.split(".")):
            overlay = {part: overlay}
        result = _merge(result, overlay)
    return result
