"""A privacy switch under a running cloud request ends it: the process goes, a local model takes
over where nothing was said yet, and otherwise the answer ends with a notice. Fake CLI only."""

from __future__ import annotations

import asyncio
import sys
from collections.abc import AsyncIterator
from pathlib import Path

import psutil
import pytest

from nox.ai import router as router_module
from nox.ai.base import AiChunk, AiRequest, AiResponse, AiRole
from nox.ai.cloudlog import CloudCall
from nox.ai.config import AiConfig, ClaudeCodeConfig
from nox.ai.errors import NoProviderAvailableError
from nox.ai.providers.claude_code import ClaudeCodeProvider
from nox.ai.providers.claude_session import ClaudeSession
from nox.ai.router import DefaultRouter
from nox.mcp.install import McpRuntime

from .conftest import FakeBus, FakeProvider, make_request


class Switch:
    cloud = True

    def __call__(self) -> bool:
        return self.cloud


class Hanging(FakeProvider):
    """A cloud model that says `first` and then never finishes."""

    def __init__(self, first: str = "") -> None:
        super().__init__("claude_code", local=False)
        self.first = first
        self.ended = False
        self.waiting = asyncio.Event()

    async def stream(self, request: AiRequest) -> AsyncIterator[AiChunk]:
        try:
            if self.first:
                yield AiChunk(request_id=request.request_id, delta=self.first)
            self.waiting.set()
            await asyncio.sleep(3600)
        finally:
            self.ended = True

    async def complete(self, request: AiRequest) -> AiResponse:
        self.waiting.set()
        try:
            await asyncio.sleep(3600)
        finally:
            self.ended = True
        raise AssertionError("unreachable")


def _router(cloud: Hanging, switch: Switch) -> tuple[DefaultRouter, FakeProvider]:
    local = FakeProvider("ollama", text="lokal")
    return DefaultRouter([cloud, local], FakeBus(), AiConfig().router, cloud_allowed=switch), local


def _asked() -> AiRequest:
    return make_request(role=AiRole.REASON, timeout_s=30.0, metadata={"language": "de"})


async def _switch_off(cloud: Hanging, switch: Switch) -> None:
    await cloud.waiting.wait()
    switch.cloud = False


async def test_a_switch_before_the_first_word_hands_the_turn_to_a_local_model() -> None:
    cloud, switch = Hanging(), Switch()
    router, _ = _router(cloud, switch)

    async def collect() -> str:
        return "".join([chunk.delta async for chunk in router.stream(_asked())])

    async with asyncio.timeout(3):
        _, text = await asyncio.gather(_switch_off(cloud, switch), collect())

    assert text == "lokal"
    assert cloud.ended


async def test_a_switch_under_a_running_answer_ends_it_with_a_notice() -> None:
    cloud, switch = Hanging("Halb"), Switch()
    router, local = _router(cloud, switch)

    async def collect() -> list[AiChunk]:
        return [chunk async for chunk in router.stream(_asked())]

    async with asyncio.timeout(3):
        _, chunks = await asyncio.gather(_switch_off(cloud, switch), collect())

    text = "".join(chunk.delta for chunk in chunks)
    assert text.startswith("Halb") and "nicht mehr erlaubt" in text
    assert chunks[-1].done
    assert cloud.ended
    assert local.stream_calls == 0  # no second answer is appended to the first


async def test_a_switch_while_the_consumer_is_busy_ends_the_answer_at_the_next_pull() -> None:
    cloud, switch = Hanging("Halb"), Switch()
    router, _ = _router(cloud, switch)
    stream = router.stream(_asked())

    async with asyncio.timeout(3):
        first = await anext(stream)
        switch.cloud = False  # e.g. while the first sentence is spoken
        rest = [chunk async for chunk in stream]

    assert first.delta == "Halb"
    assert "nicht mehr erlaubt" in "".join(chunk.delta for chunk in rest)
    assert cloud.ended


async def test_a_switch_under_a_running_completion_falls_back_to_a_local_model() -> None:
    cloud, switch = Hanging(), Switch()
    router, _ = _router(cloud, switch)

    async with asyncio.timeout(3):
        _, response = await asyncio.gather(_switch_off(cloud, switch), router.complete(_asked()))

    assert response.provider == "ollama"
    assert cloud.ended


async def test_a_turn_stopped_by_the_user_still_ends_as_cancelled() -> None:
    cloud, switch = Hanging(), Switch()
    router, local = _router(cloud, switch)
    task = asyncio.create_task(router.complete(_asked()))
    await cloud.waiting.wait()

    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        async with asyncio.timeout(3):
            await task
    assert cloud.ended and local.complete_calls == 0


