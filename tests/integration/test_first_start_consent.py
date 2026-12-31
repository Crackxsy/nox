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
from nox.core.state import PrivacyMode
from nox.memory.capture import note_turn_text, turn_origin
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


@asynccontextmanager
async def _before_this_rule(tmp_path: Path, *installers: Any) -> AsyncIterator[NoxCore]:
    """A start by a Nox from before the rule: a session, and nobody asked anything."""

    async def nothing(_core: Any) -> None:
        return None

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("nox.app.keep_microphone_closed_until_asked", nothing, raising=False)
        async with _running(tmp_path, *installers) as core:
            yield core


async def _say_at_setup(path: Path, microphone: bool) -> None:
    said = f"privacy:\n  capture:\n    microphone: {str(microphone).lower()}\n"
    await asyncio.to_thread(path.write_text, said, "utf-8")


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


async def test_a_first_start_that_dies_after_its_session_is_still_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def die(_core: NoxCore) -> None:
        raise RuntimeError("power cut")

    with monkeypatch.context() as patch:
        patch.setattr(NoxCore, "_start_voice_worker", die)
        core = NoxCore(_config(tmp_path), voice=False, profiles_dir=PROFILES_DIR, extensions=False)
        with pytest.raises(RuntimeError):
            await core.start()
        await core.stop()

    async with _running(tmp_path, PRIVATE) as again:
        assert _microphone(again) is False


async def test_it_does_not_hang_on_any_extension(tmp_path: Path) -> None:
    async with _running(tmp_path) as core:  # "private" could not be installed
        assert _microphone(core) is False
    async with _running(tmp_path, PRIVATE) as again:
        assert _microphone(again) is False


async def test_the_next_start_shows_it_as_off_everywhere(tmp_path: Path) -> None:
    async with _running(tmp_path, SETTINGS):
        pass
    async with _running(tmp_path, SETTINGS) as again:
        assert again.config.privacy.capture.microphone is False
        values = again.extensions["settings"].editor.values()
        assert values["privacy.capture.microphone"] is False


async def test_a_yes_given_later_at_setup_opens_it(tmp_path: Path, _user_yaml: Path) -> None:
    async with _running(tmp_path, PRIVATE):
        pass
    await _say_at_setup(_user_yaml, True)  # what `nox onboard` writes
    async with _running(tmp_path) as again:
        assert _microphone(again) is True
    await asyncio.to_thread(_user_yaml.unlink)
    async with _running(tmp_path) as later:  # the question stays answered
        assert _microphone(later) is True


async def test_an_off_chosen_in_nox_outlasts_a_yes_at_setup(
    tmp_path: Path, _user_yaml: Path
) -> None:
    async with _running(tmp_path) as core:
        assert core.security is not None
        await core.security.privacy.set_capture(microphone=False, by="dashboard")
    await _say_at_setup(_user_yaml, True)
    async with _running(tmp_path) as again:
        assert _microphone(again) is False


async def test_other_switches_do_not_answer_the_microphone_question(tmp_path: Path) -> None:
    async with _running(tmp_path) as core:
        assert core.security is not None
        await core.security.privacy.set_capture(screen=False, by="dashboard")
    async with _running(tmp_path) as again:
        assert _microphone(again) is False


async def test_an_installation_that_has_run_before_keeps_its_microphone(tmp_path: Path) -> None:
    async with _before_this_rule(tmp_path):
        pass
    async with _running(tmp_path, PRIVATE) as again:
        assert _microphone(again) is True


async def test_an_installation_that_switched_it_off_stays_off(tmp_path: Path) -> None:
    async with _before_this_rule(tmp_path) as before:
        assert before.security is not None
        await before.security.privacy.set_capture(microphone=False, by="dashboard")
    async with _running(tmp_path, PRIVATE) as again:
        assert _microphone(again) is False


async def test_an_answer_given_at_setup_is_not_asked_over(tmp_path: Path, _user_yaml: Path) -> None:
    said = "privacy:\n  capture:\n    microphone: true\n"
    await asyncio.to_thread(_user_yaml.write_text, said, "utf-8")
    async with _running(tmp_path, PRIVATE) as core:
        assert _microphone(core) is True


