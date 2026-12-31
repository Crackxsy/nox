"""`security.pin.set`: how a PIN gets set, changed and removed outside Nox OS."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
import yaml

from nox.core.config import NoxConfig
from nox.ipc.errors import ERR_PERMISSION, ERR_VALIDATION, IpcError
from nox.ipc.handlers.core import CoreHandlers, SecurityPinSet
from nox.lan import terminal
from nox.lan.terminal import PairingError
from nox.security.secrets import InMemorySecretStore, PinManager

CTX = cast("Any", SimpleNamespace(role="shell"))


@pytest.fixture(autouse=True)
def user_yaml(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "user.yaml"
    monkeypatch.setenv("NOX_USER_CONFIG", str(path))
    return path


class Listener:
    enabled = True
    stopped = False

    async def stop(self) -> None:
        self.stopped = True


def setup(core_out: list[Any] | None = None) -> tuple[CoreHandlers, PinManager]:
    pin = PinManager(InMemorySecretStore(), prefer_argon2=False)
    config = NoxConfig()
    config.ipc.lan.enabled = True
    config.desktop.computer_use.enabled = True
    core = SimpleNamespace(
        security=SimpleNamespace(pin=pin), config=config, lan_runtime=Listener(), bus=None
    )
    if core_out is not None:
        core_out.append(core)
    return CoreHandlers(cast("Any", core)), pin


async def call(handlers: CoreHandlers, current: str = "", new: str = "") -> None:
    await handlers.pin_set(CTX, SecurityPinSet(current_pin=current, new_pin=new))


async def refusal(handlers: CoreHandlers, current: str, new: str) -> tuple[str, str]:
    with pytest.raises(IpcError) as caught:
        await call(handlers, current, new)
    return caught.value.code, str(caught.value.details["reason"])


async def test_a_first_pin_needs_no_proof_and_a_change_needs_the_old_one() -> None:
    handlers, pin = setup()
    await call(handlers, new="first-111")
    assert pin.verify_pin("first-111").ok

    assert await refusal(handlers, "wrong-000", "other-222") == (ERR_PERMISSION, "wrong_pin")
    assert await refusal(handlers, "", "") == (ERR_PERMISSION, "wrong_pin")
    await call(handlers, "first-111", "other-222")
    assert pin.verify_pin("other-222").ok

    await call(handlers, "other-222")
    assert not pin.is_set()


async def test_a_short_pin_is_refused_and_guessing_is_locked_out() -> None:
    handlers, pin = setup()
    assert await refusal(handlers, "", "123") == (ERR_VALIDATION, "too_short")
    assert not pin.is_set()

    await call(handlers, new="first-111")
    for _ in range(5):
        await refusal(handlers, "wrong-000", "other-222")
    assert await refusal(handlers, "first-111", "other-222") == (ERR_PERMISSION, "locked")


async def test_removing_the_pin_switches_off_the_network_and_computer_control(
    user_yaml: Path,
) -> None:
    cores: list[Any] = []
    handlers, pin = setup(cores)
    core = cores[0]
    await call(handlers, new="first-111")
    await call(handlers, "first-111", "other-222")  # a change switches nothing off
    assert core.config.ipc.lan.enabled and not core.lan_runtime.stopped

    await call(handlers, "other-222")
    assert not pin.is_set()
    assert not core.config.ipc.lan.enabled and not core.config.desktop.computer_use.enabled
    assert core.lan_runtime.stopped and not core.lan_runtime.enabled
    written = yaml.safe_load(await asyncio.to_thread(user_yaml.read_text, "utf-8"))
    assert written["ipc"]["lan"] == {"enabled": False, "allow_public_clients": False}
    assert written["desktop"]["computer_use"] == {"enabled": False}


async def test_the_pin_stays_when_the_switches_cannot_be_saved(user_yaml: Path) -> None:
    handlers, pin = setup()
    await call(handlers, new="first-111")
    await asyncio.to_thread(user_yaml.write_text, "a: [unclosed", "utf-8")
    with pytest.raises(IpcError) as caught:
        await call(handlers, "first-111")
    assert caught.value.details["reason"] == "not_saved"
    assert pin.verify_pin("first-111").ok


async def test_a_pin_missing_from_the_secret_store_names_the_way_out() -> None:
    handlers, pin = setup()
    await call(handlers, new="first-111")
    pin._store = InMemorySecretStore()  # the configured secret store changed

    for current, new in (("first-111", "other-222"), ("first-111", ""), ("", "other-222")):
        with pytest.raises(IpcError) as caught:
            await call(handlers, current, new)
        assert caught.value.code == ERR_PERMISSION
        assert caught.value.details["reason"] == "not_in_store"
        assert "nox pin reset" in caught.value.message
    assert pin.is_set()


@pytest.mark.parametrize("language", ["de", "en"])
def test_the_command_line_passes_the_way_out_on(
    language: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def core(_dir: Path, method: str, _payload: Any, _text: Any) -> dict[str, Any]:
        if method == "security.pin.status":
            return {"configured": True}
        raise IpcError(ERR_PERMISSION, "English from the core", details={"reason": "not_in_store"})

    monkeypatch.setattr(terminal, "_call", core)
    with pytest.raises(PairingError, match="nox pin reset") as caught:
        terminal.pin_in_terminal(
            tmp_path, remove=True, ask_pin=lambda _prompt: "first-111", language=language
        )
    assert "English from the core" not in str(caught.value)
