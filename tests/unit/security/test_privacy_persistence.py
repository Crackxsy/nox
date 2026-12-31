"""What the user chose about privacy is kept, and a kept choice never gives Nox more freedom."""

from __future__ import annotations

import asyncio
import os
import stat
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest

from nox.core.logging import set_private_logging
from nox.core.state import PrivacyMode
from nox.security.privacy import PrivacyNotSavedError, PrivacyService


@pytest.fixture(autouse=True)
def _plain_logging() -> Iterator[None]:
    yield
    set_private_logging(False)


def _service(path: Path, mode: str = "balanced", **capture: bool) -> PrivacyService:
    return PrivacyService(mode=PrivacyMode(mode), capture=capture, store_path=path)


@pytest.fixture
def path(tmp_path: Path) -> Path:
    return tmp_path / "privacy.json"


@pytest.mark.parametrize(
    ("chosen", "configured", "expected"),
    [
        ("offline", "full", "offline"),
        ("private", "balanced", "private"),
        ("balanced", "full", "balanced"),
        ("full", "balanced", "balanced"),
        ("balanced", "private", "private"),
        ("private", "offline", "offline"),
    ],
)
async def test_after_a_start_the_stricter_of_choice_and_configuration_holds(
    path: Path, chosen: str, configured: str, expected: str
) -> None:
    first = _service(path, "private" if chosen != "private" else "balanced")
    await first.set_mode(PrivacyMode(chosen), confirmed=True)
    await first.flush()

    assert _service(path, configured).mode.value == expected


async def test_a_closed_capture_device_stays_closed(path: Path) -> None:
    first = _service(path)
    await first.set_capture(microphone=False, screen=False)
    await first.flush()

    flags = _service(path).capture_flags
    assert flags == {"microphone": False, "camera": False, "screen": False}


async def test_a_kept_choice_never_opens_a_device_the_configuration_closes(path: Path) -> None:
    first = _service(path)
    await first.set_capture(camera=True)
    await first.flush()

    assert _service(path).capture_flags["camera"] is False


async def test_only_what_was_chosen_is_kept(path: Path) -> None:
    first = _service(path, "private")
    await first.set_capture(screen=False)
    await first.flush()

    assert _service(path, "balanced").mode is PrivacyMode.BALANCED


async def test_private_mode_is_kept_until_it_is_ended(path: Path) -> None:
    first = _service(path)
    await first.set_private_session(True, by="dashboard")
    await first.flush()
    second = _service(path)
    assert second.private_session is True
    assert second.mode is PrivacyMode.PRIVATE

    await second.set_private_session(False, by="dashboard")
    await second.flush()
    assert _service(path).private_session is False


async def test_without_a_kept_choice_the_configuration_holds(path: Path) -> None:
    service = _service(path, "full")
    assert service.mode is PrivacyMode.FULL
    assert service.private_session is False


@pytest.mark.parametrize(
    "damaged",
    [
        b"",
        b"{",
        b"\xff\xfe",
        b'{"mode": "wide-open"}',
        b'{"private_session": "no"}',
        b'{"capture": {"microphone": "off"}}',
        b'{"unknown": 1}',
    ],
)
async def test_a_damaged_file_means_the_strictest_state(path: Path, damaged: bytes) -> None:
    path.write_bytes(damaged)  # noqa: ASYNC240 - a tiny file in tmp

    service = _service(path, "full")

    assert service.mode is PrivacyMode.OFFLINE
    assert service.private_session is True
    assert service.capture_flags == {"microphone": False, "camera": False, "screen": False}


async def test_a_file_that_cannot_be_read_means_the_strictest_state(path: Path) -> None:
    path.mkdir()  # noqa: ASYNC240

    service = _service(path, "full")

    assert service.mode is PrivacyMode.OFFLINE
    assert service.private_session is True


