"""What a first start may do without having asked, against a real core.

A new installation keeps the microphone closed until its owner says yes. One that has run before is
left exactly as it was. Learning about the user follows the setting while Nox runs.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest

from nox.app import DEFAULTS_PATH, PROFILES_DIR, NoxCore
from nox.core.config import load_config
from nox.core.logging import set_private_logging
from nox.memory.install import install as install_memory
from nox.private.install import install as install_private
from nox.settings.install import install as install_settings
from tests._ports import free_port_base


@pytest.fixture(autouse=True)
def _user_yaml(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "user.yaml"
    monkeypatch.setenv("NOX_USER_CONFIG", str(path))
    return path


@pytest.fixture(autouse=True)
def _ordinary_logging() -> None:
    set_private_logging(False)


def _config(tmp_path: Path, extra: dict[str, Any] | None = None):
    base = free_port_base()
    overrides: dict[str, Any] = {
        "paths": {
            name: str(tmp_path / name)
            for name in (
                "data_dir",
                "vault_dir",
                "index_dir",
                "database_dir",
                "cache_dir",
                "backups_dir",
                "runtime_dir",
                "logs_dir",
            )
        },
        "ipc": {"port": base, "http_port": base + 1},
        "health": {"check_interval_s": 3600},
        "logging": {"level": "WARNING"},
        **(extra or {}),
    }
    (tmp_path / "vault_dir").mkdir(exist_ok=True)
    return load_config(DEFAULTS_PATH, None, None, overrides)


@asynccontextmanager
async def _running(
    tmp_path: Path, *installers: Any, extra: dict[str, Any] | None = None
) -> AsyncIterator[NoxCore]:
    core = NoxCore(
        _config(tmp_path, extra), voice=False, profiles_dir=PROFILES_DIR, extensions=False
    )
    await asyncio.wait_for(core.start(), timeout=60)
    try:
        for name, install in installers:
            core.extensions[name] = install(core)
            await asyncio.sleep(0)  # as between two extensions at boot
        yield core
    finally:
        await asyncio.wait_for(core.stop(), timeout=30)


PRIVATE = ("private", install_private)
MEMORY = ("memory", install_memory)
SETTINGS = ("settings", install_settings)


def _microphone(core: NoxCore) -> bool:
    assert core.security is not None
    return core.security.privacy.capture_flags["microphone"]


async def _config_set(core: NoxCore, values: dict[str, Any]) -> dict[str, Any]:
    return await core.extensions["settings"].editor.apply(values, by="dashboard")


# ---- the microphone ------------------------------------------------------------------------------


async def test_a_new_installation_keeps_the_microphone_closed(tmp_path: Path) -> None:
    async with _running(tmp_path, PRIVATE) as core:
        assert _microphone(core) is False
        assert core.config.privacy.capture.microphone is False


async def test_the_real_boot_closes_it_too(tmp_path: Path) -> None:
    core = NoxCore(_config(tmp_path), voice=False, profiles_dir=PROFILES_DIR)
    await asyncio.wait_for(core.start(), timeout=120)
    try:
        assert _microphone(core) is False
    finally:
        await asyncio.wait_for(core.stop(), timeout=30)


async def test_it_stays_closed_when_the_first_start_is_abandoned(tmp_path: Path) -> None:
    async with _running(tmp_path, PRIVATE):
        pass
    async with _running(tmp_path, PRIVATE) as again:
        assert _microphone(again) is False


async def test_a_yes_opens_it_and_survives_a_restart(tmp_path: Path) -> None:
    async with _running(tmp_path, PRIVATE, SETTINGS) as core:
        result = await _config_set(core, {"privacy.capture.microphone": True})
        assert "privacy.capture.microphone" in result["applied"]
        assert _microphone(core) is True
    async with _running(tmp_path, PRIVATE) as again:
        assert _microphone(again) is True


async def test_an_installation_that_has_run_before_keeps_its_microphone(tmp_path: Path) -> None:
    async with _running(tmp_path):  # a start from before this rule: nothing was asked
        pass
    async with _running(tmp_path, PRIVATE) as again:
        assert _microphone(again) is True


async def test_an_installation_that_switched_it_off_stays_off(tmp_path: Path) -> None:
    async with _running(tmp_path) as before:
        assert before.security is not None
        await before.security.privacy.set_capture(microphone=False, by="dashboard")
    async with _running(tmp_path, PRIVATE) as again:
        assert _microphone(again) is False


async def test_an_answer_given_at_setup_is_not_asked_over(tmp_path: Path, _user_yaml: Path) -> None:
    said = "privacy:\n  capture:\n    microphone: true\n"
    await asyncio.to_thread(_user_yaml.write_text, said, "utf-8")
    async with _running(tmp_path, PRIVATE) as core:
        assert _microphone(core) is True


async def test_a_person_with_a_name_is_past_the_first_start(tmp_path: Path) -> None:
    named = {"identity": {"user_display_name": "Mila"}}
    async with _running(tmp_path, PRIVATE, extra=named) as core:
        assert _microphone(core) is True


# ---- learning ------------------------------------------------------------------------------------


def _turn(core: NoxCore, text: str) -> None:
    assert core.orchestrator is not None and core.orchestrator.on_turn_complete is not None
    core.orchestrator.on_turn_complete(text, "Verstanden.")


def _pending(core: NoxCore) -> int:
    return len(core.extensions["memory"].capture._pending)  # noqa: SLF001 - what waits to be learned


async def test_switching_learning_off_takes_effect_without_a_restart(tmp_path: Path) -> None:
    async with _running(tmp_path, MEMORY, SETTINGS) as core:
        _turn(core, "Ich spiele gern Schach.")
        assert _pending(core) == 1

        result = await _config_set(core, {"memory.capture_enabled": False})

        assert result["applied"] == ["memory.capture_enabled"]
        assert result["restart_required"] == []
        assert _pending(core) == 0  # what waited is not learned either
        _turn(core, "Mein Hund heißt Krümel.")
        assert _pending(core) == 0


async def test_switching_learning_on_takes_effect_without_a_restart(tmp_path: Path) -> None:
    off = {"memory": {"capture_enabled": False}}
    async with _running(tmp_path, MEMORY, SETTINGS, extra=off) as core:
        _turn(core, "Ich spiele gern Schach.")
        assert _pending(core) == 0

        await _config_set(core, {"memory.capture_enabled": True})

        _turn(core, "Ich spiele gern Schach.")
        assert _pending(core) == 1


async def test_an_existing_installation_goes_on_learning_as_before(tmp_path: Path) -> None:
    async with _running(tmp_path):
        pass
    async with _running(tmp_path, PRIVATE, MEMORY) as again:
        _turn(again, "Ich spiele gern Schach.")
        assert _pending(again) == 1
