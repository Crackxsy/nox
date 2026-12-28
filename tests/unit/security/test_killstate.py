"""The stored stop: whatever cannot be told counts as stopped."""

from __future__ import annotations

from pathlib import Path

import pytest

from nox.security import killstate
from nox.security.audit import SqliteAuditLog
from nox.security.killstate import KillRecord, KillStateStore
from nox.security.killswitch import KillSwitchService
from tests.unit.fakes import FakeBus


@pytest.fixture
def path(tmp_path: Path) -> Path:
    return tmp_path / "data" / "kill_switch.json"


def _service(path: Path, audit: SqliteAuditLog) -> KillSwitchService:
    store = KillStateStore(path, history=audit.stop_left_in_force)
    return KillSwitchService(bus=FakeBus(), audit=audit, state=store)


def test_nothing_stored_and_nothing_in_the_log_is_not_stopped(
    path: Path, audit: SqliteAuditLog
) -> None:
    assert not _service(path, audit).is_engaged()


async def test_the_stop_is_written_before_the_hooks_run(path: Path, audit: SqliteAuditLog) -> None:
    switch = _service(path, audit)
    seen: list[KillRecord | None] = []

    async def hook() -> None:
        seen.append(KillStateStore(path).load())

    switch.register_stop_hook("look", hook)
    await switch.engage("tray", "stop")

    assert seen[0] is not None and seen[0].engaged and seen[0].origin == "tray"


@pytest.mark.parametrize("content", [b"", b"{", b"\xff\xfe", b'{"engaged": "no"}', b"[]"])
async def test_a_damaged_file_is_a_stop_that_needs_the_pin(
    path: Path, audit: SqliteAuditLog, content: bytes
) -> None:
    path.parent.mkdir(parents=True)
    path.write_bytes(content)  # noqa: ASYNC240

    switch = _service(path, audit)

    assert switch.is_engaged() and switch.security_path
    assert not await switch.resume(pin_ok=False)
    assert await switch.resume(pin_ok=True)
    assert not _service(path, audit).is_engaged()


def test_a_file_that_cannot_be_read_is_a_stop(path: Path, audit: SqliteAuditLog) -> None:
    path.mkdir(parents=True)  # reading a folder fails with an OSError on every system
    assert _service(path, audit).is_engaged()


async def test_a_file_gone_after_a_stop_still_counts(path: Path, audit: SqliteAuditLog) -> None:
    await _service(path, audit).engage("tray")
    path.unlink()  # noqa: ASYNC240

    switch = _service(path, audit)

    assert switch.is_engaged() and switch.security_path
    assert await switch.resume(pin_ok=True)
    path.unlink()  # noqa: ASYNC240
    assert not _service(path, audit).is_engaged()


def test_a_log_that_cannot_be_asked_is_a_stop(path: Path) -> None:
    def broken() -> bool:
        raise RuntimeError("database is locked")

    record = KillStateStore(path, history=broken).load()

    assert record is not None and record.engaged and record.security_path


async def test_a_stop_that_cannot_be_written_does_not_leave_an_old_release(
    path: Path, audit: SqliteAuditLog, monkeypatch: pytest.MonkeyPatch
) -> None:
    KillStateStore(path).save(KillRecord(engaged=False))
    switch = _service(path, audit)

    def full(*_args: object) -> None:
        raise OSError("disk full")

    with monkeypatch.context() as patch:
        patch.setattr(killstate.os, "replace", full)
        report = await switch.engage("hotkey")

    assert switch.is_engaged() and "could not be written" in report.partial_failure
    assert _service(path, audit).is_engaged()


def test_the_supervisor_never_weakens_or_releases_a_panic(path: Path) -> None:
    store = KillStateStore(path)
    store.save(KillRecord(engaged=True, security_path=True, panic=True))

    store.keep("tray", "stop", security_path=False)

    record = store.load()
    assert record is not None and record.panic and record.security_path
    assert not store.release_user_stop()
    assert store.load() == record


def test_the_supervisor_releases_a_plain_stop(path: Path) -> None:
    store = KillStateStore(path)
    store.keep("hotkey", "stop", security_path=False)

    assert store.release_user_stop()
    record = store.load()
    assert record is not None and not record.engaged
