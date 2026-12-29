"""Which connection a registration was asked on.

A registration reply can arrive and only be processed after the connection was lost (and maybe made
again): the waiting request resumes as its own step. Everything was closed by then, and the state
the reply carries may no longer be in force, so it must not be applied.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

__all__ = ["Link", "StaleRegistrationError", "register_first"]


class StaleRegistrationError(RuntimeError):
    """The connection changed while a registration was in flight; ask again."""


class Link:
    """Counts the connection changes a worker was told about. Read `generation` before asking,
    call `ensure_current` with it before applying the reply."""

    def __init__(self) -> None:
        self.generation = 0
        self._connected = True

    def changed(self, connected: bool) -> None:
        self.generation += 1
        self._connected = connected

    def ensure_current(self, asked_on: int) -> None:
        if asked_on != self.generation or not self._connected:
            raise StaleRegistrationError("the connection changed while registering")


async def register_first(
    link: Link,
    register: Callable[[], Awaitable[object]],
    *,
    attempts: int,
    backoff_s: float,
    backoff_max_s: float,
) -> None:
    """The registration at start. If the connection changed under it, ask again with backoff; a
    failure on a connection that never changed surfaces at once."""
    started_on = link.generation
    delay = backoff_s
    for attempt in range(1, attempts + 1):
        try:
            await register()
            return
        except Exception:
            if link.generation == started_on or attempt == attempts:
                raise
        await asyncio.sleep(delay)
        delay = min(delay * 2, backoff_max_s)
