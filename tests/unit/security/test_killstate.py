"""The stored stop: whatever cannot be told counts as stopped."""

from __future__ import annotations

import asyncio
import os
import sqlite3
import stat
import threading
import time
from collections.abc import Callable
from pathlib import Path

import pytest
import yaml

from nox.core.config import NoxConfig
from nox.security import killstate
from nox.security.audit import SqliteAuditLog
from nox.security.constants import KILL_KEPT_PANIC_ACTION, KILL_RELEASED_ACTION
from nox.security.killstate import KillRecord, KillStateStore
from nox.security.killswitch import KillSwitchService
from nox.security.secrets import InMemorySecretStore
from nox.security.service import SecurityContext
from tests.unit.fakes import FakeBus

from .conftest import DEFAULTS_YAML, PROFILES_DIR


@pytest.fixture
def path(tmp_path: Path) -> Path:
    return tmp_path / "data" / "kill_switch.json"


def _note(audit: SqliteAuditLog) -> Callable[[str, str], None]:
    def note(actor: str, action: str) -> None:
        audit.append(
            actor=actor,
            tool="killswitch",
            action=action,
            target="",
            decision="allow",
            result="ok",
        )

    return note


def _service(path: Path, audit: SqliteAuditLog) -> KillSwitchService:
    store = KillStateStore(path, history=audit.stop_left_in_force, note=_note(audit))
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


@pytest.mark.parametrize(("origin", "secure"), [("tray", False), ("tamper", True)])
async def test_a_file_gone_after_a_stop_still_counts(
    path: Path, audit: SqliteAuditLog, origin: str, secure: bool
) -> None:
    await _service(path, audit).engage(origin)
    path.unlink()  # noqa: ASYNC240

    switch = _service(path, audit)

    assert switch.is_engaged() and switch.security_path is secure
    assert await switch.resume(pin_ok=True)
    path.unlink()  # noqa: ASYNC240
    assert not _service(path, audit).is_engaged()


def test_a_log_that_cannot_be_asked_is_a_stop(path: Path) -> None:
    def broken() -> str:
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


def test_the_supervisor_never_weakens_a_kept_panic(path: Path) -> None:
    store = KillStateStore(path)
    store.save(KillRecord(engaged=True, security_path=True, panic=True))

    store.keep("tray", "stop", security_path=False)

    record = store.load()
    assert record is not None and record.engaged and record.panic and record.security_path


def _locked(patch: pytest.MonkeyPatch, path: Path) -> None:
    """The stored file can be neither replaced nor removed."""
    real = Path.unlink

    def replace(*_args: object) -> None:
        raise OSError("locked")

    def unlink(self: Path, missing_ok: bool = False) -> None:
        if self == path:
            raise OSError("locked")
        real(self, missing_ok=missing_ok)

    patch.setattr(killstate.os, "replace", replace)
    patch.setattr(Path, "unlink", unlink)


async def test_a_supervisor_stop_over_a_gone_file_keeps_the_pin_of_an_earlier_panic(
    path: Path, audit: SqliteAuditLog
) -> None:
    await _service(path, audit).panic(by="hotkey")
    path.unlink()  # noqa: ASYNC240
    KillStateStore(path).keep("tray", "stop", security_path=False)

    switch = _service(path, audit)

    assert switch.is_engaged() and switch.security_path
    assert not await switch.resume(pin_ok=False)
    assert await switch.resume(pin_ok=True)
    assert not _service(path, audit).is_engaged()


async def test_a_first_stop_by_the_supervisor_needs_no_pin(
    path: Path, audit: SqliteAuditLog
) -> None:
    KillStateStore(path).keep("tray", "stop", security_path=False)

    switch = _service(path, audit)

    assert switch.is_engaged() and not switch.security_path
    assert await switch.resume(pin_ok=False)
    assert not _service(path, audit).is_engaged()


