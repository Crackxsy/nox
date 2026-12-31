"""The consent store and the `mic.record_long` gate (§ 201 StGB).

The negative test: with no stored consent for a context, the tool must refuse and never record.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from nox.data.db import Database
from nox.hands.consents import CONSENT_LIFETIME, ConsentRepository
from nox.hands.mic import register_mic_tool
from nox.tools.registry import ToolRegistry


async def _quiet(_on: bool) -> None:
    """A fake indicator."""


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
        registry,
        consents=consents,
        transcribe=transcribe,
        indicator=_quiet,
        allows_capture=lambda: True,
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

    register_mic_tool(
        registry,
        consents=_NoConsent(),  # type: ignore[arg-type]
        transcribe=transcribe,
        indicator=_quiet,
    )
    assert registry.get("mic.record_long").rememberable is False  # type: ignore[union-attr]


def _consented_handler(consents: ConsentRepository, recorded: list[int], **kwargs: object):  # noqa: ANN202
    async def transcribe(seconds: int) -> str:
        recorded.append(seconds)
        return "transcript"

    consents.grant(context="lesson:math", who="class", wording="ok")
    registry = ToolRegistry()
    register_mic_tool(
        registry,
        consents=consents,
        transcribe=transcribe,
        indicator=_quiet,
        **kwargs,  # type: ignore[arg-type]
    )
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

    async def transcribe(_seconds: int) -> str:
        raise AssertionError("must not record")

    consents.grant(context="lesson:math", who="class", wording="ok")
    registry = ToolRegistry()
    _maybe_register_mic(
        registry,
        consents,
        SimpleNamespace(allows_capture=allows_capture),
        transcribe=transcribe,
        indicator=_quiet,
    )
    handler = registry.get("mic.record_long").handler  # type: ignore[union-attr]

    result = asyncio.run(handler({"context": "lesson:math", "seconds": 5}))
    assert result["error"] == "capture.not_allowed" and asked == ["microphone"]


def test_the_tool_is_not_offered_while_no_recording_backend_is_wired(
    consents: ConsentRepository,
) -> None:
    from nox.hands.install import _maybe_register_mic

    async def transcribe(_seconds: int) -> str:
        return ""

    registry = ToolRegistry()
    _maybe_register_mic(registry, consents, None)
    _maybe_register_mic(registry, consents, None, transcribe=transcribe)
    _maybe_register_mic(registry, consents, None, indicator=_quiet)
    assert registry.get("mic.record_long") is None


def test_no_recording_backend_without_an_indicator(consents: ConsentRepository) -> None:
    async def transcribe(_seconds: int) -> str:
        return ""

    with pytest.raises(TypeError):
        register_mic_tool(ToolRegistry(), consents=consents, transcribe=transcribe)  # type: ignore[call-arg]


def test_a_consent_expires(consents: ConsentRepository) -> None:
    now = [datetime(2026, 1, 1, tzinfo=UTC)]
    store = ConsentRepository(consents._db, now=lambda: now[0])
    row = store.grant(context="lesson:math", who="class", wording="ok")
    assert row.expires_at == (now[0] + CONSENT_LIFETIME).isoformat()

    now[0] += CONSENT_LIFETIME - timedelta(seconds=1)
    assert store.has_consent("lesson:math")
    assert [r.id for r in store.list_active()] == [row.id]

    now[0] += timedelta(seconds=1)
    assert not store.has_consent("lesson:math")
    assert store.list_active() == []


def test_a_consent_without_a_readable_expiry_counts_as_expired(
    consents: ConsentRepository,
) -> None:
    consents.grant(context="lesson:math", who="class", wording="ok")
    consents._db.execute("UPDATE consents SET expires_at = ''")
    assert not consents.has_consent("lesson:math")


def test_consents_from_before_the_expiry_run_from_their_grant(tmp_path: Path) -> None:
    from nox.data import db as db_module

    db = Database(tmp_path / "old.db")
    db.migrate()
    db.execute("ALTER TABLE consents DROP COLUMN expires_at")
    db.execute(
        "INSERT INTO consents (id, context, who, wording, granted_at) VALUES (?, ?, ?, ?, ?)",
        ("a", "lesson:math", "class", "ok", "2026-01-01T10:00:00.123456+00:00"),
    )
    script = Path(db_module.__file__).parent / "migrations" / "0020_consent_expiry.sql"
    for statement in script.read_text(encoding="utf-8").split(";"):
        if statement.strip():
            db.execute(statement)
    row = ConsentRepository(db).get("a")
    db.close()
    assert row is not None and row.expires_at == "2026-01-31T10:00:00+00:00"


def test_the_confirmation_names_who_agreed_the_wording_and_the_date(
    consents: ConsentRepository,
) -> None:
    registry = ToolRegistry()

    async def transcribe(_seconds: int) -> str:
        return ""

    row = consents.grant(context="lesson:math", who="class 10b", wording="notes are fine")
    register_mic_tool(registry, consents=consents, transcribe=transcribe, indicator=_quiet)
    preview = registry.get("mic.record_long").preview  # type: ignore[union-attr]
    assert preview is not None

    shown = preview({"context": "lesson:math", "seconds": 30})
    assert shown["context"] == "lesson:math" and shown["seconds"] == 30
    for part in ("class 10b", "notes are fine", row.granted_at[:10], row.expires_at[:10]):
        assert part in shown["consent"]
    assert "none" in preview({"context": "lesson:physics"})["consent"]


async def _recording_that_loses(
    consents: ConsentRepository, lose: Callable[[list[bool]], None]
) -> tuple[dict[str, Any], list[str]]:
    """Start a recording that never ends by itself, then take away what allows it."""
    events: list[str] = []
    allowed = [True]
    started = asyncio.Event()

    async def transcribe(_seconds: int) -> str:
        started.set()
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            events.append("recording cancelled")
            raise
        return "secret"

    async def indicator(on: bool) -> None:
        events.append(f"indicator {on}")

    consents.grant(context="lesson:math", who="class", wording="ok")
    registry = ToolRegistry()
    register_mic_tool(
        registry,
        consents=consents,
        transcribe=transcribe,
        indicator=indicator,
        allows_capture=lambda: allowed[0],
    )
    handler = registry.get("mic.record_long").handler  # type: ignore[union-attr]
    running = asyncio.ensure_future(handler({"context": "lesson:math", "seconds": 3600}))
    await asyncio.wait_for(started.wait(), 2)
    lose(allowed)
    return await asyncio.wait_for(running, 2), events


async def test_a_running_recording_stops_when_the_microphone_is_no_longer_allowed(
    consents: ConsentRepository,
) -> None:
    result, events = await _recording_that_loses(consents, lambda a: a.__setitem__(0, False))
    assert result["ok"] is False and result["error"] == "capture.not_allowed"
    assert "transcript" not in result
    assert events == ["indicator True", "recording cancelled", "indicator False"]


async def test_a_running_recording_stops_when_the_consent_is_withdrawn(
    consents: ConsentRepository,
) -> None:
    result, events = await _recording_that_loses(
        consents, lambda _a: consents.revoke("lesson:math")
    )
    assert result["error"] == "consent.missing" and "transcript" not in result
    assert "recording cancelled" in events


async def test_a_transcript_is_discarded_when_the_stop_came_as_the_recording_ended(
    consents: ConsentRepository,
) -> None:
    allowed = [True]

    async def transcribe(_seconds: int) -> str:
        allowed[0] = False
        return "secret"

    consents.grant(context="lesson:math", who="class", wording="ok")
    registry = ToolRegistry()
    register_mic_tool(
        registry,
        consents=consents,
        transcribe=transcribe,
        indicator=_quiet,
        allows_capture=lambda: allowed[0],
    )
    handler = registry.get("mic.record_long").handler  # type: ignore[union-attr]
    result = await handler({"context": "lesson:math", "seconds": 5})
    assert result["error"] == "capture.not_allowed" and "transcript" not in result


async def test_cancelling_the_call_cancels_the_recording(consents: ConsentRepository) -> None:
    events: list[str] = []
    started = asyncio.Event()

    async def transcribe(_seconds: int) -> str:
        started.set()
        try:
            await asyncio.sleep(3600)
        finally:
            events.append("recording ended")
        return ""

    consents.grant(context="lesson:math", who="class", wording="ok")
    registry = ToolRegistry()
    register_mic_tool(
        registry,
        consents=consents,
        transcribe=transcribe,
        indicator=_quiet,
        allows_capture=lambda: True,
    )
    handler = registry.get("mic.record_long").handler  # type: ignore[union-attr]
    running = asyncio.ensure_future(handler({"context": "lesson:math", "seconds": 60}))
    await asyncio.wait_for(started.wait(), 2)
    running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await running
    assert events == ["recording ended"]
