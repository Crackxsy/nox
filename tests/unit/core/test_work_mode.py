"""The mode "work": a way into the work profile, by voice as well as by click."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest

from nox.core.mode_intents import ModeGate, match_mode_intent
from nox.core.modes import ModeGuard, guard_for, profile_for, resume_profile
from nox.core.state import Mode
from nox.paths import PROFILES_DIR
from nox.security.model import SEALING_PROFILES
from nox.security.profiles import YamlProfileProvider


@pytest.mark.parametrize(
    "text",
    [
        "Arbeitsmodus",
        "Nox, Arbeitsmodus an",
        "Starte den Arbeitsmodus",
        "Wechsle in den Arbeitsmodus",
        "Schalte den Arbeits-Modus ein",
        "work mode",
        "Switch to work mode",
    ],
)
def test_these_start_the_work_mode(text: str) -> None:
    assert match_mode_intent(text) is Mode.WORK


@pytest.mark.parametrize(
    "text",
    [
        "Arbeitsmodus aus",
        "Beende den Arbeitsmodus",
        "Schalte den Arbeitsmodus aus",
        "Stop work mode",
        "Begleitermodus",
    ],
)
def test_these_leave_the_work_mode(text: str) -> None:
    assert match_mode_intent(text) is Mode.COMPANION


@pytest.mark.parametrize(
    "text",
    [
        "Was macht der Arbeitsmodus?",
        "Ich will keinen Arbeitsmodus",
        "Der Arbeitsmodus gefällt mir gut",
        "Ich habe heute viel Arbeit",
        "Lass uns arbeiten",
    ],
)
def test_talk_about_work_goes_to_the_model(text: str) -> None:
    assert match_mode_intent(text) is None


class _Core:
    def __init__(self, mode: str, *, profile: str = "") -> None:
        self.mode = mode
        #: The profile in force; by default the mode's own.
        self.profile = profile or ("work" if mode == "work" else "companion")
        self.switched: list[Mode] = []

    async def switch(self, mode: Mode) -> str:
        self.switched.append(mode)
        self.mode = mode.value
        self.profile = profile_for(mode)
        return self.profile

    def gate(self) -> ModeGate:
        return ModeGate(
            switch=self.switch,
            current_mode=lambda: self.mode,
            stream_plugins=list,
            sealed=lambda: self.profile in SEALING_PROFILES,
        )


async def test_the_work_mode_is_entered_and_left_by_voice() -> None:
    core = _Core("companion")
    gate = core.gate()
    reply = await gate.handle("Arbeitsmodus", "de")
    assert core.switched == [Mode.WORK]
    assert reply is not None and "Arbeitsmodus ist an" in reply
    reply = await gate.handle("Arbeitsmodus aus", "de")
    assert core.switched == [Mode.WORK, Mode.COMPANION]
    assert reply is not None and "Arbeitsmodus aus" in reply


@pytest.mark.parametrize(
    ("mode", "text"),
    [
        ("work", "Stream beenden"),  # must not reopen the cloud as a side effect
        ("stream", "Arbeitsmodus aus"),
        ("companion", "Arbeitsmodus aus"),
        ("coding", "Begleitermodus"),
    ],
)
async def test_an_end_phrase_leaves_only_its_own_mode(mode: str, text: str) -> None:
    core = _Core(mode)
    gate = core.gate()
    assert not gate.claims(text)
    assert await gate.handle(text, "de") is None
    assert core.switched == []


async def test_saying_it_twice_switches_once() -> None:
    core = _Core("work")
    reply = await core.gate().handle("Arbeitsmodus", "en")
    assert core.switched == []
    assert reply is not None and "already" in reply


def _shipped_guard() -> tuple[ModeGuard, YamlProfileProvider]:
    provider = YamlProfileProvider(PROFILES_DIR)
    security = SimpleNamespace(profiles=provider, gate=SimpleNamespace(is_required=lambda: True))
    config = SimpleNamespace(
        security=SimpleNamespace(
            profile="companion",
            egress_allowlist=["api.anthropic.com:443"],
            loopback_allowlist=["127.0.0.1:11434"],
        )
    )
    return guard_for(security, config), provider


@pytest.mark.parametrize("current", ["companion", "coding", "stream", "research"])
def test_closing_into_work_needs_no_pin_on_the_default_setup(current: str) -> None:
    guard, provider = _shipped_guard()
    engine = SimpleNamespace(active_profile=lambda: provider.get(current))
    assert profile_for(Mode.WORK) == "work"
    assert not guard.needs_pin(cast("Any", engine), "work")


class _Engine:
    def __init__(self, *, refused: tuple[str, ...] = ()) -> None:
        self.active = "companion"
        self.refused = refused

    def set_profile(self, profile_id: str, *, by: str) -> None:
        if profile_id in self.refused:
            raise KeyError(profile_id)
        self.active = profile_id

    def active_profile(self) -> Any:
        return SimpleNamespace(id=self.active)


@pytest.mark.parametrize(
    ("mode", "refused", "expected"),
    [
        ("work", (), "work"),
        ("work", ("work",), "offline"),  # fail closed
        ("coding", (), "companion"),  # a restored mode never widens anything by itself
        ("stream", (), "companion"),
        ("nonsense", (), "companion"),
    ],
)
def test_a_restored_work_mode_brings_its_profile_back(
    mode: str, refused: tuple[str, ...], expected: str
) -> None:
    engine = _Engine(refused=refused)
    resume_profile(engine, mode)
    assert engine.active == expected


@pytest.mark.parametrize(
    "text",
    [
        "Schalte den Arbeitsmodus ab",
        "Schalte den Arbeitsmodus ausschalten",
        "Arbeitsmodus ausschalten",
        "Arbeitsmodus abschalten",
        "Arbeitsmodus deaktivieren",
        "Deaktiviere den Arbeitsmodus",
        "Mach den Arbeitsmodus weg",
        "Arbeitsmodus bitte wieder aus",
        "Geh aus dem Arbeitsmodus",
        "Raus aus dem Arbeitsmodus",
        "Switch off work mode",
        "Turn off the work mode",
        "Disable work mode",
        "Get out of work mode",
    ],
)
def test_an_off_phrase_never_switches_work_on(text: str) -> None:
    assert match_mode_intent(text) is Mode.COMPANION


@pytest.mark.parametrize(
    "text", ["Mach den Arbeitsmodus ab jetzt an", "Schalte ab jetzt den Arbeitsmodus ein"]
)
def test_from_now_on_still_starts_the_work_mode(text: str) -> None:
    assert match_mode_intent(text) is Mode.WORK


@pytest.mark.parametrize(
    "text",
    ["Mach den Arbeitsmodus an und das Licht aus", "Arbeitsmodus an, Musik ab"],
)
def test_switching_something_else_off_does_not_leave_work(text: str) -> None:
    assert match_mode_intent(text) is not Mode.COMPANION


@pytest.mark.parametrize(
    "text",
    [
        "Arbeitsmodus an und das Licht ausschalten",
        "Arbeitsmodus ein und die Musik stoppen",
        "Arbeitsmodus und Stream beenden",
        "Arbeitsmodus Musik stoppen",
        "Arbeitsmodus an, Benachrichtigungen deaktivieren",
        "Beende die Musik im Arbeitsmodus",
        "Schalte im Arbeitsmodus das Licht aus",
        "Mach das Licht im Arbeitsmodus aus",
        "Schalte den Arbeitsmodus an und die Musik ab",
        "Stoppe den Timer, Arbeitsmodus bleibt",
        "Disable notifications in work mode",
        "Stop the music in work mode",
        "Switch off the lights in work mode",
        "Work mode on and lights off",
        "Stop the timer and keep work mode",
        "End the call, then work mode",
        "Arbeitsmodus statt normaler Modus",
        "Erkläre mir den normalen Modus",
        "I like normal mode",
        "Arbeitsmodus an und Begleitermodus aus",
        "Disable notifications in normal mode",
    ],
)
async def test_an_off_word_aimed_elsewhere_keeps_work_on(text: str) -> None:
    core = _Core("work")
    gate = core.gate()
    await gate.handle(text, "de")
    assert Mode.COMPANION not in core.switched and core.mode == "work"


@pytest.mark.parametrize(
    "text",
    [
        "Bitte beende jetzt den Arbeitsmodus",
        "Nox, den Arbeitsmodus bitte wieder ausschalten",
        "Mach den Arbeitsmodus jetzt mal aus",
        "Please turn the work mode off now",
        "Disable the work mode, please",
        "Hey Nox, Arbeitsmodus aus",
        "Normaler Modus",
        "Zurück zum normalen Modus",
        "Wechsle in den normalen Modus",
        "Switch back to normal mode",
        "Begleitermodus an",
    ],
)
async def test_a_plain_order_still_leaves_work(text: str) -> None:
    core = _Core("work")
    await core.gate().handle(text, "de")
    assert core.switched == [Mode.COMPANION]


#: Sentences the loose start patterns read as "stream", though they ask for no such thing.
_LOOSE_STREAM = [
    "Mach den Stream Bericht fertig",
    "Starte den Stream Download vom Bericht",
    "Lass uns den Stream Bericht ablegen",
    "Ich will das Protokoll live mitschreiben",
    "Die Daten im Streaming Modus lesen",
]


@pytest.mark.parametrize("text", _LOOSE_STREAM)
@pytest.mark.parametrize(
    ("mode", "profile"), [("work", "work"), ("companion", "offline"), ("work", "companion")]
)
async def test_while_sealed_talk_about_a_stream_switches_nothing(
    mode: str, profile: str, text: str
) -> None:
    core = _Core(mode, profile=profile)
    gate = core.gate()
    assert not gate.claims(text)
    assert await gate.handle(text, "de") is None
    assert core.switched == []


@pytest.mark.parametrize(
    "text",
    [
        "Lass uns streamen",
        "Nox, lass uns jetzt live gehen",
        "Lass uns den Stream starten",
        "Ich will streamen",
        "Wir gehen jetzt live",
        "Starte den Stream",
        "Mach den Stream an",
        "Stream Modus an",
        "Wechsle in den Stream-Modus",
        "Let's go live",
    ],
)
async def test_a_whole_order_still_starts_the_stream_from_work(text: str) -> None:
    core = _Core("work")
    gate = core.gate()
    assert gate.claims(text)
    assert await gate.handle(text, "de") is not None
    assert core.switched == [Mode.STREAM]


async def test_without_a_seal_the_loose_phrases_work_as_before() -> None:
    core = _Core("companion")
    await core.gate().handle("Mach den Stream Bericht fertig", "de")
    assert core.switched == [Mode.STREAM]


@pytest.mark.parametrize("text", ["Beende das Video vom Stream", "Der Stream Bericht ist vorbei"])
async def test_while_sealed_talk_never_ends_a_stream(text: str) -> None:
    core = _Core("stream", profile="offline")
    gate = core.gate()
    assert not gate.claims(text)
    assert await gate.handle(text, "de") is None
    assert core.switched == []


@pytest.mark.parametrize(
    "text", ["Stream beenden", "Stream Modus aus", "Beende den Stream", "Normaler Modus"]
)
async def test_while_sealed_a_whole_order_still_ends_the_stream(text: str) -> None:
    core = _Core("stream", profile="offline")
    assert await core.gate().handle(text, "de") is not None
    assert core.switched == [Mode.COMPANION]


async def test_work_without_its_profile_is_entered_again() -> None:
    core = _Core("work", profile="companion")
    reply = await core.gate().handle("Arbeitsmodus", "de")
    assert core.switched == [Mode.WORK]
    assert reply is not None and "Arbeitsmodus ist an" in reply


async def test_work_under_the_offline_profile_counts_as_on() -> None:
    core = _Core("work", profile="offline")
    await core.gate().handle("Arbeitsmodus", "de")
    assert core.switched == []
