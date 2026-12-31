"""`nox pin reset`: a forgotten PIN never locks the owner out, and only someone at the machine
can use the way back."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from nox.app import DEFAULTS_PATH
from nox.core.config import NoxConfig, load_config
from nox.data.db import Database
from nox.pin_reset import CONFIRM_WORD, PinResetError, nox_is_running, reset_pin
from nox.security.pin_attempts import SqlitePinAttemptStore
from nox.security.secrets import InMemorySecretStore, PinManager
from tests._ports import free_port_base
from tests.integration.test_stop_survives_restart import (
    PIN,
    _assert_stopped,
    _config,
    _resume,
    running,
)

SRC = Path(__file__).resolve().parents[2] / "src" / "nox"


def _with_pin() -> InMemorySecretStore:
    secrets = InMemorySecretStore()
    PinManager(secrets, prefer_argon2=False).set_pin(PIN, by="test")
    return secrets


def _reset(
    config: NoxConfig,
    secrets: InMemorySecretStore,
    *,
    typed: str = CONFIRM_WORD["en"],
    interactive: bool = True,
    is_running: bool = False,
) -> list[str]:
    said: list[str] = []

    def ask(prompt: str) -> str:
        said.append(prompt)
        return typed

    reset_pin(
        config,
        language="en",
        ask=ask,
        say=said.append,
        interactive=lambda: interactive,
        running=lambda _config: is_running,
        secrets=secrets,
    )
    return said


async def test_a_forgotten_pin_does_not_keep_nox_stopped_for_good(tmp_path: Path) -> None:
    secrets = InMemorySecretStore()
    async with running(tmp_path, secrets) as core:
        assert core.security is not None
        core.security.pin.set_pin(PIN, by="test")
        await core.security.killswitch.panic(by="hotkey")

    said = _reset(_config(tmp_path), secrets)

    assert any("WARNING" in line for line in said)
    async with running(tmp_path, secrets) as core:
        assert core.security is not None
        _assert_stopped(core)  # the reset releases nothing
        assert core.security.killswitch.security_path
        assert not core.security.pin.is_set()
        assert await _resume(core) == {"ok": True}
        core.security.audit.flush()
        assert core.security.audit_store.verify_chain()
        assert any(
            entry.action == "pin.reset" and entry.actor == "owner-terminal"
            for entry in core.security.audit_store.entries(limit=1000)
        )


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"interactive": False}, "terminal"),
        ({"is_running": True}, "Stop Nox first"),
        ({"typed": "yes"}, "Nothing changed"),
        ({"typed": ""}, "Nothing changed"),
    ],
)
def test_the_reset_refuses(tmp_path: Path, kwargs: dict[str, object], message: str) -> None:
    secrets = _with_pin()

    with pytest.raises(PinResetError, match=message):
        _reset(_config(tmp_path), secrets, **kwargs)  # type: ignore[arg-type]

    assert PinManager(secrets, prefer_argon2=False).is_set()


def test_a_reset_switches_off_the_network_and_computer_control(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = tmp_path / "user.yaml"
    user.write_text("ipc:\n  lan:\n    enabled: true\n", encoding="utf-8")
    monkeypatch.setenv("NOX_USER_CONFIG", str(user))

    _reset(_config(tmp_path), _with_pin())

    written = yaml.safe_load(user.read_text(encoding="utf-8"))
    assert written["ipc"]["lan"] == {"enabled": False, "allow_public_clients": False}
    assert written["desktop"]["computer_use"] == {"enabled": False}


def test_the_pin_stays_when_the_switches_cannot_be_saved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = tmp_path / "user.yaml"
    user.write_text("a: [unclosed", encoding="utf-8")
    monkeypatch.setenv("NOX_USER_CONFIG", str(user))
    secrets = _with_pin()

    with pytest.raises(PinResetError, match="Nothing changed"):
        _reset(_config(tmp_path), secrets)

    assert PinManager(secrets, prefer_argon2=False).is_set()


def test_without_an_audit_entry_the_pin_stays(tmp_path: Path) -> None:
    secrets = _with_pin()
    (tmp_path / "database" / "nox.db").mkdir(parents=True)  # nothing can be written there

    with pytest.raises(PinResetError, match="audit log"):
        _reset(_config(tmp_path), secrets)

    assert PinManager(secrets, prefer_argon2=False).is_set()


def test_the_reset_is_the_way_out_after_the_secret_store_changed(tmp_path: Path) -> None:
    config = _config(tmp_path)
    path = Path(config.paths.database_dir) / "nox.db"

    def with_manager(secrets: InMemorySecretStore, *, set_pin: bool = False) -> bool:
        database = Database(path)
        try:
            attempts = SqlitePinAttemptStore(database.connection, lock=database.lock)
            pin = PinManager(secrets, attempts=attempts, prefer_argon2=False)
            if set_pin:
                pin.set_pin(PIN, by="test")
            return pin.is_set()
        finally:
            database.close()

    with_manager(InMemorySecretStore(), set_pin=True)

    said = _reset(config, InMemorySecretStore())  # a store without the PIN in it

    assert any("WARNING" in line for line in said)
    assert not with_manager(InMemorySecretStore())


async def test_a_running_nox_is_noticed(tmp_path: Path) -> None:
    ports = free_port_base()
    config = load_config(
        DEFAULTS_PATH,
        None,
        None,
        {
            "paths": {"runtime_dir": str(tmp_path / "runtime")},
            "ipc": {"port": ports, "http_port": ports + 1},
            "supervisor": {"control_port": free_port_base()},  # not the one of a real Nox
        },
    )
    assert not nox_is_running(config)
    async with running(tmp_path, InMemorySecretStore()):
        assert nox_is_running(config)  # found through the runtime file, whatever the port


def test_only_the_command_line_reaches_the_reset() -> None:
    """No IPC request, tool, plugin or model path: nothing else may import or name it."""
    users = sorted(
        path.relative_to(SRC).as_posix()
        for path in SRC.rglob("*.py")
        if path.name != "pin_reset.py" and "pin_reset" in path.read_text(encoding="utf-8")
    )

    assert users == ["cli.py"]
