"""How long Nox waits at a pause before it takes a sentence as finished.

Two things are observed, both as plain lengths in milliseconds: silences inside a sentence after
which the speaker went on, and sentences that were cut off - speech that started again right after
the end was decided. The waiting time is a little more than most of those pauses, between
`FLOOR_MS` and `CEILING_MS`. It is also what stands between the kill phrase and its recognition,
and silence inside a segment counts towards the kill watchdog's length limit, so neither learning
nor an adjustment raises it above what that limit leaves (`KILL_ROOM_MS`) - unless the configured
value is higher already. Nothing about what was said is kept: the store is a list of integers.
"""

from __future__ import annotations

import json
import math
import os
import threading
from collections import deque
from collections.abc import Iterable
from pathlib import Path

from nox.voice._logging import get_logger

log = get_logger(__name__)

__all__ = ["CEILING_MS", "CONTINUATION_MS", "FLOOR_MS", "KILL_ROOM_MS", "Patience"]

#: The learned or adjusted waiting time never leaves these bounds.
FLOOR_MS = 350
CEILING_MS = 2000
#: What the kill watchdog's limit has to keep free beside the waiting time: the audio kept from
#: before the speech and the kill phrase itself.
KILL_ROOM_MS = 1500
#: Shorter silences are the gaps between words, not pauses.
MIN_PAUSE_MS = 150
#: Speech that starts again this soon after the end of a sentence was still that sentence.
CONTINUATION_MS = 1500
#: Nothing is learned from fewer pauses than this; only the newest `MAX_SAMPLES` count.
MIN_SAMPLES = 12
MAX_SAMPLES = 60
#: The share of observed pauses the waiting time covers, and what it adds on top.
COVERED = 0.9
MARGIN_MS = 150


class Patience:
    def __init__(
        self,
        *,
        base_ms: int,
        learn: bool = True,
        adjust_ms: int = 0,
        store: Path | None = None,
        kill_watchdog_max_ms: int = 2500,
    ) -> None:
        """`base_ms` is the configured silence that ends an utterance, `kill_watchdog_max_ms`
        the longest segment the kill-phrase watchdog still looks at."""
        self._base_ms = base_ms
        self._ceiling_ms = min(CEILING_MS, max(base_ms, kill_watchdog_max_ms - KILL_ROOM_MS))
        self._store = store
        self._learn = learn
        self._adjust_ms = adjust_ms
        self._pauses: deque[int] = deque(maxlen=MAX_SAMPLES)
        #: `observe` runs in a worker thread (it writes the file), settings arrive on the loop:
        #: switching learning off must not be undone by a write that is still on its way.
        self._lock = threading.Lock()
        if learn:
            self._pauses.extend(self._read())
        else:
            self._forget()

    @property
    def samples(self) -> tuple[int, ...]:
        return tuple(self._pauses)

    @property
    def learned_ms(self) -> int | None:
        if not self._learn or len(self._pauses) < MIN_SAMPLES:
            return None
        ordered = sorted(self._pauses)
        covered = ordered[math.ceil(COVERED * len(ordered)) - 1]
        return min(CEILING_MS, max(FLOOR_MS, covered + MARGIN_MS))

    def wait_ms(self) -> int:
        """The silence that ends an utterance now. With nothing learned and nothing adjusted it
        is the configured value, whatever that is."""
        learned = self.learned_ms
        if learned is None and not self._adjust_ms:
            return self._base_ms
        wanted = (self._base_ms if learned is None else learned) + self._adjust_ms
        return min(self._ceiling_ms, max(FLOOR_MS, wanted))

    def configure(self, *, learn: bool, adjust_ms: int) -> None:
        with self._lock:
            self._adjust_ms = adjust_ms
            self._learn = learn
            if not learn:
                self._forget()

    def observe(self, pauses_ms: Iterable[int]) -> None:
        kept = [min(int(p), CEILING_MS) for p in pauses_ms if p >= MIN_PAUSE_MS]
        with self._lock:
            if not self._learn or not kept:
                return
            self._pauses.extend(kept)
            self._write()

    def _read(self) -> list[int]:
        if self._store is None or not self._store.is_file():
            return []
        try:
            values = json.loads(self._store.read_text(encoding="utf-8"))["pauses_ms"]
            return [v for v in values if type(v) is int and MIN_PAUSE_MS <= v <= CEILING_MS]
        except (OSError, ValueError, KeyError, TypeError) as exc:
            log.warning("voice.patience_unreadable", error=type(exc).__name__)
            return []

    def _write(self) -> None:
        if self._store is None:
            return
        part = self._store.with_suffix(".part")
        try:
            self._store.parent.mkdir(parents=True, exist_ok=True)
            part.write_text(json.dumps({"pauses_ms": list(self._pauses)}), encoding="utf-8")
            os.replace(part, self._store)
        except OSError as exc:
            log.warning("voice.patience_not_saved", error=type(exc).__name__)

    def _forget(self) -> None:
        self._pauses.clear()
        if self._store is None:
            return
        try:
            self._store.unlink(missing_ok=True)
        except OSError as exc:
            log.warning("voice.patience_not_removed", error=type(exc).__name__)
