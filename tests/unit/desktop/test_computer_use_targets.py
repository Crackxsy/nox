"""Where computer use never acts: privacy zones, terminals, and steps that cannot be taken back.
Fakes only - no real mouse or keyboard event is ever sent by these tests."""

from __future__ import annotations

import sys
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

import pytest

from nox.desktop.computer_use import (
    ComputerUse,
    ComputerUseError,
    DryRunSender,
    _default_button,
    _runs_shell,
    commit_refusal,
    enter_target,
    is_button_class,
    is_text_class,
)
from nox.security.privacy import PrivacyService

EDITOR = (100, "Unbenannt - Editor", "Notepad")
PROCESSES = {
    100: "notepad.exe",
    200: "chrome.exe",
    300: "keepassxc.exe",
    400: "python.exe",
    600: "code.exe",
}


@dataclass
class Recorder:
    events: list[tuple[Any, ...]] = field(default_factory=list)
    front: tuple[Any, ...] = EDITOR
    under_cursor: tuple[Any, ...] = EDITOR
    at_target: tuple[Any, ...] = EDITOR
    button: str = ""
    default: str | None = None
    unreadable_default: bool = False
    text_focus: bool = True

    def focus_is_text(self) -> bool:
        return self.text_focus

    def default_button(self) -> str | None:
        if self.unreadable_default:
            raise ComputerUseError("this dialog's default button cannot be read")
        return self.default

    def screen(self) -> tuple[int, int, int, int]:
        return (0, 0, 1920, 1080)

    def window_at(self, x: int, y: int) -> tuple[Any, ...]:
        return self.under_cursor if (x, y) == (500, 500) else self.at_target

    def foreground(self) -> tuple[Any, ...]:
        return self.front

    def cursor(self) -> tuple[int, int]:
        return (500, 500)

    def stop_pressed(self) -> bool:
        return False

    def button_at(self, x: int, y: int) -> str:
        return self.button

    def focused_button(self) -> str | None:
        return self.button or None

    def mouse(self, dx: int, dy: int, flags: int, data: int = 0) -> None:
        self.events.append(("mouse", flags))

    def key(self, vk: int, *, up: bool) -> None:
        self.events.append(("key", vk, up))


def make(rec: Recorder, **kwargs: Any) -> ComputerUse:
    computer = ComputerUse(
        enabled=lambda: True,
        game_running=lambda: False,
        game_in_foreground=lambda: False,
        nox_pids=set,
        sender=lambda: rec,
        audit=lambda *_a: None,
        process_name=lambda pid: PROCESSES.get(pid, ""),
        **kwargs,
    )
    program = PROCESSES.get(rec.front[0]) or "notepad.exe"
    computer.start_session(minutes=5, max_actions=50, program=program)
    return computer


def refused(computer: ComputerUse, rec: Recorder) -> None:
    for action in (
        lambda: computer.keys("a"),
        lambda: computer.pointer("click"),
        lambda: computer.pointer("scroll", amount=1),
    ):
        with pytest.raises(ComputerUseError):
            action()
    assert rec.events == []


@pytest.mark.parametrize(
    "window",
    [
        (200, "Online-Banking - Beispielbank", "Chrome_WidgetWin_1"),
        (300, "Tresor", "Qt5"),
        (200, "Posteingang - Mail", "Chrome_WidgetWin_1"),
        (200, "WhatsApp", "Chrome_WidgetWin_1"),
    ],
)
def test_nothing_is_sent_into_a_privacy_zone(window: tuple[Any, ...]) -> None:
    rec = Recorder(front=window, under_cursor=window)
    refused(make(rec), rec)
    assert make(rec).typing_refusal(window[0], window[1]) is not None


@pytest.mark.parametrize("where", ["front", "under_cursor", "at_target"])
def test_the_target_window_counts_as_much_as_the_front_one(where: str) -> None:
    rec = Recorder()
    setattr(rec, where, (200, "Posteingang - Mail", "Chrome_WidgetWin_1"))

    with pytest.raises(ComputerUseError, match="privacy zone"):
        make(rec).pointer("click", 10, 10) if where == "at_target" else make(rec).pointer("click")

    assert rec.events == []


def test_the_configured_zones_decide() -> None:
    privacy = PrivacyService(zones=[{"id": "geheim", "window_titles": ["*editor*"]}])
    rec = Recorder()
    refused(make(rec, zone_of=privacy.match_zone), rec)


