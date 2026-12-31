"""A turn's privacy is decided for the whole turn: sticky, and shared by question and answer.

A switch of the privacy mode in the middle of an answer must not store the question one way and
the answer another; a moment without cloud permission marks both private, a moment without
memory permission stores neither.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass

import pytest

from nox.ai.base import AiChunk, AiRequest
from nox.ai.providers.claude_code import render_prompt
from nox.core.orchestrator import Orchestrator
from tests.unit.fakes import (
    FakeBus,
    FakeRouter,
    FakeSpeaker,
    FakeState,
    FakeTurns,
    make_orchestrator,
)


@dataclass
class Switches:
    cloud: bool
    memory: bool = True


class Policy:
    def __init__(self, switches: Switches) -> None:
        self._switches = switches

    def allows_memory_write(self) -> bool:
        return self._switches.memory


class SwitchingRouter(FakeRouter):
    """Streams two chunks and flips the privacy switches between them."""

    def __init__(self, bus: FakeBus, flip: Callable[[], None]) -> None:
        super().__init__(bus)
        self._flip = flip

    async def stream(self, request: AiRequest) -> AsyncIterator[AiChunk]:  # type: ignore[override]
        self.requests.append(request)
        yield AiChunk(request_id=request.request_id, delta="Die Antwort ")
        self._flip()
        yield AiChunk(request_id=request.request_id, delta="kommt.", done=True)


def _orchestrator(switches: Switches, flip: Callable[[], None]) -> tuple[Orchestrator, FakeTurns]:
    bus = FakeBus()
    turns = FakeTurns()
    orchestrator = Orchestrator(
        bus=bus,
        state=FakeState(),
        router=SwitchingRouter(bus, flip),
        speaker=FakeSpeaker(),
        turns=turns,
        memory_policy=Policy(switches),
        system_prompt=lambda: "You are Nox.",
        cloud_allowed=lambda: switches.cloud,
    )
    return orchestrator, turns


async def test_offline_question_then_full_during_the_answer_stores_both_private() -> None:
    switches = Switches(cloud=False)
    orchestrator, turns = _orchestrator(switches, lambda: setattr(switches, "cloud", True))

    await orchestrator.handle_text("Eine Frage im Offline-Modus", speak=False)

    assert [row[1] for row in turns.rows] == ["user", "assistant"]
    assert turns.private == [True, True]


async def test_a_switch_away_from_the_cloud_during_the_answer_also_marks_the_question() -> None:
    switches = Switches(cloud=True)
    orchestrator, turns = _orchestrator(switches, lambda: setattr(switches, "cloud", False))

    await orchestrator.handle_text("Eine Frage im vollen Modus", speak=False)

    assert turns.private == [True, True]


async def test_a_question_in_private_mode_is_not_stored_even_if_the_mode_changes() -> None:
    switches = Switches(cloud=False, memory=False)

    def back_to_full() -> None:
        switches.cloud, switches.memory = True, True

    orchestrator, turns = _orchestrator(switches, back_to_full)

    await orchestrator.handle_text("Eine Frage im privaten Modus", speak=False)

    assert turns.rows == []


async def test_a_fast_path_answer_offline_is_stored_private_too() -> None:
    switches = Switches(cloud=False)
    orchestrator, turns = _orchestrator(switches, lambda: None)

    turn = await orchestrator.handle_text("Hallo", speak=False)

    assert turn.fast_path, "a greeting is answered without a model"
    assert turns.private == [True, True]


async def test_an_ordinary_turn_is_stored_public() -> None:
    switches = Switches(cloud=True)
    orchestrator, turns = _orchestrator(switches, lambda: None)

    await orchestrator.handle_text("Eine normale Frage", speak=False)

    assert turns.private == [False, False]


class TwoFlipRouter(FakeRouter):
    """Cloud off between the first and the second chunk, back on before the last."""

    def __init__(self, bus: FakeBus, switches: Switches) -> None:
        super().__init__(bus)
        self._switches = switches

    async def stream(self, request: AiRequest) -> AsyncIterator[AiChunk]:  # type: ignore[override]
        self.requests.append(request)
        yield AiChunk(request_id=request.request_id, delta="Eins ")
        self._switches.cloud = False
        yield AiChunk(request_id=request.request_id, delta="zwei ")
        self._switches.cloud = True
        yield AiChunk(request_id=request.request_id, delta="drei.", done=True)


async def test_a_brief_moment_without_the_cloud_marks_the_whole_turn() -> None:
    switches = Switches(cloud=True)
    orchestrator, turns = _orchestrator(switches, lambda: None)
    orchestrator.router = TwoFlipRouter(FakeBus(), switches)

    await orchestrator.handle_text("Eine Frage", speak=False)

    assert switches.cloud, "back to the cloud at the end"
    assert turns.private == [True, True]


def _cloud_prompt(request: AiRequest) -> str:
    """What a cloud provider would send for this request."""
    return "\n".join(render_prompt(request))


@pytest.mark.parametrize(
    "said",
    [
        "Mein Lieblingsfisch heißt Blubb, frag Claude nicht",
        "Ohne Claude bitte: mein Lieblingsfisch heißt Blubb",
        "My favourite fish is called Blubb, don't ask Claude",
    ],
)
async def test_a_turn_without_claude_never_reaches_a_later_cloud_turn(said: str) -> None:
    orchestrator, _, router, _, turns = make_orchestrator()
    learned: list[str] = []
    orchestrator.on_turn_complete = lambda user, _answer: learned.append(user)

    await orchestrator.handle_text(said, speak=False)
    await orchestrator.handle_text("Frag Claude, was er davon hält", speak=False)

    assert turns.private == [True, True, False, False]
    # A local model still gets the history; a cloud provider leaves both halves out.
    assert said in [m.content for m in router.requests[1].messages]
    sent = _cloud_prompt(router.requests[1])
    assert "Blubb" not in sent
    assert router.text not in sent
    assert learned == ["Frag Claude, was er davon hält"]  # nothing learned from the first turn


async def test_a_fast_path_answer_to_a_no_is_stored_private_too() -> None:
    switches = Switches(cloud=True)
    orchestrator, turns = _orchestrator(switches, lambda: None)

    turn = await orchestrator.handle_text("Wie spät ist es, ohne Claude", speak=False)

    assert turns.private == [True, True], turn.fast_path
