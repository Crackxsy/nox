"""Read one Claude CLI run as it comes and end it the moment going on would be billed.

For the callers that start the CLI themselves and only want its result (a picture, a skill build).
`nox.ai.billing.billed_by` is the rule; the chat provider and the coding session apply it in their
own read loops.
"""

from __future__ import annotations

import asyncio
import contextlib
from dataclasses import dataclass

from nox.ai.billing import BilledError, billed_by
from nox.ai.providers.claude_stream import ClaudeStreamParser, StreamItem
from nox.util.proc import end_process

__all__ = ["CliResult", "read_result"]

STDERR_TAIL_BYTES = 8192


@dataclass(slots=True)
class CliResult:
    #: The CLI's `result` line, None when it ended without one.
    result: StreamItem | None
    stderr_tail: str = ""


async def _tail(stream: asyncio.StreamReader, into: bytearray) -> None:
    while chunk := await stream.read(4096):
        into += chunk
        del into[:-STDERR_TAIL_BYTES]


async def _feed(stream: asyncio.StreamWriter, payload: bytes) -> None:
    # A CLI that is ended early closes the pipe under the writer.
    with contextlib.suppress(ConnectionError, OSError):
        stream.write(payload)
        await stream.drain()
        stream.close()


async def read_result(
    proc: asyncio.subprocess.Process, payload: bytes, *, allow_paid: bool
) -> CliResult:
    """Hand `payload` to `proc` and read its stream-json until it has ended. Raises `BilledError`
    with the process already gone. The caller bounds the time and ends the process on leaving."""
    assert proc.stdin is not None and proc.stdout is not None
    parser = ClaudeStreamParser()
    errors = bytearray()
    writer = asyncio.ensure_future(_feed(proc.stdin, payload))
    reader = asyncio.ensure_future(_tail(proc.stderr, errors)) if proc.stderr else None
    result: StreamItem | None = None
    try:
        while raw := await proc.stdout.readline():
            item = parser.feed(raw.decode("utf-8", errors="replace"))
            if item is None:
                continue
            if cost := billed_by(item, allow_paid=allow_paid):
                await end_process(proc)
                raise BilledError(cost, item.limit_resets_at)
            if item.kind == "result":
                result = item
        await proc.wait()
    finally:
        writer.cancel()
        if reader is not None:
            with contextlib.suppress(TimeoutError, asyncio.CancelledError):
                await asyncio.wait_for(reader, 1.0)
    return CliResult(result, errors.decode("utf-8", errors="replace")[-300:])