@pytest.mark.parametrize(
    "window",
    [
        (400, "C:", "ConsoleWindowClass"),
        (400, "Start", "CASCADIA_HOSTING_WINDOW_CLASS"),
        (500, "Start", "Fenster"),
    ],
)
def test_nothing_is_sent_into_a_terminal(window: tuple[Any, ...]) -> None:
    PROCESSES[500] = "pwsh.exe"
    rec = Recorder(front=window, under_cursor=window)
    refused(make(rec), rec)


def test_nothing_is_typed_into_a_shell_window() -> None:
    PROCESSES[500] = "cmd.exe"
    assert make(Recorder()).typing_refusal(500, "Start") is not None


def test_a_program_that_cannot_be_identified_is_off_limits() -> None:
    def unreadable(_pid: int) -> str:
        raise PermissionError

    rec = Recorder()
    computer = make(rec)
    computer._process_name = unreadable
    refused(computer, rec)


@pytest.mark.parametrize(
    "combo",
    [
        "shift+delete",
        "Shift+Del",
        "umschalt+entf",
        "SHIFT + Entf",
        "ctrl+shift+delete",
        "alt+shift+delete",
        "ctrl+enter",
    ],
)
def test_deleting_for_good_and_send_shortcuts_are_never_pressed(combo: str) -> None:
    rec = Recorder()
    with pytest.raises(ComputerUseError):
        make(rec).keys(combo)
    assert rec.events == []


@pytest.mark.parametrize(
    "label", ["&Senden", "Jetzt bezahlen", "Zahlungspflichtig bestellen", "&Delete", "Löschen"]
)
def test_a_button_that_sends_pays_or_deletes_is_left_to_the_user(label: str) -> None:
    rec = Recorder(button=label)
    computer = make(rec)
    for action in (lambda: computer.pointer("click"), lambda: computer.keys("enter")):
        with pytest.raises(ComputerUseError, match="yourself"):
            action()
    assert rec.events == []


@pytest.mark.parametrize(
    "window",
    [
        (200, "Kasse - Beispielshop", "Chrome_WidgetWin_1"),
        (200, "Checkout | Example Store", "Chrome_WidgetWin_1"),
        (400, "Datei löschen", "#32770"),
    ],
)
def test_a_checkout_or_delete_dialog_is_not_confirmed(window: tuple[Any, ...]) -> None:
    rec = Recorder(front=window, under_cursor=window)
    computer = make(rec)
    for action in (lambda: computer.pointer("click"), lambda: computer.keys("enter")):
        with pytest.raises(ComputerUseError, match="yourself"):
            action()
    assert rec.events == []


def test_ordinary_buttons_and_keys_still_work() -> None:
    rec = Recorder(button="&Speichern")
    computer = make(rec)
    computer.pointer("click")
    computer.keys("enter")
    computer.keys("delete")
    assert len(rec.events) == 6


@pytest.mark.parametrize(
    "window",
    [(200, "Editor", ""), (0, "Editor", "Notepad"), (999, "Editor", "Notepad")],
)
def test_a_window_that_cannot_be_identified_gets_nothing(window: tuple[Any, ...]) -> None:
    rec = Recorder(front=window, under_cursor=window)
    refused(make(rec), rec)


@pytest.mark.parametrize(
    ("klass", "refusal"),
    [("", "cannot be read"), ("ConsoleWindowClass", "terminal"), ("#32770", "deletes")],
)
def test_typing_looks_at_the_window_class(klass: str, refusal: str) -> None:
    computer = make(Recorder(), window_class=lambda _handle: klass)

    assert refusal in (computer.typing_refusal(100, "Datei löschen", 7) or "")


@pytest.mark.parametrize(
    "klass",
    ["Button", "TButton", "TBitBtn", "TcxButton", "WindowsForms10.BUTTON.app.0.141b42a_r6_ad1"],
)
def test_native_delphi_and_winforms_buttons_are_recognised(klass: str) -> None:
    assert is_button_class(klass)


@pytest.mark.parametrize("klass", ["Edit", "TEdit", "WindowsForms10.EDIT.app.0.1", "Notepad"])
def test_other_controls_are_no_buttons(klass: str) -> None:
    assert not is_button_class(klass)


@pytest.mark.parametrize("label", ["&Senden", "&Speichern", ""])
def test_nothing_is_typed_into_a_focused_button(label: str) -> None:
    computer = make(Recorder(), window_class=lambda _h: "Notepad", focused_button=lambda: label)

    assert computer.typing_refusal(100, "Editor", 7) is None  # not yet in front
    assert "button" in (computer.typing_refusal(100, "Editor", 7, in_front=True) or "")


