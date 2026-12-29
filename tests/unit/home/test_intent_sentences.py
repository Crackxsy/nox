"""Sentences and what they may switch: a room, a question, a negation.

The rule behind every row: when in doubt, switch nothing. A sentence the matcher cannot account for
word by word resolves to `None`, which the caller answers with "not understood".
"""

from __future__ import annotations

import pytest

from nox.home.intent import IntentMatch, IntentSnapshot, KnownEntity, resolve_intent

HOUSE = IntentSnapshot(
    entities=(
        KnownEntity("light.wz_decke", "Deckenlampe", "Wohnzimmer"),
        KnownEntity("light.wz_steh", "Stehlampe", "Wohnzimmer"),
        KnownEntity("light.kueche", "Küchenlicht", "Küche"),
        KnownEntity("light.flur", "Flurlampe", "Flur"),
        KnownEntity("switch.kaffee", "Kaffeemaschine", "Küche"),
        KnownEntity("media_player.wz", "Fernseher", "Wohnzimmer"),
        KnownEntity("climate.bad", "Heizung Bad", "Bad"),
        KnownEntity("cover.wz_rollo", "Rollladen", "Wohnzimmer"),
        KnownEntity("scene.kino", "Kinoabend", "Wohnzimmer"),
        KnownEntity("script.gute_nacht", "Gute Nacht Routine"),
    ),
    areas=("Wohnzimmer", "Küche", "Flur", "Bad"),
)

WZ = "light.wz_decke light.wz_steh"
ALL_LIGHTS = f"{WZ} light.kueche light.flur"


@pytest.mark.parametrize(
    ("text", "ids", "on"),
    [
        # a room wins over "all"
        ("Alle Lichter im Wohnzimmer aus", WZ, False),
        ("mach alle lampen in der küche aus", "light.kueche", False),
        ("alles Licht im Flur an", "light.flur", True),
        ("turn off all lights in the Wohnzimmer", WZ, False),
        ("alle Lichter im Wohnzimmer und in der Küche aus", f"{WZ} light.kueche", False),
        # "all" still means all
        ("alle Lichter aus", ALL_LIGHTS, False),
        ("mach überall das Licht aus", ALL_LIGHTS, False),
        ("alle Lichter im ganzen Haus aus", ALL_LIGHTS, False),
        ("turn off all the lights", ALL_LIGHTS, False),
        ("switch off all lights", ALL_LIGHTS, False),
        # exceptions
        ("alle Lichter außer in der Küche aus", f"{WZ} light.flur", False),
        ("alle Lichter aus außer im Flur und im Wohnzimmer", "light.kueche", False),
        (
            "turn off all lights except the Stehlampe",
            "light.wz_decke light.kueche light.flur",
            False,
        ),
        ("mach das Licht im Wohnzimmer außer der Stehlampe aus", "light.wz_decke", False),
        # "switch" is a verb here, not the kind of device
        ("switch off the light in the Küche", "light.kueche", False),
        # polite requests stay commands
        ("kannst du das Licht im Flur anmachen?", "light.flur", True),
        ("Könntest du bitte mal das Licht in der Küche ausschalten?", "light.kueche", False),
        ("machst du das Licht im Flur an?", "light.flur", True),
        ("Nox, würdest du die Stehlampe anmachen?", "light.wz_steh", True),
        ("can you turn on the light in the Flur?", "light.flur", True),
        ("could you please switch the lights in the Wohnzimmer off", WZ, False),
        # ordinary commands
        ("mach bitte das Licht im Wohnzimmer wieder an", WZ, True),
        ("mach's Licht im Flur aus", "light.flur", False),
        ("schalte die Stehlampe im Wohnzimmer an", "light.wz_steh", True),
        ("mach die Kaffeemaschine an", "switch.kaffee", True),
        ("dimm das Licht im Flur auf 30%", "light.flur", True),
        ("stell die Heizung im Bad auf 21,5 °C", "climate.bad", None),
        ("fahr den Rollladen im Wohnzimmer runter", "cover.wz_rollo", None),
        ("pausier den Fernseher im Wohnzimmer", "media_player.wz", None),
        ("starte die Gute Nacht Routine", "script.gute_nacht", None),
    ],
)
def test_a_command_switches_exactly_what_it_names(text: str, ids: str, on: bool | None) -> None:
    result = resolve_intent(text, HOUSE)
    assert isinstance(result, IntentMatch), f"{text!r} did not match: {result!r}"
    assert sorted(result.entity_ids) == sorted(ids.split())
    if on is not None:
        assert result.arguments["on"] is on


