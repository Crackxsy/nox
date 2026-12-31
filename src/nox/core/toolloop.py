"""`ToolLoop`: the one place a conversation can reach a tool.

The orchestrator streams text and knows nothing about permissions; the executor checks permissions
and knows nothing about conversations. This sits between them. Per chat turn it opens an
`ActiveTurn` - the offer for that turn, a `TurnBudget`, and a random token - and every tool call of
that turn, whichever way it arrives, goes through `ToolLoop.execute`:

* native calls from a model Nox drives itself (Ollama's `tool_calls`, and the text-sentinel
  fallback for models without tool support, which the provider turns into the same calls),
* calls Claude Code makes through Nox's MCP bridge (`nox.mcp.gate` looks the turn up by token).

Decisions worth keeping:

* **The offer comes from the capability report, not from the registry.** A tool the active profile
  denies is never offered, which is both cheaper and more honest than offering it and refusing the
  call. A tool that would ask the user first *is* offered, marked as such, because hiding it would
  take the choice away from the person the dialog is for.
* **Nothing here decides what may run.** Every call goes through the executor under the `companion`
  agent, so it meets the same permission check, audit entry and kill switch as a click in the
  dashboard. This module only adds what a conversation needs on top: the call must be in this
  turn's offer, the turn must still be open, and the budget must allow it.
* **A turn's token dies with the turn.** A call that arrives after the turn ended (a model that kept
  going after barge-in, a stale bridge) finds no turn and is refused.
"""

from __future__ import annotations

import asyncio
import contextlib
import secrets
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from nox.ai.base import ToolDefinition
from nox.ai.tooluse import OfferedTool, render_unavailable
from nox.ai.tooluse import Unavailable as UnavailableItem
from nox.core.logging import get_logger
from nox.core.turnbudget import TurnBudget
from nox.security.taint import CONVERSATION, result_taints, untrusted_text

log = get_logger(__name__)

__all__ = ["ActiveTurn", "ToolEvent", "ToolLoop", "ToolOutcome", "ToolRun"]

#: Error codes a refused call carries, so the model and the tests can tell the cases apart.
REFUSED_NOT_OFFERED = "tool.not_offered"
REFUSED_TURN_OVER = "turn.closed"
REFUSED_BUDGET = "turn.budget"
REFUSED_WITHDRAWN = "tool.withdrawn"
REFUSED_UNSURE = (
    "turn.unsure: the words may have been heard wrong, so only looking things up is allowed; "
    "ask the user 'did you mean ...?' and wait for the answer"
)
REFUSED_NEEDS_NAME = (
    "turn.needs_name: these words were not addressed to you by name or key, so only looking "
    "things up is allowed; ask the user to repeat the request with your name"
)
REFUSED_ON_AIR = (
    "turn.on_air: a stream is live, so notes, memory and files stay closed because viewers could "
    "see them; tell the user to ask again after the stream"
)
REFUSED_UNCHECKED = "stream_guard: the call could not be checked, so it did not run."


class ToolOutcome(Protocol):
    """What the executor returns. Structural, so this module imports nothing from `nox.tools`."""

    ok: bool
    data: dict[str, Any] | None
    error: str | None


Offer = Callable[[], Sequence[OfferedTool]]
Call = Callable[[str, dict[str, Any]], Awaitable[ToolOutcome]]
Unavailable = Callable[[], Sequence[UnavailableItem]]
BudgetFactory = Callable[[], TurnBudget]
#: Marks a conversation as holding content Nox did not author (`nox.security.taint`), with that
#: content's text (`None` = not readable as text).
TaintSetter = Callable[[str, str | None], None]
#: Tells the permission engine the user's words of the turn starting in a conversation.
UserMessage = Callable[[str, str], None]
#: The conversation's context was discarded: its taint goes with it.
TaintClear = Callable[[str], None]


