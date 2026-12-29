"""The hard boundary of what Nox may see and do in a home, in one place.

A language model must not be able to unlock a door. That is not a prompt instruction and not a
permission rule that a profile could relax: the entity domains that open a house are refused in
code, before any service call is built, and the refusal is logged with the entity that caused it.

Three lists make up the boundary:

* :data:`FORBIDDEN_DOMAINS` - Home Assistant domains Nox never reads and never calls a service on.
  Locks, alarm panels and valves. There is no tool for them, they are filtered out of every
  listing, and naming one explicitly is an error, not a denied permission.
* :data:`FORBIDDEN_COVER_DEVICE_CLASSES` - `cover` is exposed for blinds, and a garage door is a
  `cover` too. A cover that reports itself as a garage, a gate or a door is therefore treated like
  a lock. Many report nothing, so a cover without a class is judged by its id and name
  (:func:`is_entrance_word`), and so is every `switch`: it may be the relay of a gate.
* :data:`CONTROLLABLE_DOMAINS` / :data:`READABLE_DOMAINS` - the allow-list. Anything that is on
  neither list is invisible to Nox, so a domain Home Assistant adds in a future release is not
  silently reachable.

Both halves of the feature import this module - the `home` plugin worker that talks to Home
Assistant and the core-side intent layer - so the two can never drift apart.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping
from typing import Any, Final

from nox.home import lexicon

__all__ = [
    "CONTROLLABLE_DOMAINS",
    "DOMAIN_TOOLS",
    "FORBIDDEN_COVER_DEVICE_CLASSES",
    "FORBIDDEN_DOMAINS",
    "PRIVATE_DOMAINS",
    "READABLE_DOMAINS",
    "ForbiddenEntityError",
    "domain_of",
    "forbidden_reason",
    "is_entrance_word",
    "is_exposed",
    "names_an_entrance",
    "require_allowed",
]

#: Domains that secure a building. Never listed, never read, never actuated - a hard boundary, not
#: a risk level, because "confirm before unlocking" is still a door an AI layer can ask to open.
FORBIDDEN_DOMAINS: Final[frozenset[str]] = frozenset(
    {
        "lock",  # door locks
        "alarm_control_panel",  # intruder alarms
        "valve",  # water/gas valves
    }
)

#: `cover` carries blinds *and* garage doors. These device classes are the second kind.
FORBIDDEN_COVER_DEVICE_CLASSES: Final[frozenset[str]] = frozenset({"garage", "gate", "door"})

#: Domains Nox excludes because they describe people rather than devices: who is home and where a
#: phone is. Not a safety boundary - a privacy one (see docs/PRIVACY.md).
PRIVATE_DOMAINS: Final[frozenset[str]] = frozenset({"person", "device_tracker"})

#: Domain -> the one tool that may act on it. A domain absent here has no write path at all.
DOMAIN_TOOLS: Final[Mapping[str, str]] = {
    "light": "home.light",
    "switch": "home.switch",
    "scene": "home.scene",
    "media_player": "home.media",
    "climate": "home.climate",
    "cover": "home.cover",
    "script": "home.script",
    "automation": "home.automation.trigger",
}

#: Domains with a write path (the keys of :data:`DOMAIN_TOOLS`).
CONTROLLABLE_DOMAINS: Final[frozenset[str]] = frozenset(DOMAIN_TOOLS)

#: Domains Nox may read but never act on: measurements and the weather.
READABLE_DOMAINS: Final[frozenset[str]] = frozenset({"sensor", "binary_sensor", "weather"})


def _plain(text: str) -> str:
    """Lowercase, with "Tür", "Tuer" and "Tur" spelled the same."""
    plain = unicodedata.normalize("NFC", text).lower().replace("ß", "ss")
    for umlaut, letter in (("ä", "a"), ("ö", "o"), ("ü", "u"), ("ae", "a"), ("oe", "o")):
        plain = plain.replace(umlaut, letter)
    return plain.replace("ue", "u")


def _words(text: str) -> list[str]:
    """The words of a name, numbers apart: "Rolltor2" and "cover.gate_1" name a gate."""
    return re.findall(r"[a-z]+|[0-9]+", _plain(text))


def _table(entries: str) -> tuple[str, ...]:
    """A word list in the spelling the input is compared in ("steuerung" is not one as typed)."""
    return tuple(_plain(entry) for entry in entries.split())


#: A word ending like this names a way in: "Rolltor", "Haustüre", "side gate".
_ENTRANCE_ENDINGS: Final = _table("tor tore tur ture turen gate gates door doors")
#: What may follow the way in within one word: "Torantrieb", "Türöffner", "Toraktor". None of
#: these may itself be a refused word.
_COMPOUND_TAILS: Final = _table(
    "offner opener antrieb motor relais taster summer steuerung aktor aktoren schalter steckdose "
    "stecker switch rollladen rolladen rollo rollos jalousie jalousien"
)
#: A lamp opens nothing, so "Garagenlicht" stays a light.
_LIGHT_TAILS: Final = _table("licht lichter lampe lampen leuchte leuchten beleuchtung light lights")
#: Words that only look like one of the endings.
_HARMLESS_ENDINGS: Final = _table(
    "monitor ventilator radiator generator frigerator kondensator transformator akkumulator "
    "percolator indicator incubator elevator kalkulator calculator projektor detektor sektor "
    "reflektor kollektor direktor doktor editor adaptor indoor outdoor kultur tastatur "
    "temperatur armatur garnitur signatur reparatur agentur abenteuer"
)
_HARMLESS_WORDS: Final = _table(
    "natur rotor temperature aperture armature culture feature fixture furniture lecture mixture "
    "moisture nature picture signature creature adventure capture future miniature literature "
    "structure"
)
_REFUSED: Final[frozenset[str]] = frozenset(_plain(word) for word in lexicon.REFUSAL_WORDS)


def is_entrance_word(word: str) -> bool:
    """Whether a word of a sentence or a name is about a door, a gate, a garage or a lock."""
    return any(_is_entrance(part) for part in _words(word))


def _is_refused(word: str) -> bool:
    """On the refusal list, also with the joining letter of a compound ("Alarmanlagen")."""
    return not _REFUSED.isdisjoint((word, word.removesuffix("n"), word.removesuffix("s")))


def _is_entrance(word: str) -> bool:
    if _is_refused(word):
        return True
    if word.endswith(_LIGHT_TAILS):
        return False
    if "garage" in word or word.endswith("schloss"):
        return True
    while tail := next((t for t in _COMPOUND_TAILS if word.endswith(t)), ""):
        word = word.removesuffix(tail)
        if _is_refused(word):
            return True
    singular = (word, *(word.removesuffix(ending) for ending in ("n", "en", "s", "e")))
    if any(form.endswith(_HARMLESS_ENDINGS) or form in _HARMLESS_WORDS for form in singular):
        return False
    return word.endswith(_ENTRANCE_ENDINGS)


def names_an_entrance(*texts: str) -> bool:
    """Whether any word of a name, room or id says that this is a way into the building."""
    return any(is_entrance_word(text) for text in texts)


class ForbiddenEntityError(PermissionError):
    """An entity on the wrong side of the boundary was named explicitly.

    A `PermissionError` rather than a `ValueError` so that a caller which turns exceptions into
    user-facing text cannot mistake it for a typo: the entity exists, and Nox refuses it.
    """

    def __init__(self, entity_id: str, reason: str) -> None:
        super().__init__(f"{entity_id}: {reason}")
        self.entity_id = entity_id
        self.reason = reason


def domain_of(entity_id: str) -> str:
    """`"light.kitchen"` -> `"light"`. An id without a dot has no domain and yields `""`."""
    domain, separator, _ = entity_id.partition(".")
    return domain if separator else ""


def _device_class(attributes: Mapping[str, Any] | None) -> str:
    if not attributes:
        return ""
    value = attributes.get("device_class")
    return str(value).strip().lower() if value is not None else ""


def forbidden_reason(entity_id: str, attributes: Mapping[str, Any] | None = None) -> str | None:
    """Why this entity is off limits, or `None` when it is not.

    The string is a developer-facing explanation for the log and the tool error; the dashboard
    never shows it, because a forbidden entity never reaches the dashboard in the first place.
    """
    domain = domain_of(entity_id)
    if domain in FORBIDDEN_DOMAINS:
        return (
            f"the {domain!r} domain secures the building and is never exposed to Nox "
            "(hard boundary, see docs/PRIVACY.md)"
        )
    if domain == "cover":
        device_class = _device_class(attributes)
        if device_class in FORBIDDEN_COVER_DEVICE_CLASSES:
            return (
                f"a cover with device_class {device_class!r} is an entrance, not a blind, "
                "and is never exposed to Nox (hard boundary)"
            )
    # A socket or relay opens what it is wired to, whatever class it reports; a cover is taken at
    # its word only when it says what it is.
    if domain == "switch" or (domain == "cover" and not _device_class(attributes)):
        name = str((attributes or {}).get("friendly_name") or "")
        if names_an_entrance(entity_id.partition(".")[2], name):
            return (
                f"a {domain} whose name is about a door, gate, garage, lock or alarm is treated "
                "as an entrance and is never exposed to Nox (hard boundary)"
            )
    if domain in PRIVATE_DOMAINS:
        return f"the {domain!r} domain describes people rather than devices and stays private"
    return None


def is_exposed(entity_id: str, attributes: Mapping[str, Any] | None = None) -> bool:
    """Whether this entity may appear in a listing at all."""
    if forbidden_reason(entity_id, attributes) is not None:
        return False
    domain = domain_of(entity_id)
    return domain in CONTROLLABLE_DOMAINS or domain in READABLE_DOMAINS


def require_allowed(
    entity_id: str,
    *,
    expected_domain: str | None = None,
    attributes: Mapping[str, Any] | None = None,
) -> str:
    """Check one entity id before a service call is built; returns its domain.

    Raises :class:`ForbiddenEntityError` for anything on the wrong side of the boundary and
    `ValueError` for a mismatch the caller can fix (wrong tool for the domain, malformed id).
    """
    domain = domain_of(entity_id)
    if not domain:
        raise ValueError(f"{entity_id!r} is not a Home Assistant entity id (expected 'domain.id')")
    reason = forbidden_reason(entity_id, attributes)
    if reason is not None:
        raise ForbiddenEntityError(entity_id, reason)
    if expected_domain is not None and domain != expected_domain:
        tool = DOMAIN_TOOLS.get(domain)
        hint = f"; use {tool} for it" if tool else ""
        raise ValueError(f"{entity_id!r} is a {domain!r} entity, not {expected_domain!r}{hint}")
    if expected_domain is None and domain not in CONTROLLABLE_DOMAINS:
        raise ValueError(f"{entity_id!r} is in the {domain!r} domain, which Nox cannot control")
    return domain