FAKE_CLI = r"""
import json, os, sys, time
args = sys.argv[1:]
if "--version" in args:
    print("9.9.9 (fake)"); sys.exit(0)
if args[:2] == ["auth", "status"]:
    print(json.dumps({"loggedIn": True, "authMethod": "claude.ai"})); sys.exit(0)
sys.stdin.read()
open(os.environ["FAKE_PIDS"], "a").write(str(os.getpid()) + "\n")
def emit(obj):
    sys.stdout.write(json.dumps(obj) + "\n"); sys.stdout.flush()
emit({"type": "system", "subtype": "init", "model": "fake-model", "session_id": "s",
      "apiKeySource": "none"})
emit({"type": "stream_event", "event": {"type": "content_block_delta",
      "delta": {"type": "text_delta", "text": "Halb"}}})
time.sleep(30)
"""


async def test_a_running_one_shot_process_is_ended(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = tmp_path / "cli.py"
    script.write_text(FAKE_CLI, encoding="utf-8")
    pids = tmp_path / "pids"
    monkeypatch.setenv("FAKE_PIDS", str(pids))
    claude = ClaudeCodeProvider(ClaudeCodeConfig(), command_override=[sys.executable, str(script)])
    switch = Switch()
    router = DefaultRouter([claude], FakeBus(), AiConfig().router, cloud_allowed=switch)
    seen: list[str] = []

    async with asyncio.timeout(20):
        async for chunk in router.stream(_asked()):
            seen.append(chunk.delta)
            switch.cloud = False
        pid = int(pids.read_text().split()[0])
        while psutil.pid_exists(pid):  # noqa: ASYNC110 - another process
            await asyncio.sleep(0.05)

    assert seen[0] == "Halb" and "nicht mehr erlaubt" in "".join(seen)


async def test_nothing_left_to_answer_says_it_is_the_privacy_mode() -> None:
    cloud, switch = Hanging(), Switch()
    router = DefaultRouter([cloud], FakeBus(), AiConfig().router, cloud_allowed=switch)

    with pytest.raises(NoProviderAvailableError, match="cloud blocked"):
        async with asyncio.timeout(3):
            await asyncio.gather(_switch_off(cloud, switch), router.complete(_asked()))
    assert cloud.ended


SESSION_CLI = Path(__file__).with_name("fake_claude.py")


@pytest.mark.parametrize("ending", ["", " FEHLER"], ids=["result", "error-result"])
@pytest.mark.parametrize("word", ["THINK", "PAUSE"], ids=["before-first-word", "after-first-word"])
async def test_a_halted_session_turn_is_no_normal_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, word: str, ending: str
) -> None:
    """Going private interrupts the warm session (`McpRuntime`), whose result line arrives before
    the router's own check is due."""
    monkeypatch.setattr(router_module, "CLOUD_RECHECK_S", 3600.0)  # only the halt ends the turn
    sent, spoke = asyncio.Event(), asyncio.Event()
    real_send = ClaudeSession.send

    async def send(session: ClaudeSession, message: str) -> None:
        await real_send(session, message)
        sent.set()

    monkeypatch.setattr(ClaudeSession, "send", send)
    calls: list[CloudCall] = []
    claude = ClaudeCodeProvider(
        ClaudeCodeConfig(),
        command_override=[sys.executable, str(SESSION_CLI)],
        workdir=tmp_path,
        recorder=calls.append,
    )
    switch = Switch()
    local = FakeProvider("ollama", text="lokal")
    router = DefaultRouter([claude, local], FakeBus(), AiConfig().router, cloud_allowed=switch)
    runtime = McpRuntime(None, claude, cloud_allowed=switch)  # type: ignore[arg-type]
    chunks: list[AiChunk] = []

    def asked(text: str) -> AiRequest:
        metadata = {"language": "de", "session_id": "talk"}
        return make_request(text, role=AiRole.REASON, timeout_s=30.0, metadata=metadata)

    async def collect(text: str) -> None:
        async for chunk in router.stream(asked(text)):
            chunks.append(chunk)
            if chunk.delta:
                spoke.set()

    try:
        async with asyncio.timeout(20):
            turn = asyncio.create_task(collect(word + ending))
            await (spoke if word == "PAUSE" else sent).wait()
            await asyncio.sleep(0.2)  # the router waits for the next line
            switch.cloud = False
            await runtime._on_privacy(None)  # type: ignore[arg-type]
            await turn

        text = "".join(chunk.delta for chunk in chunks)
        if word == "THINK":
            assert text == "lokal"
        else:
            assert text.startswith("Halb") and "nicht mehr erlaubt" in text
            assert local.stream_calls == 0
        assert chunks[-1].done
        # Nothing went wrong with Claude: no session failure, no health complaint.
        assert claude.conversation.failures == 0 and claude._failure == ""
        assert [call.outcome for call in calls] == ["cancelled"]

        pid, switch.cloud = claude.conversation.pid, True
        chunks.clear()
        await collect("Neu")
        assert "".join(chunk.delta for chunk in chunks) == "Hallo Welt."
        assert claude.conversation.pid == pid
    finally:
        await claude.conversation.close()
