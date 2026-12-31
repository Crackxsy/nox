"""A short home command is carried out without a model - and in any doubt it is left alone."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from nox.home.gate import HomeGate
from nox.security.taint import CONVERSATION
from nox.tools.executor import ERR_PERMISSION_DENIED, ToolResult

LISTING: dict[str, Any] = {
    "ok": True,
    "connected": True,
    "areas": ["Küche", "Wohnzimmer"],
    "entities": [
        {"entity_id": "light.kueche", "name": "Küchenlicht", "area": "Küche"},
        {"entity_id": "light.steh", "name": "Stehlampe", "area": "Wohnzimmer"},
        {"entity_id": "switch.kaffee", "name": "Kaffeemaschine", "area": "Küche"},
    ],
}


class Tools:
    def __init__(self, act: ToolResult | None = None, listing: ToolResult | None = None) -> None:
        self.calls: list[tuple[str, dict[str, Any], str]] = []
        self.act = act
        self.listing = listing or ToolResult(ok=True, data=LISTING)
        self.hang: str = ""
        self.entered = asyncio.Event()

    async def execute(self, name: str, arguments: dict[str, Any]) -> ToolResult:
        self.calls.append((name, dict(arguments), CONVERSATION.get()))
        if name == self.hang:
            self.entered.set()
            await asyncio.Event().wait()
        await asyncio.sleep(0)
        if name == "home.list":
            return self.listing
        return self.act or ToolResult(
            ok=True, data={"ok": True, "entity_ids": arguments["entity_ids"]}
        )

    def names(self) -> list[str]:
        return [name for name, _arguments, _conversation in self.calls]


def gate(tools: Tools, *, available: bool = True, list_timeout_s: float = 3.0) -> HomeGate:
    return HomeGate(
        execute=tools.execute,
        available=lambda: available,
        released=lambda: (),
        list_timeout_s=list_timeout_s,
    )


async def test_a_clear_command_switches_and_says_so_without_names() -> None:
    tools = Tools()
    said = await gate(tools).handle("Licht in der Küche aus", "de", "voice:1")
    assert said == "Licht aus."
    assert tools.calls[-1] == (
        "home.light",
        {"entity_ids": ["light.kueche"], "on": False},
        "voice:1",
    )
    assert tools.names() == ["home.list", "home.light"]
    assert CONVERSATION.get() == ""


async def test_english_and_several_devices_are_counted() -> None:
    tools = Tools()
    assert await gate(tools).handle("all lights off", "en", "c") == "Lights off (2 devices)."


@pytest.mark.parametrize(
    "text",
    [
        "Licht aus",  # two rooms: which one?
        "Mach das Licht in der Küche nicht aus",
        "In 10 Minuten das Licht in der Küche aus",
        "Ist das Licht in der Küche aus?",
        "Das Licht in der Küche ist aus",
        "Wenn ich gehe, mach das Licht in der Küche aus",
    ],
)
async def test_in_doubt_nothing_is_switched(text: str) -> None:
    tools = Tools()
    assert await gate(tools).handle(text, "de", "c") is None
    assert [name for name in tools.names() if name != "home.list"] == []


@pytest.mark.parametrize(
    "text",
    [
        "Wie spät ist es?",
        "Schließ die Haustür auf",
        "Stell einen Alarm auf sieben Uhr",
        "Erzähl mir eine lange Geschichte über ein Licht das in der Küche an einem Abend im "
        "Winter plötzlich ganz von allein aus ging und nie wieder an",
        "",
    ],
)
async def test_other_sentences_do_not_even_ask_the_home(text: str) -> None:
    tools = Tools()
    assert await gate(tools).handle(text, "de", "c") is None
    assert tools.calls == []


async def test_without_the_home_plugin_nothing_is_called() -> None:
    tools = Tools()
    assert await gate(tools, available=False).handle("Licht in der Küche aus", "de", "c") is None
    assert tools.calls == []


@pytest.mark.parametrize(
    "listing",
    [
        ToolResult(ok=False, error="unknown_tool"),
        ToolResult(ok=True, data={"ok": False, "reason": "private mode", "entities": []}),
        ToolResult(ok=False, error=ERR_PERMISSION_DENIED),
    ],
)
async def test_an_unreadable_home_leaves_the_sentence_to_the_model(listing: ToolResult) -> None:
    tools = Tools(listing=listing)
    assert await gate(tools).handle("Licht in der Küche aus", "de", "c") is None
    assert tools.names() == ["home.list"]


async def test_a_home_that_does_not_answer_switches_nothing() -> None:
    tools = Tools()
    tools.hang = "home.list"
    async with asyncio.timeout(2):
        said = await gate(tools, list_timeout_s=0.05).handle("Licht in der Küche aus", "de", "c")
    assert said is None and tools.names() == ["home.list"]


async def test_a_stop_while_reading_the_home_switches_nothing() -> None:
    tools = Tools()
    tools.hang = "home.list"
    task = asyncio.create_task(gate(tools).handle("Licht in der Küche aus", "de", "c"))
    await tools.entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert tools.names() == ["home.list"]


@pytest.mark.parametrize(
    ("result", "said"),
    [
        (ToolResult(ok=False, error=ERR_PERMISSION_DENIED), "Das darf ich gerade nicht."),
        (ToolResult(ok=False, error="timeout"), "Das hat nicht geklappt."),
        (ToolResult(ok=True, data={"ok": False, "reason": "gate"}), "Das hat nicht geklappt."),
    ],
)
async def test_a_refused_or_failed_command_is_said_and_not_tried_again(
    result: ToolResult, said: str
) -> None:
    tools = Tools(act=result)
    assert await gate(tools).handle("Licht in der Küche aus", "de", "c") == said
    assert tools.names() == ["home.list", "home.light"]


async def test_what_was_left_out_is_said() -> None:
    data = {"ok": True, "entity_ids": ["light.kueche"], "kept": ["light.a"], "unavailable": ["b"]}
    tools = Tools(act=ToolResult(ok=True, data=data))
    said = await gate(tools).handle("Alle Lichter aus", "de", "c")
    assert said == "Licht aus. 1 geschützt und nicht geschaltet. 1 nicht erreichbar."


async def test_two_commands_at_once_keep_their_own_conversation() -> None:
    tools = Tools()
    both = gate(tools)
    await asyncio.gather(
        both.handle("Licht in der Küche aus", "de", "a"),
        both.handle("Stehlampe an", "de", "b"),
    )
    acted = {c: a["entity_ids"] for n, a, c in tools.calls if n == "home.light"}
    assert acted == {"a": ["light.kueche"], "b": ["light.steh"]}
