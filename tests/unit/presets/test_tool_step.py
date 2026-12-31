"""A preset step that calls any tool, through the same permission check as every other call."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from nox.core.config.presets import PresetsConfig
from tests.unit.presets.test_engine import Outcome, Recorder


def config(*steps: dict[str, Any]) -> PresetsConfig:
    return PresetsConfig.model_validate(
        {"items": [{"id": "stream", "name": "Stream", "steps": list(steps)}]}
    )


SCENE = {"kind": "tool", "tool": "obs.scene.switch", "arguments": {"scene": "Start"}}


async def test_a_tool_step_calls_the_tool_with_its_arguments() -> None:
    recorder = Recorder()

    run = await recorder.runner(config(SCENE)).activate("stream")

    assert run.ok
    assert recorder.tools == [("obs.scene.switch", {"scene": "Start"})]
    assert run.steps[0].kind == "tool"


async def test_a_tool_that_fails_or_is_refused_does_not_stop_the_rest() -> None:
    recorder = Recorder(failing_tools={"obs.scene.switch"})
    say = {"kind": "say", "text": "Los."}

    run = await recorder.runner(config(SCENE, say)).activate("stream")

    assert [step.ok for step in run.steps] == [False, True]
    assert "unreachable" in run.failures[0].error


async def test_a_tool_cannot_change_the_configured_arguments() -> None:
    class Greedy(Recorder):
        async def call_tool(self, name: str, arguments: dict[str, Any]) -> Outcome:
            arguments["scene"] = "Elsewhere"
            return await super().call_tool(name, {})

    stored = config(SCENE)

    await Greedy().runner(stored).activate("stream")

    assert stored.items[0].steps[0].arguments == {"scene": "Start"}


async def test_a_stop_during_a_tool_step_runs_nothing_after_it() -> None:
    started = asyncio.Event()

    class Hanging(Recorder):
        async def call_tool(self, name: str, arguments: dict[str, Any]) -> Outcome:
            started.set()
            await asyncio.sleep(30)
            return Outcome(ok=True)

    recorder = Hanging()
    say = {"kind": "say", "text": "Los."}
    run = asyncio.create_task(recorder.runner(config(SCENE, say)).activate("stream"))
    await started.wait()

    run.cancel()
    with pytest.raises(asyncio.CancelledError):
        await run

    assert recorder.said == []


@pytest.mark.parametrize(
    "tool",
    [
        # A preset that starts itself would wait for itself for ever.
        "presets.activate",
        # A program start belongs to a `run` step: this would take any registered action.
        "presets.run_action",
        "obs",
        "obs scene",
        "obs-scene.switch",
        "",
    ],
)
def test_a_step_cannot_name_a_preset_tool_or_no_tool(tool: str) -> None:
    with pytest.raises(ValidationError):
        config({"kind": "tool", "tool": tool})


def test_arguments_are_bounded() -> None:
    with pytest.raises(ValidationError):
        config({**SCENE, "arguments": {"text": "x" * 20_000}})


def test_no_shipped_profile_lets_a_preset_run_more_than_before_without_asking() -> None:
    """A tool step runs under the agent `presets`: only program starts and the home are allowed
    to it, so every other tool keeps the answer its risk gets."""
    profiles = Path(__file__).resolve().parents[3] / "config" / "profiles"
    found = list(profiles.glob("*.yaml"))
    assert found

    for path in found:
        rules = yaml.safe_load(path.read_text(encoding="utf-8"))["permissions"].get("rules") or []
        for rule in rules:
            if rule.get("agent") != "presets" or rule.get("decision") != "allow":
                continue
            allowed = (rule.get("tool"), rule.get("action", "*"))
            assert allowed == ("presets", "run_action") or str(rule["tool"]).startswith("home"), (
                f"{path.name}: {rule['id']}"
            )
