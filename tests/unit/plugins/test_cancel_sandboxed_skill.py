"""A self-built skill runs behind a relay and pipes: a cancelled call is passed on there too."""

from __future__ import annotations

import asyncio
import io
import json
from typing import Any

import pytest

from nox.skills.worker_launch import SandboxedWorker
from nox.worker.stdio import StdioClient

pytestmark = pytest.mark.timeout(30)


class Process:
    pid = 1

    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    async def send(self, data: bytes) -> None:
        self.sent.append(json.loads(data))


class Client:
    def __init__(self) -> None:
        self.handlers: dict[str, Any] = {}

    def handle(self, name: str, handler: Any) -> None:
        self.handlers[name] = handler


async def test_the_relay_passes_the_cancellation_to_the_skill() -> None:
    process = Process()
    worker = SandboxedWorker(process, Client(), "dice")  # type: ignore[arg-type]
    call = asyncio.create_task(worker._to_worker("tool.call")({"name": "dice.roll"}))
    await asyncio.sleep(0.05)

    call.cancel()
    await asyncio.wait({call})
    await asyncio.sleep(0.05)

    assert [m["t"] for m in process.sent] == ["req", "cancel"]
    assert process.sent[1]["id"] == process.sent[0]["id"]


async def test_the_skill_worker_cancels_the_named_call_only() -> None:
    out = io.BytesIO()
    client = StdioClient(io.BytesIO(), out)
    cancelled: list[str] = []
    release = asyncio.Event()

    async def handler(payload: dict[str, Any], _req: Any) -> dict[str, Any]:
        try:
            await release.wait()
        except asyncio.CancelledError:
            cancelled.append(payload["name"])
            raise
        return {"name": payload["name"]}

    client.handle("tool.call", handler)
    for rid in ("c1", "c2"):
        client._dispatch({"t": "req", "id": rid, "name": "tool.call", "payload": {"name": rid}})
    await asyncio.sleep(0.05)

    client._dispatch({"t": "cancel", "id": "c1"})
    client._dispatch({"t": "cancel", "id": "never-sent"})
    await asyncio.sleep(0.05)
    release.set()
    await asyncio.sleep(0.05)

    assert cancelled == ["c1"]
    answers = [json.loads(line) for line in out.getvalue().splitlines()]
    assert [a["id"] for a in answers] == ["c2"]
