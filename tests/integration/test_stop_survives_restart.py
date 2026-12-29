"""A stop or a panic stays until its owner lifts it, also across a restart of the core."""

from __future__ import annotations

import asyncio
import os
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

from nox.app import DEFAULTS_PATH, PROFILES_DIR, NoxCore
from nox.core.config import NoxConfig, load_config
from nox.core.state import PrivacyMode, SystemLevel
from nox.ipc.dispatch import RequestContext
from nox.ipc.handlers.core import CoreHandlers, SecurityResume
from nox.ipc.protocol import Envelope, Kind, Source
from nox.lan.terminal import PairingError, interactive_terminal, resume_in_terminal
from nox.security.secrets import InMemorySecretStore, PinManager
from tests._ports import free_port_base

PIN = "471100"


def _config(tmp_path: Path) -> NoxConfig:
    base = free_port_base()
    names = ("data", "vault", "index", "database", "cache", "backups", "runtime", "logs")
    (tmp_path / "vault").mkdir(exist_ok=True)
    overrides = {
        "paths": {f"{name}_dir": str(tmp_path / name) for name in names},
        "ipc": {"port": base, "http_port": base + 1},
        "health": {"check_interval_s": 3600},
        "logging": {"level": "WARNING"},
        "plugins": {"enabled": []},
        # never the real Windows Credential Manager
        "security": {"secret_store": "file"},
    }
    return load_config(DEFAULTS_PATH, None, None, overrides)


@asynccontextmanager
async def running(tmp_path: Path, secrets: InMemorySecretStore) -> AsyncIterator[NoxCore]:
    core = NoxCore(_config(tmp_path), voice=False, profiles_dir=PROFILES_DIR, extensions=False)
    await asyncio.wait_for(core.start(), timeout=60)
    assert core.security is not None
    core.security.secrets = secrets
    core.security.pin = PinManager(secrets, audit=core.security.audit, prefer_argon2=False)
    try:
        yield core
    finally:
        await asyncio.wait_for(core.stop(), timeout=30)


async def _resume(core: NoxCore, pin: str = "") -> object:
    envelope = Envelope(
        kind=Kind.REQUEST, name="security.resume", src=Source(role="dashboard", id="t")
    )
    context = RequestContext(client_id="c", role="dashboard", request=envelope)
    return await CoreHandlers(core).resume(context, SecurityResume(pin=pin))


def _assert_stopped(core: NoxCore) -> None:
    assert core.security is not None and core.state is not None
    assert core.security.killswitch.is_engaged()
    assert core.state.get("system.level") == SystemLevel.SAFE_MODE.value


async def test_a_panic_survives_a_restart_and_needs_the_pin(tmp_path: Path) -> None:
    secrets = InMemorySecretStore()
    async with running(tmp_path, secrets) as core:
        assert core.security is not None
        core.security.pin.set_pin(PIN, by="test")
        await core.security.killswitch.panic(by="hotkey")

    async with running(tmp_path, secrets) as core:
        assert core.security is not None
        _assert_stopped(core)
        assert core.security.privacy.panic
        assert core.security.privacy.mode is PrivacyMode.OFFLINE
        assert await _resume(core) == {"ok": False}
        _assert_stopped(core)
        assert await _resume(core, PIN) == {"ok": True}

    async with running(tmp_path, secrets) as core:
        assert core.security is not None
        assert not core.security.killswitch.is_engaged()
        assert not core.security.privacy.panic


async def test_a_stop_survives_a_restart_until_it_is_resumed(tmp_path: Path) -> None:
    secrets = InMemorySecretStore()
    async with running(tmp_path, secrets) as core:
        assert core.security is not None
        await core.security.killswitch.engage("tray", "stop")

    async with running(tmp_path, secrets) as core:
        assert core.security is not None
        _assert_stopped(core)
        assert not core.security.killswitch.security_path
        assert await _resume(core) == {"ok": True}

    async with running(tmp_path, secrets) as core:
        assert core.security is not None
        assert not core.security.killswitch.is_engaged()


async def _nox_resume(tmp_path: Path, *pins: str) -> tuple[list[str], list[str]]:
    """`nox resume` against the running core: what it printed and what it asked for."""
    said: list[str] = []
    asked: list[str] = []
    answers = list(pins)

    def ask(prompt: str) -> str:
        asked.append(prompt)
        return answers.pop(0)

    await asyncio.to_thread(
        resume_in_terminal,
        tmp_path / "runtime",
        ask_pin=ask,
        language="en",
        say=said.append,
        interactive=lambda: True,
    )
    return said, asked


async def test_nox_resume_lifts_a_panic_with_the_pin_and_no_screen(tmp_path: Path) -> None:
    secrets = InMemorySecretStore()
    async with running(tmp_path, secrets) as core:
        assert core.security is not None
        core.security.pin.set_pin(PIN, by="test")
        await core.security.killswitch.panic(by="hotkey")

    async with running(tmp_path, secrets) as core:
        assert core.security is not None and core.state is not None
        with pytest.raises(PairingError, match="PIN"):
            await _nox_resume(tmp_path, "000000")
        _assert_stopped(core)

        _said, asked = await _nox_resume(tmp_path, PIN)

        assert len(asked) == 1
        assert not core.security.killswitch.is_engaged()
        assert core.state.get("system.level") == SystemLevel.RUNNING.value


async def test_nox_resume_asks_nothing_for_a_stop_of_the_user(tmp_path: Path) -> None:
    async with running(tmp_path, InMemorySecretStore()) as core:
        assert core.security is not None
        said, asked = await _nox_resume(tmp_path)
        assert asked == [] and "not stopped" in said[0]

        await core.security.killswitch.engage("tray", "stop")
        _said, asked = await _nox_resume(tmp_path)

        assert asked == []
        assert not core.security.killswitch.is_engaged()


def test_nox_resume_needs_a_terminal_and_a_running_nox(tmp_path: Path) -> None:
    def never(_prompt: str) -> str:
        raise AssertionError("must not ask")

    with pytest.raises(PairingError, match="terminal"):
        resume_in_terminal(tmp_path, ask_pin=never, language="en", interactive=lambda: False)
    with pytest.raises(PairingError, match="not running"):
        resume_in_terminal(tmp_path, ask_pin=never, language="en", interactive=lambda: True)


def test_the_null_device_is_not_a_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    # Windows calls the null device a tty; a command a program started must still be refused.
    with open(os.devnull) as source, open(os.devnull, "w") as sink:  # noqa: PTH123
        monkeypatch.setattr(sys, "stdin", source)
        monkeypatch.setattr(sys, "stdout", sink)

        assert not interactive_terminal()


async def test_a_healthy_core_reports_the_watchdogs_stop_as_done(tmp_path: Path) -> None:
    """With the real stop hooks: raising here would make the supervisor terminate the core."""
    core = NoxCore(_config(tmp_path), voice=False, profiles_dir=PROFILES_DIR)
    await asyncio.wait_for(core.start(), timeout=60)
    try:
        await asyncio.wait_for(core._on_supervisor_kill("kill switch by tray", "tray"), timeout=10)
        _assert_stopped(core)
    finally:
        await asyncio.wait_for(core.stop(), timeout=30)
