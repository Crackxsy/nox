"""Spoken settings for waiting and signs: which sentences are commands, and what they write."""

from __future__ import annotations

from typing import Any

import pytest

from nox.core.config import NoxConfig
from nox.core.feedback_intents import SettingsGate, match_setting_intent


@pytest.mark.parametrize(
    ("text", "intent"),
    [
        ("Lass mich ausreden!", "longer"),
        ("Nox, warte etwas länger, bitte.", "longer"),
        ("Du unterbrichst mich", "longer"),
        ("let me finish", "longer"),
        ("Antworte schneller", "shorter"),
        ("du wartest zu lange", "shorter"),
        ("lerne meine Pausen", "learn_on"),
        ("lerne meine Pausen nicht mehr", "learn_off"),
        ("Töne an", "sounds_on"),
        ("Töne aus", "sounds_off"),
        ("stille Quittung ein", "receipt_on"),
        ("Stille Quittung aus", "receipt_off"),
        ("Zwischenzeichen aus", "waiting_off"),
        ("Zwischenzeichen an", "waiting_motion"),
        ("Zwischenzeichen als Ton", "waiting_sound"),
    ],
)
def test_commands_are_recognised(text: str, intent: str) -> None:
    assert match_setting_intent(text) == intent


@pytest.mark.parametrize(
    "text",
    [
        "Lass mich ausreden?",
        "Warum unterbrichst du mich",
        "Er sagte, lass mich ausreden",
        "Mach die Töne aus dem Video lauter",
        "Ich will nicht länger warten",
    ],
)
def test_talk_about_it_goes_to_the_model(text: str) -> None:
    assert match_setting_intent(text) is None


def gate(errors: dict[str, str] | None = None) -> tuple[SettingsGate, list[dict[str, Any]]]:
    config = NoxConfig()
    written: list[dict[str, Any]] = []

    async def apply(values: dict[str, Any]) -> dict[str, Any]:
        written.append(values)
        if "voice.patience.adjust_ms" in values and not errors:
            config.voice.patience.adjust_ms = values["voice.patience.adjust_ms"]
        return {"errors": errors or {}}

    return SettingsGate(config=config, apply=apply), written


async def test_longer_steps_up_to_the_limit_and_says_so() -> None:
    settings, written = gate()
    for _ in range(5):
        await settings.handle("lass mich ausreden", "de")
    assert [w["voice.patience.adjust_ms"] for w in written] == [250, 500, 750, 1000, 1200]
    assert await settings.handle("lass mich ausreden", "de") == "Länger als jetzt warte ich nicht."
    assert len(written) == 5


async def test_shorter_stops_at_the_limit() -> None:
    settings, written = gate()
    for _ in range(3):
        await settings.handle("answer faster", "en")
    assert [w["voice.patience.adjust_ms"] for w in written] == [-250, -400]


async def test_a_switch_writes_its_setting() -> None:
    settings, written = gate()
    assert await settings.handle("Töne aus", "de") == "Töne sind aus."
    assert written == [{"voice.feedback.sounds": False}]


async def test_a_refused_write_is_not_claimed() -> None:
    settings, _ = gate({"voice.feedback.sounds": "no"})
    assert await settings.handle("Töne aus", "de") == "Das konnte ich nicht speichern."


async def test_other_sentences_are_not_taken() -> None:
    settings, written = gate()
    assert await settings.handle("wie spät ist es", "de") is None
    assert written == []
