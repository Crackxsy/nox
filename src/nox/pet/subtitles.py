"""Captions: the sentence Nox is saying, shown for a moment under the desktop pet.

The one place that decides whether words may go to a pet page at all. It is off unless the user
switched `pet.subtitles` on, and then still stays silent when

- the speech is not for this room: only the `both` channel. Speech for the headphones alone
  (`private`) is private on purpose and never becomes text on a window a capture could pick up;
  a stream-only or muted utterance and a paired node's own speech (`device`) are never shown;
- private mode or the PRIVATE privacy mode is on;
- Nox is muted, stopped by the kill switch, in stream mode, or a stream is live;
- a game runs or something owns the screen: asked fresh, with the same fail-closed game guard the
  input modules use (`game_locked`), and also from the `game_running` mode event.

The text is run through `mask_personal` (secret values, e-mail addresses, IBANs, user names in
paths - not the contact data a log hides, which the user is being told) before it
leaves the core, and whatever is on screen is taken down at once when any of these switches on.

The words leave the core as `subtitle.shown`, and only the `pet` role receives that event
(`nox.ipc.server.RESTRICTED_TO`); `nox.ipc.pet_view` keeps it from the stream overlay and from
private mode once more. The pet page never sees the raw conversation stream (`tts.*` carries
no text for it): it gets this event and nothing else.

Pure event logic, like `PetService`; the page does the drawing and the wrapping.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
import time
from collections.abc import Callable

from nox.core.config import NoxConfig
from nox.core.events import E, Event, EventBus
from nox.core.logging import get_logger
from nox.core.redact import mask_personal
from nox.core.speech_policy import SILENT_MODES, StateReader

log = get_logger(__name__)

__all__ = ["MAX_CHARS", "Subtitles", "caption_text", "reading_s"]

#: Longest caption that leaves the core. The page shows it in pieces of two lines.
MAX_CHARS = 400
#: How long a caption stays after its sentence ended, so the last words can still be read.
LINGER_S = 1.6
#: How the pet page cuts and times a caption (`ui/pet/src/captionLogic.ts`); the tests on both
#: sides hold the same sentence to the same total.
_PAGE_CHARS = 60
_PAGE_CHARS_PER_S = 14
_MIN_PAGE_S = 1.4
_MAX_PAGE_S = 6.0
#: What the page may be behind: the event travels, and its timers start when it arrives.
_PAGE_SLACK_S = 0.3
#: Channels whose speech may become text (`nox.voice.base.Channel`). Speech for the user's
#: headphones alone needs `pet.subtitles_private` as well: the pet window is not hidden from a
#: screen capture.
_HEARD_CHANNELS = frozenset({"both"})
_HEADPHONE_CHANNEL = "private"
#: Modes in which no caption is shown: a game, and the stream mode (viewers may see the window).
_NO_CAPTION_MODES = SILENT_MODES | {"stream"}
#: Privacy modes in which nothing said is put on a screen.
_PRIVATE_MODES = frozenset({"private"})

_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2066-\u2069]")
_SPACES = re.compile(r"\s+")


def caption_text(text: object) -> str:
    """`text` as a single plain line of at most `MAX_CHARS`, or "" when there is nothing to show.

    Control and direction-changing characters go, runs of white space become one space, and a
    long sentence is cut at a word with an ellipsis rather than in the middle of one."""
    if not isinstance(text, str):
        return ""
    clean = _SPACES.sub(" ", _CONTROL.sub(" ", mask_personal(text, contact=False))).strip()
    if len(clean) <= MAX_CHARS:
        return clean
    cut = clean[: MAX_CHARS - 1]
    space = cut.rfind(" ")
    if space > MAX_CHARS // 2:
        cut = cut[:space]
    return cut.rstrip(" ,;:.") + "\u2026"


def reading_s(text: str) -> float:
    """How long the pet page needs until the last piece of `text` has had its full time; 0 for a
    caption that fits one piece."""
    lengths: list[int] = []
    line = 0
    for word in text.split():
        rest = len(word)
        while rest > _PAGE_CHARS:
            if line:
                lengths.append(line)
                line = 0
            lengths.append(_PAGE_CHARS)
            rest -= _PAGE_CHARS
        if line and line + 1 + rest > _PAGE_CHARS:
            lengths.append(line)
            line = rest
        else:
            line = line + 1 + rest if line else rest
    if line:
        lengths.append(line)
    if len(lengths) <= 1:
        return 0.0
    return sum(min(_MAX_PAGE_S, max(_MIN_PAGE_S, n / _PAGE_CHARS_PER_S)) for n in lengths)


class Subtitles:
    def __init__(
        self,
        bus: EventBus,
        config: NoxConfig,
        state: StateReader,
        *,
        privacy_mode: Callable[[], str],
        stream_live: Callable[[], bool],
        linger_s: float = LINGER_S,
        game_locked: Callable[[], bool] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._bus = bus
        self._config = config
        self._state = state
        self._privacy_mode = privacy_mode
        self._linger_s = linger_s
        self._clock = clock
        #: When the page has shown the last piece of the caption that is up.
        self._read_until = 0.0
        self._game_locked = game_locked
        self._stream_live = stream_live
        #: Bumped by everything that locks or clears captions. A sentence that was being decided
        #: while one of those happened is dropped, however the checks came out before it.
        self._epoch = 0
        self._streaming = False
        self._unsubs: list[Callable[[], None]] = []
        self._current: str | None = None
        self._muted = False
        self._killed = False
        self._game = False
        self._pending: asyncio.Task[None] | None = None

    # -- lifecycle ---------------------------------------------------------------------------------
    def start(self) -> None:
        sub = self._bus.subscribe
        self._unsubs = [
            sub(E.TTS_STARTED, self._on_started),
            sub(E.TTS_FINISHED, self._on_finished),
            sub(E.TTS_INTERRUPTED, self._on_interrupted),
            sub(E.VOICE_MUTED, self._on_muted),
            sub(E.SECURITY_KILL_SWITCH, self._on_kill),
            sub(E.SYSTEM_STARTED, self._on_system_started),
            sub(E.SYSTEM_MODE_CHANGED, self._on_mode),
            sub(E.PRIVACY_MODE_CHANGED, self._on_privacy),
            sub(E.STATE_CHANGED, self._on_state),
            sub(E.STREAM_STARTED, self._on_stream_started),
            sub(E.STREAM_ENDED, self._on_stream_ended),
        ]

    async def stop(self) -> None:
        for unsubscribe in self._unsubs:
            unsubscribe()
        self._unsubs.clear()
        await self._cancel_pending()
        self._current = None

    # -- the gate ----------------------------------------------------------------------------------
    @property
    def current(self) -> str | None:
        """The utterance whose caption is up, or None."""
        return self._current

    def may_show(self) -> bool:
        """Whether a caption is welcome right now, whatever is being said."""
        if not self._config.pet.subtitles:
            return False
        if self._muted or self._killed or self._game or self._streaming:
            return False
        if self._stream_is_live():
            return False
        if bool(self._state.get("assistant.muted")):
            return False
        if str(self._state.get("assistant.mode")) in _NO_CAPTION_MODES:
            return False
        if bool(self._state.get("privacy.private_session")):
            return False
        return self._privacy_mode() not in _PRIVATE_MODES

    def _stream_is_live(self) -> bool:
        """Whether a stream session runs, read from its source at every sentence (a stream that
        began before Nox did, or an event that was missed, still counts). True when that cannot be
        read: no source, no caption."""
        try:
            return bool(self._stream_live())
        except Exception:  # noqa: BLE001 - cannot tell: no caption
            return True

    # -- showing and clearing ----------------------------------------------------------------------
    async def clear(self) -> None:
        """Take the caption down now, and drop any sentence that is still being decided."""
        self._epoch += 1
        await self._cancel_pending()
        await self._clear_now()

    async def _clear_now(self) -> None:
        utterance_id, self._current = self._current, None
        if utterance_id is None:
            return
        await self._publish(E.SUBTITLE_CLEARED, {"utterance_id": utterance_id})

    async def _publish(self, name: str, payload: dict[str, str]) -> None:
        try:
            await self._bus.publish(Event(name=name, payload=payload))
        except Exception as exc:  # noqa: BLE001 - a lost caption must never stop speech
            log.debug("pet.subtitle_not_sent", name=name, error=type(exc).__name__)

    async def _cancel_pending(self) -> None:
        task, self._pending = self._pending, None
        if task is not None and task is not asyncio.current_task():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    async def _clear_after(self, utterance_id: str, delay_s: float) -> None:
        try:
            await asyncio.sleep(delay_s)
        except asyncio.CancelledError:
            raise
        if self._current == utterance_id:
            await self._clear_now()

    # -- events ------------------------------------------------------------------------------------
    async def _on_started(self, event: Event) -> None:
        payload = event.payload
        utterance_id = str(payload.get("utterance_id", ""))
        channel = str(payload.get("channel", ""))
        heard = (
            (
                channel in _HEARD_CHANNELS
                or (channel == _HEADPHONE_CHANNEL and self._config.pet.subtitles_private)
            )
            and not payload.get("device")
            and bool(utterance_id)
        )
        # Waiting for the last sentence's linger task is an await like any other: it comes first,
        # so that nothing awaits between the last check and showing.
        await self._cancel_pending()
        text = ""
        epoch = self._epoch
        if heard and self.may_show() and not await self._screen_taken():
            # The game check awaits: private mode, a stream, a game, mute or the kill switch may
            # have come in the meantime. Ask again, right before showing - and drop the sentence
            # if anything locked or cleared in between, whatever the second look says.
            if epoch == self._epoch and self.may_show():
                text = caption_text(payload.get("text"))
        # No await from the last check to the line that sets `_current`: whatever locks next finds
        # the caption already up and takes it down (`clear()`), and `_publish` below is the only
        # thing left that waits.
        if not text:
            # A sentence without a caption ends the previous one's, too: the words on screen must
            # be the words being said.
            await self._clear_now()
            return
        self._current = utterance_id
        pages_s = reading_s(text)
        self._read_until = self._clock() + pages_s + _PAGE_SLACK_S if pages_s else 0.0
        await self._publish(E.SUBTITLE_SHOWN, {"utterance_id": utterance_id, "text": text})

    async def _screen_taken(self) -> bool:
        """A game runs, or something owns the screen - read fresh; True when that cannot be told."""
        if self._game_locked is None:
            return False
        try:
            return bool(await asyncio.to_thread(self._game_locked))
        except Exception:  # noqa: BLE001 - cannot tell: no caption
            return True

    async def _on_finished(self, event: Event) -> None:
        # The voice may be faster than the page: the last pieces are still to come then.
        await self._ended(event, max(self._linger_s, self._read_until - self._clock()))

    async def _on_interrupted(self, event: Event) -> None:
        # Cut off by the user: the sentence is not going to be finished, so neither is the caption.
        await self._ended(event, 0.0)

    async def _ended(self, event: Event, delay_s: float) -> None:
        utterance_id = str(event.payload.get("utterance_id", ""))
        if self._current is None or utterance_id != self._current:
            return
        await self._cancel_pending()
        if delay_s <= 0:
            await self._clear_now()
            return
        self._pending = asyncio.create_task(
            self._clear_after(utterance_id, delay_s), name="pet-subtitle-clear"
        )

    async def _on_muted(self, event: Event) -> None:
        self._muted = bool(event.payload.get("muted", False))
        if self._muted:
            await self.clear()

    async def _on_kill(self, _: Event) -> None:
        self._killed = True
        await self.clear()

    async def _on_system_started(self, _: Event) -> None:
        self._killed = False

    async def _on_mode(self, event: Event) -> None:
        self._game = bool(event.payload.get("game_running", False))
        if self._game:
            await self.clear()

    async def _on_privacy(self, event: Event) -> None:
        if str(event.payload.get("current", "")) in _PRIVATE_MODES:
            await self.clear()

    async def _on_state(self, event: Event) -> None:
        """Private mode, mute and a mode that shows nothing take a caption down at once - also
        when the privacy mode itself does not change (private mode over OFFLINE stays OFFLINE)."""
        payload = event.payload
        path, new = str(payload.get("path", "")), payload.get("new")
        if (
            (path in ("privacy.private_session", "assistant.muted") and bool(new))
            or (path == "assistant.mode" and str(new) in _NO_CAPTION_MODES)
            or (path == "privacy.mode" and str(new) in _PRIVATE_MODES)
        ):
            await self.clear()

    async def _on_stream_started(self, _: Event) -> None:
        self._streaming = True
        await self.clear()

    async def _on_stream_ended(self, _: Event) -> None:
        self._streaming = False
