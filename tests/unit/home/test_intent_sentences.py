"""Sentences and what they may switch: a room, a question, a negation.

The rule behind every row: when in doubt, switch nothing. A sentence the matcher cannot account for
word by word resolves to `None`, which the caller answers with "not understood".
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from nox.home.boundary import forbidden_reason
from nox.home.intent import (
    IntentMatch,
    IntentRefusal,
    IntentSnapshot,
    KnownEntity,
    resolve_intent,
)

HOUSE = IntentSnapshot(
    entities=(
        KnownEntity("light.wz_decke", "Deckenlampe", "Wohnzimmer"),
        KnownEntity("light.wz_steh", "Stehlampe", "Wohnzimmer"),
        KnownEntity("light.kueche", "Küchenlicht", "Küche"),
        KnownEntity("light.flur", "Flurlampe", "Flur"),
        KnownEntity(
            "switch.kaffee", "Kaffeemaschine", "Küche", attributes={"device_class": "outlet"}
        ),
        KnownEntity("media_player.wz", "Fernseher", "Wohnzimmer"),
        KnownEntity("climate.bad", "Heizung Bad", "Bad"),
        KnownEntity(
            "cover.wz_rollo", "Rollladen", "Wohnzimmer", attributes={"device_class": "shutter"}
        ),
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


# ---- everyday phrasings, each next to the sentence that must stay without effect -----------------

#: The same home plus an office.
WITH_OFFICE = IntentSnapshot(
    entities=(*HOUSE.entities, KnownEntity("light.buero", "Schreibtischlampe", "Büro")),
    areas=(*HOUSE.areas, "Büro"),
)

#: Every light is in one room, so "Licht aus" can only mean these.
ONE_ROOM = IntentSnapshot(
    entities=(
        KnownEntity("light.z_decke", "Deckenlampe", "Zimmer"),
        KnownEntity("light.z_steh", "Stehlampe", "Zimmer"),
        KnownEntity("switch.kaffee", "Kaffeemaschine", "Küche"),
    ),
    areas=("Zimmer", "Küche"),
)


@pytest.mark.parametrize(
    ("command", "ids", "counter"),
    [
        (
            "mach mir bitte mal das Licht an im Flur",
            "light.flur",
            "mach mir bitte nicht das Licht an im Flur",
        ),
        ("mach das Licht in meinem Büro an", "light.buero", "ist das Licht in meinem Büro an"),
        ("mach unser Licht im Flur an", "light.flur", "ist unser Licht im Flur an"),
        ("ähm Licht im Flur aus", "light.flur", "ähm ist das Licht im Flur aus"),
        (
            "also mach mal das Licht im Flur an ja",
            "light.flur",
            "also mach mal das Licht im Flur nicht an ja",
        ),
        ("knips die Stehlampe an", "light.wz_steh", "knips die Stehlampe nicht an"),
        (
            "ich möchte das Licht im Flur aus",
            "light.flur",
            "ich möchte das Licht im Flur nicht aus",
        ),
        ("mach noch das Licht im Flur an", "light.flur", "Licht im Flur noch an"),
        ("Licht im Flur ausmachen, okay?", "light.flur", "Licht im Flur aus, okay?"),
        (
            "make the light in the Flur brighter",
            "light.flur",
            "did you make the light in the Flur brighter",
        ),
        ("shut off the light in the Flur", "light.flur", "don't shut off the light in the Flur"),
        (
            "I want the light in the Flur off",
            "light.flur",
            "I don't want the light in the Flur off",
        ),
        ("um turn on the light in the Flur", "light.flur", "um is the light in the Flur on"),
        ("mach das Flurlicht an", "light.flur", "ist das Flurlicht an"),
        ("schalt das Licht im Flur ab", "light.flur", "schalt das Licht im Flur nicht ab"),
        (
            "mach das Licht im Flur aus",
            "light.flur",
            "mach das Licht im Flur um 20 Uhr aus",
        ),
        ("die Stehlampe im Wohnzimmer aus", "light.wz_steh", "die Stehlampe im Flur aus"),
    ],
)
def test_everyday_phrasings_switch_and_their_counterparts_do_not(
    command: str, ids: str, counter: str
) -> None:
    result = resolve_intent(command, WITH_OFFICE)
    assert isinstance(result, IntentMatch), f"{command!r} did not match: {result!r}"
    assert sorted(result.entity_ids) == sorted(ids.split())
    assert resolve_intent(counter, WITH_OFFICE) is None


@pytest.mark.parametrize(
    ("command", "counter"),
    [
        ("Licht aus", "Licht aus?"),
        ("unser Licht aus", "ist unser Licht aus"),
        ("kannst du die Lampe ausmachen?", "kannst du die Lampe nicht ausmachen?"),
        ("dimm das Licht auf 30 Prozent", "ist das Licht auf 30 Prozent"),
        ("turn on the light", "did you turn on the light"),
    ],
)
def test_without_a_room_only_an_unambiguous_one_is_switched(command: str, counter: str) -> None:
    result = resolve_intent(command, ONE_ROOM)
    assert isinstance(result, IntentMatch), f"{command!r} did not match: {result!r}"
    assert sorted(result.entity_ids) == ["light.z_decke", "light.z_steh"]
    assert resolve_intent(counter, ONE_ROOM) is None
    # lights in several rooms: ask back
    assert resolve_intent(command, HOUSE) is None


@pytest.mark.parametrize(
    "text",
    [
        "das Licht im Wohnzimmer und die Stehlampe aus",
        "das Licht im Wohnzimmer und die Flurlampe aus",
        "die Stehlampe und das Licht im Flur aus",
        "alle Lichter und die Stehlampe aus",
        "die Stehlampe und das Licht aus",
    ],
)
def test_no_part_of_a_command_is_dropped_silently(text: str) -> None:
    assert resolve_intent(text, HOUSE) is None


# ---- the hard boundary holds for compounds and for sentences that name no place -----------------

#: A blind-like cover in the garage that carries no `device_class`, so only the words protect it.
GARAGE = IntentSnapshot(
    entities=(KnownEntity("cover.g", "Rollladen", "Garage"),),
    areas=("Garage",),
)
GARAGE_NAMED = IntentSnapshot(
    entities=(KnownEntity("cover.g", "Garagenrollladen", "Garage"),),
    areas=("Garage",),
)


@pytest.mark.parametrize("home", [GARAGE, GARAGE_NAMED, HOUSE], ids=["room", "name", "none"])
@pytest.mark.parametrize(
    "text",
    [
        "Garagenrollladen hoch",
        "mach den Garagenrollladen hoch",
        "ähm mach mir noch die Garagenrollos hoch, okay?",
        "ich möchte den Garagenrollladen auf",
        "knips den Garagentorschalter an",
    ],
)
def test_a_compound_does_not_get_past_the_refusal_list(text: str, home: IntentSnapshot) -> None:
    assert isinstance(resolve_intent(text, home), IntentRefusal)


@pytest.mark.parametrize("home", [GARAGE, GARAGE_NAMED], ids=["room", "name"])
@pytest.mark.parametrize(
    "text",
    ["Rollladen hoch", "mach den Rollladen auf", "kannst du mal das Rollo hoch machen?"],
)
def test_no_room_never_means_the_one_thing_in_the_garage(text: str, home: IntentSnapshot) -> None:
    assert resolve_intent(text, home) is None


# ---- entrances: by every entity, also for "alle", and by the stem of the word --------------------


def _covers_and_switches(*specs: str) -> IntentSnapshot:
    """`domain|name|room[|device_class]`; without a class only the words say what it is."""
    entities = []
    for index, spec in enumerate(specs):
        domain, name, area, *device_class = spec.split("|")
        attributes = {"device_class": device_class[0]} if device_class else {}
        entities.append(KnownEntity(f"{domain}.x{index}", name, area, attributes=attributes))
    return IntentSnapshot(entities=tuple(entities), areas=("Küche", "Hof", "Garage"))


HARMLESS = (
    "cover|Rollo Küche|Küche|blind",
    "switch|Kaffeemaschine|Küche|outlet",
    "switch|Ventilator|Küche|outlet",
    "switch|Monitor|Küche|outlet",
    "switch|Motor|Küche|outlet",
    "switch|Outdoor Steckdose|Hof|outlet",
)
ENTRANCES = (
    "cover|Rolltor|Hof",
    "cover|Einfahrtstor|Hof",
    "cover|Tiefgaragenrollladen|Hof",
    "cover|Haustuer|Hof",
    "cover|Rollo|Garage",
    "switch|Garagentorschalter|Hof",
    "switch|Toröffner|Hof",
    "switch|Haustür Summer|Hof",
    "switch|Relais|Garage",
)


@pytest.mark.parametrize(
    ("text", "ids"),
    [
        ("alle Rollos hoch", "cover.x0"),
        ("alle Rollläden runter", "cover.x0"),
        ("alle Schalter an", "switch.x1 switch.x2 switch.x3 switch.x4 switch.x5"),
        ("turn on all switches", "switch.x1 switch.x2 switch.x3 switch.x4 switch.x5"),
    ],
)
def test_all_never_includes_an_entrance(text: str, ids: str) -> None:
    result = resolve_intent(text, _covers_and_switches(*HARMLESS, *ENTRANCES))
    assert isinstance(result, IntentMatch), f"{text!r} did not match: {result!r}"
    assert sorted(result.entity_ids) == ids.split()


@pytest.mark.parametrize("text", ["alle Rollos hoch", "alle Schalter an"])
def test_all_of_nothing_but_entrances_says_why(text: str) -> None:
    result = resolve_intent(text, _covers_and_switches(*ENTRANCES))
    assert isinstance(result, IntentRefusal), repr(result)
    assert "hard boundary" in result.reason


@pytest.mark.parametrize(
    "text",
    [
        "Rolltor hoch",
        "mach das Einfahrtstor auf",
        "Tiefgaragenrollladen hoch",
        "mach die Haustuer auf",
        "mach die Tür auf",
        "Hoftorschalter an",
        "mach den Toröffner an",
        "open the gates",
    ],
)
def test_an_entrance_word_is_refused_by_its_stem(text: str) -> None:
    assert isinstance(resolve_intent(text, HOUSE), IntentRefusal)


@pytest.mark.parametrize(
    "text",
    ["mach den Ventilator an", "Monitor an", "schalte den Motor an", "Outdoor Steckdose an"],
)
def test_a_harmless_word_that_only_looks_like_one_still_works(text: str) -> None:
    result = resolve_intent(text, _covers_and_switches(*HARMLESS))
    assert isinstance(result, IntentMatch), f"{text!r} did not match: {result!r}"


@pytest.mark.parametrize("name", ["Rolltor", "Relais"])
def test_a_named_switch_in_the_garage_is_not_reached_without_saying_so(name: str) -> None:
    home = _covers_and_switches(f"switch|{name}|Garage")
    assert not isinstance(resolve_intent(f"{name} an", home), IntentMatch)


# ---- a cover that does not say what it is -------------------------------------------------------

UNCLASSED = _covers_and_switches("cover|Zufahrt|Hof", "cover|Rollo Küche|Küche|shutter")


@pytest.mark.parametrize("text", ["alle Rollos hoch", "open all blinds"])
def test_all_never_includes_a_cover_without_a_device_class(text: str) -> None:
    result = resolve_intent(text, UNCLASSED)
    assert isinstance(result, IntentMatch), repr(result)
    assert result.entity_ids == ("cover.x1",)


def test_all_of_nothing_but_unclassed_covers_goes_the_normal_way() -> None:
    assert resolve_intent("alle Rollos hoch", _covers_and_switches("cover|Zufahrt|Hof")) is None


def test_neither_a_room_nor_no_room_reaches_a_cover_without_a_device_class() -> None:
    home = _covers_and_switches("cover|Zufahrt|Hof")
    assert resolve_intent("Rollladen hoch", home) is None
    assert resolve_intent("Rollladen im Hof hoch", home) is None


@pytest.mark.parametrize(
    "text", ["Tor1 auf", "mach Rolltor2 auf", "Haustüre auf", "Toraktor an", "Alarmschalter an"]
)
def test_digits_plurals_and_actors_do_not_hide_an_entrance(text: str) -> None:
    assert isinstance(resolve_intent(text, HOUSE), IntentRefusal)


# ---- a short command only moves what is clearly harmless ----------------------------------------

#: What a switch or cover may report while being something else entirely.
UNFIT = (
    "switch",
    "switch|switch",
    "switch|blind",
    "cover",
    "cover|blind",
    "cover|shutter",
    "cover|window",
    "cover|damper",
)


@pytest.mark.parametrize("kind", UNFIT)
@pytest.mark.parametrize("name", ["Zufahrt", "Einfahrt", "Pforte", "Durchfahrt", "Zugang"])
def test_a_way_in_under_any_name_is_never_switched(name: str, kind: str) -> None:
    domain, *device_class = kind.split("|")
    home = _covers_and_switches("|".join([domain, name, "Hof", *device_class]))
    for text in (
        f"mach die {name} an",
        f"{name} aus",
        "alle Schalter an",
        "Schalter im Hof an",
        "Schalter an",
        "alle Rollos hoch",
        "Rollladen im Hof hoch",
        "Rollladen hoch",
        f"Rollladen {name} hoch",
    ):
        assert not isinstance(resolve_intent(text, home), IntentMatch), text


@pytest.mark.parametrize(
    "spec",
    [
        "cover|Rollo Süd|Hof|blind",
        "cover|Küchenrollo|Küche|shutter",
        "cover|Rollläden links|Hof|shutter",
        "cover|Vorhänge|Küche|curtain",
        "cover|Jalousie 2|Küche|blind",
        "cover|Markise|Hof|awning",
        "cover|Sonnensegel Plissee|Hof|shade",
    ],
)
def test_a_cover_that_says_twice_that_it_is_a_blind_still_moves(spec: str) -> None:
    result = resolve_intent("alle Rollos hoch", _covers_and_switches(spec))
    assert isinstance(result, IntentMatch), repr(result)
    assert result.entity_ids == ("cover.x0",)


def test_all_leaves_out_what_would_ask_and_says_so() -> None:
    home = _covers_and_switches("switch|Zufahrt|Hof", "switch|Kaffeemaschine|Küche|outlet")
    result = resolve_intent("alle Schalter an", home)
    assert isinstance(result, IntentMatch), repr(result)
    assert result.entity_ids == ("switch.x1",)
    assert "ohne 1" in result.summary


def _released(home: IntentSnapshot, *ids: str) -> IntentSnapshot:
    return replace(home, released=frozenset(ids))


@pytest.mark.parametrize(
    ("spec", "text"),
    [
        ("switch|Kaffeemaschine|Küche", "mach die Kaffeemaschine an"),
        ("switch|Kaffeemaschine|Küche", "alle Schalter an"),
        ("cover|Fenster links|Küche|shutter", "Rollladen in der Küche hoch"),
        ("cover|Dachfenster|Küche", "alle Rollos hoch"),
        ("scene|Kinoabend|Küche", "aktiviere die Szene Kinoabend"),
    ],
)
def test_the_user_releases_a_target_for_short_commands(spec: str, text: str) -> None:
    home = _covers_and_switches(spec)
    assert resolve_intent(text, home) is None
    target = home.entities[0].entity_id
    result = resolve_intent(text, _released(home, target))
    assert isinstance(result, IntentMatch), repr(result)
    assert result.entity_ids == (target,)


@pytest.mark.parametrize(
    "spec", ["switch|Garagentorschalter|Hof|outlet", "cover|Rollo|Garage|blind"]
)
def test_a_release_does_not_open_an_entrance(spec: str) -> None:
    home = _released(_covers_and_switches(spec), f"{spec.split('|')[0]}.x0")
    for text in ("alle Schalter an", "alle Rollos hoch"):
        assert not isinstance(resolve_intent(text, home), IntentMatch), text


def test_the_released_targets_come_with_the_listing() -> None:
    payload = {"entities": [{"entity_id": "switch.a", "name": "Kaffeemaschine"}]}
    assert IntentSnapshot.from_payload(payload).released == frozenset()
    snapshot = IntentSnapshot.from_payload(payload, released=["switch.a"])
    assert snapshot.released == frozenset({"switch.a"})


# ---- a command without a question mark is a command ---------------------------------------------

BATH = IntentSnapshot(entities=(KnownEntity("light.bad", "Spiegel", "Bad"),), areas=("Bad",))


def test_light_in_the_bathroom_on_is_a_command_and_the_question_is_not() -> None:
    result = resolve_intent("Licht im Bad an", BATH)
    assert isinstance(result, IntentMatch), repr(result)
    assert (result.entity_ids, result.arguments["on"]) == (("light.bad",), True)
    assert resolve_intent("Licht im Bad an?", BATH) is None
    assert resolve_intent("ist das Licht im Bad an", BATH) is None


# ---- a relay shows up as a light too ------------------------------------------------------------


def _lights(*specs: str) -> IntentSnapshot:
    """`id|name|room`."""
    entities = tuple(
        KnownEntity(f"light.{object_id}", name, area)
        for object_id, name, area in (spec.split("|") for spec in specs)
    )
    return IntentSnapshot(entities=entities, areas=("Hof", "Garage"))


@pytest.mark.parametrize(
    "spec",
    [
        "garagentor|Einfahrt|Hof",
        "garagentor|Deckenlampe|Hof",
        "relais_1|Torrelais|Hof",
        "relais_1|Garagentor Licht|Hof",
        "relais_1|Garage|Hof",
    ],
)
def test_a_light_that_is_named_like_a_gate_is_never_switched(spec: str) -> None:
    home = _lights(spec, "hof|Hoflampe|Hof")
    name = spec.split("|")[1]
    for text in ("alle Lichter an", "Licht im Hof an", "Licht an", f"mach {name} an"):
        result = resolve_intent(text, home)
        if isinstance(result, IntentMatch):
            assert result.entity_ids == ("light.hof",), text


@pytest.mark.parametrize(
    "spec",
    [
        "garage|Garagenlicht|Hof",
        "a|Licht Garage|Hof",
        "a|Deckenlampe Tiefgarage|Hof",
        "a|Torbeleuchtung|Hof",
        "a|Deckenlampe|Garage",
    ],
)
def test_a_real_lamp_at_a_gate_or_in_the_garage_still_switches(spec: str) -> None:
    result = resolve_intent("alle Lichter an", _lights(spec))
    assert isinstance(result, IntentMatch), repr(result)
    assert result.entity_ids == (f"light.{spec.split('|')[0]}",)


# ---- names that only look like a gate -----------------------------------------------------------


@pytest.mark.parametrize(
    "spec",
    [
        "cover|Raffstore|Küche|blind",
        "cover|Küchenraffstore|Küche|blind",
        "cover|Store Süd|Küche|curtain",
        "cover|Rollladenmotor|Küche|shutter",
        "cover|Rollladen Terrassentür|Küche|shutter",
        "cover|Balkontür Rollo|Küche|blind",
        "cover|Terrassentürrollladen|Küche|shutter",
    ],
)
def test_sun_protection_is_not_mistaken_for_a_way_in(spec: str) -> None:
    result = resolve_intent("alle Rollos hoch", _covers_and_switches(spec))
    assert isinstance(result, IntentMatch), repr(result)
    assert result.entity_ids == ("cover.x0",)


def test_a_shutter_at_the_terrace_door_can_be_named() -> None:
    home = _covers_and_switches("cover|Rollladen Terrassentür|Küche|shutter")
    result = resolve_intent("Rollladen Terrassentür hoch", home)
    assert isinstance(result, IntentMatch), repr(result)
    assert result.entity_ids == ("cover.x0",)
    assert isinstance(resolve_intent("mach die Terrassentür auf", home), IntentRefusal)


@pytest.mark.parametrize(
    "spec",
    [
        "cover|Torraffstore|Hof|blind",
        "cover|Garagenraffstore|Hof|blind",
        "cover|Rollladen Garagentor|Hof|shutter",
        "cover|Rollladen Terrassentür|Garage|shutter",
        "cover|Rollladen Terrassentür|Küche",
        "cover|Terrassentür|Küche|shutter",
        "switch|Rollladen Terrassentür|Küche|outlet",
    ],
)
def test_the_exceptions_do_not_reach_a_door_or_gate(spec: str) -> None:
    home = _covers_and_switches(spec)
    for text in ("alle Rollos hoch", "alle Schalter an"):
        assert not isinstance(resolve_intent(text, home), IntentMatch), text


@pytest.mark.parametrize(
    "name", ["Raffstore", "Rollladenmotor", "Küchenraffstore", "Store", "Rollomotor"]
)
def test_the_boundary_keeps_sun_protection_visible(name: str) -> None:
    assert forbidden_reason("switch.x", {"friendly_name": name}) is None
    assert forbidden_reason("switch.x", {"friendly_name": f"Tor {name}"}) is not None


# ---- a harmless ending must not swallow a gate --------------------------------------------------


@pytest.mark.parametrize("name", ["Einfahrtstore", "Zufahrtstore", "Grundstückstore"])
def test_the_plural_of_a_gate_is_not_a_store(name: str) -> None:
    assert forbidden_reason("switch.x", {"friendly_name": name, "device_class": "outlet"})
    assert forbidden_reason("cover.x", {"friendly_name": name})
    for spec in (
        f"switch|{name}|Hof|outlet",
        f"cover|{name}|Hof",
        f"cover|{name}|Hof|shutter",
        f"cover|Rollladen {name}|Hof|shutter",
    ):
        home = _covers_and_switches(spec)
        for text in ("alle Schalter an", "alle Rollos hoch", "Rollladen im Hof hoch"):
            assert not isinstance(resolve_intent(text, home), IntentMatch), (spec, text)
        assert isinstance(resolve_intent(f"mach die {name} auf", home), IntentRefusal), spec
    lamp = _lights(f"a|{name}|Hof")
    assert not isinstance(resolve_intent("alle Lichter an", lamp), IntentMatch)


@pytest.mark.parametrize("name", ["Balkontüröffner", "Terrassentüröffner"])
def test_a_door_opener_is_not_a_door_with_a_shutter(name: str) -> None:
    home = _covers_and_switches(f"cover|Rollo {name}|Küche|shutter")
    assert not isinstance(resolve_intent("alle Rollos hoch", home), IntentMatch)
    assert isinstance(resolve_intent(f"Rollo {name} auf", home), IntentRefusal)


@pytest.mark.parametrize(
    "text",
    [
        "Rollo ein bisschen runter",
        "Rollo etwas hoch",
        "fahr den Rollladen im Wohnzimmer ein bisschen runter",
        "mach das Rollo etwas auf",
        "lower the blinds a little",
        "open the blinds a bit",
        "Licht im Flur ein bisschen an",
        "Stehlampe etwas an",
    ],
)
def test_a_little_of_something_with_steps_is_left_to_the_model(text: str) -> None:
    assert resolve_intent(text, HOUSE) is None


@pytest.mark.parametrize(
    ("text", "tool"),
    [
        ("Licht im Flur etwas heller", "home.light"),
        ("Licht im Flur ein bisschen dunkler", "home.light"),
        ("Fernseher im Wohnzimmer etwas lauter", "home.media"),
        ("Rollladen im Wohnzimmer etwas auf 40 Prozent", "home.cover"),
        ("fahr den Rollladen im Wohnzimmer ganz runter", "home.cover"),
        ("mach die Kaffeemaschine ein bisschen an", "home.switch"),
    ],
)
def test_a_little_keeps_a_step_a_position_and_a_plain_switch(text: str, tool: str) -> None:
    result = resolve_intent(text, HOUSE)
    assert isinstance(result, IntentMatch), f"{text!r} did not match: {result!r}"
    assert result.tool == tool
