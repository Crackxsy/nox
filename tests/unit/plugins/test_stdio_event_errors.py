"""A plugin's event handler that raises leaves a log line."""

from __future__ import annotations

from typing import Any

import pytest

from nox.ipc.protocol import Envelope, Kind, Source
from nox.worker import stdio


async def test_a_raising_event_handler_is_logged(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[str, dict[str, Any]]] = []

    class Log:
        def exception(self, event: str, **fields: Any) -> None:
            seen.append((event, fields))

    monkeypatch.setattr(stdio, "log", Log(), raising=False)

    def broken(_env: Envelope) -> None:
        raise RuntimeError("boom")

    env = Envelope(kind=Kind.EVENT, name="security.panic", src=Source(role="core", id="core"))
    await stdio._call(broken, env)

    assert seen == [("plugin.event_handler_failed", {"name": "security.panic"})]
