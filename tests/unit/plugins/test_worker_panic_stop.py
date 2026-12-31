"""A plugin worker lets its plugin act on a panic before it stops, for a bounded time."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest

from nox.core.events import E
from nox.ipc.protocol import Envelope, Kind, Source
from nox.plugins.manifest import parse_manifest
from nox.worker import plugin as worker_module
from nox.worker.plugin import PluginWorker
from tests.unit.plugins.conftest import VALID_MANIFEST, write_manifest
from tests.unit.plugins.test_lifecycle import build


class Acting:
    def __init__(self, *, hangs: bool = False, result: bool = True) -> None:
        self.hangs, self.result = hangs, result
        self.calls = 0
        self.release = asyncio.Event()

    async def before_panic_stop(self) -> bool:
        self.calls += 1
        if self.hangs:
            await asyncio.Event().wait()
        await self.release.wait()
        return self.result


def _worker(plugin: Any) -> PluginWorker:
    worker = PluginWorker(
        client=object(),
        manifest=parse_manifest(VALID_MANIFEST),
        factory=None,
        panic_action=True,
    )
    worker.plugin = plugin
    return worker


def _kill(*, panic: bool) -> Envelope:
    return Envelope(
        kind=Kind.EVENT,
        name=E.SECURITY_KILL_SWITCH,
        src=Source(role="core", id="core"),
        payload={"by": "tray", "panic": panic},
    )


async def test_a_plain_stop_ends_at_once_and_asks_nothing() -> None:
    plugin = Acting()
    worker = _worker(plugin)
    await worker._on_kill_switch(_kill(panic=False))
    assert worker._stop.is_set() and plugin.calls == 0


@pytest.mark.parametrize(("result", "outcome"), [(True, "ok"), (False, "failed")])
async def test_a_panic_is_acknowledged_only_after_the_plugin_has_acted(
    result: bool, outcome: str
) -> None:
    plugin = Acting(result=result)
    worker = _worker(plugin)
    await worker._on_kill_switch(_kill(panic=True))
    stopping = asyncio.create_task(worker._on_plugin_stop({"reason": "panic"}))
    await asyncio.sleep(0.05)
    assert not stopping.done() and not worker._stop.is_set()

    plugin.release.set()
    answer = await asyncio.wait_for(stopping, timeout=1)

    assert answer["panic"] == outcome and worker._stop.is_set()
    assert plugin.calls == 1  # the event and `plugin.stop` share one action


async def test_the_stop_request_alone_is_enough_to_act() -> None:
    plugin = Acting()
    plugin.release.set()
    answer = await _worker(plugin)._on_plugin_stop({"reason": "panic"})
    assert answer["panic"] == "ok" and plugin.calls == 1


async def test_a_plugin_that_hangs_on_a_panic_is_not_waited_for(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(worker_module, "PANIC_ACTION_TIMEOUT_S", 0.05)
    worker = _worker(Acting(hangs=True))
    await worker._on_kill_switch(_kill(panic=True))
    answer = await asyncio.wait_for(worker._on_plugin_stop({"reason": "panic"}), timeout=1)
    assert answer["panic"] == "timeout" and worker._stop.is_set()


async def test_a_worker_that_is_never_told_to_stop_ends_after_its_action(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(worker_module, "PANIC_STOP_GRACE_S", 0.05)
    plugin = Acting()
    plugin.release.set()
    worker = _worker(plugin)
    await worker._on_kill_switch(_kill(panic=True))
    await asyncio.wait_for(worker._stop.wait(), timeout=1)


async def test_a_plugin_without_the_grant_ends_at_the_event_and_is_not_asked() -> None:
    plugin = Acting()
    plugin.release.set()
    worker = PluginWorker(client=object(), manifest=parse_manifest(VALID_MANIFEST), factory=None)
    worker.plugin = plugin

    await worker._on_kill_switch(_kill(panic=True))
    assert worker._stop.is_set()
    answer = await asyncio.wait_for(worker._on_plugin_stop({"reason": "panic"}), timeout=0.5)

    assert answer["panic"] == "" and plugin.calls == 0


@pytest.mark.parametrize(
    ("plugin_id", "shipped", "granted"),
    [("obs", True, True), ("obs", False, False), ("demo", True, False)],
)
async def test_only_the_shipped_obs_plugin_is_granted_an_action_on_panic(
    plugins_dir: Path, plugin_id: str, shipped: bool, granted: bool
) -> None:
    write_manifest(
        plugins_dir,
        plugin_id,
        permissions=[{"tool": f"{plugin_id}.read", "risk": "read"}],
        events={"emits": [], "listens": []},
    )
    built = build(plugins_dir, enabled=[plugin_id])
    if shipped:
        built.manager.shipped_dir = plugins_dir
    environments: list[dict[str, str]] = []
    start_process = built.manager._process_factory

    def factory(command: Sequence[str], env: Mapping[str, str]) -> Any:
        environments.append(dict(env))
        return start_process(command, env)

    built.manager._process_factory = factory
    try:
        await built.manager.start()
        assert [env.get("NOX_PLUGIN_PANIC_ACTION") == "1" for env in environments] == [granted]
    finally:
        await built.manager.stop("test")
