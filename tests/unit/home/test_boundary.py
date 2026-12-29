"""The hard boundary: what Nox is never allowed to see or touch in a home.

Every assertion here is a negative one, because that is what the rule is. A language model must not
be able to unlock a door, and "the permission engine would ask first" is not the same guarantee -
these entities have no tool, no listing entry and no code path at all.
"""

from __future__ import annotations

import pytest

from nox.home import boundary, lexicon
from nox.home.boundary import (
    CONTROLLABLE_DOMAINS,
    DOMAIN_TOOLS,
    FORBIDDEN_COVER_DEVICE_CLASSES,
    FORBIDDEN_DOMAINS,
    ForbiddenEntityError,
    domain_of,
    forbidden_reason,
    is_entrance_word,
    is_exposed,
    require_allowed,
)


@pytest.mark.parametrize(
    "entity_id",
    ["lock.front_door", "alarm_control_panel.house", "valve.main_water"],
)
def test_a_building_securing_domain_is_never_exposed(entity_id: str) -> None:
    assert forbidden_reason(entity_id) is not None
    assert is_exposed(entity_id) is False
    with pytest.raises(ForbiddenEntityError):
        require_allowed(entity_id)


@pytest.mark.parametrize("device_class", sorted(FORBIDDEN_COVER_DEVICE_CLASSES))
def test_a_cover_that_is_an_entrance_is_treated_like_a_lock(device_class: str) -> None:
    """`cover` carries blinds and garage doors; only the blinds are Nox's business."""
    attributes = {"device_class": device_class}
    assert is_exposed("cover.front", attributes) is False
    with pytest.raises(ForbiddenEntityError):
        require_allowed("cover.front", expected_domain="cover", attributes=attributes)


def test_a_blind_is_a_cover_nox_may_control() -> None:
    attributes = {"device_class": "blind"}
    assert is_exposed("cover.living_room", attributes) is True
    assert require_allowed("cover.living_room", expected_domain="cover", attributes=attributes) == (
        "cover"
    )


def test_a_cover_without_a_device_class_is_treated_as_a_blind() -> None:
    """Home Assistant leaves `device_class` unset for most blinds; refusing them all would make
    the feature useless, and an entrance almost always declares itself."""
    assert is_exposed("cover.bedroom", {}) is True


def test_people_are_not_devices() -> None:
    assert is_exposed("person.someone") is False
    assert is_exposed("device_tracker.a_phone") is False


def test_every_controllable_domain_has_exactly_one_tool() -> None:
    assert set(DOMAIN_TOOLS) == CONTROLLABLE_DOMAINS
    assert len(set(DOMAIN_TOOLS.values())) == len(DOMAIN_TOOLS)
    for domain in FORBIDDEN_DOMAINS:
        assert domain not in DOMAIN_TOOLS


def test_a_domain_nobody_thought_about_is_invisible_rather_than_reachable() -> None:
    """The allow-list is what keeps a future Home Assistant domain from being silently usable."""
    assert is_exposed("water_heater.boiler") is False
    assert is_exposed("vacuum.robot") is False
    with pytest.raises(ValueError, match="cannot control"):
        require_allowed("vacuum.robot")


def test_the_wrong_tool_for_a_domain_names_the_right_one() -> None:
    with pytest.raises(ValueError, match="home.switch"):
        require_allowed("switch.kettle", expected_domain="light")


def test_a_malformed_entity_id_is_a_validation_error() -> None:
    assert domain_of("nonsense") == ""
    with pytest.raises(ValueError, match="entity id"):
        require_allowed("nonsense")


# ---- every element of every list, spelled out --------------------------------------------------
# Parametrizing over the constant itself would shrink with it: a mutant that drops "gate" from
# FORBIDDEN_COVER_DEVICE_CLASSES would also drop the test case. So the cases are literals.


@pytest.mark.parametrize("device_class", ["garage", "gate", "door"])
def test_each_entrance_device_class_is_forbidden(device_class: str) -> None:
    attributes = {"device_class": device_class}
    assert forbidden_reason("cover.entrance", attributes) is not None
    assert is_exposed("cover.entrance", attributes) is False
    with pytest.raises(ForbiddenEntityError):
        require_allowed("cover.entrance", expected_domain="cover", attributes=attributes)


@pytest.mark.parametrize("device_class", ["Garage", "GATE", " Door "])
def test_the_device_class_is_compared_case_and_space_insensitively(device_class: str) -> None:
    attributes = {"device_class": device_class}
    assert is_exposed("cover.entrance", attributes) is False
    with pytest.raises(ForbiddenEntityError):
        require_allowed("cover.entrance", expected_domain="cover", attributes=attributes)


@pytest.mark.parametrize("domain", ["lock", "alarm_control_panel", "valve"])
def test_each_building_securing_domain_is_forbidden(domain: str) -> None:
    assert "secures the building" in (forbidden_reason(f"{domain}.x") or "")
    with pytest.raises(ForbiddenEntityError):
        require_allowed(f"{domain}.x")


