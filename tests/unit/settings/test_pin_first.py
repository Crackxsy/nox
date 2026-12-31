"""Settings that let others in or let Nox act on the computer need a PIN to exist first, and
the list of plugins is a security setting."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from nox.core.config import NoxConfig
from nox.security.gate import SecurityChangeGate
from nox.security.secret_names import SecretStoreError
from nox.security.secrets import InMemorySecretStore, PinManager
from nox.settings.editor import ConfigEditor
from tests.unit.fakes import FakeBus
from tests.unit.settings.conftest import FakeAudit
from tests.unit.settings.test_config_editor import file_exists

PIN = "first-111"
SWITCHES = ("ipc.lan.enabled", "desktop.computer_use.enabled")


def _setup(
    config: NoxConfig, defaults: Path, user: Path, *, pin_set: bool, required: bool = True
) -> ConfigEditor:
    pin = PinManager(InMemorySecretStore(), prefer_argon2=False)
    if pin_set:
        pin.set_pin(PIN)
    return ConfigEditor(
        config=config,
        defaults_path=defaults,
        user_config_path=user,
        audit=FakeAudit(),
        bus=FakeBus(),
        gate=SecurityChangeGate(pin, required=required),
    )


@pytest.mark.parametrize("required", [True, False])
@pytest.mark.parametrize("path", SWITCHES)
async def test_it_cannot_be_switched_on_without_a_pin(
    config: NoxConfig, defaults_path: Path, user_config: Path, path: str, required: bool
) -> None:
    editor = _setup(config, defaults_path, user_config, pin_set=False, required=required)

    with pytest.raises(PermissionError, match="nox pin set"):
        await editor.apply({path: True, "voice.stt.wake_word": "Luna"}, by="dashboard")

    assert not file_exists(user_config)


@pytest.mark.parametrize("path", SWITCHES)
async def test_without_a_gate_it_cannot_be_switched_on(
    config: NoxConfig, defaults_path: Path, user_config: Path, path: str
) -> None:
    editor = ConfigEditor(config=config, defaults_path=defaults_path, user_config_path=user_config)

    with pytest.raises(PermissionError):
        await editor.apply({path: True}, by="voice")

    assert not file_exists(user_config)


@pytest.mark.parametrize("path", SWITCHES)
async def test_switching_off_never_needs_a_pin_to_exist(
    config: NoxConfig, defaults_path: Path, user_config: Path, path: str
) -> None:
    editor = _setup(config, defaults_path, user_config, pin_set=False)

    assert (await editor.apply({path: False}))["ok"] is True


@pytest.mark.parametrize("path", SWITCHES)
async def test_with_a_pin_it_is_switched_on_with_that_pin(
    config: NoxConfig, defaults_path: Path, user_config: Path, path: str
) -> None:
    editor = _setup(config, defaults_path, user_config, pin_set=True)

    with pytest.raises(PermissionError):
        await editor.apply({path: True})

    assert (await editor.apply({path: True}, pin=PIN))["ok"] is True


@pytest.mark.parametrize("value", [[], ["dice"]])
async def test_the_plugin_list_needs_the_pin(
    config: NoxConfig, defaults_path: Path, user_config: Path, value: Any
) -> None:
    editor = _setup(config, defaults_path, user_config, pin_set=True)

    with pytest.raises(PermissionError):
        await editor.apply({"plugins.enabled": value})

    assert not file_exists(user_config)


class Unreadable(InMemorySecretStore):
    def get(self, name: str) -> str | None:
        raise SecretStoreError("locked")


class Garbled(InMemorySecretStore):
    def get(self, name: str) -> str | None:
        return ""


@pytest.mark.parametrize("required", [True, False])
@pytest.mark.parametrize("store", [Unreadable, Garbled])
@pytest.mark.parametrize("path", SWITCHES)
async def test_a_pin_that_cannot_be_shown_to_exist_does_not_count(
    config: NoxConfig,
    defaults_path: Path,
    user_config: Path,
    path: str,
    store: type[InMemorySecretStore],
    required: bool,
) -> None:
    gate = SecurityChangeGate(PinManager(store(), prefer_argon2=False), required=required)
    editor = ConfigEditor(
        config=config, defaults_path=defaults_path, user_config_path=user_config, gate=gate
    )

    with pytest.raises(PermissionError, match="nox pin set"):
        await editor.apply({path: True}, pin=PIN)

    assert not file_exists(user_config)


async def test_with_a_pin_learning_is_switched_on_only_with_that_pin(
    config: NoxConfig, defaults_path: Path, user_config: Path
) -> None:
    editor = _setup(config, defaults_path, user_config, pin_set=True)

    with pytest.raises(PermissionError):
        await editor.apply({"memory.capture_enabled": True}, by="dashboard")
    assert not file_exists(user_config)

    assert (await editor.apply({"memory.capture_enabled": True}, pin=PIN))["ok"] is True


async def test_learning_is_switched_off_without_a_pin(
    config: NoxConfig, defaults_path: Path, user_config: Path
) -> None:
    editor = _setup(config, defaults_path, user_config, pin_set=True)

    assert (await editor.apply({"memory.capture_enabled": False}))["ok"] is True


@pytest.mark.parametrize("value", [1, "true", "on"])
async def test_anything_but_off_needs_the_pin_for_learning(
    config: NoxConfig, defaults_path: Path, user_config: Path, value: object
) -> None:
    """Fail closed: the PIN is asked before the type is looked at, whatever a reader would
    later make of the value."""
    editor = _setup(config, defaults_path, user_config, pin_set=True)

    with pytest.raises(PermissionError):
        await editor.apply({"memory.capture_enabled": value}, by="dashboard")
    assert not file_exists(user_config)
