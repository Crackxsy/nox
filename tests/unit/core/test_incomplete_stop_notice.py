"""A stop that did not end everything is reported, whoever asked for it. The shell reads the answer
to its own stop and warns itself."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any, cast

import pytest

from nox import app
from nox.core.bus import AsyncEventBus
from nox.core.config import NoxConfig
from nox.core.events import E, Event
from nox.ipc.handlers.core import CoreHandlers, SecurityKill
from nox.security.killswitch import KillSwitchService


class Relay:
    def __init__(self) -> None:
        self.calls = 0

    async def stop_incomplete(self) -> None:
        self.calls += 1


@pytest.mark.parametrize("broken", [True, False])
@pytest.mark.parametrize("asked_by", ["voice", "panic", "dashboard", "shell"])
async def test_an_incomplete_stop_is_reported(asked_by: str, broken: bool) -> None:
    core = app.NoxCore(NoxConfig(), voice=False, extensions=False)
    killswitch = KillSwitchService(bus=AsyncEventBus())

    async def hook() -> None:
        if broken:
            raise RuntimeError("still running")

    killswitch.register_stop_hook("probe", hook)
    relay = Relay()
    core.security = cast("Any", SimpleNamespace(killswitch=killswitch))
    core.extensions = cast("Any", {"proactive": SimpleNamespace(safety=relay)})

    if asked_by == "voice":
        await core._on_kill_phrase(Event(name=E.VOICE_KILL_PHRASE, payload={}))
    elif asked_by == "panic":
        await core.panic_report(by="hotkey")
    else:
        handlers = CoreHandlers.__new__(CoreHandlers)
        handlers._core = core
        context = cast("Any", SimpleNamespace(role=asked_by))
        await handlers.kill(context, SecurityKill(reason="user"))
    await asyncio.gather(*core._tasks)

    assert relay.calls == (1 if broken and asked_by != "shell" else 0)