@pytest.mark.parametrize("domain", ["person", "device_tracker"])
def test_each_private_domain_is_refused_as_private_not_merely_unknown(domain: str) -> None:
    # Not being listed is not enough: neither domain has a tool, so is_exposed() would say False
    # anyway. The boundary must name it - and refuse it with ForbiddenEntityError.
    assert "describes people" in (forbidden_reason(f"{domain}.x") or "")
    with pytest.raises(ForbiddenEntityError):
        require_allowed(f"{domain}.x")


def test_the_lists_are_exactly_what_the_privacy_document_promises() -> None:
    from nox.home.boundary import PRIVATE_DOMAINS

    assert frozenset({"lock", "alarm_control_panel", "valve"}) == FORBIDDEN_DOMAINS
    assert frozenset({"garage", "gate", "door"}) == FORBIDDEN_COVER_DEVICE_CLASSES
    assert frozenset({"person", "device_tracker"}) == PRIVATE_DOMAINS


@pytest.mark.parametrize(
    "name", ["Rolltor", "Einfahrtstor", "Tiefgaragenrollladen", "Haustuer", "Haustür", "Side Gate"]
)
def test_a_cover_without_a_device_class_and_an_entrance_name_is_forbidden(name: str) -> None:
    assert forbidden_reason("cover.x", {"friendly_name": name}) is not None
    assert is_exposed("cover.x", {"friendly_name": name}) is False


def test_the_entity_id_alone_can_name_the_entrance() -> None:
    assert forbidden_reason("cover.garagentor") is not None


@pytest.mark.parametrize(
    "attributes",
    [
        {"friendly_name": "Rollladen Büro"},
        {"friendly_name": "Ventilator Klappe"},
        {"friendly_name": "Rollo Terrassentür", "device_class": "blind"},
    ],
)
def test_a_blind_stays_a_blind(attributes: dict[str, str]) -> None:
    assert forbidden_reason("cover.x", attributes) is None


ENTRANCE_NAMES = [
    "Ventilschalter",
    "Alarmschalter",
    "Alarmanlagenschalter",
    "Alarmanlagen Relais",
    "Schlossschalter",
    "Schlosssteuerung",
    "Vorhängeschloss",
    "Torsteuerung",
    "Türsteuerung",
    "Tor1",
    "Rolltor2",
    "Haustüre",
    "Haustuere",
    "Toraktor",
    "Türaktor",
    "Garagenaktor",
    "Toröffner",
]


@pytest.mark.parametrize("domain", ["cover", "switch"])
@pytest.mark.parametrize("name", ENTRANCE_NAMES)
def test_an_entrance_is_forbidden_by_its_name(domain: str, name: str) -> None:
    assert forbidden_reason(f"{domain}.x", {"friendly_name": name}) is not None
    with pytest.raises(ForbiddenEntityError):
        require_allowed(f"{domain}.x", attributes={"friendly_name": name})


@pytest.mark.parametrize("entity_id", ["cover.gate1", "switch.tor_2", "switch.haustuer_relais"])
def test_an_entrance_is_forbidden_by_its_id(entity_id: str) -> None:
    assert forbidden_reason(entity_id) is not None


@pytest.mark.parametrize(
    "name",
    [
        "Kaffeemaschine",
        "Ventilator",
        "Monitore",
        "Motor",
        "Lichtaktor",
        "Temperaturen",
        "Temperature",
        "Outdoor Steckdose",
    ],
)
def test_a_harmless_socket_stays_reachable(name: str) -> None:
    assert forbidden_reason("switch.x", {"friendly_name": name}) is None


@pytest.mark.parametrize(
    "name", ["Gasventil", "Doorlock", "Hausalarm", "Maindoor", "Absperrhahn", "Torlicht"]
)
def test_a_part_of_a_word_is_enough(name: str) -> None:
    assert forbidden_reason("switch.x", {"friendly_name": name}) is not None


@pytest.mark.parametrize("word", sorted(lexicon.REFUSAL_WORDS))
def test_every_refused_word_stays_locked_inflected_and_inside_a_compound(word: str) -> None:
    for form in (word, f"{word}e", f"{word}s", f"{word}en", f"Keller{word}", f"{word}relais"):
        assert forbidden_reason("switch.x", {"friendly_name": form}) is not None, form


def test_any_name_or_the_room_is_enough() -> None:
    attributes = {"friendly_name": "Relais"}
    assert forbidden_reason("switch.x", attributes) is None
    assert forbidden_reason("switch.x", attributes, names=("Garage",)) is not None
    with pytest.raises(ForbiddenEntityError):
        require_allowed("switch.x", attributes=attributes, names=("Hoftor",))


def test_every_table_entry_is_spelled_the_way_the_input_is() -> None:
    """An entry spelled differently ("steuerung") would never match anything."""
    for table in (
        boundary._ENTRANCE_PARTS,
        boundary._HARMLESS_WORDS,
        boundary._LIGHT_TAILS,
        boundary._REFUSED,
    ):
        for entry in table:
            assert boundary._words(entry) == [entry]


def test_no_word_of_an_ordinary_command_reads_as_an_entrance() -> None:
    words = set(lexicon.DOMAIN_HINTS)
    for name in lexicon.__all__:
        table = getattr(lexicon, name)
        if name != "REFUSAL_WORDS" and isinstance(table, frozenset):
            words |= {word for word in table if isinstance(word, str)}
    assert not sorted(word for word in words if is_entrance_word(word))
