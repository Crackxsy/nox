"""Without a model something is switched only when the sentence is understood completely and
means one thing: names exactly, every word accounted for, every number used as it was meant."""

from __future__ import annotations

import pytest

from nox.home.intent import IntentMatch, IntentSnapshot, KnownEntity, resolve_intent

HOUSE = IntentSnapshot(
    entities=(
        KnownEntity("light.s1", "Deckenlampe", "Schlafzimmer 1"),
        KnownEntity("light.kueche", "Küchenlicht", "Küche"),
        KnownEntity("light.wz", "Stehlampe 1", "Wohnzimmer"),
        KnownEntity("climate.bad", "Heizung Bad", "Bad"),
        KnownEntity("media_player.wz", "Fernseher", "Wohnzimmer"),
        KnownEntity("cover.wz", "Rollo", "Wohnzimmer", attributes={"device_class": "blind"}),
    ),
    areas=("Schlafzimmer 1", "Küche", "Wohnzimmer", "Bad"),
)


@pytest.mark.parametrize(
    "text",
    [
        "Mach das Licht nicht an",
        "Licht ist an",
        "Licht in Schlafzimmer 2 aus",
        "Mach die Heizung um 5 Grad wärmer",
        "Vielleicht das Küchenlicht aus",
    ],
)
def test_the_sentences_of_the_review_switch_nothing(text: str) -> None:
    assert resolve_intent(text, HOUSE) is None


@pytest.mark.parametrize(
    "text",
    [
        # a name that is only nearly right
        "Licht in Schlafzimmer 2 aus",
        "Stehlampe 2 an",
        "Licht im Wohnzimer aus",
        "Licht in der Küchen aus",
        "Stehlampen 1 an",
        "Licht in Schlafzimmer aus",
        # a word nobody can explain, or one that puts it off
        "Licht in der Küche nie aus",
        "Kein Licht in der Küche an",
        "Maybe turn off the light in the Küche",
        "Mach gleich das Küchenlicht aus",
        "Das Küchenlicht vielleicht an",
        "Lass das Licht in der Küche an",
        "Küchenlicht aus heute Abend",
    ],
)
def test_nearly_is_not_understood(text: str) -> None:
    assert resolve_intent(text, HOUSE) is None


@pytest.mark.parametrize(
    "text",
    [
        "Mach die Heizung im Bad um 5 Grad wärmer",
        "Mach die Heizung im Bad 5 Grad wärmer",
        "Mach die Heizung im Bad auf 5 Grad wärmer",
        "Stell die Heizung im Bad um 20 Grad",
        "Turn the heating in the Bad up 5 degrees",
        "Stell die Heizung im Bad +5 Grad",
        "Stell die Heizung im Bad von 18 auf 21 Grad",
        "Stell die Heizung im Bad auf 21 22 Grad",
        "Dimm das Licht in der Küche um 30 Prozent",
        "Mach das Licht in der Küche 30 Prozent heller",
        "Mach das Licht in der Küche auf 30 Prozent an",
        "Mach den Fernseher um 10 Prozent leiser",
        "Mach den Fernseher auf 30 Prozent lauter",
        "Fernseher Pause 5",
        "Rollo im Wohnzimmer um 20 Prozent runter",
        "Rollo im Wohnzimmer 30 Prozent zu",
        "Rollo im Wohnzimmer auf 30 Prozent runter",
        "Rollo im Wohnzimmer auf halb",
        "Rollo im Wohnzimmer auf 50",
    ],
)
def test_a_number_that_is_not_plainly_a_target_is_left_to_the_model(text: str) -> None:
    assert resolve_intent(text, HOUSE) is None


@pytest.mark.parametrize(
    ("text", "tool", "arguments"),
    [
        (
            "Licht in Schlafzimmer 1 aus",
            "home.light",
            {"entity_ids": ["light.s1"], "on": False},
        ),
        ("Stehlampe 1 an", "home.light", {"entity_ids": ["light.wz"], "on": True}),
        ("Licht in der Kueche aus", "home.light", {"entity_ids": ["light.kueche"], "on": False}),
        (
            "Stell die Heizung im Bad auf 21,5 Grad",
            "home.climate",
            {"entity_ids": ["climate.bad"], "temperature_c": 21.5},
        ),
        (
            "Fahr das Rollo im Wohnzimmer auf 40 Prozent",
            "home.cover",
            {"entity_ids": ["cover.wz"], "action": "set_position", "position_pct": 40},
        ),
        (
            "Mach das Rollo im Wohnzimmer auf 40%",
            "home.cover",
            {"entity_ids": ["cover.wz"], "action": "set_position", "position_pct": 40},
        ),
        (
            "Rollo im Wohnzimmer auf",
            "home.cover",
            {"entity_ids": ["cover.wz"], "action": "open"},
        ),
        (
            "Mach den Fernseher auf 30 Prozent",
            "home.media",
            {"entity_ids": ["media_player.wz"], "action": "volume_set", "volume_pct": 30},
        ),
    ],
)
def test_what_is_said_completely_is_still_done(
    text: str, tool: str, arguments: dict[str, object]
) -> None:
    result = resolve_intent(text, HOUSE)
    assert isinstance(result, IntentMatch), f"{text!r} did not match: {result!r}"
    assert (result.tool, result.arguments) == (tool, arguments)
