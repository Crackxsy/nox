"""A speech request carries no per-sentence style: nothing ever set one and no voice read it."""

from __future__ import annotations

from nox.voice.base import TtsRequest


def test_there_is_no_style_field_that_changes_nothing() -> None:
    assert "style" not in TtsRequest.model_fields


def test_a_request_that_still_names_a_style_is_spoken_as_usual() -> None:
    request = TtsRequest.model_validate({"utterance_id": "u1", "text": "Hallo.", "style": None})

    assert "style" not in request.model_dump()
