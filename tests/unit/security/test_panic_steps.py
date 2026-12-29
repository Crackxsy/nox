"""Each step of a panic is taken although another one fails."""

from __future__ import annotations

from typing import Any

from nox.security.killswitch import KillSwitchService


async def test_a_failing_privacy_step_does_not_skip_the_next() -> None:
    calls: list[str] = []

    class Privacy:
        async def set_mode(self, mode: Any, *, by: str) -> None:
            raise OSError("not writable")

        async def set_panic(self, on: bool, *, by: str) -> None:
            calls.append(f"panic={on}")

    await KillSwitchService(privacy=Privacy()).panic(by="hotkey")  # type: ignore[arg-type]

    assert calls == ["panic=True"]
