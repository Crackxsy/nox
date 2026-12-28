"""The consent store and the `mic.record_long` gate (§ 201 StGB).

The negative test: with no stored consent for a context, the tool must refuse and never record.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator

import pytest

from nox.data.db import Database
from nox.hands.consents import ConsentRepository
from nox.hands.mic import register_mic_tool
from nox.tools.registry import ToolRegistry


@pytest.fixture
def consents(tmp_path) -> Iterator[ConsentRepository]:  # noqa: ANN001
    db = Database(tmp_path / "nox.db")
    db.migrate()
    yield ConsentRepository(db)
    db.close()


def test_grant_and_has_consent(consents: ConsentRepository) -> None:
    assert not consents.has_consent("lesson:math")
    consents.grant(context="lesson:math", who="class 10b", wording="recording ok for notes")
    assert consents.has_consent("lesson:math")
    # Consent is per context: another context is still ungranted.
    assert not consents.has_consent("lesson:physics")


def test_revoke(consents: ConsentRepository) -> None:
    consents.grant(context="lesson:math", who="x", wording="ok")
    assert consents.revoke("lesson:math") == 1
    assert not consents.has_consent("lesson:math")


def test_grant_needs_all_fields(consents: ConsentRepository) -> None:
    with pytest.raises(ValueError):
        consents.grant(context="", who="x", wording="ok")


def test_mic_refuses_without_consent(consents: ConsentRepository) -> None:
    registry = ToolRegistry()
    recorded: list[int] = []

    async def transcribe(seconds: int) -> str:
        recorded.append(seconds)
        return "transcript"

    register_mic_tool(
        registry, consents=consents, transcribe=transcribe, allows_capture=lambda: True
    )
    handler = registry.get("mic.record_long").handler  # type: ignore[union-attr]

    result = asyncio.run(handler({"context": "lesson:math", "seconds": 30}))
    assert result["ok"] is False and result["error"] == "consent.missing"
    assert recorded == []  # nothing was recorded


def test_mic_records_with_consent_and_drops_raw_audio(consents: ConsentRepository) -> None:
    registry = ToolRegistry()
    indicators: list[bool] = []

    async def transcribe(seconds: int) -> str:
        return "the lesson transcript"

    async def indicator(on: bool) -> None:
        indicators.append(on)

    consents.grant(context="lesson:math", who="class", wording="ok")
    register_mic_tool(
        registry,
        consents=consents,
        transcribe=transcribe,
        indicator=indicator,
        allows_capture=lambda: True,
    )
    handler = registry.get("mic.record_long").handler  # type: ignore[union-attr]

    result = asyncio.run(handler({"context": "lesson:math", "seconds": 30}))
    assert result["ok"] is True
    assert result["transcript"] == "the lesson transcript"
    assert result["raw_audio_kept"] is False
    assert indicators == [True, False]  # indicator on while recording, off after


def test_mic_is_not_rememberable() -> None:
    registry = ToolRegistry()

    async def transcribe(seconds: int) -> str:
        return ""

    class _NoConsent:
        def has_consent(self, context: str) -> bool:
            return False

    register_mic_tool(registry, consents=_NoConsent(), transcribe=transcribe)  # type: ignore[arg-type]
    assert registry.get("mic.record_long").rememberable is False  # type: ignore[union-attr]


def _consented_handler(consents: ConsentRepository, recorded: list[int], **kwargs: object):  # noqa: ANN202
    async def transcribe(seconds: int) -> str:
        recorded.append(seconds)
        return "transcript"

    consents.grant(context="lesson:math", who="class", wording="ok")
    registry = ToolRegistry()
    register_mic_tool(registry, consents=consents, transcribe=transcribe, **kwargs)  # type: ignore[arg-type]
    return registry.get("mic.record_long").handler  # type: ignore[union-attr]


def test_mic_refuses_while_the_microphone_is_not_allowed(consents: ConsentRepository) -> None:
    """Consent is not enough: the privacy state (capture setting, panic, safe mode, a zone) is
    checked as well, so a backend wired later cannot get past it."""
    recorded: list[int] = []
    handler = _consented_handler(consents, recorded, allows_capture=lambda: False)

    result = asyncio.run(handler({"context": "lesson:math", "seconds": 30}))
    assert result["ok"] is False and result["error"] == "capture.not_allowed"
    assert recorded == []


def test_mic_refuses_when_nobody_can_say_whether_the_microphone_is_allowed(
    consents: ConsentRepository,
) -> None:
    recorded: list[int] = []
    handler = _consented_handler(consents, recorded)

    result = asyncio.run(handler({"context": "lesson:math", "seconds": 30}))
    assert result["ok"] is False and result["error"] == "capture.not_allowed"
    assert recorded == []


def test_mic_asks_the_privacy_state_on_every_call(consents: ConsentRepository) -> None:
    recorded: list[int] = []
    allowed = [True]
    handler = _consented_handler(consents, recorded, allows_capture=lambda: allowed[0])

    assert asyncio.run(handler({"context": "lesson:math", "seconds": 5}))["ok"] is True
    allowed[0] = False
    assert asyncio.run(handler({"context": "lesson:math", "seconds": 5}))["ok"] is False
    assert recorded == [5]


def test_the_installed_tool_is_wired_to_the_privacy_state(consents: ConsentRepository) -> None:
    from types import SimpleNamespace

    from nox.hands.install import _maybe_register_mic

    asked: list[str] = []

    def allows_capture(kind: str) -> bool:
        asked.append(kind)
        return False

    consents.grant(context="lesson:math", who="class", wording="ok")
    registry = ToolRegistry()
    _maybe_register_mic(registry, consents, SimpleNamespace(allows_capture=allows_capture))
    handler = registry.get("mic.record_long").handler  # type: ignore[union-attr]

    result = asyncio.run(handler({"context": "lesson:math", "seconds": 5}))
    assert result["error"] == "capture.not_allowed" and asked == ["microphone"]