async def test_a_name_alone_is_no_yes(tmp_path: Path) -> None:
    named = {"identity": {"user_display_name": "Mila"}}
    async with _running(tmp_path, PRIVATE, extra=named) as core:
        assert _microphone(core) is False


async def test_an_installation_whose_database_was_lost_keeps_its_microphone(tmp_path: Path) -> None:
    database = tmp_path / "database_dir"
    await asyncio.to_thread(database.mkdir)
    await asyncio.to_thread((database / "nox.db").write_bytes, b"no longer a database" * 100)
    async with _running(tmp_path) as core:
        assert _microphone(core) is True


async def test_the_question_is_on_disk_before_anyone_can_connect(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def taken(_core: NoxCore) -> None:
        raise RuntimeError("port in use")

    monkeypatch.setattr(NoxCore, "_build_ipc", taken)
    core = NoxCore(_config(tmp_path), voice=False, profiles_dir=PROFILES_DIR, extensions=False)
    with pytest.raises(RuntimeError):
        await core.start()
    await core.stop()

    kept = await asyncio.to_thread((tmp_path / "data_dir" / "privacy.json").read_text, "utf-8")
    assert '"awaiting_microphone":true' in kept


@pytest.mark.parametrize("during", ["panic", "a privacy level"])
async def test_a_choice_made_during_the_first_boot_does_not_answer_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, during: str
) -> None:
    real = NoxCore._build_health

    async def health(core: NoxCore) -> None:  # the hub is up by now
        await real(core)
        assert core.security is not None
        if during == "panic":
            await core.security.killswitch.panic(by="user")
        else:
            await core.security.privacy.set_mode(PrivacyMode.PRIVATE, by="dashboard")
        await core.security.privacy.flush()

    with monkeypatch.context() as patch:
        patch.setattr(NoxCore, "_build_health", health)
        async with _running(tmp_path):
            pass
    async with _running(tmp_path) as again:
        assert _microphone(again) is False


@pytest.mark.parametrize("answered_first", [False, True])
async def test_a_no_at_setup_keeps_the_question_closed(
    tmp_path: Path, _user_yaml: Path, answered_first: bool
) -> None:
    if not answered_first:
        async with _running(tmp_path):
            pass
    await _say_at_setup(_user_yaml, False)
    async with _running(tmp_path) as core:
        assert _microphone(core) is False
    await asyncio.to_thread(_user_yaml.unlink)
    async with _running(tmp_path) as later:
        assert _microphone(later) is False


@pytest.mark.parametrize("value", ["null", "maybe", "'yes'", "1", "[]"])
async def test_only_a_plain_yes_at_setup_opens_it(
    tmp_path: Path, _user_yaml: Path, value: str
) -> None:
    said = f"privacy:\n  capture:\n    microphone: {value}\n"
    await asyncio.to_thread(_user_yaml.write_text, said, "utf-8")
    async with _running(tmp_path):
        pass
    await asyncio.to_thread(_user_yaml.unlink)
    async with _running(tmp_path) as later:
        assert _microphone(later) is False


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
    async with _before_this_rule(tmp_path):
        pass
    async with _running(tmp_path, PRIVATE, MEMORY) as again:
        _turn(again, "Ich spiele gern Schach.")
        assert _pending(again) == 1


async def _write_tool(core: NoxCore, text: str, *, said: str) -> dict[str, Any]:
    """`memory.write` as the model calls it, inside a turn with these words."""
    tool = core.tool_registry.get("memory.write")
    assert tool is not None

    async def turn() -> dict[str, Any]:
        with turn_origin("voice"):
            note_turn_text(said)
            return await asyncio.create_task(tool.handler({"text": text}))

    return await asyncio.create_task(turn())


async def test_with_learning_off_the_model_cannot_note_on_its_own(tmp_path: Path) -> None:
    async with _running(tmp_path, MEMORY, SETTINGS) as core:
        await _config_set(core, {"memory.capture_enabled": False})

        refused = await _write_tool(core, "Mila spielt gern Schach.", said="Was spiele ich gern?")
        asked = await _write_tool(core, "Mila mag Tee.", said="Merk dir, dass ich Tee mag.")

        assert refused["ok"] is False
        assert asked["ok"] is True
