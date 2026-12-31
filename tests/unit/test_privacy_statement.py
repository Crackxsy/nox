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
