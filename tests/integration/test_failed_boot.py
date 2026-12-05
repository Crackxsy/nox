"""A boot that fails half way is released like a running core.

`stop()` used to return at once until `start()` had reached its end, so the entry point's cleanup
did nothing: the database stayed open, the hub kept its port and the session token stayed on disk.
"""

from __future__ import annotations

import asyncio
import inspect
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from nox.app import DEFAULTS_PATH, PROFILES_DIR, NoxCore
from nox.core.config import load_config
from nox.ipc.server import RUNTIME_INFO_FILE
from nox.ipc.tokens import SESSION_TOKEN_FILE
from tests._ports import free_port_base

BOOT_STEPS = (
    "_build_supervisor_client",
    "_open_database",
    "_build_bus_and_state",
    "_restore_state",
    "_build_security",
    "_build_ipc",
    "_reclaim_on_nox_os",
    "_build_tools_and_plugins",
    "_build_models",
    "_build_health",
    "_build_assistant_services",
    "_register_kill_switch_hooks",
    "_build_stream_services",
    "_start_voice_worker",
    "_install_extensions",
    "_announce_started",
    "_start_plugins",
)


def _config(tmp_path: Path) -> Any:
    base = free_port_base()
    names = ("data", "vault", "index", "database", "cache", "backups", "runtime", "logs")
    (tmp_path / "vault").mkdir()
    overrides = {
        "paths": {f"{name}_dir": str(tmp_path / name) for name in names},
        "ipc": {"port": base, "http_port": base + 1},
        "health": {"check_interval_s": 3600},
        "logging": {"level": "WARNING"},
        "plugins": {"enabled": []},
    }
    return load_config(DEFAULTS_PATH, None, None, overrides)


def _fail_at(core: NoxCore, step: str, monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("boot step failed")

    async def fail_later(*_args: Any, **_kwargs: Any) -> None:
        fail()

    asynchronous = inspect.iscoroutinefunction(getattr(NoxCore, step))
    monkeypatch.setattr(core, step, fail_later if asynchronous else fail)


def test_every_boot_step_is_covered() -> None:
    source = inspect.getsource(NoxCore.start)
    called = [
        line.split("self.")[1].split("(")[0]
        for line in source.splitlines()
        if "self._" in line and "(" in line
    ]
    assert set(called) - {"_prepare_filesystem_and_logging"} == set(BOOT_STEPS)


@pytest.mark.parametrize("step", BOOT_STEPS)
async def test_stop_releases_a_boot_that_failed_at(
    step: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    core = NoxCore(_config(tmp_path), voice=False, profiles_dir=PROFILES_DIR, extensions=False)
    _fail_at(core, step, monkeypatch)
    with pytest.raises(RuntimeError, match="boot step failed"):
        await asyncio.wait_for(core.start(), timeout=60)
    await asyncio.wait_for(core.stop(), timeout=30)

    assert core.stopped.is_set()
    assert not (tmp_path / "runtime" / SESSION_TOKEN_FILE).exists()
    assert not (tmp_path / "runtime" / RUNTIME_INFO_FILE).exists()
    if core.db is not None:
        with pytest.raises(sqlite3.ProgrammingError):
            core.db.connection.execute("SELECT 1")