async def test_a_choice_that_cannot_be_written_never_leaves_the_looser_one(
    path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = _service(path)
    await first.set_capture(screen=True)
    await first.flush()

    monkeypatch.setattr(os, "replace", _refuse)
    await first.set_mode(PrivacyMode.OFFLINE)
    with pytest.raises(PrivacyNotSavedError):
        await first.flush()
    monkeypatch.undo()

    assert _service(path).mode is PrivacyMode.OFFLINE


async def test_a_change_takes_effect_without_waiting_for_the_disk(
    path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A stop forces OFFLINE through here: a slow disk must not hold up what follows it."""
    release = threading.Event()
    real = os.replace

    def slow(source: str, target: str) -> None:
        release.wait(5)
        real(source, target)

    monkeypatch.setattr(os, "replace", slow)
    service = _service(path)
    await asyncio.wait_for(service.set_mode(PrivacyMode.OFFLINE), 1)
    await asyncio.wait_for(service.set_capture(microphone=False), 1)
    assert not path.exists()  # noqa: ASYNC240

    release.set()
    await service.flush()
    kept = _service(path)
    assert kept.mode is PrivacyMode.OFFLINE
    assert kept.capture_flags["microphone"] is False


def _refuse(*_args: object, **_kwargs: object) -> None:
    raise PermissionError("held by another program")


async def test_a_read_only_file_is_still_updated(path: Path) -> None:
    first = _service(path)
    await first.set_capture(screen=True)
    await first.flush()
    os.chmod(path, stat.S_IREAD)

    await first.set_mode(PrivacyMode.OFFLINE)
    await first.flush()

    assert _service(path).mode is PrivacyMode.OFFLINE


async def test_a_choice_that_cannot_be_written_is_reported_and_marked(
    path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = _service(path)
    await first.set_capture(screen=True)
    await first.flush()
    monkeypatch.setattr(os, "replace", _refuse)

    await first.set_mode(PrivacyMode.PRIVATE)
    with pytest.raises(PrivacyNotSavedError):
        await first.flush()
    monkeypatch.undo()

    restarted = _service(path, "full")
    assert restarted.mode is PrivacyMode.OFFLINE
    assert restarted.kept_choice_unreadable is True


async def test_a_later_flush_saves_what_an_earlier_one_could_not(
    path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = _service(path)
    monkeypatch.setattr(os, "replace", _refuse)
    await first.set_mode(PrivacyMode.PRIVATE)
    with pytest.raises(PrivacyNotSavedError):
        await first.flush()
    monkeypatch.undo()

    await first.flush()

    restarted = _service(path)
    assert restarted.mode is PrivacyMode.PRIVATE
    assert restarted.kept_choice_unreadable is False


async def test_without_marker_the_file_is_damaged_where_it_lies(
    path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = _service(path)
    await first.set_capture(screen=True)
    await first.flush()
    path.with_suffix(".strict").mkdir()  # noqa: ASYNC240 - and it cannot be written over
    monkeypatch.setattr(os, "replace", _refuse)
    monkeypatch.setattr(Path, "write_text", _refuse)

    await first.set_mode(PrivacyMode.OFFLINE)
    with pytest.raises(PrivacyNotSavedError):
        await first.flush()

    assert path.read_bytes() == b""  # noqa: ASYNC240


async def test_the_open_question_is_written_down_and_closes_the_microphone(path: Path) -> None:
    await _service(path).await_microphone_answer()

    again = _service(path)

    assert again.awaiting_microphone is True
    assert again.capture_flags["microphone"] is False


@pytest.mark.parametrize(
    ("by", "switches", "open_"),
    [
        ("dashboard", {"microphone": True}, False),
        ("voice", {"microphone": False}, False),
        ("dashboard", {"screen": False}, True),
        ("telegram", {"microphone": False}, True),
        ("system", {"microphone": False}, True),
    ],
)
async def test_only_the_owners_word_on_the_microphone_ends_the_question(
    path: Path, by: str, switches: dict[str, bool], open_: bool
) -> None:
    service = _service(path)
    await service.await_microphone_answer()

    await service.set_capture(**switches, by=by)

    assert service.awaiting_microphone is open_


@pytest.mark.parametrize(
    ("configured", "off_in_nox"), [(True, False), (False, False), (True, True)]
)
async def test_an_answer_at_setup_ends_the_question_but_not_an_off(
    path: Path, configured: bool, off_in_nox: bool
) -> None:
    first = _service(path)
    await first.await_microphone_answer()
    if off_in_nox:
        await first.set_capture(microphone=False, by="telegram")
    await first.flush()

    again = _service(path, microphone=configured)
    await again.microphone_answered(configured)
    await again.flush()

    assert again.awaiting_microphone is False
    assert again.capture_flags["microphone"] is (configured and not off_in_nox)


async def test_a_file_without_an_open_question_stays_readable_by_an_older_nox(path: Path) -> None:
    service = _service(path)
    await service.set_capture(screen=False)
    await service.flush()

    assert "awaiting_microphone" not in await asyncio.to_thread(path.read_text, "utf-8")