@dataclass(frozen=True, slots=True)
class ToolRun:
    """The result of one call as the model will read it, plus whether it ran at all."""

    name: str
    ok: bool
    data: dict[str, Any] | None = None
    error: str = ""
    #: True when Nox refused before the executor saw the call (not offered, turn over, budget).
    refused: bool = False


@dataclass(frozen=True, slots=True)
class ToolEvent:
    kind: Literal["started", "finished"]
    name: str
    ok: bool = False
    #: The call's input, as the model gave it.
    arguments: Mapping[str, Any] = field(default_factory=dict)


@dataclass(eq=False)
class ActiveTurn:
    """One turn's tools. Created by `ToolLoop.begin`, closed by `ToolLoop.end`."""

    turn_id: str
    token: str
    offered: dict[str, OfferedTool]
    budget: TurnBudget
    #: Tools that actually ran, in order (refused calls are not in here).
    used: list[str] = field(default_factory=list)
    listeners: list[Callable[[ToolEvent], None]] = field(default_factory=list)
    closed: bool = False
    #: The conversation this turn belongs to (taint is tracked per conversation, because the
    #: model keeps earlier turns' tool results in its context). Defaults to the turn itself.
    conversation: str = ""
    #: The MCP bridge the turn's token was handed to (`nox.mcp.gate`); empty for a turn whose
    #: calls come back through the orchestrator.
    client: str = ""
    #: The words of this turn were a follow-up without name or key: it may only read.
    follow_up: bool = False
    #: The words may have been heard wrong: reading only.
    unsure: bool = False
    tasks: set[asyncio.Task[Any]] = field(default_factory=set)
    #: Whether others may be watching right now (`Orchestrator.on_air`).
    on_air: Callable[[], bool] | None = None
    #: Why a call may not run because of what it would show others, or None
    #: (`nox.stream.outgoing.OutgoingGuard.tool_refusal`).
    refuse: Callable[[str, Mapping[str, Any]], str | None] | None = None

    def definitions(self) -> list[ToolDefinition]:
        return [
            ToolDefinition(
                name=tool.name,
                description=tool.description,
                input_schema=dict(tool.schema_),
                asks_first=tool.asks_first,
            )
            for tool in self.offered.values()
        ]

    def emit(self, event: ToolEvent) -> None:
        for listener in list(self.listeners):
            try:
                listener(event)
            except Exception as exc:  # noqa: BLE001 - a listener must not break the call
                log.warning("toolloop.listener_failed", error=f"{type(exc).__name__}: {exc}")


