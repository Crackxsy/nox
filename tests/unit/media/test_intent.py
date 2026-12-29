"""Spoken playback commands: whole sentences only, German and English."""

from __future__ import annotations

import pytest

from nox.media.intent import MusicCommand, match_music_intent


@pytest.mark.parametrize(
    ("text", "action"),
    [
        ("Spiel die Musik ab", "play"),
        ("Nox, Musik weiter", "play"),
        ("Weiterspielen", "play"),
        ("Mach die Musik wieder an", "play"),
        ("play the music", "play"),
        ("resume", "play"),
        ("Pause.", "pause"),
        ("Pausiere die Musik bitte", "pause"),
        ("Musik aus", "pause"),
        ("Halt die Musik an", "pause"),
        ("Stoppe das Video", "pause"),
        ("pause the video", "pause"),
        ("stop the music", "pause"),
        ("Nächstes Lied", "next"),
        ("Spiel den nächsten Song", "next"),
        ("Lied überspringen", "next"),
        ("next track", "next"),
        ("skip this song", "next"),
        ("Voriges Lied", "previous"),
        ("Spiel das letzte Lied nochmal", "previous"),
        ("Ein Lied zurück", "previous"),
        ("previous song", "previous"),
        ("go back a track", "previous"),
        ("Lauter", "louder"),
        ("Mach die Musik etwas lauter", "louder"),
        ("turn the music up", "louder"),
        ("Leiser", "quieter"),
        ("Dreh die Lautstärke runter", "quieter"),
        ("volume down", "quieter"),
        ("Ton stumm", "mute"),
        ("mute the music", "mute"),
        ("Stummschaltung aufheben", "unmute"),
        ("unmute", "unmute"),
    ],
)
def test_control_sentences(text: str, action: str) -> None:
    command = match_music_intent(text)

    assert command is not None and command.action == action and command.level is None


@pytest.mark.parametrize(
    ("text", "level"),
    [
        ("Lautstärke auf 30", 30),
        ("Stell die Lautstärke auf 45 Prozent.", 45),
        ("Musik auf 20 %", 20),
        ("Lautstärke 100", 100),
        ("set the volume to 55 percent", 55),
        ("volume 0", 0),
    ],
)
def test_volume_with_a_level(text: str, level: int) -> None:
    assert match_music_intent(text) == MusicCommand("volume", level)


@pytest.mark.parametrize(
    "text",
    [
        "Was läuft gerade?",
        "Nox, was läuft gerade",
        "Welches Lied ist das?",
        "Wie heißt der Song?",
        "Wer singt das?",
        "What's playing?",
        "what song is this",
        "who sings this",
    ],
)
def test_now_playing_questions(text: str) -> None:
    command = match_music_intent(text)

    assert command is not None and command.action == "now"


@pytest.mark.parametrize(
    "text",
    [
        "Pause?",
        "Soll ich die Musik pausieren?",
        "Ich will die Musik nicht pausieren",
        "Nicht leiser",
        "Ich brauche eine Pause",
        "Mach weiter",
        "weiter",
        "zurück",
        "stopp",
        "stop",
        "Nox Notaus",
        "continue",
        "sprich leiser",
        "Töne aus",
        "Mach die Musik im Wohnzimmer aus",
        "Licht aus",
        "Lautstärke auf 130",
        "Welches Lied sollte ich lernen?",
        "Was läuft bei dir so falsch?",
        "Wann kommt das nächste Lied von der Band raus?",
        "Stream beenden",
        "",
    ],
)
def test_everything_else_is_not_a_command(text: str) -> None:
    assert match_music_intent(text) is None


def test_single_words_are_marked_bare() -> None:
    bare = match_music_intent("Pause")
    named = match_music_intent("Pausiere die Musik")

    assert bare is not None and bare.bare
    assert named is not None and not named.bare
