"""Signs that are not sentences: short tones, a movement of the figure, and the silent receipt.

This is the one place that decides whether such a sign is given at all. None is while Nox is
muted, after the kill switch or while a game runs; tones are also left out when the voice does
not go to the private device. Whether the microphone could hear a tone is the voice worker's
part (`nox.voice.pipeline.DefaultVoicePipeline.play_cue`).

The silent receipt replaces one kind of sentence only: the plain confirmation of a preset that
worked (`Receipt`). A question back, an error, a run that asked for permission and a switch into
stream mode are always said.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from nox.core.config import NoxConfig
from nox.core.events import E, Event, EventBus
from nox.core.logging import get_logger
from nox.core.speech_policy import SILENT_MODES, StateReader
from nox.core.state import Mode

log = get_logger(__name__)

__all__ = ["Failed", "Feedback", "Mark", "Receipt", "Unrecorded"]


class Receipt(str):
    """An answer that only says "done": a tone and a nod can stand in for it."""


class Failed(str):
    """An answer that says something did not work: always said, with the error tone."""


class Unrecorded(str):
    """An answer about what is being removed: nothing of the turn goes into the history."""


#: Asks the voice worker to play one tone; True when it was played.
Play = Callable[[str], Awaitable[bool]]
#: Shows an expression on the figure for a moment: (expression, intensity, seconds).
Flash = Callable[[str, float, float], Awaitable[bool]]


@dataclass(frozen=True, slots=True)
class Mark:
    """What had happened before a command ran."""

    questions: int
    mode: str


class Feedback:
    def __init__(
        self,
        *,
        config: NoxConfig,
        state: StateReader,
        play: Play,
        flash: Flash,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._config = config
        self._state = state
        self._play = play
        self._flash = flash
        self._sleep = sleep
        self._muted = False
        self._killed = False
        self._game = False
        self._questions = 0
        self._tasks: set[asyncio.Task[object]] = set()

    def attach(self, bus: EventBus) -> None:
        bus.subscribe(E.VOICE_TRANSCRIPT_READY, self._on_transcript)
        bus.subscribe(E.VOICE_MUTED, self._on_muted)
        bus.subscribe(E.SECURITY_PERMISSION_REQUESTED, self._on_question)
        bus.subscribe(E.AI_TURN_FAILED, self._on_failed)
        bus.subscribe(E.VOICE_STT_FAILED, self._on_failed)
        bus.subscribe(E.SECURITY_KILL_SWITCH, self._on_kill)
        bus.subscribe(E.SYSTEM_STARTED, self._on_started)
        bus.subscribe(E.SYSTEM_MODE_CHANGED, self._on_mode)

    # -- the gate -------------------------------------------------------------------------------

    def _mode(self) -> str:
        return str(self._state.get("assistant.mode"))

    def quiet(self) -> bool:
        """Nothing is to be played or shown now."""
        return (
            self._muted
            or self._killed
            or self._game
            or bool(self._state.get("assistant.muted"))
            or self._mode() in SILENT_MODES
        )

    async def cue(self, cue: str) -> bool:
        voice = self._config.voice
        if self.quiet() or not voice.feedback.sounds:
            return False
        if voice.channels.routing not in ("private", "both"):
            return False
        try:
            return await self._play(cue)
        except Exception as exc:  # noqa: BLE001 - a missing tone must never break a turn
            log.debug("feedback.cue_failed", cue=cue, error=type(exc).__name__)
            return False

    async def move(self, expression: str, seconds: float) -> bool:
        if self.quiet():
            return False
        try:
            return await self._flash(expression, 0.9, seconds)
        except Exception as exc:  # noqa: BLE001 - a missing movement must never break a turn
            log.debug("feedback.move_failed", error=type(exc).__name__)
            return False

    # -- waiting and receipts -------------------------------------------------------------------

    async def wait_then_sign(self) -> None:
        """One sign, once, when an answer takes longer than `waiting_after_s`. The caller
        cancels this as soon as the answer is there."""
        settings = self._config.voice.feedback
        if settings.waiting_sign == "off":
            return
        await self._sleep(settings.waiting_after_s)
        if settings.waiting_sign in ("motion", "both"):
            await self.move("curious", 1.2)
        if settings.waiting_sign in ("sound", "both"):
            await self.cue("waiting")

    def mark(self) -> Mark:
        return Mark(self._questions, self._mode())

    async def receipt(self, before: Mark) -> bool:
        """Acknowledge a command without a sentence. False: say the sentence after all -
        also when neither a movement nor a tone got out (a game, no figure, tones off)."""
        if not self._config.voice.feedback.silent_receipt or self._muted or self._killed:
            return False
        if self._questions != before.questions:
            return False  # something asked for permission on the way: say how it ended
        mode = self._mode()
        if mode == Mode.STREAM.value and before.mode != mode:
            return False  # going live is never acknowledged by a nod alone
        moved = await self.move("happy", 1.0)
        played = await self.cue("done")
        return moved or played

    async def failure(self) -> None:
        await self.cue("error")

    # -- events ---------------------------------------------------------------------------------

    def _spawn(self, cue: str) -> None:
        # Never awaited in a handler: it may run inside the delivery of the voice worker's own
        # event, and asking that worker for a tone from there would wait on itself.
        self._keep(asyncio.create_task(self.cue(cue), name=f"nox-cue-{cue}"))

    def _keep(self, task: asyncio.Task[object]) -> None:
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _on_transcript(self, event: Event) -> None:
        if not event.payload.get("addressed_to_nox"):
            return
        self._spawn("heard")
        if not str(event.payload.get("text", "")).strip():
            # The name alone: no answer follows, so show as well that Nox is listening.
            self._keep(asyncio.create_task(self.move("curious", 1.5), name="nox-listening"))

    async def _on_question(self, _: Event) -> None:
        self._questions += 1
        self._spawn("question")

    async def _on_failed(self, _: Event) -> None:
        self._spawn("error")

    async def _on_muted(self, event: Event) -> None:
        self._muted = bool(event.payload.get("muted", False))

    async def _on_kill(self, _: Event) -> None:
        self._killed = True

    async def _on_started(self, _: Event) -> None:
        self._killed = False

    async def _on_mode(self, event: Event) -> None:
        self._game = bool(event.payload.get("game_running", False))
