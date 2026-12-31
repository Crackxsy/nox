"""The core tells a connecting voice worker whether Nox is muted."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest

from nox.core.config import NoxConfig
from nox.ipc.handlers.core import CoreHandlers, WorkerReady, WorkerRegister


def _handlers(muted: bool) -> CoreHandlers:
    worker = SimpleNamespace(client_id="worker:voice", registered=SimpleNamespace(set=lambda: None))
    core = SimpleNamespace(
        config=NoxConfig(),
        security=None,
        hub=SimpleNamespace(declare_services=lambda *_a: None),
        state=SimpleNamespace(get=lambda path: muted if path == "assistant.muted" else None),
        health=SimpleNamespace(run_once=lambda: None),
        workers=SimpleNamespace(attach=lambda *_a: worker, get=lambda _s: worker),
        spawn_task=lambda _c: None,
    )
    handlers = CoreHandlers.__new__(CoreHandlers)
    handlers._core = cast("Any", core)
    return handlers


@pytest.mark.parametrize("muted", [True, False])
async def test_register_and_ready_say_whether_nox_is_muted(muted: bool) -> None:
    handlers = _handlers(muted)
    ctx = cast("Any", SimpleNamespace(client_id="worker:voice", role="worker"))
    registered = await handlers.worker_register(ctx, WorkerRegister(service="voice", pid=1))
    ready = await handlers.worker_ready(ctx, WorkerReady(service="voice"))
    assert registered["muted"] is muted and ready["muted"] is muted