def test_typing_into_any_other_control_goes_on() -> None:
    computer = make(Recorder(), window_class=lambda _h: "Notepad", focused_button=lambda: None)

    assert computer.typing_refusal(100, "Editor", 7, in_front=True) is None


@pytest.mark.parametrize("combo", ["a", "7", "shift+s"])
def test_no_character_key_goes_into_a_focused_button(combo: str) -> None:
    rec = Recorder(button="&Speichern")
    with pytest.raises(ComputerUseError, match="button"):
        make(rec).keys(combo)
    assert rec.events == []


def test_the_focused_button_is_checked_before_space_and_enter_are_typed() -> None:
    rec = Recorder(button="Jetzt bezahlen")
    computer = make(rec)
    for combo in ("space", "enter", "shift+space"):
        with pytest.raises(ComputerUseError, match="yourself"):
            computer.keys(combo)
    assert rec.events == []


@pytest.mark.parametrize(
    ("title", "process"),
    [
        ("payment.py - shop - Visual Studio Code", "Code.exe"),
        ("Run actions/checkout@v4 · Workflow", "chrome.exe"),
    ],
)
def test_a_file_in_an_editor_or_a_ci_step_is_no_checkout(title: str, process: str) -> None:
    assert commit_refusal(title, "Chrome_WidgetWin_1", process=process) is None


@pytest.mark.parametrize(
    ("title", "process"),
    [
        ("payment.js - Example Store", "chrome.exe"),
        ("payment.js - Example Store", "firefox.exe"),
        ("payment.js - Example Store", "msedge.exe"),
        ("payment.js - Example Store", ""),
        ("actions/checkout - Example Store", "chrome.exe"),
        ("Actions/Checkout@v4 - Example Store", "chrome.exe"),
    ],
)
def test_a_page_title_cannot_excuse_itself(title: str, process: str) -> None:
    assert commit_refusal(title, "Chrome_WidgetWin_1", process=process) is not None


@pytest.mark.parametrize(("pid", "allowed"), [(600, True), (200, False)])
def test_the_program_of_the_window_decides_about_a_file_name(pid: int, allowed: bool) -> None:
    window = (pid, "payment.py - shop", "Chrome_WidgetWin_1")
    rec = Recorder(front=window, under_cursor=window)
    computer = make(rec, window_class=lambda _h: "Chrome_WidgetWin_1")

    assert (computer.typing_refusal(pid, window[1], 7) is None) is allowed
    for action in (lambda: computer.pointer("click"), lambda: computer.keys("enter")):
        if allowed:
            action()
        else:
            with pytest.raises(ComputerUseError, match="yourself"):
                action()


@pytest.mark.parametrize("title", ["Payment - Example Store", "shop.example/checkout", "Kasse"])
def test_a_checkout_is_still_one(title: str) -> None:
    assert commit_refusal(title, "Chrome_WidgetWin_1") is not None


def test_the_dry_run_sender_still_works() -> None:
    computer = make(Recorder())
    sender = DryRunSender()
    computer._make_sender = lambda: sender

    computer.pointer("click")
    computer.keys("enter")

    assert len(sender.events) == 4


@pytest.mark.parametrize("combo", ["alt+s", "alt+7", "alt+shift+d", "Alt+J"])
def test_alt_and_a_character_is_never_pressed(combo: str) -> None:
    rec = Recorder()
    with pytest.raises(ComputerUseError, match="shortcut"):
        make(rec).keys(combo)
    assert rec.events == []


@pytest.mark.parametrize("combo", ["j", "7", "shift+n", "ctrl+alt+e"])
def test_no_character_goes_anywhere_but_into_a_text_field(combo: str) -> None:
    rec = Recorder(text_focus=False)
    with pytest.raises(ComputerUseError, match="text field"):
        make(rec).keys(combo)
    assert rec.events == []


def test_shortcuts_and_navigation_need_no_text_field() -> None:
    rec = Recorder(text_focus=False)
    computer = make(rec)
    computer.keys("ctrl+s")
    computer.keys("tab")
    assert rec.events


@pytest.mark.parametrize("combo", ["enter", "shift+enter", "alt+enter"])
def test_enter_does_not_press_a_default_button_that_commits(combo: str) -> None:
    rec = Recorder(default="Jetzt &bezahlen")
    with pytest.raises(ComputerUseError, match="yourself"):
        make(rec).keys(combo)
    assert rec.events == []


