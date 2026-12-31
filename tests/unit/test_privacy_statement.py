"""BEF-erlebnis-E075: the privacy statement says the same about listening as the user guide."""

from __future__ import annotations

from pathlib import Path

REPO = Path(__file__).resolve().parents[2]


def test_hands_free_listening_is_said_as_it_is() -> None:
    text = " ".join((REPO / "docs" / "PRIVACY.md").read_text(encoding="utf-8").split())
    listening = text[text.index("**Microphone audio**") : text.index("**Screen / HUD**")]
    assert "after the wake word fires" not in listening
    # Hands-free: everything heard is turned into text on this machine before "Nox" is looked for.
    assert "hands-free" in listening.lower() and "every stretch of speech" in listening


def test_a_node_without_a_screen_is_named_as_listening_all_the_time() -> None:
    text = " ".join((REPO / "docs" / "PRIVACY.md").read_text(encoding="utf-8").split())
    captured = text[text.index("## What is captured") : text.index("## What is stored")]
    assert "without a screen" in captured and "`auto`" in captured
    assert "listens for the word \"Nox\" all the time" in captured
    assert "audio that does not pass the gate is never transcribed" not in text
