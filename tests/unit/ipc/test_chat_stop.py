"""Stopping an answer from the chat: the request that was waiting for it is still answered."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any, cast

import pytest

from nox.ipc.errors import ERR_UNAVAILABLE, IpcError
from nox.ipc.handlers.core import ChatSend, CoreHandlers
from tests.unit.fakes import make_orchestrator, wait_until


async def _no_stream(_payload: dict[str, Any], _done: bool = False) -> None:
    return None


def _handlers(orchestrator: object) -> CoreHandlers:
    registry = SimpleNamespace(policy=SimpleNamespace(chat_untrusted=lambda _client: False))
    core = SimpleNamespace(orchestrator=orchestrator, registry=registry)
    return CoreHandlers(cast(Any, core))


def _context() -> Any:
    return SimpleNamespace(
        client_id="dashboard:1", role="dashboard", client=None, stream=_no_stream
    )


async def test_a_stopped_answer_is_still_answered_to_the_page_that_waits() -> None:
    orch, _, router, _, _ = make_orchestrator()
    await orch.start()
    handlers = _handlers(orch)
    router.delay = 30.0
    waiting = asyncio.create_task(handlers.chat_send(_context(), ChatSend(text="Erzähl etwas")))
    await wait_until(lambda: bool(router.requests), what="the model is asked")

    await asyncio.wait_for(handlers.chat_send(_context(), ChatSend(text="Stopp")), 1.0)

    with pytest.raises(IpcError) as stopped:
        await asyncio.wait_for(waiting, 0.5)
    assert stopped.value.code == ERR_UNAVAILABLE
    assert stopped.value.details == {"reason": "stopped"}
    await orch.stop()


async def test_a_request_that_is_given_up_itself_stays_cancelled() -> None:
    orch, _, router, _, _ = make_orchestrator()
    await orch.start()
    router.delay = 30.0
    waiting = asyncio.create_task(
        _handlers(orch).chat_send(_context(), ChatSend(text="Erzähl etwas"))
    )
    await wait_until(lambda: bool(router.requests), what="the model is asked")

    waiting.cancel()  # the connection is gone

    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(waiting, 1.0)
    await orch.stop()
