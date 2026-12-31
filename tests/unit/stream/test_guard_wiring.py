"""The stream guard is in every way out: a model's tool calls, the chat responder, a voice
satellite, the core's own wiring and what the calendar may say on air."""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from types import SimpleNamespace
from typing import Any

from nox.ai.base import AiChunk, AiRequest, ToolCallRequest
from nox.ai.tooluse import OfferedTool
from nox.core.config import NoxConfig, RelevanceConfig
from nox.core.toolloop import ToolLoop
from nox.node.wire import protocol as p
from nox.stream.outgoing import build_outgoing_guard, core_on_air, private_names
from nox.stream.responder import StreamResponder
from tests.unit.fakes import FakeBus, FakeRouter, wait_until
from tests.unit.fakes import make_orchestrator as make
from tests.unit.node.support_voice import fake_session, heard, voice_hub
from tests.unit.stream.conftest import MutableClock
from tests.unit.stream.test_responder import (
    FakeCompleteRouter,
    FakeExecutor,
    FakeKillSwitch,
    _message,
)

NAME = "Erika Mustermann"


def _refuse_private(name: str, arguments: Mapping[str, Any]) -> str | None:
    return "stream_guard: held back" if NAME in str(dict(arguments)) else None


# -- a model's tool calls --------------------------------------------------------------------------


class SendsTheName(FakeRouter):
    async def stream(self, request: AiRequest) -> AsyncIterator[AiChunk]:
        if not self.requests:
            self.requests.append(request)
            calls = [ToolCallRequest(id="c1", name="twitch.chat.send", arguments={"text": NAME})]
            yield AiChunk(request_id=request.request_id, delta="", done=True, tool_calls=calls)
            return
        async for chunk in super().stream(request):
            yield chunk


async def test_a_call_the_guard_refuses_is_not_run() -> None:
    orch, bus, _, _, _ = make()
    orch.router = router = SendsTheName(bus)
    ran: list[str] = []

    async def call(name: str, _arguments: dict[str, Any]) -> Any:
        ran.append(name)
        return SimpleNamespace(ok=True, data={}, error=None)

    tool = OfferedTool(name="twitch.chat.send", description="", schema={})
    orch.tool_loop = ToolLoop(offer=lambda: [tool], call=call)
    orch.screen_call = _refuse_private
    await orch.start()

    await orch.handle_text("Sag es dem Chat", speak=False)

    assert ran == []
    told = [m.content for m in router.requests[-1].messages if m.role == "tool"]
    assert told and "stream_guard" in told[0]
    await orch.stop()


async def test_a_guard_that_fails_refuses_the_call() -> None:
    def broken(_name: str, _arguments: Mapping[str, Any]) -> str | None:
        raise RuntimeError("boom")

    async def call(_name: str, _arguments: dict[str, Any]) -> Any:
        raise AssertionError("must not run")

    tool = OfferedTool(name="twitch.chat.send", description="", schema={})
    loop = ToolLoop(offer=lambda: [tool], call=call)
    turn = loop.begin("t", refuse=broken)

    run = await loop.execute(turn, "twitch.chat.send", {"text": "Hallo"})

    assert run.refused and not run.ok


# -- the chat responder ----------------------------------------------------------------------------


async def test_the_responder_does_not_send_a_held_answer() -> None:
    bus, executor = FakeBus(), FakeExecutor()
    router = FakeCompleteRouter(f"Sie heißt {NAME}.")
    responder = StreamResponder(
        bus,
        router,
        executor,
        RelevanceConfig(),
        FakeKillSwitch(),
        clock=MutableClock(),
        screen=_refuse_private,
    )
    responder.start()

    await _message(bus, text="nox wie heißt sie", addressed=True)

    assert router.requests and executor.calls == []
    await responder.stop()


# -- a voice satellite -----------------------------------------------------------------------------