def test_enter_is_refused_when_a_dialogs_default_button_cannot_be_read() -> None:
    rec = Recorder(unreadable_default=True)
    with pytest.raises(ComputerUseError, match="default button"):
        make(rec).keys("enter")
    assert rec.events == []


def typing(default: Any, **kwargs: Any) -> str | None:
    probes = {"window_class": lambda _h: "Notepad", "focus_is_text": lambda: True, **kwargs}
    computer = make(Recorder(), focused_button=lambda: None, default_button=default, **probes)
    return computer.typing_refusal(100, "Editor", 7, in_front=True, press_enter=True)


def test_press_enter_is_checked_against_the_default_button() -> None:
    assert "yourself" in (typing(lambda: "&Senden") or "")
    assert typing(lambda: "&Speichern") is None
    assert typing(lambda: None) is None


def test_press_enter_is_refused_when_the_default_button_cannot_be_read() -> None:
    def unreadable() -> str:
        raise ComputerUseError("this dialog's default button cannot be read")

    assert "default button" in (typing(unreadable) or "")


def test_nothing_is_typed_into_a_dialog_outside_a_text_field() -> None:
    refusal = typing(lambda: "OK", window_class=lambda _h: "#32770", focus_is_text=lambda: False)
    assert "text field" in (refusal or "")


@pytest.mark.parametrize(
    "klass",
    [
        "Edit",
        "RichEdit20W",
        "RichEditD2DPT",
        "TEdit",
        "TMemo",
        "TcxCustomInnerTextEdit",
        "Scintilla",
        "WindowsForms10.EDIT.app.0.1",
        "WindowsForms10.RichEdit20W.app.0.1",
    ],
)
def test_text_fields_are_recognised(klass: str) -> None:
    assert is_text_class(klass)


@pytest.mark.parametrize("klass", ["", "Button", "SysListView32", "ListBox", "TForm", "Static"])
def test_other_controls_are_no_text_fields(klass: str) -> None:
    assert not is_text_class(klass)


def test_a_dialog_without_a_default_button_gets_no_enter() -> None:
    assert enter_target(["&Ja"], dialog=True) == "&Ja"
    assert enter_target([], dialog=False) is None
    with pytest.raises(ComputerUseError, match="default button"):
        enter_target([], dialog=True)


class FakeUser32:
    """One front window (1) with its child controls; reads only."""

    def __init__(self, klass: str, children: dict[int, tuple[str, int, str]]) -> None:
        self.klass = klass
        self.children = children

    def GetForegroundWindow(self) -> int:  # noqa: N802
        return 1

    def GetClassNameW(self, handle: int, buffer: Any, _size: int) -> int:  # noqa: N802
        buffer.value = self.klass if handle == 1 else self.children[handle][0]
        return len(buffer.value)

    def GetWindowTextW(self, handle: int, buffer: Any, _size: int) -> int:  # noqa: N802
        buffer.value = self.children[handle][2]
        return len(buffer.value)

    def GetWindowLongW(self, handle: int, index: int) -> int:  # noqa: N802
        return self.children[handle][1] if handle != 1 and index == -16 else 0

    def GetWindow(self, _handle: int, _which: int) -> int:  # noqa: N802
        return 0

    def IsWindowVisible(self, _handle: int) -> int:  # noqa: N802
        return 1

    def IsWindowEnabled(self, _handle: int) -> int:  # noqa: N802
        return 1

    def EnumChildWindows(self, _parent: int, visit: Any, param: int) -> int:  # noqa: N802
        for handle in self.children:
            visit(handle, param)
        return 1


