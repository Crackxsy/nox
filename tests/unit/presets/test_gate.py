"""What Nox answers when a spoken phrase activated a preset.

The rule under test is honesty over tidiness: a preset that half worked must not sound like it
fully worked. The other half is that the user's own words win - a preset with a `say` step says
exactly that, without a generic confirmation stapled to it.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from nox.core.config.presets import PresetsConfig
from nox.presets.engine import PresetRun, PresetRunner, StepResult
from nox.presets.gate import VoicePresetGate, compose_answer
from tests.unit.fakes import make_orchestrator

CONFIG = PresetsConfig.model_validate(
    {
        "items": [
            {
                "id": "gaming",
                "name": "Gaming",
                "triggers": {"phrases": ["gaming mode"]},
                "steps": [{"kind": "light", "entity_ids": ["light.desk"], "on": True}],
            }
        ]
    }
)

SATELLITE_CONFIG = PresetsConfig.model_validate(
    {"items": [{**CONFIG.items[0].model_dump(), "from_satellites": True}]}
)


def run_with(*steps: StepResult) -> PresetRun:
    return PresetRun(preset_id="gaming", name="Gaming", trigger="phrase", steps=list(steps))


def ok_step(kind: str = "light") -> StepResult:
    return StepResult(index=1, kind=kind, ok=True)


def failed_step(reason: str, kind: str = "light") -> StepResult:
    return StepResult(index=1, kind=kind, ok=False, error=reason)


async def _unused_tool(_name: str, _arguments: dict[str, Any]) -> Any:
    raise AssertionError("no tool should be called")


async def _unused_mode(_mode: str) -> None:
    raise AssertionError("the mode should not change")


async def _unused_say(_text: str) -> None:
    raise AssertionError("nothing should be spoken")


def test_a_silent_preset_is_confirmed_by_name() -> None:
    assert compose_answer(run_with(ok_step()), [], "de") == "Gaming ist an."
    assert compose_answer(run_with(ok_step()), [], "en") == "Gaming is on."


def test_the_users_own_words_replace_the_confirmation() -> None:
    answer = compose_answer(run_with(ok_step()), ["Viel Erfolg."], "de")

    assert answer == "Viel Erfolg."


def test_one_failure_is_named() -> None:
    answer = compose_answer(run_with(failed_step("die Lampe antwortet nicht")), [], "de")

    assert "Gaming ist an" in answer
    assert "die Lampe antwortet nicht" in answer


def test_several_failures_are_counted() -> None:
    steps = (failed_step("Lampe weg"), failed_step("Maus weg", kind="run"))

    answer = compose_answer(run_with(*steps), [], "de")

    assert "2 Schritte" in answer
    assert "Lampe weg" in answer


def test_a_failure_is_not_said_twice() -> None:
    """The step already announced itself; the summary must not repeat it word for word."""
    answer = compose_answer(run_with(failed_step("Maus weg", kind="run")), ["Maus weg"], "de")

    assert answer.count("Maus weg") == 1


@pytest.mark.asyncio
async def test_a_sentence_without_a_phrase_is_left_alone() -> None:
    """`None` is what tells the orchestrator to carry on to the fast path and the model."""
    runner = PresetRunner(
        settings=lambda: CONFIG,
        call_tool=_unused_tool,
        set_mode=_unused_mode,
        say=_unused_say,
    )

    gate = VoicePresetGate(runner, mark=lambda _where, _text: None)

    assert await gate.handle("wie spaet ist es", "de", "chat#1") is None


def gate_with(
    ok: bool, marked: list[tuple[str, str]], reason: str = "bridge offline"
) -> VoicePresetGate:
    async def call_tool(_name: str, _arguments: dict[str, Any]) -> Any:
        data = {"ok": ok} if ok else {"ok": False, "reason": reason}
        return SimpleNamespace(ok=ok, data=data, error=None if ok else "tool.error")

    runner = PresetRunner(
        settings=lambda: SATELLITE_CONFIG,
        call_tool=call_tool,
        set_mode=_unused_mode,
        say=_unused_say,
    )
    return VoicePresetGate(runner, mark=lambda where, text: marked.append((where, text)))


@pytest.mark.asyncio
async def test_an_answer_with_a_tools_words_marks_the_conversation() -> None:
    marked: list[tuple[str, str]] = []
    gate = gate_with(False, marked)

    answer = await gate.handle("gaming mode", "de", "chat#1")
    await gate.handle_from_satellite("gaming mode", "de", conversation="voice:node:a#1")

    assert answer is not None and "bridge offline" in answer
    assert marked == [("chat#1", "bridge offline"), ("voice:node:a#1", "bridge offline")]


@pytest.mark.asyncio
async def test_an_answer_of_noxs_own_words_marks_nothing() -> None:
    marked: list[tuple[str, str]] = []

    await gate_with(True, marked).handle("gaming mode", "de", "chat#1")

    assert marked == []


@pytest.mark.asyncio
async def test_a_tools_reason_is_spoken_as_one_short_line() -> None:
    marked: list[tuple[str, str]] = []
    gate = gate_with(False, marked, "first\r\nsecond\x1b\u200b " + "x" * 1000)

    answer = await gate.handle("gaming mode", "de", "chat#1")

    assert answer is not None and "first second" in answer
    assert answer.isprintable() and len(marked[0][1]) <= 200


@pytest.mark.asyncio
async def test_the_orchestrator_hands_the_gate_the_turns_conversation() -> None:
    orch, *_ = make_orchestrator(speak=False)
    marked: list[tuple[str, str]] = []
    orch.preset_gate = gate_with(False, marked)
    await orch.start()

    turn = await orch.handle_text("gaming mode", language="de")

    assert [where for where, _text in marked] == [turn.conversation]
