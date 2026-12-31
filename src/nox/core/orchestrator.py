"""Orchestrator: turns a user utterance/text into an AI request, streams the answer sentence-wise to
the voice layer and records the turn (Component Model §Orchestrator flow, v0.1 Walking Skeleton).
Every side effect stays behind the injected callables; the orchestrator never touches hardware.

Every turn is timed per stage (:class:`TurnTimings`) because the felt latency of the assistant is
the product this module owns; `scripts/bench_chat.py` reads those numbers rather than guessing
them from the outside.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
import time
import uuid
from collections import deque
from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, NamedTuple, Protocol
from weakref import WeakSet

from nox.ai.base import AiRequest, AiRole, Message, Router, ToolCallRequest, ToolDefinition
from nox.ai.errors import (
    BudgetExceededError,
    NoProviderAvailableError,
    NoProviderCause,
    ProviderError,
    RouterError,
)
from nox.ai.escalation import ASKED_CLAUDE, EscalationPolicy, declines_claude
from nox.ai.fastpath import FastPath
from nox.ai.limits import ProviderLimit
from nox.ai.notices import CLAUDE_NOT_REACHED, GAVE_UP_ON_TOOLS, failure_notice
from nox.ai.tooluse import render_result
from nox.core.completion import run_to_completion
from nox.core.events import E, Event, EventBus
from nox.core.feedback import Failed, Feedback, Receipt, Unrecorded
from nox.core.hooks import NamedHooks
from nox.core.logging import get_logger
from nox.core.state import Mode, StateManager
from nox.core.toolloop import ActiveTurn, ToolEvent, ToolLoop
from nox.security.taint import FOLLOW_UP_CONVERSATION, UNTRUSTED_CONVERSATIONS
from nox.voice.barge_in import is_stop_phrase
from nox.voice.base import Channel, TtsRequest
from nox.voice.tts.normalize import CodeSkipper, strip_markup
from nox.voice.tts.sentences import split_stream

log = get_logger(__name__)

_SENTENCE_END = re.compile(r"(?<=[.!?…])\s+|(?<=[.!?…])$")

#: Clause boundaries the first utterance of a turn may be cut at, and the length from which a long
#: opening sentence is worth starting early: below ~40 characters the sentence ends soon anyway,
#: and a two-word fragment spoken alone sounds broken.
_CLAUSE_MARKS = (", ", ": ", " - ", " – ", "; ")
FIRST_CLAUSE_MIN_CHARS = 40

#: A turn with tools may take its whole budget plus time for dialogs and the final answer.
TOOL_TURN_MARGIN_S = 30.0

#: The most messages private mode keeps in memory, over all conversations.
PRIVATE_HISTORY_MAX = 200

#: Said once when a tool loop keeps the user waiting with nothing said yet (`filler_delay_s`).
TOOL_FILLER = {"de": "Moment, ich schau nach.", "en": "One moment, let me check."}

#: Provider id reported for a turn the deterministic fast path answered. It is a real provider name
#: in the dashboard badge on purpose: the user must be able to see that no language model was asked.
FAST_PATH_PROVIDER = "fastpath"

#: Provider id reported for a turn no model answered and Nox itself said why (`failure_notice`).
NOTICE_PROVIDER = "notice"


class Speaker(Protocol):
    async def say(self, request: TtsRequest) -> None: ...
    async def interrupt(self, *, reason: str) -> None: ...


class PresetGate(Protocol):
    """Resolves a sentence to a preset, runs it, and returns what to answer.

    `None` means no preset matched and the sentence continues on its ordinary path.
    """

    def claims(self, text: str) -> bool:
        """Whether `handle` would take `text` as its command; runs nothing."""
        ...

    async def handle(self, text: str, language: str) -> str | None: ...


class CommandGate(Protocol):
    """Sentences Nox carries out itself, without a model (forgetting, snoozing a reminder)."""

    def claims(self, text: str, conversation: str = "") -> bool: ...

    def heard(self, text: str, conversation: str) -> None:
        """Called for every turn, before anything answers it: an open question ends with a
        sentence that does not answer it."""

    async def handle(
        self, text: str, language: str, conversation: str, *, on_air: bool
    ) -> str | None: ...


class MarkingGate(Protocol):
    """Like `PresetGate`, for presets and playback: an answer with words that are not Nox's own (a
    title, a tool's reason) taints `conversation`."""

    def claims(self, text: str) -> bool: ...

    async def handle(self, text: str, language: str, conversation: str) -> str | None: ...


class SpokenAnswers(Protocol):
    """An open permission question answered by voice (`nox.core.spoken_confirmation`)."""

    def answer(self, text: str, language: str) -> str | None: ...


class HomeCommands(Protocol):
    """Carries out a short home command; `None`: not one, the sentence goes on."""

    def claims(self, text: str) -> bool:
        """Whether `text` may be a home command; looks nothing up."""
        ...

    async def handle(self, text: str, language: str, conversation: str) -> str | None: ...


class RecordedTurn(NamedTuple):
    """One turn of the history, with whether it was said while cloud models were not allowed."""

    role: str
    text: str
    private: bool = False


class TurnStore(Protocol):
    async def record(
        self,
        session_id: str,
        role: str,
        text: str,
        *,
        provider: str = "",
        latency_ms: int = 0,
        private: bool = False,
        conversation: str = "",
    ) -> None: ...
    async def recent(self, session_id: str, limit: int) -> list[tuple[str, str]]: ...
    async def recent_turns(
        self, session_id: str, limit: int, *, conversation: str = ""
    ) -> list[RecordedTurn]: ...


class MemoryPolicy(Protocol):
    def allows_memory_write(self) -> bool: ...


@dataclass(frozen=True, slots=True)
class TurnContext:
    """What the memory layer contributes to one turn.

    `block` is prompt-ready text (heading included) that is appended to the system message, or
    empty when nothing relevant was found. `relevance` is the best semantic score behind that
    block (0.0 when the block is empty or came from keyword search only), which is what the
    escalation policy weighs - a long question with no relevant memory is the case a 3B model
    answers badly.
    """

    block: str = ""
    relevance: float = 0.0
    items: int = 0
    #: Whether `block` carries text of the user's notes (`ToolLoop.mark_note_text`).
    notes: bool = False


#: Awaited once per turn, before the system message is built. Returning an empty
#: :class:`TurnContext` means "nothing to add"; raising is the caller's bug, not the turn's.
ContextProvider = Callable[[str], Awaitable[TurnContext]]


@dataclass
class TurnTimings:
    """Wall-clock milliseconds per stage of one turn, measured, never estimated."""

    context_ms: float = 0.0
    prompt_build_ms: float = 0.0
    first_token_ms: float = 0.0
    #: First *complete sentence*, which is when sentence-wise TTS can start speaking.
    first_sentence_ms: float = 0.0
    total_ms: float = 0.0


@dataclass
class Turn:
    request_id: str
    text: str
    response: str = ""
    provider: str = ""
    degraded: bool = False
    chunks: int = 0
    #: Spoken without name or key right after an answer: possibly not the user's words.
    follow_up: bool = False
    #: The recogniser hardly trusted the words (`OrchestratorConfig.min_action_confidence`).
    unsure: bool = False
    #: What the user got of the answer: the sentences that were played, or, unspoken, the text.
    heard: str = ""
    timings: TurnTimings = field(default_factory=TurnTimings)
    #: Fast-path intent that answered this turn without a language model; empty when a model did.
    fast_path: str = ""
    #: Why this turn was routed to the reasoning chain instead of the chat chain; empty when not.
    escalated: str = ""
    #: Tools this turn used, in order. Empty for the great majority of turns, and that is the
    #: point: it is data, so "did it actually do something" is answerable without the transcript.
    tools_used: list[str] = field(default_factory=list)
    #: Tools the provider ran on its own side (Claude Code's web search), outside Nox's tool loop.
    provider_tools: list[str] = field(default_factory=list)
    #: Cloud models were not allowed at some point during this turn. Sticky, and shared by the
    #: user's message and the answer: both are stored private, whatever the mode at the end.
    private: bool = False
    #: Memory writes were not allowed at some point during the turn: nothing of it is stored.
    unrecordable: bool = False
    #: Private mode was on at some point during the turn: kept in memory only, never stored.
    off_record: bool = False
    recorded: bool = False
    #: The conversation the turn belongs to (`Orchestrator.conversation_for`).
    conversation: str = ""
    #: Whether Nox was on air when that conversation was resolved; holds for the whole turn.
    on_stream: bool = False
    #: A call of this turn that can start the stream succeeded, so a stream that starts now may
    #: be its own doing. `obs_starting` counts such calls still running: OBS may report the
    #: stream before the call returns.
    used_obs: bool = False
    obs_starting: int = 0


#: The channel of a turn whose caller named none: the local chat.
DEFAULT_CHANNEL = "chat"
#: Channel of the voice pipeline.
VOICE_CHANNEL = "voice"
#: What the user says to start over: a fresh conversation, with nothing of the old one in it.
_NEW_CONVERSATION = re.compile(
    r"^(?:(?:hey |ok |okay )?nox[,:]? )?(?:bitte )?(?:lass uns (?:ein )?|starte? (?:ein |a )?)?"
    r"(?:neues gespräch|neuer chat|new conversation|new chat|neu anfangen|start over)"
    r"(?: (?:anfangen|beginnen|starten|bitte|please))?[.!]?$",
    re.IGNORECASE,
)
#: The answer to `_NEW_CONVERSATION`.
NEW_CONVERSATION_REPLY: dict[str, str] = {
    "de": "Okay, neues Gespräch.",
    "en": "Okay, new conversation.",
}


#: The `obs.request` types that can start the stream output.
_STARTS_STREAM = frozenset({"StartStream", "ToggleStream", "StartOutput", "ToggleOutput"})


#: Stands for a stop whose words did not reach the core.
STOP_WORD = "stopp"
#: What a typed stop is answered with. Nothing is said aloud: silence is what was asked for.
STOPPED_REPLY = {"de": "Gestoppt.", "en": "Stopped."}


