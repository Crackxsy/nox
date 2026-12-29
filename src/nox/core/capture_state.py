"""A worker's copy of the core's privacy state: closed until told otherwise, and in order.

The core announces changes with `privacy.capture_changed` and `privacy.mode_changed` and hands the
state in force to a worker or plugin when it registers (`worker.register`, `plugin.register`).
Every one of them is stamped by the privacy service: `epoch`, which names the core instance (new
after every core start), and `seq`, which rises with every state that instance hands out
(`nox.core.events.CaptureChanged`, `PrivacyModeChanged`). On the worker side `Ordered` keeps one
value (the capture permissions, or the privacy mode) by these rules:

- It starts at the strictest value. Until the first registration reply of a connection has been
  applied, nothing can loosen it: an event before the reply may only tighten. The newest such
  event of each core instance is kept, though, because one of the instance that answers may be
  newer than its reply (events of an old connection can still run after a reconnect). An
  unstamped event before the reply has no age; it keeps tightening after the reply too.
- The reply and events do not arrive in a fixed order. The reply resolves a waiting request while
  each event runs as its own task, so an event the core sent right after the reply (seq N+1) can be
  applied before the reply (seq N). So the reply is not applied blindly either: of the reply and
  the newest event of the same epoch seen before it, the newer one is the state in force; and a
  reply that is older than the state a live session already holds changes nothing.
- After the reply, an event is applied when it is newer than the state held (same epoch, higher
  `seq`). An event without a usable stamp, or from another core instance than the one that
  answered the registration, cannot prove it is newer: it may only tighten. (After an unnumbered
  reply, which only an older core or a test sends, the first stamped event sets the baseline.)
- `close()` (the connection is lost) returns to the strictest value and forgets the baseline, so
  the next registration, from the same or a restarted core, starts afresh. A restarted core counts
  from one again under a new epoch; within a connection there is only ever one core instance. A
  reply that was asked on a connection lost since must not reach `registration` at all: the workers
  discard it (`nox.worker.link`).

`CaptureState` and `ModeState` are the two uses.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any, Final

from nox.core.state import PrivacyMode

__all__ = ["CAPTURE_KINDS", "CaptureState", "ModeState", "Stamp", "mode_of", "stamp_of"]

CAPTURE_KINDS: Final = ("microphone", "camera", "screen", "cloud")

#: (epoch, seq): which core instance, and how late in its life.
Stamp = tuple[str | None, int]


def stamp_of(payload: Mapping[str, Any]) -> Stamp | None:
    """The stamp of an event or reply payload; None when it has no usable `seq` (0 means none)."""
    seq = payload.get("seq")
    if type(seq) is not int or seq < 1:
        return None
    epoch = payload.get("epoch")
    return (epoch if isinstance(epoch, str) and epoch else None, seq)


def _newer(a: Stamp, b: Stamp) -> bool:
    """True when `a` is later than `b` from the same core instance. Stamps of different instances
    are not comparable."""
    return a[0] == b[0] and a[1] > b[1]


class Ordered[T]:
    def __init__(self, strictest: T, tighten: Callable[[T, T], T]) -> None:
        self._strictest = strictest
        self._tighten = tighten
        self.value: T = strictest
        self._stamp: Stamp | None = None
        self._registered = False
        # Before the reply: the newest stamped event per core instance (an event of the old
        # connection can still run after a reconnect), and what unstamped events tightened.
        self._pending: dict[str | None, tuple[Stamp, T]] = {}
        self._unordered: T | None = None

    def event(self, value: T, stamp: Stamp | None) -> bool:
        """Apply an announced change; False when it was ignored as overtaken."""
        if not self._registered:
            # No reply yet on this connection: tighten only, but remember the newest one of each
            # core instance; the reply decides which instance counts.
            if stamp is None:
                held = self._unordered
                self._unordered = value if held is None else self._tighten(held, value)
            else:
                known = self._pending.get(stamp[0])
                if known is None or _newer(stamp, known[0]):
                    self._pending[stamp[0]] = (stamp, value)
            self.value = self._tighten(self.value, value)
            return True
        if stamp is None or (self._stamp is not None and stamp[0] != self._stamp[0]):
            self.value = self._tighten(self.value, value)
            return True
        if self._stamp is not None and not _newer(stamp, self._stamp):
            return False
        # Newer than the state held, or the first stamp after an unnumbered reply (which only an
        # older core or a test sends; it gave no baseline to compare with).
        self.value, self._stamp = value, stamp
        return True

    def registration(self, value: T, stamp: Stamp | None) -> None:
        """Apply the state from a registration reply, unless something newer is already known."""
        if stamp is None:
            # An unnumbered reply is the baseline only if nothing is known yet; else it tightens.
            known = self._registered or bool(self._pending) or self._unordered is not None
            self.value = self._tighten(self.value, value) if known else value
        elif self._registered and self._stamp is not None and _newer(self._stamp, stamp):
            pass  # a live session already holds a newer state than this reply
        else:
            # Only an event of the instance that answered can be newer than its reply; events of
            # another instance (an old connection's, still running) do not count.
            ran_first = self._pending.get(stamp[0])
            if ran_first is not None and _newer(ran_first[0], stamp):
                stamp, value = ran_first  # the newer event that ran first
            if self._unordered is not None:
                value = self._tighten(value, self._unordered)  # no age known: it only closes
            self._stamp, self.value = stamp, value
        self._registered = True
        self._pending = {}
        self._unordered = None

    def close(self) -> None:
        self.value = self._strictest
        self._stamp = None
        self._registered = False
        self._pending = {}
        self._unordered = None


def _capture_of(payload: Any) -> dict[str, bool]:
    if not isinstance(payload, Mapping):
        return dict.fromkeys(CAPTURE_KINDS, False)
    return {kind: payload.get(kind) is True for kind in CAPTURE_KINDS}


def _both_allow(held: dict[str, bool], incoming: dict[str, bool]) -> dict[str, bool]:
    return {kind: held[kind] and incoming[kind] for kind in CAPTURE_KINDS}


class CaptureState:
    """Which capture kinds the core allows; every kind closed until told otherwise, and only an
    explicit `True` opens one."""

    def __init__(self) -> None:
        self._state: Ordered[dict[str, bool]] = Ordered(
            dict.fromkeys(CAPTURE_KINDS, False), _both_allow
        )

    def allows(self, kind: str) -> bool:
        return self._state.value.get(kind, False)

    def snapshot(self) -> dict[str, bool]:
        return dict(self._state.value)

    def apply_registration(self, capture: Any) -> None:
        stamp = stamp_of(capture) if isinstance(capture, Mapping) else None
        self._state.registration(_capture_of(capture), stamp)

    def apply_event(self, payload: Any) -> bool:
        """A `privacy.capture_changed` payload. False when it was ignored as overtaken."""
        if not isinstance(payload, Mapping):
            return False
        return self._state.event(_capture_of(payload), stamp_of(payload))

    def close(self) -> None:
        self._state.close()


#: Strictness of the privacy modes, loosest first.
_MODE_RANK: Final = {
    PrivacyMode.FULL: 0,
    PrivacyMode.BALANCED: 1,
    PrivacyMode.PRIVATE: 2,
    PrivacyMode.OFFLINE: 3,
}


def mode_of(value: Any) -> PrivacyMode:
    """A privacy mode from the wire; anything missing or unknown is OFFLINE."""
    try:
        return PrivacyMode(value) if isinstance(value, str) else PrivacyMode.OFFLINE
    except ValueError:
        return PrivacyMode.OFFLINE


def _stricter(held: PrivacyMode, incoming: PrivacyMode) -> PrivacyMode:
    return incoming if _MODE_RANK[incoming] >= _MODE_RANK[held] else held


class ModeState:
    """The privacy mode in force; OFFLINE until told otherwise."""

    def __init__(self, mode: PrivacyMode = PrivacyMode.OFFLINE) -> None:
        self._state: Ordered[PrivacyMode] = Ordered(PrivacyMode.OFFLINE, _stricter)
        self._state.value = mode

    @property
    def mode(self) -> PrivacyMode:
        return self._state.value

    def set_unordered(self, mode: PrivacyMode) -> None:
        """Set the mode directly (a local caller or a test, not the wire)."""
        self._state.value = mode

    def apply_registration(self, mode: Any, stamp: Stamp | None) -> None:
        self._state.registration(mode_of(mode), stamp)

    def apply_event(self, payload: Mapping[str, Any]) -> bool:
        """A `privacy.mode_changed` payload. False when it was ignored as overtaken."""
        return self._state.event(mode_of(payload.get("current")), stamp_of(payload))

    def close(self) -> None:
        self._state.close()