async def test_a_satellites_answer_is_screened_sentence_by_sentence() -> None:
    async def turn(text: str, language: str, on_chunk: Any, channel: str, note: str) -> None:
        await on_chunk("Gern. ")
        await on_chunk(f"Das ist {NAME}. ")
        await on_chunk("Fertig.")

    def screen(text: str, _language: str) -> str | None:
        return None if NAME in text else text

    hub, _ = voice_hub(turn=turn, screen=screen)
    session = fake_session()
    await hub.handle(session, p.M_VOICE_HEARD, heard())
    await wait_until(
        lambda: any(params.get("last") for _m, params in session.client.sent),
        what="the node was never sent the last sentence of the answer",
    )

    said = [params["text"] for method, params in session.client.sent if method == p.M_VOICE_SAY]
    assert [text for text in said if text] == ["Gern.", "Fertig."]
    await hub.close()


# -- the core --------------------------------------------------------------------------------------


def _core(*, on_air: bool = True, session: bool = False, facts: tuple[str, ...] = ()) -> Any:
    config = NoxConfig.model_validate(
        {
            "identity": {"user_display_name": NAME},
            "stream": {"guard": {"private_names": ["Beispielmann"]}},
        }
    )
    notices: list[tuple[str, str, str, bool]] = []
    spawned: list[Any] = []

    async def notify(
        kind: str, priority: str, text: str, *, context_key: str = "", speak: bool = True
    ) -> None:
        notices.append((kind, text, context_key, speak))

    rows = [SimpleNamespace(text=text) for text in facts]
    profile = SimpleNamespace(items=lambda limit=None: rows)
    return SimpleNamespace(
        config=config,
        orchestrator=SimpleNamespace(on_air=lambda: on_air),
        stream_sessions=SimpleNamespace(is_active=lambda: session),
        extensions={
            "proactive": SimpleNamespace(service=SimpleNamespace(notify=notify)),
            "memory": SimpleNamespace(profile=profile),
        },
        spawn_task=spawned.append,
        notices=notices,
        spawned=spawned,
    )


def test_on_air_is_told_by_any_source_and_in_doubt() -> None:
    assert core_on_air(_core(on_air=True))
    assert core_on_air(_core(on_air=False, session=True))
    assert not core_on_air(_core(on_air=False))
    assert core_on_air(SimpleNamespace(orchestrator=None, stream_sessions=None))


def test_private_names_come_from_the_settings_and_from_what_nox_knows() -> None:
    core = _core(facts=("Alex' Schwester heißt Maria Platzhalter.",))

    assert private_names(core) == ("Beispielmann", NAME, "Maria Platzhalter")


async def test_the_person_is_told_silently_and_without_the_words() -> None:
    core = _core(facts=("Alex' Schwester heißt Maria Platzhalter.",))
    guard = build_outgoing_guard(core)

    assert guard.spoken("Maria Platzhalter ist da", "de") == "ausgeblendet ist da"
    assert len(core.spawned) == 1
    await core.spawned[0]

    ((kind, text, key, speak),) = core.notices
    assert (kind, key, speak) == ("urgent", "stream.guard", False)
    assert "Platzhalter" not in text


def test_without_a_stream_nothing_is_changed() -> None:
    guard = build_outgoing_guard(_core(on_air=False))

    assert guard.spoken(f"Du bist {NAME}", "de") == f"Du bist {NAME}"


# -- what the calendar says on air -----------------------------------------------------------------


def test_calendar_and_reminders_stay_closed_on_air() -> None:
    from datetime import datetime

    from nox.day.tools import (
        make_calendar_today_tool,
        make_calendar_upcoming_tool,
        make_reminder_list_tool,
    )

    specs = (
        make_calendar_today_tool(None),  # type: ignore[arg-type]
        make_calendar_upcoming_tool(None),  # type: ignore[arg-type]
        make_reminder_list_tool(None, datetime.now),  # type: ignore[arg-type]
    )

    assert all(spec.private_content for spec in specs)
