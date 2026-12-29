"""Things that happen show on the figure for a moment (`PetService` reactions)."""

from __future__ import annotations

import ast
from datetime import datetime
from pathlib import Path

import pytest

from nox.core.config import QuietHoursConfig
from nox.core.events import E, Event
from nox.pet.service import REACTIONS, PetService
from tests.unit.fakes import FakeBus, FakeState

ROOT = Path(__file__).resolve().parents[3]
#: Calls that put an event on the bus, the name being their first argument.
PUBLISHERS = {"emit", "publish", "_publish_event"}

MOMENTS = [
    (E.CLIP_SAVED, {}, "proud"),
    (E.CODING_SESSION_ENDED, {"outcome": "ended"}, "celebrating"),
    (E.CODING_SESSION_FAILED, {}, "sad"),
    (E.STREAM_FUNKEN_AWARDED, {"reason": "raid"}, "hype"),
    (E.STREAM_FUNKEN_AWARDED, {"reason": "bit"}, "hype"),
    (E.PROACTIVE_NOTIFICATION, {"kind": "proactive"}, "curious"),
    (E.PROACTIVE_NOTIFICATION, {"kind": "urgent", "priority": "security"}, "scared"),
    (E.PROACTIVE_NOTIFICATION, {"kind": "urgent", "priority": "data_loss"}, "scared"),
    (E.PROACTIVE_NOTIFICATION, {"kind": "urgent", "priority": "reminder"}, "curious"),
    (E.PROACTIVE_NOTIFICATION, {"kind": "urgent", "priority": "task_result"}, "curious"),
    (E.PROACTIVE_NOTIFICATION, {"kind": "urgent", "priority": "resources"}, "curious"),
]


def _name_of(node: ast.expr, constants: dict[str, str]) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if (
        isinstance(node, ast.Attribute)
        and isinstance(node.value, ast.Name)
        and node.value.id == "E"
    ):
        return str(getattr(E, node.attr))
    return constants.get(node.id) if isinstance(node, ast.Name) else None


def _published_names() -> set[str]:
    """Every event name that code in `src/` or a plugin puts on the bus."""
    names: set[str] = set()
    for path in [*ROOT.glob("src/**/*.py"), *ROOT.glob("plugins/*/src/**/*.py")]:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        constants = {
            target.id: node.value.value
            for node in tree.body
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant)
            for target in node.targets
            if isinstance(target, ast.Name) and isinstance(node.value.value, str)
        }
        for call in (n for n in ast.walk(tree) if isinstance(n, ast.Call)):
            called = getattr(call.func, "attr", getattr(call.func, "id", ""))
            if called == "Event":
                args = [kw.value for kw in call.keywords if kw.arg == "name"]
            else:
                args = call.args[:1] if called in PUBLISHERS else []
            names.update(name for arg in args if (name := _name_of(arg, constants)))
    return names


def test_every_event_the_figure_reacts_to_has_a_source():
    assert sorted(set(REACTIONS) - _published_names()) == []


async def _expressions(bus: FakeBus, name: str, payload: dict, **kwargs) -> list[str]:
    svc = PetService(bus, FakeState(), tick_seconds=1000, **kwargs)
    await svc.start()
    try:
        await bus.publish(Event(name=name, payload=payload))
        return [svc.snapshot().expression]
    finally:
        await svc.stop()


@pytest.mark.parametrize(("name", "payload", "expression"), MOMENTS)
async def test_a_moment_shows_on_the_figure(name, payload, expression):
    assert await _expressions(FakeBus(), name, payload) == [expression]


@pytest.mark.parametrize(
    ("name", "payload"),
    [
        (E.CODING_SESSION_ENDED, {"outcome": "cancelled"}),
        (E.STREAM_FUNKEN_AWARDED, {"reason": "message"}),
        (E.STREAM_FUNKEN_AWARDED, {"reason": "rps_win"}),
    ],
)
async def test_what_is_nothing_to_show_stays_calm(name, payload):
    assert await _expressions(FakeBus(), name, payload) == ["normal"]


async def test_a_moment_leaves_the_microphone_off_word_standing():
    bus = FakeBus()
    svc = PetService(bus, FakeState(), tick_seconds=1000, microphone_allowed=lambda: False)
    await svc.start()
    try:
        await bus.publish(Event(name=E.CLIP_SAVED, payload={}))
        assert svc.snapshot().rest == "microphone_off"
    finally:
        await svc.stop()


async def test_nothing_is_cheered_in_the_quiet_hours():
    shown = await _expressions(
        FakeBus(),
        E.CLIP_SAVED,
        {},
        quiet_hours=QuietHoursConfig(start="22:00", end="08:00"),
        clock=lambda: datetime(2031, 3, 4, 23, 0).astimezone(),
    )
    assert shown != ["proud"]