@pytest.mark.parametrize(
    "text",
    [
        "Ist das Licht im Bad an",
        "Ist das Licht in der Küche an?",
        "ist das Licht im Flur aus",
        "Sind alle Lichter aus",
        "Sind im Wohnzimmer noch Lampen an?",
        "Brennt in der Küche noch Licht an",
        "Läuft die Musik auf 50 Prozent im Wohnzimmer",
        "Ist die Heizung im Bad auf 21 Grad",
        "Ist der Rollladen im Wohnzimmer zu",
        "Warum ist das Licht im Flur an",
        "Wie mache ich das Licht im Flur an",
        "Welche Lampen in der Küche sind an",
        "Hast du das Licht in der Küche aus",
        "Habe ich die Kaffeemaschine an",
        "Kann ich das Licht im Flur ausmachen",
        "Kannst du mir sagen, ob das Licht im Flur an ist?",
        "Weißt du, ob alle Lichter aus sind",
        "Das Licht im Flur ist an",
        "Licht im Flur an?",
        "Licht in der Küche noch an?",
        "Stehlampe an?",
        "Licht in der Küche noch an",
        "is the light in the Flur on",
        "are all the lights off",
        "did you turn off the lights in the Küche",
        "do I have to turn off the lights",
        "will the lights in the Flur turn off",
        "can I turn on the light in the Flur",
        "can you tell me if the light in the Flur is on?",
        "the light in the Küche is on",
    ],
)
def test_a_question_or_a_statement_switches_nothing(text: str) -> None:
    assert resolve_intent(text, HOUSE) is None


@pytest.mark.parametrize(
    "text",
    [
        "mach das Licht im Wohnzimmer nicht aus",
        "nicht das Licht im Flur anmachen",
        "bitte keine Lampen in der Küche anschalten",
        "mach auf keinen Fall alle Lichter aus",
        "alle Lichter nie ausschalten",
        "don't turn off the lights in the Flur",
        "do not switch off all lights",
        "never turn off all the lights",
        "kannst du das Licht im Flur nicht anmachen?",
        "mach die Stehlampe nicht an",
        "starte die Gute Nacht Routine nicht",
    ],
)
def test_a_negation_switches_nothing(text: str) -> None:
    assert resolve_intent(text, HOUSE) is None


@pytest.mark.parametrize(
    "text",
    [
        # an unknown room never means the whole house, or some other room
        "alle Lichter im Arbeitszimmer aus",
        "mach alles Licht auf dem Dachboden aus",
        "turn off all lights in the living room",
        "all the lights downstairs off",
        "alle Lichter beim Fernseher aus",
        "mach das Licht im Arbeitszimmer aus",
        "mach die Stehlampe im Arbeitszimmer an",
        "mach die Deckenlampe im Bad an",
        "alle Lichter außer im Arbeitszimmer aus",
        "turn off all lights except the hallway",
        # which of the two readings was meant?
        "alle Lichter aus außer der Stehlampe im Wohnzimmer",
        "turn off all lights except the Stehlampe in the Wohnzimmer",
        "alle Lichter aus außer der Deckenlampe im Flur",
        # not now, or not only one thing
        "mach alle Lichter in zehn Minuten aus",
        "wenn ich gehe, mach alle Lichter aus",
        "turn off all lights at 10",
        "mach das Licht im Flur an und in der Küche aus",
    ],
)
def test_in_doubt_nothing_is_switched(text: str) -> None:
    assert resolve_intent(text, HOUSE) is None
