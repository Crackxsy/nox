"""A session whose polite close is cancelled must not outlive it."""

from __future__ import annotations

import asyncio
import contextlib
import sys
from pathlib import Path

import psutil

from nox.ai.providers.claude_session import ClaudeSession, SessionSpec


async def test_a_cancelled_close_still_ends_the_process(tmp_path: Path) -> None:
    script = tmp_path / "ignores_eof.py"
    script.write_text("import time\ntime.sleep(20)\n", encoding="utf-8")
    session = ClaudeSession(SessionSpec(args=(), env=None, cwd=None, model="x"))
    await session.start([sys.executable, str(script)])
    pid = session.pid
    assert pid is not None

    closing = asyncio.create_task(session.close())
    await asyncio.sleep(0.3)
    closing.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await closing

    try:
        for _ in range(100):
            if not psutil.pid_exists(pid):
                break
            await asyncio.sleep(0.05)
        assert not psutil.pid_exists(pid), "the process survived the cancelled close"
    finally:
        if psutil.pid_exists(pid):
            psutil.Process(pid).kill()  # our own test child
