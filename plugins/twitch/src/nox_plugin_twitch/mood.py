"""The chat's mood, as one aggregate: are several viewers cheering right now?

Nothing about a viewer leaves this object or is written anywhere: the window holds, in memory and
for `window_s` seconds, who wrote and whether it was cheering, only so that one person repeating
themselves does not count as a crowd.
"""

from __future__ import annotations

import re
from collections import deque

_CHEER = re.compile(
    r"\b(pog|pogchamp|poggers|hype|gg|ggwp|lets ?go+|let's go+|go+al|insane|wow|krass|geil|"
    r"nice|clutch)\b|!{3,}",
    re.IGNORECASE,
)

#: Messages kept at most, however busy the chat is.
MAX_WINDOW = 500


class ChatMood:
    def __init__(
        self, *, window_s: float = 30.0, min_cheering: int = 4, cooldown_s: float = 60.0
    ) -> None:
        self._window_s = window_s
        self._min_cheering = min_cheering
        self._cooldown_s = cooldown_s
        self._window: deque[tuple[float, str, bool]] = deque(maxlen=MAX_WINDOW)
        self._reported_at: float | None = None

    def observe(self, viewer_id: str, text: str, now: float) -> bool:
        """Count one message; True when the chat has just turned into hype."""
        self._window.append((now, viewer_id, _CHEER.search(text) is not None))
        while now - self._window[0][0] > self._window_s:
            self._window.popleft()
        if self._reported_at is not None and now - self._reported_at < self._cooldown_s:
            return False
        active = {viewer for _, viewer, _ in self._window}
        cheering = {viewer for _, viewer, cheer in self._window if cheer}
        if len(cheering) < self._min_cheering or 2 * len(cheering) < len(active):
            return False
        self._reported_at = now
        return True

    def clear(self) -> None:
        self._window.clear()