async def test_an_old_release_that_cannot_be_removed_is_not_believed(
    path: Path, audit: SqliteAuditLog, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = _service(path, audit)
    await first.engage("tray")
    await first.resume(pin_ok=False)

    with monkeypatch.context() as patch:
        _locked(patch, path)
        await first.engage("tray")

    switch = _service(path, audit)
    assert switch.is_engaged()
    assert await switch.resume(pin_ok=True)
    assert not _service(path, audit).is_engaged()


def test_a_stop_without_a_log_that_cannot_replace_the_release_leaves_a_marker(
    path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    KillStateStore(path).save(KillRecord(engaged=False))

    with monkeypatch.context() as patch:
        _locked(patch, path)
        with pytest.raises(OSError, match="locked"):
            KillStateStore(path).keep("hotkey", "stop", security_path=False)

    record = KillStateStore(path).load()
    assert record is not None and record.engaged
    KillStateStore(path).save(KillRecord(engaged=False))  # a later release that works
    record = KillStateStore(path).load()
    assert record is not None and not record.engaged


async def test_a_restored_stop_is_written_back(path: Path, audit: SqliteAuditLog) -> None:
    await _service(path, audit).engage("tray")
    path.write_bytes(b"{")  # noqa: ASYNC240

    await _service(path, audit).reassert()

    record = KillRecord.model_validate_json(path.read_bytes())  # noqa: ASYNC240
    assert record.engaged and record.origin == "unreadable-state"


def _no_replace(*_args: object) -> None:
    raise OSError("locked")


@pytest.mark.parametrize("engaged", [False, True])
def test_a_failed_write_never_loses_a_stop_without_a_log(
    path: Path, monkeypatch: pytest.MonkeyPatch, engaged: bool
) -> None:
    KillStateStore(path).save(KillRecord(engaged=engaged))

    with monkeypatch.context() as patch:
        patch.setattr(killstate.os, "replace", _no_replace)
        with pytest.raises(OSError, match="locked"):
            KillStateStore(path).keep("hotkey", "stop", security_path=False)

    record = KillStateStore(path).load()
    assert record is not None and record.engaged


def test_without_a_marker_the_outdated_release_is_damaged_in_place(
    path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    KillStateStore(path).save(KillRecord(engaged=False))

    def no_marker(*_args: object, **_kwargs: object) -> None:
        raise OSError("locked")

    with monkeypatch.context() as patch:
        patch.setattr(killstate.os, "replace", _no_replace)
        patch.setattr(Path, "write_text", no_marker)
        with pytest.raises(OSError, match="locked"):
            KillStateStore(path).keep("hotkey", "stop", security_path=False)

    record = KillStateStore(path).load()
    assert record is not None and record.engaged and record.security_path


async def test_a_held_database_lock_does_not_delay_the_stop(
    tmp_path: Path,
    conn: sqlite3.Connection,
    build_security: Callable[..., SecurityContext],
) -> None:
    defaults = DEFAULTS_YAML.read_text(encoding="utf-8")  # noqa: ASYNC240
    config = NoxConfig.model_validate(yaml.safe_load(defaults))
    lock = threading.RLock()
    context = build_security(
        config,
        connection_lock=lock,
        profiles_dir=PROFILES_DIR,
        secret_store=InMemorySecretStore(),
        kill_state_path=tmp_path / "kill_switch.json",
    )
    held, release = threading.Event(), threading.Event()

    def hold() -> None:
        with lock:
            held.set()
            release.wait(3)

    holder = threading.Thread(target=hold)
    holder.start()
    held.wait(3)
    try:
        started = time.monotonic()
        await context.killswitch.engage("hotkey", "stop")
        elapsed = time.monotonic() - started
        record = KillStateStore(tmp_path / "kill_switch.json").load()
    finally:
        release.set()
        holder.join(5)

    assert elapsed < 1.5 and record is not None and record.engaged
    assert await context.killswitch.resume(pin_ok=False)
    context.audit.flush()
    assert context.audit_store.stop_left_in_force() is None


def test_only_the_kill_switch_writes_the_history(audit: SqliteAuditLog) -> None:
    def claim(tool: str, action: str) -> None:
        audit.append(actor="x", tool=tool, action=action, target="", decision="allow", result="ok")

    claim("other.tool", KILL_KEPT_PANIC_ACTION)
    assert audit.stop_left_in_force() is None
    _note(audit)("tray", "kill_switch.kept")
    claim("other.tool", KILL_RELEASED_ACTION)
    assert audit.stop_left_in_force() == "kill_switch.kept"


async def test_a_read_only_file_does_not_turn_a_user_stop_into_a_pin_stop(
    path: Path, audit: SqliteAuditLog
) -> None:
    KillStateStore(path).save(KillRecord(engaged=False))
    os.chmod(path, stat.S_IREAD)
    try:
        report = await _service(path, audit).engage("tray", "stop")
        again = _service(path, audit)
        assert again.is_engaged() and not again.security_path
        assert report.partial_failure == ""
        assert await again.resume(pin_ok=False)
        assert not _service(path, audit).is_engaged()
    finally:
        os.chmod(path, stat.S_IREAD | stat.S_IWRITE)


@pytest.mark.parametrize(("security", "panic"), [(False, False), (True, False), (True, True)])
def test_a_marked_stop_keeps_its_kind(
    path: Path, monkeypatch: pytest.MonkeyPatch, security: bool, panic: bool
) -> None:
    KillStateStore(path).save(KillRecord(engaged=False))

    with monkeypatch.context() as patch:
        patch.setattr(killstate.os, "replace", _no_replace)
        with pytest.raises(OSError, match="locked"):
            KillStateStore(path).save(KillRecord(engaged=True, security_path=security, panic=panic))
        with pytest.raises(OSError, match="locked"):  # a later user stop must not weaken it
            KillStateStore(path).save(KillRecord(engaged=True))

    record = KillStateStore(path).load()
    assert record is not None and record.engaged
    assert (record.security_path, record.panic) == (security, panic)


@pytest.mark.parametrize("content", [b"", b"\xff", b"use"])
def test_a_marker_that_cannot_be_told_needs_the_pin(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True)
    path.with_suffix(".stop").write_bytes(content)

    record = KillStateStore(path).load()

    assert record is not None and record.engaged and record.security_path


async def test_a_resume_during_a_newer_stop_releases_nothing(
    path: Path, audit: SqliteAuditLog
) -> None:
    switch = _service(path, audit)
    await switch.engage("tray")
    asked = switch.stops
    await switch.engage("hotkey")

    assert not await switch.resume(pin_ok=True, since=asked)
    assert switch.is_engaged() and _service(path, audit).is_engaged()


async def test_a_stop_takes_effect_while_a_resume_waits_for_the_log(
    tmp_path: Path,
    build_security: Callable[..., SecurityContext],
) -> None:
    defaults = DEFAULTS_YAML.read_text(encoding="utf-8")  # noqa: ASYNC240
    config = NoxConfig.model_validate(yaml.safe_load(defaults))
    lock = threading.RLock()
    context = build_security(
        config,
        connection_lock=lock,
        profiles_dir=PROFILES_DIR,
        secret_store=InMemorySecretStore(),
        kill_state_path=tmp_path / "kill_switch.json",
    )
    await context.killswitch.engage("tray", "stop")
    context.audit.flush()
    held, release = threading.Event(), threading.Event()

    def hold() -> None:
        with lock:
            held.set()
            release.wait(2)

    holder = threading.Thread(target=hold)
    holder.start()
    held.wait(3)
    try:
        started = time.monotonic()
        resuming = asyncio.create_task(context.killswitch.resume(pin_ok=True))
        await asyncio.sleep(0.05)
        await context.killswitch.engage("hotkey", "stop again")
        elapsed = time.monotonic() - started
    finally:
        release.set()
        holder.join(5)

    assert elapsed < 1.0
    assert not await resuming
    assert context.killswitch.is_engaged()
    record = KillStateStore(tmp_path / "kill_switch.json").load()
    assert record is not None and record.engaged and record.origin == "hotkey"
    context.audit.flush()
    assert context.audit_store.stop_left_in_force() is not None
