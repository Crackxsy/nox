"""`mode.set` never switches without the PIN because its first check of the profile failed."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest

from nox.core.config import NoxConfig
from nox.core.modes import ModeSwitchError
from nox.core.state import Mode
from nox.ipc.errors import ERR_UNAVAILABLE, IpcError
from nox.ipc.handlers import core as handlers_core
from nox.ipc.handlers.core import CoreHandlers, ModeSet


class FlakyGuard:
    """The profile cannot be read on the first look; on the second it needs the PIN."""

    def __init__(self) -> None:
        self.calls = 0

    def needs_pin(self, _engine: Any, _profile_id: str) -> bool:
        self.calls += 1
        if self.calls == 1:
            raise ModeSwitchError("profile cannot be loaded")
        return True


@pytest.mark.parametrize("pin", [None, "2468"])
async def test_a_failed_first_look_authorises_nothing(
    pin: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    changes: list[str] = []
    guard = FlakyGuard()
    monkeypatch.setattr(handlers_core, "guard_for", lambda _security, _config: guard)
    engine = SimpleNamespace(
        active_profile=lambda: SimpleNamespace(id="offline"),
        set_profile=lambda profile_id, **_kw: changes.append(profile_id),
    )

    async def require(*_args: Any, **_kw: Any) -> None:
        raise AssertionError("the PIN was not checked, so it must not count")

    async def record(*args: Any, **_kw: Any) -> None:
        changes.append(str(args[0]))

    core = SimpleNamespace(
        config=NoxConfig(),
        security=SimpleNamespace(engine=engine, gate=SimpleNamespace(require=require)),
        state=SimpleNamespace(get=lambda _path: "idle", update=record),
        bus=SimpleNamespace(publish=record),
    )
    handlers = CoreHandlers.__new__(CoreHandlers)
    handlers._core = cast("Any", core)
    request = ModeSet(mode=Mode.STREAM, **({} if pin is None else {"pin": pin}))

    with pytest.raises(IpcError) as refused:
        await handlers.mode_set(cast("Any", SimpleNamespace(role="shell")), request)

    assert refused.value.code == ERR_UNAVAILABLE
    assert guard.calls == 2
    assert changes == []