#: The answer to a command that was heard unsurely. `{text}` is what was understood.
UNSURE_REPLY = {
    "de": "Ich bin nicht sicher, ob ich dich richtig verstanden habe: „{text}“. "
    "Sag es bitte noch einmal.",
    "en": "I am not sure I heard you right: “{text}”. Please say it again.",
}
#: Said to the model about words the recogniser hardly trusts; the limit itself is enforced by
#: the tool loop.
UNSURE_NOTE = (
    "The speech recogniser is unsure about these words. If they ask you to do something, do not "
    "do it: ask 'did you mean ...?' first."
)
#: Ends the stored form of an answer that was cut off: what was heard of it, then this.
INTERRUPTED_MARK = "[unterbrochen]"


#: Said when words meant for Nox could not be recognised, and what may help when it goes on.
NOT_UNDERSTOOD = {"de": "Das habe ich nicht verstanden.", "en": "I did not catch that."}
NOT_UNDERSTOOD_HELP = {
    "de": "Ich verstehe dich gerade nicht. Prüf bitte dein Mikrofon oder schreib mir im Chat.",
    "en": "I cannot understand you right now. Please check your microphone or type to me.",
}


#: The answer to a follow-up that asks for something only the name or the key may ask for.
NEEDS_NAME_REPLY = {
    "de": "Dafür brauche ich meinen Namen oder die Sprechtaste.",
    "en": "For that I need my name or the talk key.",
}


#: Said to the model about a follow-up turn; the limit itself is enforced by the tool loop.
FOLLOW_UP_NOTE = (
    "These words followed your answer without your name, so they may not be meant for you: you "
    "may only look things up. Anything that changes something needs a request with your name. "
    "You have no web search for this: when the answer needs current or online information "
    "(weather, news, prices), do not guess - ask the user to say your name and ask again."
)


#: In front of what is stored of a follow-up turn (both sides): possibly not the user's words, so
#: a turn that may act does not get it back as history.
FOLLOW_UP_MARK = "[without wake word] "


def is_new_conversation_request(text: str) -> bool:
    """Whether `text` asks for a fresh conversation ("neues Gespräch", "new conversation")."""
    return _NEW_CONVERSATION.match(text.strip()) is not None


@dataclass(slots=True)
class _Conversation:
    channel: str
    id: str
    last_used: float
    #: A follow-up ran in it, so tool results may sit under its follow-up key as well.
    followed_up: bool = False
    #: Held on air: kept apart from what was said off air.
    on_stream: bool = False


#: The turns `_cancel_once` has cancelled. Not `Task.cancelling()`: that also counts a time limit
#: inside the turn that is just expiring, and a stop in that moment would be lost.
_cancelled_turns: WeakSet[asyncio.Task[Turn]] = WeakSet()

#: A newer input takes the turn's place, or Nox went on air: these cancel it only once. Every
#: other reason says stop, and cancels again a turn that is still running after an earlier
#: cancellation.
_REPLACE_REASONS = frozenset({"new_input", "barge_in", "went_on_air"})

#: The request id of the turn on whose behalf the current task runs, so that a switch a turn makes
#: itself does not end that turn.
_ACTING_TURN: ContextVar[str] = ContextVar("nox_acting_turn", default="")

#: Said when Nox went on air between a tool call and the model's answer to it.
WENT_ON_AIR_REPLY = {
    "de": "Ich bin jetzt auf Sendung und höre hier auf.",
    "en": "I am on air now, so I stop here.",
}


def _cancel_once(task: asyncio.Task[Turn]) -> None:
    """Cancel `task` unless it already was: a turn that is unwinding after one cancellation must
    not have that cut short by the next barge-in or caller that gives up."""
    if not task.done() and task not in _cancelled_turns:
        _cancelled_turns.add(task)
        task.cancel()


async def _unwound(task: asyncio.Task[Turn]) -> Turn:
    """`await task`, except when the caller is cancelled: then the turn is cancelled once and
    waited for until it has finished unwinding - however often the caller is cancelled
    meanwhile - so the turn slot is never handed on while the turn still runs, and its clean-up
    is never cut short by a second cancellation."""
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        _cancel_once(task)
        while not task.done():
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.wait({task})
        if not task.cancelled():
            task.exception()  # retrieved: the caller's cancellation is what goes up
        raise


@dataclass
class OrchestratorConfig:
    history_turns: int = 8
    max_tokens: int = 400
    default_language: str = "de"
    channel: Channel = Channel.PRIVATE
    speak: bool = True
    #: How long a tool loop may keep a speaking user waiting in silence before the filler.
    filler_delay_s: float = 2.0
    #: A conversation idle this long is over: the next turn on its channel starts a fresh one -
    #: no history, a new model context, no taint. 0 = never.
    conversation_idle_s: float = 3600.0
    #: A spoken turn the recogniser trusts less than this switches and writes nothing before the
    #: user has said it again.
    min_action_confidence: float = 0.55


@dataclass
class _TurnSpeech:
    """Speech state of one turn: whether anything was said yet, and the pending filler."""

    speak: bool
    spoken: bool = False
    filler_task: asyncio.Task[None] | None = None
    #: A code block is announced, not read out (`nox.voice.tts.normalize`).
    code: CodeSkipper = field(default_factory=CodeSkipper)
    #: The one sign that an answer is taking a while (`nox.core.feedback`).
    sign_task: asyncio.Task[None] | None = None

    def text_arrived(self) -> None:
        """The model's own words are here: a filler that has not started yet is not needed."""
        self.cancel_sign()
        task = self.filler_task
        if task is not None and not task.done() and not self.spoken:
            task.cancel()

    def cancel_sign(self) -> None:
        if self.sign_task is not None and not self.sign_task.done():
            self.sign_task.cancel()

    def cancel_filler(self) -> None:
        if self.filler_task is not None and not self.filler_task.done():
            self.filler_task.cancel()


