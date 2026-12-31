"""The work mode survives a restart together with its profile.

The mode comes back from the state checkpoint; the profile used to start at the configured one, so
Nox showed "work" while the cloud and the memory were open again.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from nox.app import DEFAULTS_PATH, PROFILES_DIR, NoxCore
from nox.core.config import load_config
from nox.core.state import Mode
from tests._ports import free_port_base

_DIRS = ("data", "vault", "index", "database", "cache", "backups", "runtime", "logs")


def _config(tmp_path: Path) -> Any:
    base = free_port_base()
    overrides = {
        "paths": {f"{name}_dir": str(tmp_path / name) for name in _DIRS},
        "ipc": {"port": base, "http_port": base + 1},
        "health": {"check_interval_s": 3600},
        "logging": {"level": "WARNING"},
        "plugins": {"enabled": []},
        "ai": {"providers": {"claude_code": {"enabled": False}, "ollama": {"enabled": False}}},
    }
    return load_config(DEFAULTS_PATH, None, None, overrides)


def _core(tmp_path: Path) -> NoxCore:
    return NoxCore(_config(tmp_path), voice=False, profiles_dir=PROFILES_DIR, extensions=False)


async def test_a_restart_in_work_mode_stays_closed(tmp_path: Path) -> None:
    (tmp_path / "vault").mkdir()
    core = _core(tmp_path)
    await core.start()
    try:
        assert await core._switch_mode(Mode.WORK) == "work"  # noqa: SLF001 - the voice path
    finally:
        await core.stop()

    core = _core(tmp_path)
    await core.start()
    try:
        assert core.state is not None and core.security is not None
        assert core.state.get("assistant.mode") == Mode.WORK.value
        assert core.security.engine.active_profile().id == "work"
        assert not core.security.privacy.allows_cloud()
        assert not core.security.privacy.allows_memory_write()
    finally:
        await core.stop()
