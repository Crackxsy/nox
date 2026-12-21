"""A worker's copy of the core's capture permissions: closed until told otherwise, and in order.

The core announces capture changes with `privacy.capture_changed` and hands the state in force to a
worker or plugin when it registers (`worker.register`, `plugin.register`). Both carry `seq`, which
rises with every state the privacy service hands out (`nox.core.events.CaptureChanged`). This class
holds the copy on the worker side:

- Every kind starts closed; only an explicit `True` opens one.
- The registration reply is the baseline: it replaces whatever was held, including `seq`, because a
  restarted core counts from the beginning again.
- An event is applied only when its `seq` is newer than the one held. An event without a usable
  `seq` cannot prove it is newer, so it may close kinds but never open one.
- `close()` closes everything (the connection to the core is lost: nobody can say what is allowed).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final

__all__ = ["CAPTURE_KINDS", "CaptureState"]

CAPTURE_KINDS: Final = ("microphone", "camera", "screen", "cloud")


def _seq_of(payload: Mapping[str, Any]) -> int | None:
    seq = payload.get("seq")
    return seq if type(seq) is int and seq >= 0 else None


class CaptureState:
    def __init__(self) -> None:
        self._allowed: dict[str, bool] = dict.fromkeys(CAPTURE_KINDS, False)
        self._seq: int | None = None

    def allows(self, kind: str) -> bool:
        return self._allowed.get(kind, False)

    def snapshot(self) -> dict[str, bool]:
        return dict(self._allowed)

    def apply_registration(self, capture: Any) -> None:
        """The state in force from a registration reply; anything unclear counts as closed."""
        if not isinstance(capture, Mapping):
            self._allowed = dict.fromkeys(CAPTURE_KINDS, False)
            self._seq = None
            return
        self._allowed = {kind: capture.get(kind) is True for kind in CAPTURE_KINDS}
        self._seq = _seq_of(capture)

    def apply_event(self, payload: Any) -> bool:
        """A `privacy.capture_changed` payload. False when it was ignored as overtaken."""
        if not isinstance(payload, Mapping):
            return False
        seq = _seq_of(payload)
        if seq is None:
            # No order to judge by: closing is always safe, opening is not.
            for kind in CAPTURE_KINDS:
                if payload.get(kind) is not True:
                    self._allowed[kind] = False
            return True
        if self._seq is not None and seq <= self._seq:
            return False
        self._allowed = {kind: payload.get(kind) is True for kind in CAPTURE_KINDS}
        self._seq = seq
        return True

    def close(self) -> None:
        self._allowed = dict.fromkeys(CAPTURE_KINDS, False)
