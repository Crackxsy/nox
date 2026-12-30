"""`chat.send` and `mode.set` at the request boundary: bounded text, the PIN when it is due."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest
from pydantic import ValidationError

from nox.core.state import Mode
from nox.ipc.errors import ERR_PERMISSION, IpcError
from nox.ipc.handlers.core import ChatSend, CoreHandlers, ModeSet
from nox.security.gate import PinRequiredError
from nox.security.model import Profile


def test_chat_text_is_bounded() -> None:
    assert ChatSend(text="a" * 16_000).text
    with pytest.raises(ValidationError, match="at most 16000"):
        ChatSend(text="a" * 16_001)


class Gate:
    def is_required(self) -> bool:
        return True

    async def require(self, pin: str | None, *, action: str, by: str) -> None:
        if pin != "4711":
            raise PinRequiredError(action, f"{action} requires the security PIN")


class Engine:
    def __init__(self) -> None:
        self.active = "offline"

    def set_profile(self, profile_id: str, *, by: str) -> None:
        self.active = profile_id

    def active_profile(self) -> Profile:
        return PROFILES[self.active]


class Recorder:
    mode = "companion"

    def get(self, _path: str) -> str:
        return self.mode

    async def update(self, _path: str, value: str, *, reason: str) -> None:
        self.mode = value

    async def publish(self, _event: object) -> None:
        return None


PROFILES = {
    "offline": Profile(id="offline", rules=[], cloud_allowed=False),
    "companion": Profile(id="companion", rules=[]),
}


async def test_leaving_the_offline_setup_over_ipc_needs_the_pin() -> None:
    engine, recorder = Engine(), Recorder()
    core = SimpleNamespace(
        state=recorder,
        bus=recorder,
        security=SimpleNamespace(engine=engine, gate=Gate(), profiles=PROFILES),
        config=SimpleNamespace(
            security=SimpleNamespace(profile="offline", egress_allowlist=[], loopback_allowlist=[]),
            identity=SimpleNamespace(ui_language="en"),
        ),
    )
    handlers = CoreHandlers(cast("Any", core))
    ctx = cast("Any", SimpleNamespace(role="dashboard"))
    with pytest.raises(IpcError) as refused:
        await handlers.mode_set(ctx, ModeSet(mode=Mode.COMPANION))
    assert refused.value.code == ERR_PERMISSION
    assert engine.active == "offline"
    reply = await handlers.mode_set(ctx, ModeSet(mode=Mode.COMPANION, pin="4711"))
    assert reply["profile"] == "companion"
