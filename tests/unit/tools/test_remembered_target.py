"""A remembered "allow" covers the thing it was given for - that file, device or recipient."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from pydantic import BaseModel

from nox.security.model import Decision, Risk
from nox.security.permissions import DefaultPermissionEngine
from nox.tools.executor import ERR_CONFIRM_REQUIRED, ToolExecutor
from nox.tools.registry import ToolRegistry, ToolSpec


class FileArgs(BaseModel):
    path: str
    text: str = ""


class DeviceArgs(BaseModel):
    """A tool without a `targets` function, like every plugin tool."""

    entity_ids: list[str]
    brightness_pct: int | None = None


class MessageArgs(BaseModel):
    chat_id: str
    text: str = ""
    message: str = ""


async def _done(_payload: dict[str, Any]) -> dict[str, Any]:
    return {}


@pytest.fixture
def confirm_timeout_s() -> float:
    return 30.0


@pytest.fixture
def executor(
    registry: ToolRegistry, engine: DefaultPermissionEngine, audit: Any, bus: Any, killswitch: Any
) -> ToolExecutor:
    for name, model, targets in (
        ("file.write", FileArgs, lambda payload: str(payload.get("path") or "")),
        ("home.light", DeviceArgs, None),
        ("telegram.send", MessageArgs, None),
        ("dice.send", MessageArgs, None),  # a made-up self-built tool
    ):
        registry.register(
            ToolSpec(
                name=name,
                description=name,
                input_model=model,
                risk=Risk.MEDIUM,
                handler=_done,
                targets=targets,
            )
        )
    return ToolExecutor(registry, engine, audit, bus, killswitch)


async def _asked(
    executor: ToolExecutor,
    engine: DefaultPermissionEngine,
    name: str,
    arguments: dict[str, Any],
    *,
    remember: bool = False,
) -> bool:
    """Run one call, answer "allow" if it asks, and say whether it asked."""
    call = asyncio.ensure_future(executor.call("companion", name, arguments, mode="companion"))
    while not call.done() and not engine.pending():  # noqa: ASYNC110 - no event to wait on
        await asyncio.sleep(0)
    asked = bool(engine.pending())
    for grant_id in engine.pending():
        engine.reply(grant_id, Decision.ALLOW, remember=remember)
    assert (await call).ok
    return asked


@pytest.mark.parametrize(
    ("name", "first", "same", "other"),
    [
        (
            "file.write",
            {"path": "notes/shopping.txt", "text": "milk"},
            {"path": "notes/shopping.txt", "text": "bread"},
            {"path": "notes/diary.txt", "text": "milk"},
        ),
        (
            "home.light",
            {"entity_ids": ["light.desk"]},
            {"entity_ids": ["light.desk"], "brightness_pct": 20},
            {"entity_ids": ["light.bedroom"]},
        ),
        (
            "home.light",
            {"entity_ids": ["light.desk", "light.shelf"]},
            {"entity_ids": ["light.shelf", "light.desk"]},
            {"entity_ids": ["light.desk", "light.shelf", "light.hall"]},
        ),
        (
            "telegram.send",
            {"chat_id": "club", "text": "hello"},
            {"chat_id": "club", "text": "see you"},
            {"chat_id": "boss", "text": "hello"},
        ),
        # Nothing is known about a foreign tool's arguments: each of them counts.
        (
            "dice.send",
            {"chat_id": "club", "text": "hello"},
            {"chat_id": "club", "text": "hello"},
            {"chat_id": "club", "text": "see you"},
        ),
        (
            "dice.send",
            {"chat_id": "club", "message": "hello"},
            {"chat_id": "club", "message": "hello"},
            {"chat_id": "club", "message": "see you"},
        ),
    ],
)
async def test_a_remembered_allow_covers_only_that_target(
    executor: ToolExecutor,
    engine: DefaultPermissionEngine,
    name: str,
    first: dict[str, Any],
    same: dict[str, Any],
    other: dict[str, Any],
) -> None:
    assert await _asked(executor, engine, name, first, remember=True)
    assert not await _asked(executor, engine, name, same)
    assert await _asked(executor, engine, name, other)


@pytest.mark.parametrize(
    ("name", "arguments"),
    [
        ("telegram.send", {"chat_id": "club", "text": "hello"}),
        ("shell.run", {"path": f"cmd:tool#{'a' * 16} argv={'b' * 32} tool build"}),
    ],
)
async def test_a_remembered_allow_is_not_used_where_nobody_can_be_asked(
    executor: ToolExecutor,
    engine: DefaultPermissionEngine,
    registry: ToolRegistry,
    name: str,
    arguments: dict[str, Any],
) -> None:
    ran: list[dict[str, Any]] = []

    async def handler(payload: dict[str, Any]) -> dict[str, Any]:
        ran.append(payload)
        return {}

    if name == "shell.run":
        registry.register(
            ToolSpec(
                name=name,
                description=name,
                input_model=FileArgs,
                risk=Risk.HIGH,
                handler=handler,
                targets=lambda payload: str(payload.get("path") or ""),
            )
        )
    assert await _asked(executor, engine, name, arguments, remember=True)
    assert not await _asked(executor, engine, name, arguments), "remembered for the chat"
    ran.clear()

    result = await executor.call(
        "plugin", name, arguments, mode="companion", origin="plugin", interactive=False
    )

    assert result.ok is False
    assert result.error == ERR_CONFIRM_REQUIRED
    assert ran == [] and engine.pending() == []