@pytest.mark.skipif(sys.platform != "win32", reason="Win32 callback types")
def test_the_default_button_is_found_by_its_style(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeUser32("#32770", {2: ("Button", 0, "Abbrechen"), 3: ("Button", 1, "&Senden")})
    monkeypatch.setattr("ctypes.windll", SimpleNamespace(user32=fake))
    assert _default_button() == "&Senden"
    fake.children = {2: ("Button", 0, "Abbrechen")}
    with pytest.raises(ComputerUseError, match="default button"):
        _default_button()


@pytest.mark.parametrize(
    "process",
    [
        "conemu64.exe",
        "cmder.exe",
        "hyper.exe",
        "tabby.exe",
        "putty.exe",
        "kitty.exe",
        "rio.exe",
        "ghostty.exe",
        "mobaxterm.exe",
    ],
)
def test_other_terminal_programs_get_nothing(process: str) -> None:
    PROCESSES[700] = process
    window = (700, "Sitzung", "Fenster")
    rec = Recorder(front=window, under_cursor=window)
    refused(make(rec), rec)


def test_a_window_with_a_shell_beneath_it_is_a_terminal() -> None:
    PROCESSES[700] = "unbekannt.exe"
    window = (700, "Sitzung", "Fenster")
    rec = Recorder(front=window, under_cursor=window)
    computer = make(rec, runs_shell=lambda _pid: True)
    refused(computer, rec)
    assert "terminal" in (computer.typing_refusal(700, "Sitzung") or "")


@pytest.mark.parametrize("process", ["code.exe", "explorer.exe"])
def test_an_editor_or_the_explorer_is_no_terminal_for_its_shells(process: str) -> None:
    PROCESSES[700] = process
    assert make(Recorder(), runs_shell=lambda _pid: True).typing_refusal(700, "a.txt") is None


class Node:
    def __init__(self, name: str, *args: str, children: tuple[Node, ...] = ()) -> None:
        self._name, self._args, self._children = name, [name, *args], children

    def name(self) -> str:
        return self._name

    def cmdline(self) -> list[str]:
        return self._args

    def children(self, recursive: bool = False) -> list[Node]:
        return [n for c in self._children for n in [c, *c.children(recursive=True)]]


@pytest.mark.parametrize(
    ("child", "shell"),
    [
        (Node("pwsh.exe"), True),
        (Node("cmd.exe", "/k", "x.bat"), True),
        (Node("helfer.exe", children=(Node("bash.exe", "--login", "-i"),)), True),
        (Node("cmd.exe", "/d", "/c", "host.bat"), False),
        (Node("powershell.exe", "-NoProfile", "-File", "x.ps1"), False),
        (Node("helfer.exe"), False),
    ],
)
def test_an_interactive_shell_in_the_process_tree_is_found(
    monkeypatch: pytest.MonkeyPatch, child: Node, shell: bool
) -> None:
    monkeypatch.setattr("psutil.Process", lambda _pid: Node("app.exe", children=(child,)))
    assert _runs_shell(700) is shell


def test_a_process_tree_that_cannot_be_read_counts_as_a_shell(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def denied(_pid: int) -> Node:
        raise PermissionError

    monkeypatch.setattr("psutil.Process", denied)
    assert _runs_shell(700) is True


@pytest.mark.skipif(sys.platform != "win32", reason="Win32 callback types")
@pytest.mark.parametrize(
    ("klass", "style"),
    [("WindowsForms10.BUTTON.app.0.141b42a_r6_ad1", 0xB), ("TBitBtn", 0xB), ("Button", 0xB)],
)
def test_a_self_drawn_button_that_commits_stops_enter(
    monkeypatch: pytest.MonkeyPatch, klass: str, style: int
) -> None:
    fake = FakeUser32("TForm", {2: (klass, style, "&Senden")})
    monkeypatch.setattr("ctypes.windll", SimpleNamespace(user32=fake))
    assert _default_button() == "&Senden"
    fake.children = {2: (klass, style, "&Speichern")}
    assert _default_button() is None


@pytest.mark.skipif(sys.platform != "win32", reason="Win32 callback types")
@pytest.mark.parametrize(
    ("klass", "style"),
    [("WindowsForms10.BUTTON.app.0.141b42a_r6_ad1", 0xB), ("TBitBtn", 0), ("Button", 0xB)],
)
def test_a_self_drawn_button_without_a_label_stops_enter(
    monkeypatch: pytest.MonkeyPatch, klass: str, style: int
) -> None:
    tabstop = 0x00010000  # WS_TABSTOP
    fake = FakeUser32("TForm", {2: (klass, style | tabstop, "")})
    monkeypatch.setattr("ctypes.windll", SimpleNamespace(user32=fake))
    with pytest.raises(ComputerUseError, match="default button"):
        _default_button()
    # An icon button that takes no tab focus (a toolbar) does not stop Enter.
    fake.children = {2: (klass, style, "")}
    assert _default_button() is None


def test_a_default_button_without_a_label_counts_as_unreadable() -> None:
    with pytest.raises(ComputerUseError, match="default button"):
        enter_target([""], dialog=False)


def test_the_text_field_refusal_names_the_typing_tool() -> None:
    with pytest.raises(ComputerUseError, match="desktop.type_text"):
        make(Recorder(text_focus=False)).keys("j")
