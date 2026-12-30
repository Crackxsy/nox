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


# ---- a device opened with `privacy.set` ---------------------------------------------------------


async def _open(service: PrivacyService, **kinds: bool) -> None:
    """What `privacy.set` from this computer does."""
    await service.set_capture(by="dashboard", lasting=True, **kinds)
    await service.flush()


async def test_a_device_opened_with_privacy_set_stays_open(path: Path) -> None:
    await _open(_service(path, screen=False), screen=True)

    for _ in range(2):
        flags = _service(path, screen=False).capture_flags
        assert flags == {"microphone": True, "camera": False, "screen": True}


async def test_it_stays_closed_once_switched_off_again(path: Path) -> None:
    first = _service(path, screen=False)
    await _open(first, screen=True)
    await _open(first, screen=False)

    assert _service(path, screen=False).capture_flags["screen"] is False


async def test_a_later_change_elsewhere_replaces_the_switch(path: Path) -> None:
    first = _service(path, screen=False)
    await _open(first, screen=True)
    await first.set_capture(screen=False, by="settings")
    await first.set_capture(screen=True, by="system")
    await first.flush()

    assert _service(path, screen=False).capture_flags["screen"] is False


async def test_a_configuration_that_closes_a_device_later_wins(path: Path) -> None:
    await _open(_service(path, screen=True), screen=True)

    assert _service(path, screen=False).capture_flags["screen"] is False


async def test_a_configuration_that_opened_it_meanwhile_ends_the_switch(path: Path) -> None:
    await _open(_service(path, screen=False), screen=True)

    assert _service(path, screen=True).capture_flags["screen"] is True
    assert _service(path, screen=False).capture_flags["screen"] is False


async def test_opening_and_closing_at_the_same_time_ends_closed(path: Path) -> None:
    first = _service(path, screen=False)
    await asyncio.gather(
        first.set_capture(screen=True, lasting=True),
        first.set_capture(screen=False, lasting=True),
    )
    await first.flush()

    assert _service(path, screen=False).capture_flags["screen"] is False


@pytest.mark.parametrize(
    "kept",
    [
        b'{"capture": {"screen": false}, "granted": ["screen"]}',
        b'{"granted": ["screen", "camera"]}',
        b'{"capture": {"screen": true}, "granted": "screen"}',
        b'{"capture": {"screen": true}, "granted": ["everything"]}',
    ],
)
async def test_a_file_that_only_half_says_so_opens_nothing(path: Path, kept: bytes) -> None:
    path.write_bytes(kept)  # noqa: ASYNC240

    flags = _service(path, screen=False).capture_flags

    assert flags["screen"] is False and flags["camera"] is False


async def test_without_such_a_switch_the_file_looks_as_before(path: Path) -> None:
    """An earlier version of Nox reads the file as unreadable when it has a key it does not know."""
    first = _service(path)
    await first.set_capture(screen=False)
    await first.flush()

    assert b"granted" not in path.read_bytes()  # noqa: ASYNC240 - a tiny file in tmp
