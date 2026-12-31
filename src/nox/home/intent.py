"""Deterministic German/English intent matching for home control - no AI round trip.

"Mach das Licht im Wohnzimmer aus" is not a reasoning problem. It is a verb, a kind of device and
a room. This module owns the verb half - which `home.*` tool a sentence means and with which
arguments - and hands the "which thing" half to `nox.home.targets`.

* :func:`resolve_intent` returns an :class:`IntentMatch` (tool name plus validated-shaped
  arguments), an :class:`IntentRefusal` (the sentence was about a lock, an alarm or a garage door)
  or `None`.
* `None` means "this matcher does not understand it", and the caller is expected to fall back to
  the model or ask back. It never guesses: names are taken only word for word, every word and
  every number has to be accounted for, a sentence that names a room but no kind of device
  ("mach das Wohnzimmer aus") is `None`, not a coin flip over the lights. So is a question, a
  negation and a sentence naming a place or device the home does not have, and so is a command
  for something that is not clearly harmless (`nox.home.targets`).
* Matching is pure and synchronous. It takes a snapshot of entities/areas the caller already has,
  so a match costs no I/O and is trivially testable and measurable.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Final

from nox.home import lexicon
from nox.home.boundary import forbidden_reason, is_entrance_word, without_shuttered_doors
from nox.home.targets import (
    IntentSnapshot,
    KnownEntity,
    best_entity,
    domain_hint,
    first_of,
    fold,
    normalize,
    resolve_targets,
    scene_or_script,
    split_compounds,
)

__all__ = [
    "Intent",
    "IntentMatch",
    "IntentRefusal",
    "IntentSnapshot",
    "KnownEntity",
    "normalize",
    "resolve_intent",
]

#: A number is a target only behind "auf"/"to"; "at 10" is a time unless it names degrees.
_PERCENT_RE: Final[re.Pattern[str]] = re.compile(
    r"\b(?:auf|to|at)\s+(\d{1,3})\s*(?:prozent|percent)"
)
_DEGREES_RE: Final[re.Pattern[str]] = re.compile(
    r"\b(?:(?:auf|to)\s+(\d{1,2}(?:[.,]\d)?)|at\s+(\d{1,2}(?:[.,]\d)?)\s*(?:grad|degrees|celsius))"
    r"(?![.,]?\d)"
)
#: "um 5 Grad", "by 10", "+5": a change, never a target. "21 22": which one?
_UNCLEAR_NUMBER_RE: Final[re.Pattern[str]] = re.compile(
    r"\b(?:um|by)\s+(?:(?:etwa|ca\.?|about)\s+)?\d|(?<!\w)[+-]\s*\d|\d[,;.]?\s+\d"
)
#: Words that make a sentence about more or less of something, not about a temperature.
_CHANGE_WORDS: Final[frozenset[str]] = (
    lexicon.BRIGHTNESS_UP
    | lexicon.BRIGHTNESS_DOWN
    | lexicon.COLOR_TEMP_WARMER
    | lexicon.COLOR_TEMP_COOLER
    | lexicon.VOLUME_UP
    | lexicon.VOLUME_DOWN
    | lexicon.OPEN_WORDS_STRONG
    | lexicon.CLOSE_WORDS_STRONG
)

#: Second-person verb forms that turn a sentence ending in "?" into a request.
_REQUEST_VERBS: Final[frozenset[str]] = frozenset(
    {"kannst", "konntest", "wurdest", "konnt", "wurdet"}
)


# ---- what a match is ------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class IntentMatch:
    """A resolved command: which tool to call, with which arguments, and how sure the match is.

    `summary` is plain German, because it is what the dashboard echoes and what a voice reply would
    read out; `tool` and `arguments` are the machine-readable truth and never localized.
    """

    tool: str
    arguments: dict[str, Any]
    entity_ids: tuple[str, ...]
    confidence: float
    summary: str


@dataclass(frozen=True, slots=True)
class IntentRefusal:
    """The sentence was about something Nox never controls; `reason` is logged by the caller."""

    reason: str
    matched_word: str


Intent = IntentMatch | IntentRefusal | None


# ---- reading the numbers and the verb out of a sentence --------------------------------------


def _percent(text: str) -> int | None:
    match = _PERCENT_RE.search(text)
    if match is None:
        return None
    value = int(match.group(1))
    return value if 0 <= value <= 100 else None


def _degrees(text: str) -> float | None:
    match = _DEGREES_RE.search(text)
    if match is None:
        return None
    value = float((match.group(1) or match.group(2)).replace(",", "."))
    return value if 4.0 <= value <= 35.0 else None


def _refusal(tokens: Sequence[str]) -> IntentRefusal | None:
    """A sentence about a lock, an alarm, a garage door or a valve, before anything else runs."""
    # "Rollladen Terrassentür" names a blind; which blinds may move is judged per device.
    blind = any(token.endswith(tuple(lexicon.COVER_WORDS)) for token in tokens)
    for token in tokens:
        if is_entrance_word(without_shuttered_doors(token) if blind else token):
            return IntentRefusal(
                reason=(
                    "locks, alarm panels, garage doors and valves are never controlled by Nox "
                    "(hard boundary, docs/PRIVACY.md)"
                ),
                matched_word=token,
            )
    return None


def _asks(text: str, tokens: Sequence[str]) -> bool:
    """A question mark without a request ("kannst du ...?", "can you ...?").

    Questions that need no question mark ("ist das Licht an") carry a word that is in no
    vocabulary, so `nox.home.targets` drops them; "Licht im Bad an?" has only the mark.
    """
    if "?" not in text:
        return False
    pairs = zip(tokens, tokens[1:], strict=False)
    tagged = tokens[-1] in lexicon.TAG_WORDS
    if tagged and first_of(tokens, lexicon.COMMAND_VERBS) is not None:
        return False
    return first_of(tokens, _REQUEST_VERBS) is None and not any(
        pair in lexicon.REQUEST_PAIRS for pair in pairs
    )


def _only_entrances(domain: str) -> IntentRefusal:
    return IntentRefusal(
        reason=(
            "everything that matched is at a door or gate or in a garage, and Nox does not switch "
            "those with 'alle' (hard boundary, docs/PRIVACY.md)"
        ),
        matched_word=domain,
    )


def _plural(count: int) -> str:
    return "Gerät" if count == 1 else "Geräte"


# ---- one matcher per kind of command ---------------------------------------------------------


def _light_arguments(tokens: Sequence[str], text: str) -> list[dict[str, Any]]:
    """What a sentence asks of a lamp beyond on and off: brightness or colour temperature."""
    asked: list[dict[str, Any]] = []
    percent = _percent(text)
    if first_of(tokens, lexicon.DIM_WORDS) is not None and percent is not None:
        asked.append({"brightness_pct": percent})
    for words, change in (
        (lexicon.BRIGHTNESS_UP, {"brightness_step_pct": 20}),
        (lexicon.BRIGHTNESS_DOWN, {"brightness_step_pct": -20}),
        (lexicon.COLOR_TEMP_WARMER, {"color_temp_kelvin": 2700}),
        (lexicon.COLOR_TEMP_COOLER, {"color_temp_kelvin": 5000}),
    ):
        if first_of(tokens, words) is not None:
            asked.append(change)
    return asked


def _media_action(tokens: Sequence[str], text: str) -> tuple[str, int | None] | None:
    if first_of(tokens, lexicon.MEDIA_PAUSE) is not None:
        return "pause", None
    if first_of(tokens, lexicon.MEDIA_NEXT) is not None:
        return "next", None
    if first_of(tokens, lexicon.MEDIA_PREVIOUS) is not None:
        return "previous", None
    if first_of(tokens, lexicon.VOLUME_UP) is not None:
        return "volume_up", None
    if first_of(tokens, lexicon.VOLUME_DOWN) is not None:
        return "volume_down", None
    percent = _percent(text)
    if percent is not None:
        return "volume_set", percent
    if first_of(tokens, lexicon.MEDIA_PLAY) is not None:
        return "play", None
    return None


def _cover_action(tokens: Sequence[str]) -> str | None:
    opening = first_of(tokens, lexicon.OPEN_WORDS_STRONG) is not None
    if opening and first_of(tokens, lexicon.CLOSE_WORDS_STRONG) is not None:
        return None
    if first_of(tokens, lexicon.COVER_CLOSE) is not None:
        return "close"
    if first_of(tokens, lexicon.COVER_OPEN) is not None:
        return "open"
    return None


def _on_off(tokens: Sequence[str]) -> bool | None:
    """`True` for "an", `False` for "aus", `None` when the sentence says neither.

    `aus` is checked first: "mach das Licht aus" and "schalte das Licht an" both contain a token
    from the other table as a prefix of some German verbs, and switching off is the answer that
    must never be wrong.
    """
    off = first_of(tokens, lexicon.TURN_OFF) is not None
    # "ein" is mostly the article, so it does not contradict an "aus".
    if off:
        return None if first_of(tokens, lexicon.TURN_ON - {"ein"}) is not None else False
    if first_of(tokens, lexicon.TURN_ON) is not None:
        return True
    return None


def _cover_intent(tokens: Sequence[str], text: str, snapshot: IntentSnapshot) -> Intent:
    if first_of(tokens, lexicon.COVER_WORDS) is None:
        return None
    percent = _percent(text)
    arguments: dict[str, Any]
    if percent is None:
        action = _cover_action(tokens)
        if action is None or first_of(tokens, lexicon.QUANTITY_WORDS) is not None:
            return None
        arguments = {"action": action}
        verb = "auf" if action == "open" else "zu"
    else:
        # "auf 40 Prozent" is the position; "40 Prozent zu" or "... runter" could mean either.
        closing = lexicon.COVER_CLOSE | lexicon.OPEN_WORDS_STRONG
        if first_of(tokens, closing) is not None:
            return None
        arguments = {"action": "set_position", "position_pct": percent}
        verb = f"{percent} %"
    targets = resolve_targets(tokens, snapshot, "cover", values=0 if percent is None else 1)
    if targets is None:
        return None
    ids, label = targets
    if not ids:
        return _only_entrances("cover")
    return IntentMatch(
        tool="home.cover",
        arguments={"entity_ids": list(ids), **arguments},
        entity_ids=ids,
        confidence=1.0,
        summary=f"Rollladen {label}: {verb} ({len(ids)} {_plural(len(ids))})",
    )


def _climate_intent(tokens: Sequence[str], text: str, snapshot: IntentSnapshot) -> Intent:
    hint = domain_hint(tokens)
    if hint != "climate" and first_of(tokens, lexicon.CLIMATE_WORDS) is None:
        return None
    degrees = _degrees(text)
    if degrees is None or first_of(tokens, _CHANGE_WORDS) is not None:
        return None
    targets = resolve_targets(tokens, snapshot, "climate", values=1)
    if targets is None:
        return None
    ids, label = targets
    return IntentMatch(
        tool="home.climate",
        arguments={"entity_ids": list(ids), "temperature_c": degrees},
        entity_ids=ids,
        confidence=1.0,
        summary=f"Heizung {label}: {degrees:g} °C ({len(ids)} {_plural(len(ids))})",
    )


def _scene_intent(tokens: Sequence[str], _text: str, snapshot: IntentSnapshot) -> Intent:
    if first_of(tokens, lexicon.SCENE_WORDS) is None:
        return None
    entity = scene_or_script(tokens, snapshot, "scene")
    if entity is None:
        return None
    return IntentMatch(
        tool="home.scene",
        arguments={"entity_id": entity.entity_id},
        entity_ids=(entity.entity_id,),
        confidence=1.0,
        summary=f"Szene {entity.name} aktivieren",
    )


def _media_intent(tokens: Sequence[str], text: str, snapshot: IntentSnapshot) -> Intent:
    hint = domain_hint(tokens)
    if hint is not None and hint != "media_player":
        return None
    action = _media_action(tokens, text)
    if action is None:
        return None
    verb, volume = action
    targets = resolve_targets(tokens, snapshot, "media_player", values=0 if volume is None else 1)
    if targets is None:
        return None
    ids, label = targets
    arguments: dict[str, Any] = {"entity_ids": list(ids), "action": verb}
    if volume is not None:
        arguments["volume_pct"] = volume
    return IntentMatch(
        tool="home.media",
        arguments=arguments,
        entity_ids=ids,
        confidence=1.0,
        summary=f"Wiedergabe {label}: {verb}",
    )


def _light_or_switch_intent(tokens: Sequence[str], text: str, snapshot: IntentSnapshot) -> Intent:
    domain = domain_hint(tokens)
    if domain not in ("light", "switch"):
        return None
    asked = _light_arguments(tokens, text) if domain == "light" else []
    state = _on_off(tokens)
    # Two changes, or a change and "aus": one of them would be dropped.
    if len(asked) > 1 or (asked and state is False) or (not asked and state is None):
        return None
    if not asked and domain == "light" and first_of(tokens, lexicon.QUANTITY_WORDS) is not None:
        return None
    targets = resolve_targets(
        tokens, snapshot, domain, values=1 if asked and "brightness_pct" in asked[0] else 0
    )
    if targets is None:
        return None
    ids, label = targets
    if not ids:
        return _only_entrances(domain)
    if asked:
        return IntentMatch(
            tool="home.light",
            arguments={"entity_ids": list(ids), "on": True, **asked[0]},
            entity_ids=ids,
            confidence=1.0,
            summary=f"Licht {label}: angepasst ({len(ids)} {_plural(len(ids))})",
        )
    noun = "Licht" if domain == "light" else "Schalter"
    return IntentMatch(
        tool="home.light" if domain == "light" else "home.switch",
        arguments={"entity_ids": list(ids), "on": state},
        entity_ids=ids,
        confidence=1.0,
        summary=f"{noun} {label}: {'an' if state else 'aus'} ({len(ids)} {_plural(len(ids))})",
    )


def _script_intent(tokens: Sequence[str], _text: str, snapshot: IntentSnapshot) -> Intent:
    if first_of(tokens, lexicon.SCRIPT_WORDS) is None:
        return None
    for domain, tool in (("script", "home.script"), ("automation", "home.automation.trigger")):
        entity = scene_or_script(tokens, snapshot, domain)
        if entity is None:
            continue
        return IntentMatch(
            tool=tool,
            arguments={"entity_id": entity.entity_id},
            entity_ids=(entity.entity_id,),
            confidence=1.0,
            summary=f"{entity.name} starten",
        )
    return None


#: Domains a bare "mach X an/aus" may resolve to when the sentence names no kind of device.
#: Deliberately only the two that have an unambiguous on/off: "mach den Fernseher an" is a
#: `media_player.turn_on`, which is not the same thing as pressing play, so it is left to the model.
_NAMED_ON_OFF_DOMAINS: Final[frozenset[str]] = frozenset({"light", "switch"})


def _named_entity_intent(tokens: Sequence[str], _text: str, snapshot: IntentSnapshot) -> Intent:
    """ "Schalte die Stehlampe an": an on/off verb plus a thing, with no word for its kind."""
    if domain_hint(tokens) is not None:
        return None
    state = _on_off(tokens)
    if state is None:
        return None
    entity = best_entity(tokens, snapshot, _NAMED_ON_OFF_DOMAINS)
    if entity is None:
        return None
    if entity.domain == "light" and first_of(tokens, lexicon.QUANTITY_WORDS) is not None:
        return None
    if forbidden_reason(entity.entity_id, entity.attributes) is not None:
        return None
    tool = "home.light" if entity.domain == "light" else "home.switch"
    return IntentMatch(
        tool=tool,
        arguments={"entity_ids": [entity.entity_id], "on": state},
        entity_ids=(entity.entity_id,),
        confidence=1.0,
        summary=f"{entity.name}: {'an' if state else 'aus'}",
    )


#: Matchers in the order they are tried. The order is the whole design: a sentence about a
#: thermostat contains "auf", which is also a cover verb, so the more specific matcher runs first.
_MATCHERS: Final[tuple[Callable[[Sequence[str], str, IntentSnapshot], Intent], ...]] = (
    _cover_intent,
    _climate_intent,
    _scene_intent,
    _media_intent,
    _light_or_switch_intent,
    _named_entity_intent,
    _script_intent,
)


def resolve_intent(text: str, snapshot: IntentSnapshot) -> Intent:
    """Map one utterance onto a `home.*` tool call, a refusal, or `None` for "ask the model".

    Pure and synchronous: the same text and snapshot always produce the same answer, and no
    network, disk or clock is involved.
    """
    spelled = text.replace("%", " prozent ").replace("°C", " grad ").replace("°", " grad ")
    folded = fold(spelled)
    tokens = normalize(spelled)
    if not tokens:
        return None
    refusal = _refusal(tokens)
    if refusal is not None:
        return refusal
    if _asks(text, tokens) or _UNCLEAR_NUMBER_RE.search(folded):
        return None
    # Again on the taken-apart compounds: "Garagenrollladen" is one token above.
    tokens = split_compounds(tokens, snapshot)
    refusal = _refusal(tokens)
    if refusal is not None:
        return refusal
    for matcher in _MATCHERS:
        result = matcher(tokens, folded, snapshot)
        if result is not None:
            return result
    return None