@dataclass
class Orchestrator:
    bus: EventBus
    state: StateManager
    router: Router
    speaker: Speaker | None
    turns: TurnStore | None
    memory_policy: MemoryPolicy | None
    system_prompt: Callable[[], str]
    config: OrchestratorConfig = field(default_factory=OrchestratorConfig)
    session_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    #: Set by `nox.memory.install` to make the prompt retrieval-augmented. `None` = no memory.
    context_provider: ContextProvider | None = None
    #: Set by `nox.memory.install`: what Nox knows about the user, rendered for the prompt. It sits
    #: between the stable personality and the per-turn memory context, so it is cached as part of
    #: the prefix until a fact changes. `None` = nothing known, or no memory.
    profile_block: Callable[[], str] | None = None
    #: Set by `nox.memory.install`: told about every finished model turn, so facts about the user
    #: can be captured from it in the background. Never awaited inside the turn.
    on_turn_complete: Callable[[str, str], None] | None = None
    #: Set by `nox.presets.install` so a registered phrase reaches its preset before any
    #: model is asked. `None` = no presets.
    preset_gate: MarkingGate | None = None
    #: Set by `NoxCore` so "lass uns streamen" switches to stream mode instead of being talked
    #: about (`nox.core.mode_intents`). Asked after the presets: a phrase the user registered
    #: themselves wins over the built-in one. Same contract as `PresetGate`.
    mode_gate: PresetGate | None = None
    #: Set by `nox.settings.install`: spoken settings for waiting and signs
    #: (`nox.core.feedback_intents`). Asked after the mode gate, same contract.
    settings_gate: PresetGate | None = None
    #: Set by `nox.media.install`: spoken playback commands (`nox.media.intent`). Asked after
    #: the settings gate.
    music_gate: MarkingGate | None = None
    #: Set by `nox.home.install`: short home commands without a model (`nox.home.gate`). Asked
    #: after the music gate, and only for words that are the owner's and were heard surely.
    home_gate: HomeCommands | None = None
    #: Filled by `nox.memory.install` ("vergiss, dass ...") and `nox.day.install` (snooze).
    #: Asked after the settings gate; only words that are the user's own reach them.
    command_gates: list[CommandGate] = field(default_factory=list)
    #: Set by `NoxCore`: a spoken "nein" refuses the question the running voice turn waits on;
    #: a spoken "ja" allows nothing.
    spoken_confirmation: SpokenAnswers | None = None
    #: Set by `NoxCore`: tones, movements and the silent receipt (`nox.core.feedback`).
    feedback: Feedback | None = None
    #: Set by `nox.capabilities.install` so that everything reachable from the dashboard is
    #: also reachable by saying it. `None` = the model can only talk.
    tool_loop: ToolLoop | None = None
    #: Current facts (time, mode, privacy) for the turn context; `None` = none. An extension adds
    #: its own lines with `add_fact_source`, which sit after these and never replace them.
    facts: Callable[[], str] | None = None
    #: Set by `NoxCore` (the stream guard): why a model's call may not run because of what it
    #: would show others, and what a sentence may still say (None: nothing of it).
    screen_call: Callable[[str, Mapping[str, Any]], str | None] | None = None
    screen_spoken: Callable[[str, str], str | None] | None = None
    #: Whether cloud models are allowed right now. Turns recorded while they are not are marked
    #: private, and cloud providers never send them, not even later as history. `None` = always.
    cloud_allowed: Callable[[], bool] | None = None
    #: Set by `NoxCore`: told the id of every conversation that is discarded (a new conversation
    #: was asked for, or it sat idle past `conversation_idle_s`), which ends the permission
    #: session - every "remember for this session" grant goes with it. `None` = nobody listens.
    on_conversation_end: Callable[[str], None] | None = None
    fast_path: FastPath = field(default_factory=FastPath)
    escalation: EscalationPolicy = field(default_factory=EscalationPolicy)
    #: Set by `NoxCore`: whether Nox may say aloud, as the answer to the user, that a turn failed
    #: (`SpeechPolicy.may_report_failure`). Until it is set Nox stays quiet: a missing wiring must
    #: not become speech during mute or a game.
    failure_may_speak: Callable[[], bool] = lambda: False
    #: Monotonic seconds, for the idle timeout of conversations; a field so tests can move time.
    clock: Callable[[], float] = time.monotonic
    #: Set by `nox.private`: whether private mode is on. Its turns are never stored; they are
    #: kept here, in memory only, so the running conversation still has its history.
    private_session: Callable[[], bool] = lambda: False
    #: Set by `nox.private`: the spoken command for private mode. Asked only about words from
    #: this machine's microphone; returns the confirmation, or None when it was no command.
    #: The third argument: the words were addressed by name or key, not merely a follow-up.
    private_command: Callable[[str, str, bool], Awaitable[str | None]] | None = None
    _private_history: deque[tuple[str, RecordedTurn]] = field(
        default_factory=lambda: deque(maxlen=PRIVATE_HISTORY_MAX)
    )

    _active: asyncio.Task[Turn] | None = None
    #: The request id of the turn in `_active`: the first part of every utterance id it speaks
    #: (`_speak`), which is how a `tts.interrupted` is matched to the turn it belongs to.
    _active_request_id: str | None = None
    #: The request id of the newest turn from this machine's microphone: what is said for it is an
    #: answer the user may reply to without the wake word.
    _voice_request_id: str | None = None
    voice_turn: asyncio.Task[None] | None = None
    #: Sentences said beside a running turn, held so they are not collected mid-run.
    _asides: set[asyncio.Task[None]] = field(default_factory=set)
    _unsubs: list[Callable[[], None]] = field(default_factory=list)
    #: Cancellations started by a barge-in event, held so they are not collected mid-run.
    _barge_cancels: set[asyncio.Task[None]] = field(default_factory=set)
    _safe_mode: bool = False
    #: Shutdown has begun: nothing that still waits for its turn may start.
    _stopping: bool = False
    #: The live conversation of each channel (`conversation_for`).
    _conversations: dict[tuple[str, bool], _Conversation] = field(default_factory=dict)
    #: What currently reports a running stream, whatever the mode (`set_live_source`).
    _live_sources: set[str] = field(default_factory=set)
    #: The turn that has its conversation and may still be running.
    _running: Turn | None = None
    #: The one turn that may run (`handle_text`), and how many barge-ins wait to take it.
    _slot: asyncio.Lock = field(default_factory=asyncio.Lock)
    _barge_pending: int = 0
    #: Counts barge-ins; the newest one's number is the one that may run.
    _barge_ticket: int = 0
    #: What extensions add to the facts (`add_fact_source`), in the order they registered.
    _fact_sources: NamedHooks[Callable[[], str]] = field(
        default_factory=lambda: NamedHooks("fact source")
    )
    #: What a stop ends besides the turn (`add_user_stop_hook`).
    _user_stop_hooks: NamedHooks[Callable[[], None]] = field(
        default_factory=lambda: NamedHooks("user stop hook")
    )

    def add_fact_source(self, name: str, source: Callable[[], str]) -> None:
        """Add a line source to the turn context, after `facts` and the sources registered before
        it (an empty answer adds nothing). A name registers once: a second registration under it
        raises `DuplicateHookError` instead of showing the same line twice."""
        self._fact_sources.add(name, source)

    def add_user_stop_hook(self, name: str, hook: Callable[[], None]) -> None:
        """Run `hook` when the user says stop: for what outlives a turn, like a computer-use
        session. A name registers once."""
        self._user_stop_hooks.add(name, hook)

    def _user_stopped(self) -> None:
        for hook in self._user_stop_hooks:
            try:
                hook()
            except Exception as exc:  # noqa: BLE001 - one failure never keeps the rest running
                log.error("orchestrator.stop_hook_failed", error=type(exc).__name__)

    async def start(self) -> None:
        self._stopping = False
        self._unsubs = [
            self.bus.subscribe(E.VOICE_TRANSCRIPT_READY, self._on_transcript),
            self.bus.subscribe(E.VOICE_STOP_PHRASE, self._on_stop_phrase),
            self.bus.subscribe(E.VOICE_STT_FAILED, self._on_stt_failed),
            self.bus.subscribe(E.TTS_INTERRUPTED, self._on_tts_interrupted),
            self.bus.subscribe(E.SECURITY_KILL_SWITCH, self._on_kill),
            self.bus.subscribe(E.SYSTEM_STARTED, self._on_started),
            self.bus.subscribe(E.SYSTEM_STOPPING, self._on_stopping),
            self.bus.subscribe(E.STATE_CHANGED, self._on_state_changed),
            self.bus.subscribe(E.STREAM_STARTED, self._on_stream_started),
            self.bus.subscribe(E.STREAM_ENDED, self._on_stream_ended),
        ]
        await self.bus.publish(
            Event(name=E.SESSION_STARTED, payload={"session_id": self.session_id})
        )

    async def stop(self) -> None:
        self._stopping = True
        for u in self._unsubs:
            u()
        self._unsubs.clear()
        for pending in list(self._barge_cancels):
            pending.cancel()
        await self.cancel(reason="stop")
        if self.voice_turn is not None and not self.voice_turn.done():
            self.voice_turn.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self.voice_turn
        await self.bus.publish(Event(name=E.SESSION_ENDED, payload={"session_id": self.session_id}))

    # -- entry points -----------------------------------------------------------------------------
    async def handle_text(
        self,
        text: str,
        *,
        language: str | None = None,
        speak: bool | None = None,
        on_chunk: Callable[[str], Awaitable[None] | None] | None = None,
        channel: str = DEFAULT_CHANNEL,
        barge_in: bool = True,
        context_note: str = "",
        follow_up: bool = False,
        untrusted: bool = False,
        unsure: bool = False,
        local_owner: bool = False,
    ) -> Turn:
        """Process a user utterance. Cancels an in-flight turn (barge-in semantics).

        `channel` names where the user is talking: `voice`, `chat:<client>` for a dashboard client,
        `remote:<device>` for a paired phone. Each channel has a conversation of its own - its own
        history, model context and taint (`nox.security.taint`).

        `barge_in=False` (a node's voice satellite) cancels nothing and interrupts no speech:
        the turn waits until the one in flight - and the question it may be waiting on - is over.
        `context_note` is said to the model in this turn's context (where the words came from).
        `follow_up`: spoken right after an answer, without the wake word or a key, so possibly by
        somebody else. It switches nothing, may only use tools that read, and is not counted as
        the user's words.
        `untrusted`: the words may not be the user's own, so the conversation they land in counts
        as holding content Nox cannot read, and they take no shortcut (a routine, a mode, a
        setting, music, a memory or home command).
        `unsure`: the recogniser hardly trusts the words, so they switch and write nothing.
        `local_owner`: typed by the owner in the shell or the dashboard on this computer. Every
        other caller but the local voice counts as away: a command gate with `handle_remote`
        only says where its command works.

        A bare stop phrase ("Nox, stopp") is not a turn: it ends the one that runs, whether it is
        still thinking, using a tool or speaking, and reaches no model.
        """
        # Before every way out below (a stop, a refusal, being overtaken by newer input).
        self._heard_in(text, channel)
        if self._safe_mode:
            raise RuntimeError("safe mode: AI requests are disabled until resume")
        language = language or self.config.default_language
        if is_stop_phrase(text):
            return await self._stop_requested(language, on_chunk, channel, barge_in=barge_in)
        # One turn at a time (the slot). A barge-in says so before its first await, cancels what
        # runs and takes the slot next; a waiting turn that gets the slot while a barge-in is
        # pending gives it back at once - so two turns never run together, and a kill or the next
        # input always cancels the one that does. Of two barge-ins in the same cancel window the
        # newer wins: the older one, once it holds the slot, sees that it was superseded before
        # it starts anything and steps aside, exactly as if its turn had been cancelled.
        if barge_in:
            self._barge_pending += 1
            self._barge_ticket += 1
            mine = self._barge_ticket
            try:
                await self.cancel(reason="new_input")
                await self._slot.acquire()
            finally:
                self._barge_pending -= 1
            if mine != self._barge_ticket:
                self._slot.release()
                raise asyncio.CancelledError("superseded by newer input")
        else:
            await self._wait_for_slot()
        try:
            if self._safe_mode:
                raise RuntimeError("safe mode: AI requests are disabled until resume")
            if self._stopping:
                raise RuntimeError("shutting down: no new requests")
            request_id = uuid.uuid4().hex
            task = asyncio.create_task(
                self._run(
                    text,
                    language,
                    speak,
                    on_chunk,
                    channel,
                    note=context_note,
                    request_id=request_id,
                    follow_up=follow_up,
                    untrusted=untrusted,
                    unsure=unsure,
                    local_owner=local_owner,
                )
            )
            self._active = task
            self._active_request_id = request_id
            try:
                return await _unwound(task)
            finally:
                if self._active is task:
                    self._active = None
                    self._active_request_id = None
                    self._running = None
        finally:
            self._slot.release()

    async def _stop_requested(
        self,
        language: str,
        on_chunk: Callable[[str], Awaitable[None] | None] | None,
        channel: str,
        *,
        barge_in: bool,
    ) -> Turn:
        """Answer a stop phrase: cancel what runs and what is about to take the slot. A turn that
        may not barge in (a node's satellite) stops nothing."""
        if barge_in:
            self._user_stopped()
            running = self._active is not None and not self._active.done()
            self._barge_ticket += 1  # a barge-in still waiting for the slot steps aside
            await self.cancel(reason="user_stop")
            if running and channel == VOICE_CHANNEL:
                await self._stop_receipt()
        reply = STOPPED_REPLY.get(language[:2], STOPPED_REPLY["en"])
        if on_chunk is not None:
            result = on_chunk(reply)
            if result is not None:
                await result
        return Turn(
            request_id=uuid.uuid4().hex,
            text="",
            response=reply,
            provider=FAST_PATH_PROVIDER,
            fast_path="stop",
        )

    async def _stop_receipt(self) -> None:
        """The short tone that says the stop was understood (`Feedback` decides whether)."""
        if self.feedback is not None:
            await self.feedback.cue("done")

    async def _wait_for_slot(self) -> None:
        """The slot for a turn that waits its turn: never ahead of a pending barge-in."""
        while True:
            await self._slot.acquire()
            if self._barge_pending == 0:
                return
            self._slot.release()
            await asyncio.sleep(0.01)

    async def cancel(self, *, reason: str, end_tools: bool = False) -> None:
        """Cancel the running turn and wait until it is over. `end_tools` ends every open tool
        turn before that wait."""
        task = self._active
        running = task if task is not None and not task.done() else None
        if running is not None:
            if reason in _REPLACE_REASONS:
                _cancel_once(running)
            else:
                _cancelled_turns.add(running)
                running.cancel()
        # After the turn was told to stop, so it does not take a tool that ended for a result.
        if end_tools and self.tool_loop is not None:
            await self.tool_loop.end_all()
        if running is not None:
            # `wait`, not `await task`: when this caller is cancelled meanwhile (a barge-in whose
            # caller gave up) the error goes up - it must not take the slot and start a turn
            # nobody waits for - and the turn's own clean-up goes on.
            await asyncio.wait({running})
            error = None if running.cancelled() else running.exception()
            log.debug("orchestrator.cancelled", reason=reason, error=str(error or "cancelled"))
        if self.speaker is not None:
            try:
                await self.speaker.interrupt(reason=reason)
            except Exception as exc:
                log.warning("orchestrator.interrupt_failed", error=str(exc))

    # -- conversations -----------------------------------------------------------------------------
    def conversation_for(self, channel: str, *, on_stream: bool | None = None) -> str:
        """The id of `channel`'s live conversation; a fresh one after the idle timeout. On air a
        channel has a conversation of its own, so neither the history nor a warm model session
        carries over from off air."""
        now = self.clock()
        key = (channel, self.on_air() if on_stream is None else on_stream)
        live = self._conversations.get(key)
        idle = self.config.conversation_idle_s
        if live is not None and idle > 0 and now - live.last_used > idle:
            log.info("orchestrator.conversation_expired", channel=channel)
            self._discard(live)
            live = None
        if live is None:
            identifier = f"{channel}#{uuid.uuid4().hex[:12]}"
            live = _Conversation(channel, identifier, now, on_stream=key[1])
            self._conversations[key] = live
        live.last_used = now
        return live.id

    def on_air(self) -> bool:
        """Whether others may be watching: a live source reports a stream, or the mode is
        `stream`, whatever else the mode says. A recording alone does not count."""
        return (
            bool(self._live_sources) or str(self.state.get("assistant.mode")) == Mode.STREAM.value
        )

    def set_live_source(self, source: str, live: bool) -> None:
        """`source` (OBS, the Twitch channel) says whether the stream runs. Each source only ends
        what it reported itself: on air lasts until the last one has ended."""
        if not live:
            self._live_sources.discard(source)
        elif source not in self._live_sources:
            self._live_sources.add(source)
            self._end_off_air_turn(by_obs=True)

    def _overtaken(self, turn: Turn) -> bool:
        """Nox went on air after `turn` began off air: nothing more of it may be released."""
        return not turn.on_stream and self.on_air()

    def _bind(self, turn: Turn, channel: str, *, untrusted: bool) -> None:
        """Give `turn` its conversation, for on air or off air as it is right now."""
        turn.on_stream = self.on_air()
        turn.conversation = self.conversation_for(channel, on_stream=turn.on_stream)
        self._running = turn
        if turn.follow_up:
            self._conversations[channel, turn.on_stream].followed_up = True
        # Before anything can look at the conversation, a tool call above all.
        if untrusted and self.tool_loop is not None and self.tool_loop.taint is not None:
            self.tool_loop.taint(turn.conversation, None)

    def new_conversation(self, channel: str) -> None:
        """Start `channel` over: the next turn has no history, a new model context, no taint."""
        for on_stream in (False, True):
            live = self._conversations.pop((channel, on_stream), None)
            if live is not None:
                self._discard(live)

    def _discard(self, conversation: _Conversation) -> None:
        """The conversation's context is gone for good: its history is no longer replayed (the
        next one has another id), the warm model session is replaced on the next turn (it belongs
        to another conversation), so whatever untrusted content it held is gone - and only now
        does its taint go too. The remembered grants end with it (`on_conversation_end`)."""
        key = (conversation.channel, conversation.on_stream)
        if self._conversations.get(key) is conversation:
            del self._conversations[key]
        kept = [item for item in self._private_history if item[0] != conversation.id]
        self._private_history.clear()
        self._private_history.extend(kept)
        if self.tool_loop is not None:
            self.tool_loop.forget(conversation.id)
            if conversation.followed_up:
                self.tool_loop.forget(f"{FOLLOW_UP_CONVERSATION}{conversation.id}")
        if self.on_conversation_end is not None:
            self.on_conversation_end(conversation.id)

    def voice_turn_conversation(self) -> str | None:
        """The conversation of the running turn when it was spoken at this machine's
        microphone; None without such a turn."""
        if self._active is None or self._active.done() or self._running is None:
            return None
        if self._active_request_id != self._voice_request_id:
            return None
        return self._running.conversation

    async def ask_aloud(self, text: str, language: str) -> None:
        """Say something about the running turn while it waits: on the private channel, with the
        answer heard without the name, and as no sentence of that turn - talking over it must not
        end the turn. Held back like a failure notice (mute, a running game)."""
        if self.speaker is None or not self.failure_may_speak():
            return
        request = TtsRequest(
            utterance_id=f"ask:{uuid.uuid4().hex[:8]}",
            text=text,
            language=language,
            channel=Channel.PRIVATE,
            reply_window=True,
        )
        try:
            await self.speaker.say(request)
        except Exception as exc:  # noqa: BLE001 - the question is on the screen as well
            log.warning("orchestrator.speech_failed", error=type(exc).__name__)

    def _answers_a_question(self, text: str, language: str) -> bool:
        """Whether `text` answered an open permission question, which leaves the turn running."""
        if self.spoken_confirmation is None:
            return False
        reply = self.spoken_confirmation.answer(text, language)
        if reply is None:
            return False
        task = asyncio.create_task(self.ask_aloud(reply, language), name="nox-answered")
        self._asides.add(task)
        task.add_done_callback(self._asides.discard)
        return True

    async def say_notice(self, text: str, language: str) -> None:
        """Say something Nox itself has to tell the user, unless speaking is held back (mute,
        a running game) - the same rule as for a failure notice."""
        await self._say_failure(text, language, uuid.uuid4().hex)

    async def end_private_session(self) -> None:
        """Private mode ended: drop what was held in memory for it. Every conversation starts
        over, so neither the history nor a warm model session carries the private part on."""
        # A turn still running holds that context (and its taint): it ends first. The turn that
        # carries the spoken command itself is not cancelled.
        if self._active is not None and self._active is not asyncio.current_task():
            await self.cancel(reason="private_mode_off")
        self._private_history.clear()
        for channel, _ in list(self._conversations):
            self.new_conversation(channel)

    # -- handlers ----------------------------------------------------------------------------------
    async def _on_transcript(self, ev: Event) -> None:
        if not ev.payload.get("addressed_to_nox", False):
            return
        text = str(ev.payload.get("text", "")).strip()
        if not text:
            return
        language = str(ev.payload.get("language") or self.config.default_language)
        # Before anything that drops or replaces: the answer belongs to the turn that waits.
        if self._answers_a_question(text, language):
            return
        follow_up = bool(ev.payload.get("follow_up", False))
        if follow_up and self._active is not None and not self._active.done():
            # Without its name nobody cuts Nox off in the middle of a turn: this was heard in a
            # pause of an answer that is still being written.
            log.debug("orchestrator.follow_up_during_turn")
            return
        # Never await the turn here. This handler runs inside the hub's delivery of the worker's
        # inbound event; awaiting LLM + TTS there stalled that connection's dispatch, and the
        # `tts.finished` the turn waits for (from the same worker) could never arrive - a deadlock
        # that killed the worker after 45 s of missed heartbeats (2026-09-15).
        unsure = float(ev.payload.get("confidence", 1.0)) < self.config.min_action_confidence
        self.voice_turn = asyncio.create_task(
            self._voice_turn(text, language, follow_up, unsure), name="nox-voice-turn"
        )

    async def _voice_turn(
        self, text: str, language: str, follow_up: bool = False, unsure: bool = False
    ) -> None:
        try:
            await self.handle_text(
                text,
                language=language,
                channel=VOICE_CHANNEL,
                follow_up=follow_up,
                unsure=unsure,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - a failed turn is logged, never fatal
            log.warning("orchestrator.turn_failed", error=str(exc))
            if not self._safe_mode:  # after the kill switch silence is what the user asked for
                # Only a provider's own error is told as the model's; a broken store is not
                # "the model does not answer".
                cause = (
                    NoProviderCause.FAILED
                    if isinstance(exc, ProviderError)
                    else NoProviderCause.INTERNAL
                )
                text = failure_notice(language, cause, now=datetime.now(UTC))
                await self._say_failure(text, language, "voice")
                await self._publish_turn_failed(cause, language)

    async def _on_stop_phrase(self, _: Event) -> None:
        """The worker heard a stop phrase that is no request of its own: end the voice turn that
        is still at work. Only a voice turn - a word from the room does not end what somebody is
        typing. In a task of its own, like a barge-in (`_on_tts_interrupted`)."""
        # No transcript follows: an open question ("vergiss ...") ends here.
        self._heard_in(STOP_WORD, VOICE_CHANNEL)
        self._user_stopped()
        turn = self._active
        if turn is None or turn.done() or self._active_request_id != self._voice_request_id:
            return
        task = asyncio.create_task(self._stop_voice_turn(turn), name="nox-stop-cancel")
        self._barge_cancels.add(task)
        task.add_done_callback(self._barge_cancels.discard)

    async def _on_stt_failed(self, ev: Event) -> None:
        """Words for Nox were not recognised: say so, and after three in a row what may help.
        In a task of its own: this runs inside the delivery of the worker's event."""
        if self._safe_mode or (self._active is not None and not self._active.done()):
            return
        language = str(ev.payload.get("language") or "")
        if language in ("", "auto"):
            language = self.config.default_language
        failures = int(ev.payload.get("failures", 1))
        notices = NOT_UNDERSTOOD_HELP if failures % 3 == 0 else NOT_UNDERSTOOD
        text = notices.get(language[:2], notices["en"])
        task = asyncio.create_task(
            self._say_failure(text, language, "voice"), name="nox-not-understood"
        )
        self._barge_cancels.add(task)
        task.add_done_callback(self._barge_cancels.discard)

    async def _stop_voice_turn(self, turn: asyncio.Task[Turn]) -> None:
        if self._active is turn:
            await self.cancel(reason="user_stop")
            await self._stop_receipt()

    async def _on_tts_interrupted(self, ev: Event) -> None:
        """The user talked over Nox (the worker decided that): stop the turn that is still
        producing sentences, so none of its later sentences is spoken after the interruption.

        Only the worker's own barge-in counts; the interruptions this class asks for itself
        (`new_input`, kill, stop) carry other reasons and would otherwise come back as events.
        The cancel runs in a task of its own: this handler runs inside the delivery of the
        worker's event, and `cancel` waits on the worker (see `_on_transcript`).

        The event names the sentence it cut off, and that sentence has to be one of the running
        turn's: the worker reports an interruption for every sentence it drops, and such a report
        can arrive after the user has already moved on and a newer turn has started. That turn did
        not say anything that was interrupted, and must not be cancelled for it.
        """
        turn = self._active
        if ev.payload.get("reason") != "barge_in" or turn is None or turn.done():
            return
        if not self._speech_is_of_active_turn(ev.payload.get("utterance_id")):
            log.debug(
                "orchestrator.barge_in_of_another_turn", utterance=ev.payload.get("utterance_id")
            )
            return
        task = asyncio.create_task(self._cancel_turn(turn, "barge_in"), name="nox-barge-in-cancel")
        self._barge_cancels.add(task)
        task.add_done_callback(self._barge_cancels.discard)

    @property
    def active_request_id(self) -> str | None:
        """The request id of the turn that is running, or None between turns."""
        return self._active_request_id

    def _speech_is_of_active_turn(self, utterance_id: object) -> bool:
        """Whether `utterance_id` (`<request id>:<suffix>`, see `_speak`) belongs to the running
        turn. An id without a turn in front of it - a capture notice, a proactive remark - never
        does."""
        if self._active_request_id is None or not isinstance(utterance_id, str):
            return False
        return utterance_id.partition(":")[0] == self._active_request_id

    async def _cancel_turn(self, turn: asyncio.Task[Turn], reason: str) -> None:
        """Cancel `turn` unless a newer one has taken its place meanwhile."""
        if self._active is turn:
            await self.cancel(reason=reason)

    async def _on_state_changed(self, ev: Event) -> None:
        payload = ev.payload
        if payload.get("path") == "assistant.mode" and payload.get("new") == Mode.STREAM.value:
            self._end_off_air_turn(by_obs=False)

    async def _on_stream_started(self, _: Event) -> None:
        self.set_live_source("obs", True)

    async def _on_stream_ended(self, _: Event) -> None:
        self.set_live_source("obs", False)

    def _end_off_air_turn(self, *, by_obs: bool) -> None:
        """Nox went on air: a turn that began off air ends, unless it made the switch itself. In
        a task of its own, like a barge-in (`_on_tts_interrupted`)."""
        task, turn = self._active, self._running
        if task is None or task.done() or turn is None or turn.on_stream:
            return
        obs_own = turn.used_obs or turn.obs_starting > 0
        if _ACTING_TURN.get() == turn.request_id or (by_obs and obs_own):
            return
        cancel = asyncio.create_task(
            self._cancel_turn(task, "went_on_air"), name="nox-on-air-cancel"
        )
        self._barge_cancels.add(cancel)
        cancel.add_done_callback(self._barge_cancels.discard)

    async def _on_kill(self, _: Event) -> None:
        self._safe_mode = True
        for channel, _on_stream in list(self._conversations):
            self._heard_in(STOP_WORD, channel)
        await self.cancel(reason="kill_switch", end_tools=True)

    async def _on_started(self, _: Event) -> None:
        self._safe_mode = False

    async def _on_stopping(self, _: Event) -> None:
        self._stopping = True
        await self.cancel(reason="stopping")

    # -- core flow ---------------------------------------------------------------------------------
    async def _run(
        self,
        text: str,
        language: str,
        speak: bool | None,
        on_chunk: Callable[[str], Awaitable[None] | None] | None = None,
        channel: str = DEFAULT_CHANNEL,
        *,
        note: str = "",
        request_id: str | None = None,
        follow_up: bool = False,
        untrusted: bool = False,
        unsure: bool = False,
        local_owner: bool = False,
    ) -> Turn:
        started = time.perf_counter()
        request_id = request_id or uuid.uuid4().hex
        _ACTING_TURN.set(request_id)
        if channel == VOICE_CHANNEL:
            self._voice_request_id = request_id
        speak_enabled = self.config.speak if speak is None else speak
        # A node's voice satellite: words from a room, not necessarily the owner's. Neither
        # the preset nor the mode shortcut runs on them (only presets the owner marked
        # `from_satellites`, as an untrusted turn's), and "neues Gespräch" does not discard the
        # conversation or end its grants: the text goes on like any other untrusted turn.
        satellite = channel.startswith(UNTRUSTED_CONVERSATIONS)
        # Exactly the local voice channel: typed chat, phone bridge, stream and node satellites
        # never reach the switch, whatever they say.
        if channel == VOICE_CHANNEL and self.private_command is not None:
            spoken = await self.private_command(text, language, not (follow_up or unsure))
            if spoken is not None:
                turn = Turn(request_id=request_id, text=text, fast_path="private_mode")
                self._bind(turn, channel, untrusted=untrusted)
                self._heard(text, turn.conversation)
                turn.unrecordable = True  # the command itself is not kept either way
                return await self._deliver_fast_path(
                    turn,
                    spoken,
                    language,
                    speak=speak_enabled,
                    on_chunk=on_chunk,
                    started=started,
                )
        if unsure and not satellite and self._is_shortcut(text, channel):
            turn = Turn(request_id=request_id, text=text, fast_path="unsure")
            self._bind(turn, channel, untrusted=untrusted)
            reply = UNSURE_REPLY.get(language[:2], UNSURE_REPLY["en"]).format(text=text)
            return await self._deliver_fast_path(
                turn, reply, language, speak=speak_enabled, on_chunk=on_chunk, started=started
            )
        if is_new_conversation_request(text) and not satellite and not follow_up:
            self.new_conversation(channel)
            turn = Turn(request_id=request_id, text=text, fast_path="new_conversation")
            self._bind(turn, channel, untrusted=untrusted)
            reply = NEW_CONVERSATION_REPLY.get(language[:2], NEW_CONVERSATION_REPLY["en"])
            return await self._deliver_fast_path(
                turn, reply, language, speak=speak_enabled, on_chunk=on_chunk, started=started
            )
        turn = Turn(request_id=request_id, text=text, follow_up=follow_up, unsure=unsure)
        self._bind(turn, channel, untrusted=untrusted)
        #: Where this turn's tool calls are judged: a follow-up's count as untrusted, without
        #: marking the conversation itself (which would outlast the turn).
        judged = FOLLOW_UP_CONVERSATION if follow_up else ""
        judged_in = judged + turn.conversation
        # Before the first await: words said in private mode stay unrecordable even when the
        # mode is switched off while the turn is still being prepared.
        self._note_privacy(turn)
        self._heard(text, turn.conversation)

        before = self.feedback.mark() if self.feedback is not None else None
        if self.preset_gate is not None and not untrusted:
            if satellite or follow_up:
                # Only presets the owner released for words that may not be theirs.
                from_satellite = getattr(self.preset_gate, "handle_from_satellite", None)
                spoken = (
                    await from_satellite(text, language, conversation=judged_in)
                    if from_satellite is not None
                    else None
                )
            else:
                spoken = await self.preset_gate.handle(text, language, turn.conversation)
            if spoken is not None:
                turn.fast_path = "preset"
                say = speak_enabled
                if self.feedback is not None and say and channel == VOICE_CHANNEL:
                    if isinstance(spoken, Failed):
                        await self.feedback.failure()
                    elif isinstance(spoken, Receipt) and before is not None:
                        # The words still reach the chat and the history; only the voice is spared.
                        say = not await self.feedback.receipt(before)
                return await self._deliver_fast_path(
                    turn,
                    spoken,
                    language,
                    speak=say,
                    on_chunk=on_chunk,
                    started=started,
                )

        if follow_up and self._is_shortcut(text, channel):
            turn.fast_path = "needs_name"
            reply = NEEDS_NAME_REPLY.get(language[:2], NEEDS_NAME_REPLY["en"])
            return await self._deliver_fast_path(
                turn, reply, language, speak=speak_enabled, on_chunk=on_chunk, started=started
            )

        if self.mode_gate is not None and not (satellite or follow_up or untrusted):
            spoken = await self.mode_gate.handle(text, language)
            if spoken is not None:
                turn.fast_path = "mode"
                return await self._deliver_fast_path(
                    turn,
                    spoken,
                    language,
                    speak=speak_enabled,
                    on_chunk=on_chunk,
                    started=started,
                )

        if self.settings_gate is not None and not (satellite or follow_up or untrusted):
            spoken = await self.settings_gate.handle(text, language)
            if spoken is not None:
                turn.fast_path = "setting"
                return await self._deliver_fast_path(
                    turn,
                    spoken,
                    language,
                    speak=speak_enabled,
                    on_chunk=on_chunk,
                    started=started,
                )

        if not (satellite or follow_up or untrusted):
            at_the_computer = local_owner or channel == VOICE_CHANNEL
            for gate in self.command_gates:
                # Away from the computer a gate may only say where its command is carried out.
                away = None if at_the_computer else getattr(gate, "handle_remote", None)
                if away is not None:
                    spoken = away(text, language)
                else:
                    spoken = await gate.handle(
                        text, language, turn.conversation, on_air=turn.on_stream
                    )
                if spoken is None:
                    continue
                turn.fast_path = "command"
                if isinstance(spoken, Unrecorded):
                    turn.unrecordable = True
                return await self._deliver_fast_path(
                    turn,
                    spoken,
                    language,
                    speak=speak_enabled,
                    on_chunk=on_chunk,
                    started=started,
                )

        if self.music_gate is not None and not (satellite or follow_up or untrusted):
            spoken = await self.music_gate.handle(text, language, turn.conversation)
            if spoken is not None:
                turn.fast_path = "music"
                return await self._deliver_fast_path(
                    turn,
                    spoken,
                    language,
                    speak=speak_enabled,
                    on_chunk=on_chunk,
                    started=started,
                )

        if self.home_gate is not None and not (satellite or follow_up or untrusted or unsure):
            spoken = await self.home_gate.handle(text, language, turn.conversation)
            if spoken is not None:
                turn.fast_path = "home"
                return await self._deliver_fast_path(
                    turn,
                    spoken,
                    language,
                    speak=speak_enabled,
                    on_chunk=on_chunk,
                    started=started,
                )

        answer = self.fast_path.match(text, language)
        if answer is not None:
            turn.fast_path = answer.intent
            return await self._deliver_fast_path(
                turn, answer.text, language, speak=speak_enabled, on_chunk=on_chunk, started=started
            )

        context = await self._retrieve_context(text, turn.timings)
        build_started = time.perf_counter()
        history = await self._history(turn.conversation, follow_up=follow_up)
        # Nox may have gone on or off air while this turn was being prepared.
        while turn.on_stream != self.on_air():
            self._bind(turn, channel, untrusted=untrusted)
            history = await self._history(turn.conversation, follow_up=follow_up)
        judged_in = judged + turn.conversation
        # A note can carry words someone else wrote: saving asks from here on. On air the
        # block is left out of the prompt (`_turn_context`), so nothing is marked.
        if context.notes and context.block and not turn.on_stream and self.tool_loop is not None:
            self.tool_loop.mark_note_text(turn.conversation)
            if follow_up:
                self.tool_loop.mark_note_text(judged_in)
        tools = (
            self.tool_loop.begin(
                request_id,
                conversation=judged_in,
                user_text=text,
                follow_up=follow_up,
                on_air=lambda: turn.on_stream or self.on_air(),
                refuse=self.screen_call,
                unsure=unsure,
            )
            if self.tool_loop is not None
            else None
        )
        messages = [Message(role="system", content=self.system_prompt())]
        for past in history:
            messages.append(Message(role=past.role, content=past.text, private=past.private))
        messages.append(Message(role="user", content=text))
        if follow_up:
            note = "\n".join(part for part in (note, FOLLOW_UP_NOTE) if part)
        if unsure:
            note = "\n".join(part for part in (note, UNSURE_NOTE) if part)
        turn_context = self._turn_context(
            context, with_caveats=tools is not None, note=note, on_stream=turn.on_stream
        )
        decision = self.escalation.decide(text, relevance=context.relevance)
        turn.escalated = decision.reason
        turn.timings.prompt_build_ms = (time.perf_counter() - build_started) * 1000
        if decision.reason:
            log.info("orchestrator.escalated", request_id=request_id, reason=decision.reason)
        # Both messages are stored when the turn ends, with the privacy the whole turn had: a
        # switch in the middle must not leave the question public and the answer private.
        self._note_privacy(turn)
        ready: dict[str, object] = {}

        def _capture_ready(ev: Event) -> None:
            if ev.payload.get("request_id") == request_id:
                ready.update(ev.payload)

        unsub = self.bus.subscribe(E.AI_RESPONSE_READY, _capture_ready)
        speech = _TurnSpeech(
            speak=speak_enabled and self.speaker is not None, code=CodeSkipper(language)
        )
        if tools is not None:
            tools.listeners.append(lambda event: self._on_tool_event(event, speech, language, turn))
        failed = False
        try:
            if self.feedback is not None and speech.speak and channel == VOICE_CHANNEL:
                speech.sign_task = asyncio.create_task(
                    self.feedback.wait_then_sign(), name="nox-waiting-sign"
                )
            try:
                await self._converse(
                    turn,
                    messages,
                    decision.role,
                    language,
                    turn_context,
                    tools,
                    speech,
                    on_chunk,
                    started,
                )
            except RouterError as exc:
                failed = True
                await self._announce_failure(turn, exc, language, speech.speak, on_chunk)
                ready = {"provider": NOTICE_PROVIDER, "degraded": True}
            if not ready:  # router emitted ready after the generator finished: ask it
                explain = self.router.explain(request_id)
                ready = {
                    "provider": explain.split(" ")[0] if explain else "",
                    "degraded": "degraded" in explain,
                }
            turn.provider = str(ready.get("provider", ""))
            turn.degraded = bool(ready.get("degraded", False))
            if decision.reason == ASKED_CLAUDE and turn.provider != "claude_code" and not failed:
                remark = CLAUDE_NOT_REACHED.get(language[:2], CLAUDE_NOT_REACHED["en"])
                await self._add_remark(turn, remark, language, speech.speak, on_chunk)
            self._note_first_sentence(turn, started)
            turn.timings.total_ms = (time.perf_counter() - started) * 1000
            # A failure notice is Nox's, not an answer: the question is kept in the history, the
            # notice is not, so the next turn's model never reads it as something it said.
            await self._record_turn(turn, answer=not failed)
            withheld = turn.private or turn.on_stream or self.on_air()
            if not (failed or follow_up or unsure or turn.unrecordable or withheld):
                self._notify_turn_complete(text, turn.response)
            return turn
        finally:
            unsub()
            speech.cancel_sign()
            speech.cancel_filler()
            cut_off = asyncio.current_task() in _cancelled_turns
            await run_to_completion(self._close_turn(turn, tools, cut_off=cut_off))

    async def _close_turn(self, turn: Turn, tools: ActiveTurn | None, *, cut_off: bool) -> None:
        """The end of every model turn, cancelled or not."""
        if not turn.recorded:
            # The turn failed or was cancelled: the question still belongs in the history, and
            # of a cut-off answer what the user got of it.
            heard = turn.heard.strip() if cut_off else ""
            if heard:
                turn.response = f"{heard} {INTERRUPTED_MARK}"
            await self._record_turn(turn, answer=bool(heard))
        if tools is not None and self.tool_loop is not None:
            turn.tools_used = list(tools.used)
            await self.tool_loop.end(tools)

    def _heard(self, text: str, conversation: str) -> None:
        for gate in self.command_gates:
            gate.heard(text, conversation)

    def _heard_in(self, text: str, channel: str) -> None:
        """`_heard` for whatever conversation `channel` has, on air or off; none is opened or
        prolonged by it."""
        for on_stream in (False, True):
            live = self._conversations.get((channel, on_stream))
            if live is not None:
                self._heard(text, live.id)

    def claimed_after_gates(self, text: str) -> bool:
        """Whether a path behind the command gates would take `text`: playback, the home or
        small talk. For a gate with an open question, which comes before them."""
        later = (self.music_gate, self.home_gate)
        if any(gate is not None and gate.claims(text) for gate in later):
            return True
        return self.fast_path.match(text, self.config.default_language) is not None

    def _is_shortcut(self, text: str, channel: str) -> bool:
        """Whether `text` asks for a new conversation or is the command of a shortcut."""
        gates = (
            self.preset_gate,
            self.mode_gate,
            self.settings_gate,
            self.music_gate,
        )
        if is_new_conversation_request(text):
            return True
        if any(gate is not None and gate.claims(text) for gate in gates):
            return True
        if not self.command_gates:
            return False
        conversation = self.conversation_for(channel)
        return any(gate.claims(text, conversation) for gate in self.command_gates)

    async def _history(self, conversation: str, *, follow_up: bool) -> list[RecordedTurn]:
        """What was said in this conversation: the stored turns, then private mode's. Only a
        follow-up turn gets earlier follow-ups back: they may not be the user's words, and every
        other turn may act and search."""
        limit = self.config.history_turns
        past: list[RecordedTurn] = []
        if self.turns is not None:
            past += await self.turns.recent_turns(self.session_id, limit, conversation=conversation)
        past += [item for key, item in self._private_history if key == conversation]
        if not follow_up:
            past = [item for item in past if not item.text.startswith(FOLLOW_UP_MARK)]
        return past[-limit:] if limit > 0 else []

    async def _converse(
        self,
        turn: Turn,
        messages: list[Message],
        role: AiRole,
        language: str,
        turn_context: str,
        tools: ActiveTurn | None,
        speech: _TurnSpeech,
        on_chunk: Callable[[str], Awaitable[None] | None] | None,
        started: float,
    ) -> None:
        """Model steps until the model answers without asking for a tool.

        A provider that runs its own agent loop (Claude Code through the MCP bridge) finishes in
        one step: its tool calls reach `ToolLoop.execute` from the bridge. A provider Nox drives
        (Ollama, native or through the sentinel adapter) hands its calls back here; Nox runs them
        and asks again with the results. Either way the turn's `TurnBudget` decides how far it
        goes, and once it is spent the tools are withdrawn so the model has to answer.
        """
        offered = tools.definitions() if tools is not None else []
        max_steps = (tools.budget.max_calls + 2) if tools is not None else 1
        for _step in range(max_steps):
            if self._overtaken(turn):
                # What was gathered off air does not go to a model whose answer is heard on air.
                await self._deliver_went_on_air(turn, language, speech, on_chunk)
                return
            request = self._request(
                turn.request_id,
                role,
                messages,
                language,
                context=turn_context,
                tools=offered,
                tool_turn=tools.token if tools is not None else "",
                timeout_s=(
                    tools.budget.wall_clock_s + TOOL_TURN_MARGIN_S if tools is not None else None
                ),
                conversation=turn.conversation,
                follow_up=turn.follow_up,
                escalation=turn.escalated,
            )
            produced, calls, cut = await self._stream(
                request, turn, language, speech, on_chunk, started
            )
            if cut:
                await self._deliver_went_on_air(turn, language, speech, on_chunk)
                return
            if not calls:
                return
            if tools is None or self.tool_loop is None:
                log.warning("orchestrator.tool_calls_without_an_offer", request_id=turn.request_id)
                break
            messages.append(Message(role="assistant", content=produced, tool_calls=calls))
            for call in calls:
                run = await self.tool_loop.execute(tools, call.name, call.arguments)
                messages.append(
                    Message(
                        role="tool",
                        content=render_result(call.name, ok=run.ok, data=run.data, error=run.error),
                        tool_name=call.name,
                        tool_call_id=call.id,
                    )
                )
            if tools.budget.exhausted:
                # Out of budget. Take the offer away so the model answers with what it has; the
                # alternative is a user left with silence or with a refusal loop.
                offered = []
                log.info("orchestrator.tool_budget_spent", request_id=turn.request_id)
        if not turn.response.strip():
            await self._deliver_plain(
                turn,
                GAVE_UP_ON_TOOLS.get(language[:2], GAVE_UP_ON_TOOLS["en"]),
                language,
                speak=speech.speak,
                on_chunk=on_chunk,
            )

    async def _deliver_went_on_air(
        self,
        turn: Turn,
        language: str,
        speech: _TurnSpeech,
        on_chunk: Callable[[str], Awaitable[None] | None] | None,
    ) -> None:
        """Replace the answer of an overtaken turn with the fixed one."""
        speech.cancel_filler()
        await self._deliver_plain(
            turn,
            WENT_ON_AIR_REPLY.get(language[:2], WENT_ON_AIR_REPLY["en"]),
            language,
            speak=speech.speak,
            on_chunk=on_chunk,
        )

    async def _announce_failure(
        self,
        turn: Turn,
        error: RouterError,
        language: str,
        speak: bool,
        on_chunk: Callable[[str], Awaitable[None] | None] | None,
    ) -> None:
        """No model answered: say why and what to do, as the reply (so a typed chat shows it) and,
        for a turn that was to be spoken, aloud - directly, not through the proactive layer: it is
        the answer to what the user said, held back only by `failure_may_speak` (mute, a game).
        The proactive layer then only shows it as a notification (`ai.turn_failed`)."""
        cause, limit = NoProviderCause.FAILED, None
        if isinstance(error, NoProviderAvailableError):
            cause, limit = error.cause, error.limit
        elif isinstance(error, BudgetExceededError):
            cause = NoProviderCause.BUDGET
        log.warning("orchestrator.turn_failed", request_id=turn.request_id, cause=cause.value)
        notice = failure_notice(
            language,
            cause,
            until=limit.until if limit else None,
            now=datetime.now(UTC),
            estimated=bool(limit and limit.estimated),
        )
        if turn.response and not turn.response[-1:].isspace():
            notice = f" {notice}"  # after an answer the failure cut short
        turn.response += notice
        if on_chunk is not None:
            result = on_chunk(notice)
            if result is not None:
                await result
        if speak:
            await self._say_failure(notice.strip(), language, turn.request_id)
            await self._publish_turn_failed(cause, language, limit)

    async def _say_failure(self, text: str, language: str, request_id: str) -> None:
        """Say the failure notice aloud, as the reply to a spoken turn - never as a proactive hint,
        so it is not held back by privacy mode or quiet hours, nor repeated away: only what
        `failure_may_speak` forbids (mute, a running game) keeps it quiet."""
        if self.speaker is None:
            return
        if not self.failure_may_speak():
            return
        await self._speak(text, language, request_id)

    async def _publish_turn_failed(
        self,
        cause: NoProviderCause,
        language: str,
        limit: ProviderLimit | None = None,
    ) -> None:
        await self.bus.publish(
            Event(
                name=E.AI_TURN_FAILED,
                payload={
                    "cause": cause.value,
                    "language": language[:2],
                    "until": limit.until.isoformat() if limit else "",
                    "estimated": bool(limit and limit.estimated),
                },
                source="orchestrator",
            )
        )

    def _notify_turn_complete(self, user_text: str, response: str) -> None:
        if self.on_turn_complete is None or not response.strip():
            return
        if self.memory_policy is not None and not self.memory_policy.allows_memory_write():
            return
        try:
            self.on_turn_complete(user_text, response)
        except Exception as exc:  # noqa: BLE001 - a listener must never break the turn it heard
            log.warning("orchestrator.turn_listener_failed", error=f"{type(exc).__name__}: {exc}")

    def _request(
        self,
        request_id: str,
        role: AiRole,
        messages: list[Message],
        language: str,
        *,
        context: str = "",
        tools: list[ToolDefinition] | None = None,
        tool_turn: str = "",
        timeout_s: float | None = None,
        conversation: str = "",
        follow_up: bool = False,
        escalation: str = "",
    ) -> AiRequest:
        """One model request. Built per step, because the messages grow with every tool result.

        `conversation` goes out as the request's `session_id`: the warm Claude session belongs to
        one conversation, and a request of another one replaces it (`PersistentClaude`).
        """
        return AiRequest(
            request_id=request_id,
            role=role,
            messages=list(messages),
            mode=str(self.state.get("assistant.mode")),
            privacy_mode=str(self.state.get("privacy.mode")),
            max_tokens=self.config.max_tokens,
            metadata={"language": language, "session_id": conversation, "escalation": escalation},
            context=context,
            tools=list(tools or []),
            tool_turn=tool_turn,
            follow_up=follow_up,
            **({"timeout_s": timeout_s} if timeout_s is not None else {}),
        )

    async def _add_remark(
        self,
        turn: Turn,
        text: str,
        language: str,
        speak: bool,
        on_chunk: Callable[[str], Awaitable[None] | None] | None,
    ) -> None:
        """One sentence of Nox's own after the model's answer."""
        before = turn.response
        await self._deliver_plain(turn, text.strip(), language, speak=speak, on_chunk=None)
        turn.response = before + text
        if on_chunk is not None:
            result = on_chunk(text)
            if result is not None:
                await result

    async def _deliver_plain(
        self,
        turn: Turn,
        text: str,
        language: str,
        *,
        speak: bool,
        on_chunk: Callable[[str], Awaitable[None] | None] | None,
    ) -> None:
        """Put one sentence of Nox's own on the same path a streamed answer takes.

        Used only when the model produced nothing usable. Kept separate from `_deliver_fast_path`
        because that one owns a whole turn, including recording the user message.
        """
        turn.response = text
        if on_chunk is not None:
            result = on_chunk(text)
            if result is not None:
                await result
        if speak and self.speaker is not None:
            await self._speak(text, language, turn.request_id)

    async def _stream(
        self,
        request: AiRequest,
        turn: Turn,
        language: str,
        speech: _TurnSpeech,
        on_chunk: Callable[[str], Awaitable[None] | None] | None,
        started: float,
    ) -> tuple[str, list[ToolCallRequest], bool]:
        """Stream one model step; returns its text, the tool calls it asked Nox to run, and
        whether it was cut off because Nox went on air (`_overtaken`): then the provider is
        closed, nothing more is released and no call of the step is run.

        Text is released as it arrives - there is no protocol line to hide any more: native tool
        calls arrive as data, and the sentinel fallback is parsed inside the provider. Speech
        starts at the first complete sentence (or, for a long opening sentence, its first clause).
        """
        produced = ""
        buffer = ""
        calls: list[ToolCallRequest] = []
        stream = self.router.stream(request)
        try:
            async for chunk in stream:
                turn.chunks += 1
                self._note_privacy(turn)
                if chunk.tool_activity:
                    self._on_provider_tools(chunk.tool_activity, speech, language, turn)
                calls.extend(chunk.tool_calls)
                if self._overtaken(turn):
                    break
                if not chunk.delta and not chunk.done:
                    continue
                if chunk.delta and turn.timings.first_token_ms == 0.0:
                    turn.timings.first_token_ms = (time.perf_counter() - started) * 1000
                produced += chunk.delta
                turn.response += chunk.delta
                if not speech.speak:
                    turn.heard += chunk.delta  # not spoken: what is on the screen counts
                buffer += chunk.delta
                if chunk.delta:
                    speech.text_arrived()
                if on_chunk is not None and chunk.delta:
                    result = on_chunk(chunk.delta)
                    if result is not None:
                        await result
                if speech.speak:
                    sentences, buffer = self._split(
                        buffer, final=chunk.done, first=not speech.spoken
                    )
                    for sentence in sentences:
                        if self._overtaken(turn):
                            break
                        await self._speak_answer(sentence, language, turn, speech, started)
                elif turn.timings.first_sentence_ms == 0.0 and _SENTENCE_END.search(buffer):
                    # Not speaking, but the number still matters: it is when speech *could* start.
                    self._note_first_sentence(turn, started)
                if self._overtaken(turn):
                    break
        finally:
            # A stop can arrive while a sentence is being spoken, with the stream suspended:
            # close it here, so the provider lets go of its request now.
            if isinstance(stream, AsyncGenerator):
                await stream.aclose()
        if self._overtaken(turn):
            return produced, [], True
        if speech.speak and buffer.strip():
            await self._speak_answer(buffer.strip(), language, turn, speech, started)
        return produced, calls, False

    async def _speak_answer(
        self,
        sentence: str,
        language: str,
        turn: Turn,
        speech: _TurnSpeech,
        started: float,
    ) -> None:
        """Say one sentence of a model's answer; code and bare markup stay on the screen."""
        said = speech.code.speakable(sentence)
        if not strip_markup(said, language).strip():
            return
        self._note_first_sentence(turn, started)
        speech.spoken = True
        turn.heard += f" {said}"  # it starts to play now: cut off, it was heard in part
        await self._speak(said, language, turn.request_id)

    # -- tool activity and the "let me check" filler -------------------------------------------

    def _on_tool_event(
        self, event: ToolEvent, speech: _TurnSpeech, language: str, turn: Turn
    ) -> None:
        starts_stream = (
            event.name == "obs.request" and event.arguments.get("request_type") in _STARTS_STREAM
        )
        if starts_stream and event.kind == "finished":
            turn.obs_starting -= 1
            turn.used_obs = turn.used_obs or event.ok
        if event.kind == "started":
            # A tool call may come in from outside the turn's task (the MCP bridge).
            _ACTING_TURN.set(turn.request_id)
            turn.obs_starting += starts_stream
            self._arm_filler(speech, language, turn)

    def _on_provider_tools(
        self, names: list[str], speech: _TurnSpeech, language: str, turn: Turn
    ) -> None:
        log.debug("orchestrator.provider_tools", request_id=turn.request_id, tools=names)
        # Nox's own tools are recorded (and taint) in the tool loop when they run; only the
        # provider's own (web search) would otherwise be invisible.
        own = set(self.tool_loop.current_offer_names()) if self.tool_loop is not None else set()
        theirs = [name for name in names if name not in own]
        try:
            turn.provider_tools += theirs
            self._arm_filler(speech, language, turn)
        finally:
            # Taint now, while the stream is still running: the provider may call one of Nox's
            # tools over the bridge right after its own search, and that call must already see
            # the search result's taint. In `finally`, so a failing filler cannot skip it.
            if self.tool_loop is not None:
                for name in theirs:
                    self.tool_loop.mark_external(turn.conversation, name)

    def _arm_filler(self, speech: _TurnSpeech, language: str, turn: Turn) -> None:
        """Say "let me check" if a tool loop keeps the user waiting with nothing said yet.

        Once per turn, only when speaking, only if nothing has been said so far, and called off
        the moment the model's own words arrive - a model that already said "ich schau nach"
        must not be followed by Nox saying it again.
        """
        if not speech.speak or speech.spoken or speech.filler_task is not None:
            return

        async def _filler() -> None:
            await asyncio.sleep(self.config.filler_delay_s)
            if speech.spoken:
                return
            speech.spoken = True
            speech.cancel_sign()
            text = TOOL_FILLER.get(language[:2], TOOL_FILLER["en"])
            log.info("orchestrator.filler", request_id=turn.request_id)
            await self._speak(text, language, turn.request_id)

        speech.filler_task = asyncio.create_task(_filler(), name="nox-tool-filler")

    async def _retrieve_context(self, text: str, timings: TurnTimings) -> TurnContext:
        """Memory context for this turn. A failing provider degrades to no context, not a
        failed turn."""
        if self.context_provider is None:
            return TurnContext()
        started = time.perf_counter()
        try:
            return await self.context_provider(text)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - a broken retrieval must not break the turn
            log.warning("orchestrator.context_failed", error=f"{type(exc).__name__}: {exc}")
            return TurnContext()
        finally:
            timings.context_ms = (time.perf_counter() - started) * 1000

    def _turn_context(
        self, context: TurnContext, *, with_caveats: bool, note: str, on_stream: bool
    ) -> str:
        """Per-turn context: current facts, what Nox knows about the user, memory, and what is
        not available right now (only when tools are on offer - a model told about caveats of a
        protocol it cannot use will eventually try to use it anyway).

        Kept out of the system message so the stable prefix stays cacheable and a provider with a
        long-lived session can send it along with the user's message.
        """
        facts = self._facts()
        caveats = self.tool_loop.caveats() if with_caveats and self.tool_loop is not None else ""
        # On air the answer is public: nothing about the user goes into the prompt.
        personal = () if on_stream else (self._profile(), context.block)
        parts = [facts, note, *personal, caveats]
        return "\n\n".join(part for part in parts if part)

    def _facts(self) -> str:
        try:
            parts = [self.facts()] if self.facts is not None else []
            parts += [source() for source in self._fact_sources]
        except Exception as exc:  # noqa: BLE001 - an answer without the clock beats no answer
            log.warning("orchestrator.facts_failed", error=str(exc))
            return ""
        return "\n".join(part for part in parts if part)

    def _profile(self) -> str:
        """What Nox knows about the user, or nothing: a broken profile must not fail the turn."""
        if self.profile_block is None:
            return ""
        try:
            return self.profile_block()
        except Exception as exc:  # noqa: BLE001 - the answer matters more than the profile
            log.warning("orchestrator.profile_block_failed", error=str(exc))
            return ""

    @staticmethod
    def _note_first_sentence(turn: Turn, started: float) -> None:
        if turn.timings.first_sentence_ms == 0.0 and turn.response.strip():
            turn.timings.first_sentence_ms = (time.perf_counter() - started) * 1000

    async def _deliver_fast_path(
        self,
        turn: Turn,
        text: str,
        language: str,
        *,
        speak: bool,
        on_chunk: Callable[[str], Awaitable[None] | None] | None,
        started: float,
    ) -> Turn:
        """Deliver a deterministic answer on the same path a streamed one takes.

        The consumers downstream (dashboard stream frames, TTS, turn history) must not be able to
        tell the difference apart from the provider badge, which says `fastpath` so the user can
        see that no language model was involved.
        """
        self._note_privacy(turn)
        # No tools are opened here, but the words stay in the history: pasted text must still
        # count against the conversation's trust.
        if not turn.follow_up and self.tool_loop is not None:
            self.tool_loop.note_shortcut_words(turn.conversation, turn.text)
        turn.response = text
        turn.chunks = 1
        turn.provider = FAST_PATH_PROVIDER
        turn.timings.first_token_ms = (time.perf_counter() - started) * 1000
        if on_chunk is not None:
            result = on_chunk(text)
            if result is not None:
                await result
        if speak and self.speaker is not None:
            sentences, _ = self._split(text, final=True)
            for sentence in sentences:
                await self._speak(sentence, language, turn.request_id)
        turn.timings.first_sentence_ms = (time.perf_counter() - started) * 1000
        turn.timings.total_ms = (time.perf_counter() - started) * 1000
        await self._record_turn(turn)
        return turn

    async def _speak(self, sentence: str, language: str, request_id: str) -> None:
        """Say one sentence. A voice that fails costs the sound, never the answer."""
        assert self.speaker is not None
        try:
            await self.speaker.say(
                TtsRequest(
                    utterance_id=f"{request_id}:{uuid.uuid4().hex[:8]}",
                    text=sentence,
                    language=language,
                    channel=self.config.channel,
                    reply_window=request_id == self._voice_request_id,
                )
            )
        except Exception as exc:  # noqa: BLE001 - the text still reaches the chat and history
            # A speaker may report the cancellation of a stop as an error of its own.
            if asyncio.current_task() in _cancelled_turns:
                raise asyncio.CancelledError from exc
            log.warning("orchestrator.speech_failed", error=f"{type(exc).__name__}: {exc}")

    def _note_privacy(self, turn: Turn) -> None:
        """Sticky privacy of the turn: private if cloud models were not allowed at any point or the
        user said no to Claude, and not to be stored at all if memory writes were not (privacy mode
        private, a zone)."""
        if declines_claude(turn.text) or (
            self.cloud_allowed is not None and not self.cloud_allowed()
        ):
            turn.private = True
        if self.private_session():
            turn.off_record = turn.unrecordable = True
        if self.memory_policy is not None and not self.memory_policy.allows_memory_write():
            turn.unrecordable = True

    async def _record_turn(self, turn: Turn, *, answer: bool = True) -> None:
        """Store the user's message and (unless the turn failed) the answer, once, together."""
        if turn.recorded:
            return
        turn.recorded = True
        self._note_privacy(turn)
        mark = FOLLOW_UP_MARK if turn.follow_up else ""
        if turn.unrecordable:
            # In memory only, and only while the mode is still on: see `end_private_session`.
            if turn.off_record and self.private_session():
                said = [("user", mark + turn.text)]
                said += [("assistant", mark + turn.response)] if answer else []
                self._private_history.extend(
                    (turn.conversation, RecordedTurn(role, text, turn.private))
                    for role, text in said
                )
            return
        await self._record(
            "user", mark + turn.text, conversation=turn.conversation, private=turn.private
        )
        if answer:
            await self._record(
                "assistant",
                mark + turn.response,
                conversation=turn.conversation,
                provider=turn.provider,
                private=turn.private,
            )

    async def _record(
        self,
        role: str,
        text: str,
        *,
        conversation: str,
        provider: str = "",
        private: bool = False,
    ) -> None:
        if self.turns is None:
            return
        if self.memory_policy is not None and not self.memory_policy.allows_memory_write():
            return
        try:
            await self.turns.record(
                self.session_id,
                role,
                text,
                provider=provider,
                private=private,
                conversation=conversation,
            )
        except Exception as exc:
            log.warning("orchestrator.record_failed", error=str(exc))

    @staticmethod
    def _split(buffer: str, *, final: bool, first: bool = False) -> tuple[list[str], str]:
        """Complete sentences out of `buffer`, and the rest.

        With `first`, a long opening sentence is cut at its last clause boundary (comma, colon,
        dash) once it is long enough to be worth saying on its own: the listener hears the first
        words while the model is still writing the end of that sentence.
        """
        sentences, rest = split_stream(buffer, final=final)
        if final or sentences:
            return sentences, rest
        if first and len(buffer) >= FIRST_CLAUSE_MIN_CHARS:
            cut = max(buffer.rfind(mark) for mark in _CLAUSE_MARKS)
            if cut >= FIRST_CLAUSE_MIN_CHARS // 2:
                head = buffer[: cut + 1].strip()
                return [head], buffer[cut + 1 :].lstrip()
        return [], buffer
