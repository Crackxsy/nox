"""A stop or a panic stays until its owner lifts it, also across a restart of the core."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from nox.app import DEFAULTS_PATH, PROFILES_DIR, NoxCore
from nox.core.config import NoxConfig, load_config
from nox.core.state import PrivacyMode, SystemLevel
from nox.ipc.dispatch import RequestContext
from nox.ipc.handlers.core import CoreHandlers, SecurityResume
from nox.ipc.protocol import Envelope, Kind, Source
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
