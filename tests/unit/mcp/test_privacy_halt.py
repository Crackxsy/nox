"""Going private interrupts the answer in progress even when ending the open turns fails."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from nox.mcp.install import McpRuntime


async def test_the_answer_is_interrupted_although_ending_the_turns_fails() -> None:
    halted: list[bool] = []

    class Loop:
        async def end_all(self) -> None:
            raise RuntimeError("a turn did not end")

    provider: Any = SimpleNamespace(conversation=SimpleNamespace(halt=lambda: halted.append(True)))
    runtime = McpRuntime(
        None,  # type: ignore[arg-type]
        provider,
        cloud_allowed=lambda: False,
        tool_loop=lambda: Loop(),  # type: ignore[arg-type,return-value]
    )

    with pytest.raises(RuntimeError):
        await runtime._on_privacy(None)  # type: ignore[arg-type]

    assert halted == [True]
