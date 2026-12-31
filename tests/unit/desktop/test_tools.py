"""The window tools, and the case that matters most: several windows match.

"Close Chrome" with four Chrome windows open must not pick one. A guess closes the wrong window
and the user cannot tell a guess was made, so the answer is the candidates and nothing else.
"""

from __future__ import annotations

from typing import Any

import pytest

from nox.desktop.tools import register_desktop_tools
from nox.desktop.win32 import WindowInfo
from nox.security.model import Risk
from nox.security.privacy import PrivacyService, configured_zones
from nox.tools.registry import ToolRegistry

CHROME_A = WindowInfo(
    handle=11, title="Nox - Google Chrome", process_name="chrome.exe", pid=100, minimized=False
)
CHROME_B = WindowInfo(
    handle=12, title="Wetter - Google Chrome", process_name="chrome.exe", pid=100, minimized=True
)
EDITOR = WindowInfo(
    handle=13, title="notizen.txt - Editor", process_name="notepad.exe", pid=200, minimized=False
)
GAME = WindowInfo(
    handle=14, title="Rocket League", process_name="RocketLeague.exe", pid=300, minimized=False
)


class FakeProbe:
    """Records what it was asked to do, so "did nothing" is an assertable outcome."""

    def __init__(self, windows: list[WindowInfo], works: bool = True) -> None:
        self._windows = windows
        self.works = works
        self.focused: list[int] = []
        self.closed: list[int] = []
        self.minimized: list[int] = []
        self.restored: list[int] = []

    def windows(self) -> list[WindowInfo]:
        return list(self._windows)

    def focus(self, handle: int) -> bool:
        self.focused.append(handle)
        return self.works

    def minimize(self, handle: int) -> bool:
        self.minimized.append(handle)
        return self.works

    def restore(self, handle: int) -> bool:
        self.restored.append(handle)
        return self.works

    def close(self, handle: int) -> bool:
        self.closed.append(handle)
        return self.works


def build(
    windows: list[WindowInfo] | None = None, *, games: set[int] | None = None, works: bool = True
) -> tuple[dict[str, Any], FakeProbe]:
    registry = ToolRegistry()
    probe = FakeProbe(windows if windows is not None else [CHROME_A, EDITOR], works=works)
    register_desktop_tools(registry, probe, lambda: games or set())
    return {name: registry.get(name).handler for name in registry.names()}, probe


async def test_listing_windows_reports_what_is_open() -> None:
    handlers, _ = build()

    answer = await handlers["desktop.windows"]({})

    assert [window["title"] for window in answer["windows"]] == [CHROME_A.title, EDITOR.title]
    assert answer["windows"][1]["process"] == "notepad.exe"


async def test_the_game_is_listed_and_marked() -> None:
    """Knowing the game is open is observation. Acting on it is what the boundary refuses."""
    handlers, _ = build([CHROME_A, GAME], games={GAME.pid})

    answer = await handlers["desktop.windows"]({})

    assert [window["is_game"] for window in answer["windows"]] == [False, True]


async def test_a_title_fragment_finds_one_window() -> None:
    handlers, probe = build()

    answer = await handlers["desktop.window_focus"]({"title": "notizen"})

    assert answer["ok"] and probe.focused == [EDITOR.handle]


async def test_the_program_name_also_matches() -> None:
    handlers, probe = build()

    answer = await handlers["desktop.window_minimize"]({"title": "notepad"})

    assert answer["ok"] and probe.minimized == [EDITOR.handle]


async def test_several_matches_change_nothing_and_say_so() -> None:
    handlers, probe = build([CHROME_A, CHROME_B, EDITOR])

    answer = await handlers["desktop.window_close"]({"title": "chrome"})

    assert answer["ok"] is False and "2 windows match" in answer["error"]
    assert [entry["handle"] for entry in answer["candidates"]] == [11, 12]
    assert probe.closed == [], "an ambiguous request must not close anything"


async def test_a_handle_from_the_listing_removes_the_ambiguity() -> None:
    handlers, probe = build([CHROME_A, CHROME_B, EDITOR])

    answer = await handlers["desktop.window_close"]({"handle": 12})

    assert answer["ok"] and probe.closed == [12]


async def test_nothing_matching_is_an_answer_not_a_crash() -> None:
    handlers, probe = build()

    answer = await handlers["desktop.window_focus"]({"title": "photoshop"})

    assert answer["ok"] is False and "no open window matches" in answer["error"]
    assert probe.focused == []


async def test_a_window_tool_refuses_the_game() -> None:
    handlers, probe = build([GAME], games={GAME.pid})

    answer = await handlers["desktop.window_close"]({"title": "rocket"})

    assert answer["ok"] is False and "observed only" in answer["error"]
    assert probe.closed == []


async def test_focusing_reports_when_windows_refused() -> None:
    """`SetForegroundWindow` fails for reasons this code cannot influence; saying it worked lies."""
    handlers, _ = build(works=False)

    answer = await handlers["desktop.window_focus"]({"title": "notizen"})

    assert answer["ok"] is False and "did not bring" in answer["error"]


async def test_a_reference_has_to_be_one_thing_or_the_other() -> None:
    handlers, _ = build()

    with pytest.raises(ValueError, match="either a title fragment or a handle"):
        await handlers["desktop.window_focus"]({})
    with pytest.raises(ValueError, match="either a title fragment or a handle"):
        await handlers["desktop.window_focus"]({"title": "x", "handle": 11})