@dataclass(slots=True)
class ToolLoop:
    """Tool use for one orchestrator. `None` there means conversations get no tools at all."""

    offer: Offer
    call: Call
    #: What cannot be done right now, and why; rendered into the turn context.
    unavailable: Unavailable | None = None
    budget_factory: BudgetFactory = TurnBudget
    #: Marks the conversation tainted in the permission engine once a tool result that is not
    #: trusted-internal entered it. Never cleared here: see `nox.security.taint`.
    taint: TaintSetter | None = None
    #: Hands the user's words of each turn to the permission engine, so it can tell a lookup the
    #: user asked for from one that untrusted content suggested (`TaintLedger.user_directed`).
    user_message: UserMessage | None = None
    #: Clears a conversation's taint; the orchestrator calls `forget` exactly when it discards
    #: that conversation's context.
    clear_taint: TaintClear | None = None
    #: Told that text of the user's notes went into a conversation's prompt.
    note_text: TaintClear | None = None
    #: Told the words of a turn that never opened tools (a shortcut's), for their trust level.
    heard: UserMessage | None = None
    _turns: dict[str, ActiveTurn] = field(default_factory=dict)

    # -- offer -----------------------------------------------------------------------------------

    def current_offer(self) -> list[OfferedTool]:
        """The tools usable right now. Refreshed per call: profile, mode and privacy all change
        between two sentences, and an offer made from a stale report is a promise Nox cannot keep.
        """
        try:
            return list(self.offer())
        except Exception as exc:  # noqa: BLE001 - no offer is a worse turn, not a failed one
            log.warning("toolloop.offer_failed", error=f"{type(exc).__name__}: {exc}")
            return []

    def current_offer_names(self) -> list[str]:
        return [tool.name for tool in self.current_offer()]

    def caveats(self) -> str:
        """The "not available right now" section for the turn context, or empty."""
        if self.unavailable is None:
            return ""
        try:
            return render_unavailable(list(self.unavailable()))
        except Exception as exc:  # noqa: BLE001 - the offer still stands without the caveats
            log.warning("toolloop.unavailable_failed", error=f"{type(exc).__name__}: {exc}")
            return ""

    # -- turns -------------------------------------------------------------------------------------

    def begin(
        self,
        turn_id: str,
        *,
        conversation: str = "",
        user_text: str = "",
        follow_up: bool = False,
        on_air: Callable[[], bool] | None = None,
        refuse: Callable[[str, Mapping[str, Any]], str | None] | None = None,
        unsure: bool = False,
    ) -> ActiveTurn:
        """Open a turn. `conversation` keys the taint; a new turn never clears it. `user_text` is
        what the user said in this turn. A `follow_up` turn may only read, and its words are not
        counted as the user's; its `conversation` is one that counts as untrusted from the start.
        An `unsure` turn (words the recogniser hardly trusts) may only read, too."""
        turn = ActiveTurn(
            turn_id=turn_id,
            token=secrets.token_urlsafe(32),
            offered={tool.name: tool for tool in self.current_offer()},
            budget=self.budget_factory(),
            conversation=conversation or f"turn:{turn_id}",
            follow_up=follow_up,
            on_air=on_air,
            refuse=refuse,
            unsure=unsure,
        )
        self._turns[turn.token] = turn
        if self.user_message is not None and not follow_up and not unsure:
            self.user_message(turn.conversation, user_text)
        return turn

    def forget(self, conversation: str) -> None:
        """`conversation`'s context was discarded (a fresh conversation): clear its taint."""
        if self.clear_taint is not None and conversation:
            self.clear_taint(conversation)

    def mark_note_text(self, conversation: str) -> None:
        if self.note_text is not None and conversation:
            self.note_text(conversation)

    def note_shortcut_words(self, conversation: str, text: str) -> None:
        if self.heard is not None and conversation:
            self.heard(conversation, text)

    def mark_external(self, conversation: str, name: str) -> None:
        """The provider ran a tool of its own (Claude Code's `WebSearch`): its result is in the
        model's context but never passed through Nox: it taints, and as unreadable content."""
        if self.taint is not None and conversation and result_taints(name):
            self.taint(conversation, None)

    def by_token(self, token: str) -> ActiveTurn | None:
        """The open turn this token belongs to, compared in constant time against each token."""
        found: ActiveTurn | None = None
        for candidate, turn in list(self._turns.items()):
            if secrets.compare_digest(candidate.encode(), token.encode()):
                found = turn
        return found

    def open_turns(self) -> list[ActiveTurn]:
        return list(self._turns.values())

    async def end(self, turn: ActiveTurn) -> None:
        """Close the turn: its token stops working and calls still running are cancelled."""
        turn.closed = True
        self._turns.pop(turn.token, None)
        running = [task for task in turn.tasks if not task.done()]
        for task in running:
            task.cancel()
        for task in running:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task

    async def end_all(self) -> None:
        """Kill switch: every open turn ends now."""
        for turn in list(self._turns.values()):
            await self.end(turn)

    # -- calls -------------------------------------------------------------------------------------

    async def execute(self, turn: ActiveTurn, name: str, arguments: dict[str, Any]) -> ToolRun:
        """Run one call of `turn`. Refusals, timeouts and crashes come back as a `ToolRun`, never
        as an exception: the model is mid-conversation and "that did not work, here is why" is the
        only useful shape."""
        if turn.closed:
            return ToolRun(name, ok=False, error=REFUSED_TURN_OVER, refused=True)
        if name not in turn.offered:
            log.info("toolloop.not_offered", tool=name)
            return ToolRun(name, ok=False, error=REFUSED_NOT_OFFERED, refused=True)
        if name not in self.current_offer_names():
            # The profile, mode or privacy changed during the turn: the offer it started with
            # no longer holds for this tool.
            log.info("toolloop.no_longer_offered", tool=name)
            return ToolRun(name, ok=False, error=REFUSED_WITHDRAWN, refused=True)
        if turn.follow_up and not turn.offered[name].read_only:
            # Checked here and not by offering less: the offer is part of the warm model session.
            log.info("toolloop.follow_up_refused", tool=name)
            return ToolRun(name, ok=False, error=REFUSED_NEEDS_NAME, refused=True)
        if turn.unsure and not turn.offered[name].read_only:
            log.info("toolloop.unsure_refused", tool=name)
            return ToolRun(name, ok=False, error=REFUSED_UNSURE, refused=True)
        if turn.offered[name].private_content and turn.on_air is not None and turn.on_air():
            log.info("toolloop.on_air_refused", tool=name)
            return ToolRun(name, ok=False, error=REFUSED_ON_AIR, refused=True)
        if turn.refuse is not None:
            try:
                held = turn.refuse(name, arguments)
            except Exception as exc:  # noqa: BLE001 - unchecked words do not leave
                log.warning("toolloop.screen_failed", tool=name, error=type(exc).__name__)
                held = REFUSED_UNCHECKED
            if held is not None:
                log.info("toolloop.screen_refused", tool=name)
                return ToolRun(name, ok=False, error=held, refused=True)
        refusal = turn.budget.admit(name, arguments)
        if refusal is not None:
            log.info("toolloop.budget_refused", tool=name, calls=turn.budget.calls)
            return ToolRun(name, ok=False, error=f"{REFUSED_BUDGET}: {refusal}", refused=True)
        turn.emit(ToolEvent("started", name, arguments=arguments))
        # The call's permission check reads the conversation from this context variable; the task
        # copies the context when it is created, so parallel turns never see each other's key.
        reset = CONVERSATION.set(turn.conversation)
        try:
            task = asyncio.ensure_future(self.call(name, arguments))
        finally:
            CONVERSATION.reset(reset)
        turn.tasks.add(task)
        try:
            outcome = await task
        except asyncio.CancelledError:
            turn.emit(ToolEvent("finished", name, ok=False, arguments=arguments))
            if turn.closed and not _current_task_cancelling():
                return ToolRun(name, ok=False, error=REFUSED_TURN_OVER, refused=True)
            raise
        except Exception as exc:  # noqa: BLE001 - a broken tool must not end the conversation
            log.warning("toolloop.call_raised", tool=name, error=f"{type(exc).__name__}: {exc}")
            self._mark(turn, name, type(exc).__name__)
            turn.budget.record(name, arguments, ok=False)
            turn.emit(ToolEvent("finished", name, ok=False, arguments=arguments))
            return ToolRun(name, ok=False, error=type(exc).__name__)
        finally:
            turn.tasks.discard(task)
        turn.budget.record(name, arguments, ok=outcome.ok)
        turn.used.append(name)
        # Whatever the tool returned - a result or an error text - is now in the model's context.
        self._mark(turn, name, untrusted_text(outcome.data, outcome.error or ""))
        turn.emit(ToolEvent("finished", name, ok=outcome.ok, arguments=arguments))
        log.info("toolloop.called", tool=name, ok=outcome.ok)
        return ToolRun(name, ok=outcome.ok, data=outcome.data, error=outcome.error or "")

    def _mark(self, turn: ActiveTurn, name: str, content: str) -> None:
        if self.taint is not None and result_taints(name):
            self.taint(turn.conversation, content)


def _current_task_cancelling() -> bool:
    """Whether the caller itself is being cancelled (as opposed to only the inner call)."""
    task = asyncio.current_task()
    return task is not None and task.cancelling() > 0