def test_the_risk_levels_say_what_each_tool_costs() -> None:
    """Closing asks the program; stopping kills it. The levels have to reflect that difference."""
    registry = ToolRegistry()
    register_desktop_tools(registry, FakeProbe([]), set)

    assert registry.get("desktop.windows").risk is Risk.READ
    assert registry.get("desktop.processes").risk is Risk.READ
    assert registry.get("desktop.window_focus").risk is Risk.LOW
    assert registry.get("desktop.window_close").risk is Risk.MEDIUM
    assert registry.get("desktop.process_stop").risk is Risk.HIGH


# ---- typing ------------------------------------------------------------------------------------


def typing(
    windows: list[WindowInfo] | None = None,
    *,
    games: set[int] | None = None,
    focus_works: bool = True,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[dict[str, Any], FakeProbe, list[dict[str, Any]]]:
    """A registry plus a recording stand-in for `type_text`.

    Patched without exception: a test that let the real call through would type into whatever window
    had focus on the machine running the suite. What is asserted is that the tool reaches it
    with the right window, or does not reach it at all.
    """
    sent: list[dict[str, Any]] = []

    async def fake_type(
        text: str,
        *,
        press_enter: bool,
        game_running: bool,
        expected_window: int,
        interrupt: Any,
    ) -> int:
        sent.append(
            {
                "text": text,
                "press_enter": press_enter,
                "game_running": game_running,
                "expected_window": expected_window,
            }
        )
        return len(text)

    monkeypatch.setattr("nox.desktop.tools.type_text", fake_type)
    handlers, probe = build(windows, games=games, works=focus_works)
    return handlers, probe, sent


async def test_typing_brings_the_window_forward_first(monkeypatch: pytest.MonkeyPatch) -> None:
    handlers, probe, sent = typing(monkeypatch=monkeypatch)

    answer = await handlers["desktop.type_text"]({"title": "notizen", "text": "hallo"})

    assert answer["ok"] and answer["characters"] == 5
    assert probe.focused == [EDITOR.handle], (
        "the text must go to a window that is actually in front"
    )
    assert sent == [
        {
            "text": "hallo",
            "press_enter": False,
            "game_running": False,
            "expected_window": EDITOR.handle,
        }
    ]


async def test_a_running_game_stops_it_before_the_window_is_even_found(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """First check of all: the answer "no" must not depend on getting anything else right."""
    handlers, probe, sent = typing(games={GAME.pid}, monkeypatch=monkeypatch)

    answer = await handlers["desktop.type_text"]({"title": "notizen", "text": "hallo"})

    assert answer["ok"] is False and "a game is running" in answer["error"]
    assert sent == [] and probe.focused == []


async def test_typing_into_the_game_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    handlers, probe, sent = typing([GAME], games={GAME.pid}, monkeypatch=monkeypatch)

    answer = await handlers["desktop.type_text"]({"title": "rocket", "text": "hallo"})

    assert answer["ok"] is False
    assert sent == [] and probe.focused == []


async def test_a_window_that_will_not_come_forward_gets_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handlers, _, sent = typing(focus_works=False, monkeypatch=monkeypatch)

    answer = await handlers["desktop.type_text"]({"title": "notizen", "text": "hallo"})

    assert answer["ok"] is False and "would not come to the front" in answer["error"]
    assert sent == []


async def test_an_ambiguous_window_gets_nothing_typed(monkeypatch: pytest.MonkeyPatch) -> None:
    handlers, probe, sent = typing([CHROME_A, CHROME_B, EDITOR], monkeypatch=monkeypatch)

    answer = await handlers["desktop.type_text"]({"title": "chrome", "text": "hallo"})

    assert answer["ok"] is False and "2 windows match" in answer["error"]
    assert sent == [] and probe.focused == []


async def test_typing_asks_the_user_first() -> None:
    """High risk: every profile that has not said otherwise opens a confirmation."""
    registry = ToolRegistry()
    register_desktop_tools(registry, FakeProbe([]), set)

    assert registry.get("desktop.type_text").risk is Risk.HIGH


# ---- windows of a protected zone ------------------------------------------------------------

BANK = WindowInfo(
    handle=21,
    title="Sparkasse Beispielstadt - Chrome",
    process_name="chrome.exe",
    pid=100,
    minimized=False,
)
DIARY = WindowInfo(
    handle=22, title="Mein Tagebuch - Editor", process_name="editor.exe", pid=400, minimized=False
)


async def test_a_protected_window_is_listed_without_its_title() -> None:
    handlers, _ = build([BANK, EDITOR])

    answer = await handlers["desktop.windows"]({})

    assert [w["title"] for w in answer["windows"]] == ["[hidden: privacy]", EDITOR.title]
    assert "Sparkasse" not in str(answer)


async def test_the_users_own_zones_hide_titles_too() -> None:
    privacy = PrivacyService(zones=configured_zones(["Tagebuch"]))
    registry = ToolRegistry()
    register_desktop_tools(registry, FakeProbe([DIARY]), set, zone_of=privacy.match_zone)

    answer = await registry.get("desktop.windows").handler({})

    assert "Tagebuch" not in str(answer)


async def test_a_title_fragment_does_not_find_a_protected_window() -> None:
    handlers, probe = build([BANK, EDITOR])

    answer = await handlers["desktop.window_close"]({"title": "Sparkasse"})

    assert answer["ok"] is False
    assert probe.closed == []
    assert "candidates" not in answer


async def test_by_program_or_handle_it_is_found_and_stays_unnamed() -> None:
    handlers, probe = build([BANK, CHROME_B])

    several = await handlers["desktop.window_focus"]({"title": "chrome"})
    one = await handlers["desktop.window_focus"]({"handle": BANK.handle})

    assert [c["title"] for c in several["candidates"]] == ["[hidden: privacy]", CHROME_B.title]
    assert one["ok"] is True
    assert probe.focused == [BANK.handle]
    assert "Sparkasse" not in str(one) + str(several)
