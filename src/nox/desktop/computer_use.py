"""Mouse and key combinations - the second and last file allowed to synthesise input.

`nox.desktop.keyboard` types letters and nothing else. This module adds what that one refuses: the
pointer (move, click, scroll) and key combinations (Ctrl+S, Alt+Tab). The owner approved this change
of the security model on 2026-10-18, and every line of what follows is a condition of it:

**Off unless switched on.** `desktop.computer_use.enabled` ships `false`, and turning it on is a
security setting: it needs the PIN when one is set.

**One confirmation per session, never per click and never forever.** A session is opened by
`computer.session_start`, which always asks the user (risk high). The confirmation grants the two
action tools for this session only - `session_minutes` and `max_actions_per_session` at most - and
ends with the session. A visible notice is shown while it runs, and every action is audited.

**Stop means stop.** The kill switch ends the session, and so does `stop_hotkey`
(Ctrl+Alt+Shift+K by default), read from the key state before every single event, not only
between actions. The same key, the kill switch and a stop end a `desktop.type_text` under way
(`typing_stopped`), and while one types, mouse and keys wait.

**Never while a game runs.** The rule `keyboard.py` set holds here too, checked in this module and
not left to a caller: refused when a watched game is running anywhere, and when any game is in the
foreground. The check runs first, and again immediately before every event of an action, because a
game can start between two clicks. `game.input.send` stays a hard prohibition no profile lifts, and
the third-party automation libraries and the process-memory calls stay forbidden here as everywhere
(the CI guard in docs/SECURITY.md names them; the CI scan cannot tell a mention from a call, so
they are not written out). The Win32 calls below are Nox's own.

**Not on itself.** Nox may not click into, move onto or send keys to its own windows - its
confirmation dialogs are in them, and a model that can click "Allow" has no permissions left.
Before *every* event - each button down and up, each wheel turn, each key down - the window under
the cursor (`WindowFromPoint(GetCursorPos())`) and the foreground window are checked against
Nox's windows: its processes, its Qt window classes, a title naming Nox (which covers the
dashboard tab in a browser while it is the active tab), and - where the caller asks for it, as a
node does - a terminal window whose process tree runs Nox (`terminal_runs_nox`: a console host,
Windows Terminal or a shell with `nox-node` beneath it; a tree that cannot be read counts as
Nox's). A move whose destination is a Nox window is refused too, and nothing at all is sent while
a Nox confirmation is waiting for an answer.

That check is a race by nature (a window can appear between the check and the event), so it is
not the guard that matters most. **A confirmation cannot be given by synthetic input:** while a
session is open and for a few seconds after Nox's last event, the core refuses an "allow" answer
and every privileged dashboard request (`blocks_confirmation`, wired in `nox.desktop.install`).
The user ends the session with the stop hotkey - a combination this module never sends - and then
answers. `desktop.type_text` shares this lock (`typing_refusal`, `mark_input`): it is refused into
Nox's windows by the same check and while a confirmation waits, and its keystrokes - Enter
included - arm the same quiet period, so typing cannot press a focused "Allow" either.
The combination blocklist (anything with Win, Ctrl+Esc, Alt+Tab, Alt+Esc, Alt+Space,
Ctrl+Alt+Del, Ctrl+Shift+Esc, the stop hotkey, Alt+F4 on Nox) only keeps the obvious ways of
handing control to something else out; it is not the boundary.

**Not into privacy zones or terminals.** Before every event the same two windows are matched
against the user's privacy zones (banking, password manager, mail, chats, ...) and against console
hosts, terminals and shells - typing a command there would sidestep the shell tool's sandbox and
permissions. A window whose program cannot be read is treated as off limits.

**One program per session.** `computer.session_start` names it, the confirmation shows it, and
nothing goes into a window of another one. A store app's window belongs to the Windows frame
host; the app's own process inside it is what counts. Another program coming to the front after the
first action ends the session; before that the action is only refused.

**Steps that cannot be taken back stay with the user.** Shift+Delete and the send shortcut
Ctrl+Enter are never pressed, nor is Alt with a character (a button's shortcut). A character
without Ctrl goes only into a text field, and Enter only where the default button it presses passes
the same check as a click (a dialog whose default button cannot be read gets no Enter). A button
that says send, pay, order or delete is not activated, no text goes into a focused button; and on
a checkout page or in a delete dialog only Escape and navigation keys work. A button's label can
only be read on native Windows controls, so this narrows the risk inside web pages (by their
title) and does not close it.

**The first monitor only.** Points are taken on the primary monitor and nowhere else, a pointer
resting on another monitor is not clicked, and nothing goes to a front window (or is typed into a
window) that lies on another one. After a move the pointer must have arrived; it is moved once more
if not, and then nothing is clicked. Whether an action had a visible effect is judged by
`nox.desktop.effect`, never here.

**Releasing keys respects the game rule too.** Keys that were pressed are released in a `finally`,
but not into a game: if a game came to the foreground or started meanwhile, the key-ups are
skipped and logged, and the session ends (the user's next physical key press clears the state).
The same holds for a mouse button that is down when an action is cut short.
"""

from __future__ import annotations

import ctypes
import re
import sys
import time
from collections.abc import Callable, Iterable, Sequence
from ctypes import wintypes
from dataclasses import dataclass
from typing import Any, Literal, Protocol

from nox.core.globbing import value_matches
from nox.core.logging import get_logger
from nox.desktop.win32 import FRAME_HOST, hosted_pid
from nox.security.privacy import BUILTIN_ZONES, ZoneSpec

log = get_logger(__name__)

__all__ = [
    "BLOCKED_COMBOS",
    "ComputerUse",
    "ComputerUseError",
    "GameRunningError",
    "PointerAction",
    "enter_target",
    "foreground_pid",
    "is_button_class",
    "is_text_class",
    "parse_combo",
    "program_name",
    "stop_hotkey_vks",
    "terminal_runs_nox",
    "zone_among",
]

PointerAction = Literal["move", "click", "double_click", "right_click", "scroll"]

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002
MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_ABSOLUTE = 0x8000
WHEEL_DELTA = 120
_BUTTON_UPS = {MOUSEEVENTF_LEFTDOWN: MOUSEEVENTF_LEFTUP, MOUSEEVENTF_RIGHTDOWN: MOUSEEVENTF_RIGHTUP}
SM_CXSCREEN, SM_CYSCREEN = 0, 1  # the primary monitor; its top left corner is (0, 0)
MONITOR_DEFAULTTONEAREST = 2
MONITORINFOF_PRIMARY = 0x1
#: How far off (pixels) the pointer may be and still count as arrived.
ARRIVAL_PX = 2
ARRIVAL_WAIT_S = 0.02

MODIFIERS: dict[str, int] = {"ctrl": 0x11, "alt": 0x12, "shift": 0x10, "win": 0x5B}
_ALIASES = {
    "control": "ctrl",
    "strg": "ctrl",
    "option": "alt",
    "umschalt": "shift",
    "windows": "win",
    "super": "win",
    "cmd": "win",
    "esc": "escape",
    "del": "delete",
    "entf": "delete",
    "return": "enter",
    "pgup": "pageup",
    "pgdn": "pagedown",
}
KEYS: dict[str, int] = {
    **{chr(c): c - 0x20 for c in range(ord("a"), ord("z") + 1)},
    **{str(d): 0x30 + d for d in range(10)},
    **{f"f{n}": 0x6F + n for n in range(1, 25)},
    "enter": 0x0D,
    "tab": 0x09,
    "escape": 0x1B,
    "space": 0x20,
    "backspace": 0x08,
    "delete": 0x2E,
    "insert": 0x2D,
    "home": 0x24,
    "end": 0x23,
    "pageup": 0x21,
    "pagedown": 0x22,
    "left": 0x25,
    "up": 0x26,
    "right": 0x27,
    "down": 0x28,
}

#: Combinations that hand control to something Nox cannot see, or end the guard itself. Any
#: combination with the Windows key is refused as well (`combo_refusal`): Win+R/S/E/X/L/D/Tab and
#: Win+<number> all launch or switch something.
BLOCKED_COMBOS: frozenset[frozenset[str]] = frozenset(
    {
        frozenset({"win", "r"}),
        frozenset({"win", "x"}),
        frozenset({"ctrl", "alt", "delete"}),
        frozenset({"ctrl", "shift", "escape"}),
        frozenset({"ctrl", "alt", "shift", "k"}),
        frozenset({"ctrl", "escape"}),
        frozenset({"alt", "tab"}),
        frozenset({"alt", "shift", "tab"}),
        frozenset({"ctrl", "alt", "tab"}),
        frozenset({"alt", "escape"}),
        frozenset({"alt", "space"}),
    }
)
#: The shipped stop hotkey, for a caller that passes no reader of the configured one.
DEFAULT_STOP_HOTKEY = "ctrl+alt+shift+k"
_TYPING = "Nox is typing; wait until it is done"
_OTHER_MONITOR = (
    "that is not on the first (primary) monitor; Nox only works there, so nothing was sent"
)
#: Seconds after Nox's last synthetic event during which a confirmation is still refused.
CONFIRMATION_QUIET_S = 3.0
#: Refused when Nox itself is in front: closing it would close the dialogs that guard it.
BLOCKED_ON_NOX: frozenset[frozenset[str]] = frozenset({frozenset({"alt", "f4"})})
MAX_KEYS = 4

#: Window classes of a console and of Windows Terminal, whatever program owns the window.
TERMINAL_CLASSES = frozenset({"consolewindowclass", "cascadia_hosting_window_class"})
#: Titles of a page or window where the next step pays or orders.
_PAY_TITLE = re.compile(
    r"(?i)\b(kasse|checkout|check out|bezahlen|zahlung|payment|place order|"
    r"bestellung abschlie(?:ß|ss)en)\b"
)
#: Titles of a Windows dialog (class `#32770`) that asks before deleting.
_DELETE_TITLE = re.compile(
    r"(?i)\b(löschen|delete|entfernen|remove|papierkorb leeren|recycle bin)\b"
)
#: Button labels whose effect cannot be taken back.
_COMMIT_LABEL = re.compile(
    r"(?i)\b(senden|absenden|send|abschicken|bezahlen|pay|kaufen|buy|bestellen|place order|"
    r"order now|überweisen|transfer|löschen|delete|endgültig|empty recycle bin|"
    r"papierkorb leeren)\b"
)
#: A code file's name may hold a payment word. Excused only in a code editor: elsewhere, and in a
#: browser above all, the title is whatever the content says.
_SOURCE_FILE = re.compile(
    r"(?i)\b[\w-]+\.(?:py|js|jsx|ts|tsx|java|cs|pas|md|json|ya?ml|sql|rb|go|rs)\b"
)
_CODE_EDITORS = frozenset(
    {
        "code.exe",
        "code - insiders.exe",
        "vscodium.exe",
        "cursor.exe",
        "windsurf.exe",
        "zed.exe",
        "devenv.exe",
        "bds.exe",
        "idea64.exe",
        "pycharm64.exe",
        "webstorm64.exe",
        "rider64.exe",
        "clion64.exe",
        "goland64.exe",
        "phpstorm64.exe",
        "rubymine64.exe",
        "rustrover64.exe",
        "datagrip64.exe",
        "studio64.exe",
        "sublime_text.exe",
        "notepad++.exe",
    }
)
#: The CI step of that name, in exactly this form.
_CI_CHECKOUT = "actions/checkout@"
#: Keys that move around or back out, the only ones pressed where a step would commit.
_SAFE_KEYS = frozenset(
    {"escape", "tab", "up", "down", "left", "right", "pageup", "pagedown", "home", "end"}
)


def commit_refusal(title: str, klass: str, label: str = "", *, process: str = "") -> str | None:
    """Why activating something here is left to the user, or None. `process`: the executable
    name of the window's program."""
    if label and _COMMIT_LABEL.search(label.replace("&", "")):
        return "that button cannot be taken back; press it yourself"
    named = title.replace(_CI_CHECKOUT, " ")
    if process.lower() in _CODE_EDITORS:
        named = _SOURCE_FILE.sub(" ", named)
    if _PAY_TITLE.search(named):
        return "this is a payment or checkout step; do it yourself"
    if klass == "#32770" and _DELETE_TITLE.search(title):
        return "this dialog deletes something; answer it yourself"
    return None


class ComputerUseError(Exception):
    """Nothing was sent; the message says why."""


_UNREADABLE = "which window or control that is cannot be read; nothing was sent"
_ON_BUTTON = "a button has the focus; Nox does not type into buttons"
_NOT_TEXT = (
    "the focus is not in a text field, where a character can act as a button's shortcut; "
    "write text into a text field with desktop.type_text"
)
_SHORTCUT = "Alt with a character is a button's shortcut and is not pressed; click it instead"
_NO_DEFAULT = "this dialog's default button cannot be read, so Enter is not pressed"
#: Edit controls besides those named `...Edit` or `...Memo` (Delphi).
_TEXT_CLASSES = frozenset({"edit", "scintilla", "tsynedit"})
#: Button styles (the low four bits) Enter activates: default push, split and command link.
_DEFAULT_STYLES = frozenset({0x1, 0xD, 0xF})
_OWNER_DRAWN = 0xB  # BS_OWNERDRAW: the style no longer says which button is the default
_TABSTOP = 0x00010000  # WS_TABSTOP


def is_button_class(klass: str) -> bool:
    """Whether a window class is a push button: native, Delphi (`TButton`, `TBitBtn` and the
    like) or WinForms."""
    name = klass.lower()
    if name == "button" or name.startswith("windowsforms10.button."):
        return True
    return name.startswith("t") and name.endswith(("button", "btn"))


def is_text_class(klass: str) -> bool:
    """Whether a window class is a text field: native, rich edit, Scintilla, Delphi (`TEdit`,
    `TMemo` and the like) or WinForms."""
    name = klass.lower()
    if name in _TEXT_CLASSES or name.startswith("richedit"):
        return True
    if name.startswith(("windowsforms10.edit.", "windowsforms10.richedit")):
        return True
    return name.startswith("t") and name.endswith(("edit", "memo"))


def enter_target(labels: Sequence[str], *, dialog: bool) -> str | None:
    """The default button(s) Enter would press; None in a window that has none. A dialog without
    a readable one is refused, and so is a default button without a label."""
    if any(not label.strip() for label in labels):
        raise ComputerUseError(_NO_DEFAULT)
    if labels:
        return " / ".join(labels)
    if dialog:
        raise ComputerUseError(_NO_DEFAULT)
    return None


def _window_class(handle: int) -> str:
    """The window class of a handle; "" when it cannot be read."""
    if sys.platform != "win32" or not hasattr(ctypes, "windll"):
        return ""
    buffer = ctypes.create_unicode_buffer(256)
    if not ctypes.windll.user32.GetClassNameW(handle, buffer, 256):
        return ""
    return buffer.value


def _button_text(handle: int) -> str | None:
    """The label of the button `handle` ("" without one); None for any other control or none."""
    if not handle:
        return None
    klass = _window_class(handle)
    if not klass:
        raise ComputerUseError(_UNREADABLE)
    if not is_button_class(klass):
        return None
    if sys.platform != "win32" or not hasattr(ctypes, "windll"):
        raise ComputerUseError(_UNREADABLE)
    buffer = ctypes.create_unicode_buffer(256)
    ctypes.windll.user32.GetWindowTextW(handle, buffer, 256)
    return buffer.value


def _focus() -> tuple[int, int]:
    """(flags, focused control) of the foreground window's thread."""
    if sys.platform != "win32" or not hasattr(ctypes, "windll"):
        raise ComputerUseError(_UNREADABLE)
    user32 = ctypes.windll.user32
    thread = user32.GetWindowThreadProcessId(user32.GetForegroundWindow(), None)
    info = _GuiThreadInfo(cbSize=ctypes.sizeof(_GuiThreadInfo))
    if not user32.GetGUIThreadInfo(thread, ctypes.byref(info)):
        raise ComputerUseError(_UNREADABLE)
    return int(info.flags), int(info.hwndFocus or 0)


def _focused_button() -> str | None:
    """The label of the button that has the keyboard focus; None for any other control."""
    return _button_text(_focus()[1])


def _focus_is_text() -> bool:
    """Whether characters go into a text field now; a menu being open takes them itself."""
    flags, handle = _focus()
    if flags & 0x4 or not handle:  # GUI_INMENUMODE
        return False
    klass = _window_class(handle)
    if not klass:
        raise ComputerUseError(_UNREADABLE)
    return is_text_class(klass)


def _self_drawn(klass: str, style: int) -> bool:
    """Whether a button may be the default without its style saying so."""
    name = klass.lower()
    return style == _OWNER_DRAWN or name == "tbitbtn" or name.startswith("windowsforms10.button.")


def _default_button() -> str | None:
    """The default button(s) of the foreground window, read from the button styles (`enter_target`),
    and every self-drawn button that commits, as any of those may be the default. A self-drawn
    button without a label counts as unreadable if it takes the tab focus (icon buttons of a
    toolbar do not). Nothing is sent to the window."""
    if sys.platform != "win32" or not hasattr(ctypes, "windll"):
        raise ComputerUseError(_UNREADABLE)
    user32 = ctypes.windll.user32
    front = user32.GetForegroundWindow()
    klass = _window_class(front) if front else ""
    if not klass:
        raise ComputerUseError(_UNREADABLE)
    labels: list[str] = []
    unreadable: list[int] = []

    def visit(child: int, _param: int) -> bool:
        if not (user32.IsWindowVisible(child) and user32.IsWindowEnabled(child)):
            return True
        child_class = _window_class(child)
        if not child_class:
            unreadable.append(child)
        elif is_button_class(child_class):
            bits = user32.GetWindowLongW(child, -16)  # GWL_STYLE
            style = bits & 0xF
            buffer = ctypes.create_unicode_buffer(256)
            user32.GetWindowTextW(child, buffer, 256)
            commits = _COMMIT_LABEL.search(buffer.value.replace("&", ""))
            drawn = _self_drawn(child_class, style)
            blind = drawn and bits & _TABSTOP and not buffer.value.replace("&", "").strip()
            if style in _DEFAULT_STYLES or (drawn and commits) or blind:
                labels.append(buffer.value)
        return True

    callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)(visit)
    user32.EnumChildWindows(front, callback, 0)
    if unreadable:
        raise ComputerUseError(_NO_DEFAULT)
    owner = user32.GetWindow(front, 4)  # GW_OWNER; a modal dialog disables its owner
    dialog = (
        klass == "#32770"
        or bool(user32.GetWindowLongW(front, -20) & 0x1)  # WS_EX_DLGMODALFRAME
        or bool(owner and not user32.IsWindowEnabled(owner))
    )
    return enter_target(labels, dialog=dialog)


class GameRunningError(ComputerUseError):
    """A game is running or in front. Nothing is sent anywhere while that is true."""


def program_name(name: str) -> str:
    """The executable name a session is for; raises for anything but one program's name."""
    text = name.strip().lower()
    if not text or any(char in text for char in '\\/:*?"<>|'):
        raise ComputerUseError("name the one program the session is for, such as notepad.exe")
    text = text if text.endswith(".exe") else f"{text}.exe"
    if text == FRAME_HOST:
        raise ComputerUseError("that program frames every store app; name the app itself")
    return text


def parse_combo(combo: str) -> tuple[list[str], str]:
    """`"Ctrl+Shift+S"` -> (["ctrl", "shift"], "s"). Raises `ComputerUseError` for anything else."""
    parts = [_ALIASES.get(p.strip().lower(), p.strip().lower()) for p in combo.split("+")]
    if not parts or any(not p for p in parts) or len(parts) > MAX_KEYS:
        raise ComputerUseError(f"not a key combination: {combo!r}")
    *mods, key = parts
    for mod in mods:
        if mod not in MODIFIERS:
            raise ComputerUseError(f"{mod!r} is not a modifier (ctrl, alt, shift, win)")
    if len(set(mods)) != len(mods):
        raise ComputerUseError(f"a modifier appears twice in {combo!r}")
    if key not in KEYS and key not in MODIFIERS:
        raise ComputerUseError(f"unknown key {key!r}")
    return mods, key


def combo_refusal(mods: Sequence[str], key: str, *, nox_in_front: bool) -> str | None:
    pressed = frozenset([*mods, key])
    # Shift+Delete deletes past the Recycle Bin; Ctrl+Enter sends in mail and chat programs.
    deletes = {"shift", "delete"} <= pressed
    sends = {"ctrl", "enter"} <= pressed
    if pressed in BLOCKED_COMBOS or "win" in pressed or deletes or sends:
        return f"{'+'.join([*mods, key])} is never sent"
    if nox_in_front and pressed in BLOCKED_ON_NOX:
        return "Nox is in front; it does not close itself"
    return None


# ---- the Win32 half ------------------------------------------------------------------------------


class Sender(Protocol):
    """What actually sends. Tests use a recorder; the real one is `Win32Sender`."""

    def screen(self) -> tuple[int, int, int, int]:
        """(left, top, width, height) of the primary monitor, the only one Nox works on."""

    def window_at(self, x: int, y: int) -> tuple[Any, ...]:
        """(process id, title[, window class]) of the top-level window at a point."""

    def foreground(self) -> tuple[Any, ...]:
        """(process id, title[, window class]) of the foreground window."""

    def cursor(self) -> tuple[int, int]:
        """Where the pointer is now (`GetCursorPos`)."""

    def stop_pressed(self) -> bool: ...
    def mouse(self, dx: int, dy: int, flags: int, data: int = 0) -> None: ...
    def key(self, vk: int, *, up: bool) -> None: ...


# ctypes structures are defined on every platform (the types exist everywhere); only the
# sender that uses them refuses to start off Windows.
class _MouseInput(ctypes.Structure):
    _fields_ = (
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
    )


class _KeybdInput(ctypes.Structure):
    _fields_ = (
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
    )


class _Union(ctypes.Union):
    _fields_ = (("mi", _MouseInput), ("ki", _KeybdInput))


class _Input(ctypes.Structure):
    _fields_ = (("type", wintypes.DWORD), ("union", _Union))


class _MonitorInfo(ctypes.Structure):
    _fields_ = (
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
    )


def _on_primary(user32: Any, handle: int) -> bool:
    """Whether a window lies (mostly) on the primary monitor; unreadable counts as elsewhere."""
    user32.MonitorFromWindow.restype = wintypes.HANDLE
    monitor = user32.MonitorFromWindow(handle, MONITOR_DEFAULTTONEAREST)
    if not monitor:
        return False
    info = _MonitorInfo(cbSize=ctypes.sizeof(_MonitorInfo))
    if not user32.GetMonitorInfoW(wintypes.HANDLE(monitor), ctypes.byref(info)):
        return False
    return bool(info.dwFlags & MONITORINFOF_PRIMARY)


def _window_on_primary(handle: int) -> bool:
    """`_on_primary` for a window typed into. A handle that is no window has no monitor; bringing
    it to the front fails on its own."""
    if sys.platform != "win32" or not hasattr(ctypes, "windll"):
        return True
    user32 = ctypes.windll.user32
    return not user32.IsWindow(handle) or _on_primary(user32, handle)


class _GuiThreadInfo(ctypes.Structure):
    _fields_ = (
        ("cbSize", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("hwndActive", wintypes.HWND),
        ("hwndFocus", wintypes.HWND),
        ("hwndCapture", wintypes.HWND),
        ("hwndMenuOwner", wintypes.HWND),
        ("hwndMoveSize", wintypes.HWND),
        ("hwndCaret", wintypes.HWND),
        ("rcCaret", wintypes.RECT),
    )


def _keys_down(user32: Any, vks: Sequence[int]) -> bool:
    state = user32.GetAsyncKeyState
    return bool(vks) and all(int(state(vk)) & 0x8000 for vk in vks)


def hotkey_down(hotkey: str) -> bool:
    """Whether the keys of `hotkey` are held down now. Raises where that cannot be read."""
    if sys.platform != "win32" or not hasattr(ctypes, "windll"):
        raise ComputerUseError("the stop hotkey cannot be read here")
    return _keys_down(ctypes.windll.user32, stop_hotkey_vks(hotkey))


def _framed(pid: int) -> bool:
    try:
        return _process_name(pid).lower() == FRAME_HOST
    except Exception:  # noqa: BLE001 - unreadable: the zone check refuses it anyway
        return False


def _hosted(handle: int, pid: int) -> int:
    if sys.platform != "win32" or not hasattr(ctypes, "windll"):
        return pid
    return hosted_pid(ctypes.windll.user32, handle, pid)


class Win32Sender:
    """`SendInput` for one event at a time, plus the reads the guards need."""

    _user32: Any
    _stop_vks: tuple[int, ...]

    def __init__(self, stop_vks: Sequence[int]) -> None:
        if sys.platform != "win32" or not hasattr(ctypes, "windll"):
            raise ComputerUseError("computer use is only available on Windows")
        self._user32 = ctypes.windll.user32  # type: ignore[attr-defined,unused-ignore]
        self._stop_vks = tuple(stop_vks)

    def screen(self) -> tuple[int, int, int, int]:
        metric = self._user32.GetSystemMetrics
        return (0, 0, int(metric(SM_CXSCREEN)), int(metric(SM_CYSCREEN)))

    def front_on_primary(self) -> bool:
        return _on_primary(self._user32, int(self._user32.GetForegroundWindow()))

    def _describe(self, handle: int) -> tuple[int, str, str]:
        if not handle:
            return 0, "", ""
        root = int(self._user32.GetAncestor(handle, 2)) or handle  # GA_ROOT
        pid = wintypes.DWORD()
        self._user32.GetWindowThreadProcessId(root, ctypes.byref(pid))
        buffer = ctypes.create_unicode_buffer(512)
        self._user32.GetWindowTextW(root, buffer, 512)
        owner = int(pid.value)
        if _framed(owner):
            owner = hosted_pid(self._user32, root, owner)
        return owner, buffer.value, _window_class(root)

    def window_at(self, x: int, y: int) -> tuple[int, str, str]:
        return self._describe(int(self._user32.WindowFromPoint(wintypes.POINT(x, y))))

    def foreground(self) -> tuple[int, str, str]:
        return self._describe(int(self._user32.GetForegroundWindow()))

    def button_at(self, x: int, y: int) -> str:
        """The label of the button at a point; "" for anything else."""
        handle = int(self._user32.WindowFromPoint(wintypes.POINT(x, y)) or 0)
        return _button_text(handle) or ""

    def focused_button(self) -> str | None:
        return _focused_button()

    def focus_is_text(self) -> bool:
        return _focus_is_text()

    def default_button(self) -> str | None:
        return _default_button()

    def cursor(self) -> tuple[int, int]:
        point = wintypes.POINT()
        self._user32.GetCursorPos(ctypes.byref(point))
        return int(point.x), int(point.y)

    def stop_pressed(self) -> bool:
        return _keys_down(self._user32, self._stop_vks)

    def _send(self, event: Any) -> None:
        sent = int(self._user32.SendInput(1, ctypes.byref(event), ctypes.sizeof(_Input)))
        if sent != 1:
            raise ComputerUseError("Windows did not accept the input event")

    def mouse(self, dx: int, dy: int, flags: int, data: int = 0) -> None:
        mi = _MouseInput(dx=dx, dy=dy, mouseData=data & 0xFFFFFFFF, dwFlags=flags, time=0)
        self._send(_Input(type=INPUT_MOUSE, union=_Union(mi=mi)))

    def key(self, vk: int, *, up: bool) -> None:
        ki = _KeybdInput(wVk=vk, wScan=0, dwFlags=KEYEVENTF_KEYUP if up else 0, time=0)
        self._send(_Input(type=INPUT_KEYBOARD, union=_Union(ki=ki)))


#: The process id of the imaginary window the dry run acts on; no real process has it.
DRY_RUN_PID = 0x7FFFFFF0


class DryRunSender:
    """Sends nothing: for the benchmark world (`NOX_COMPUTER_USE_DRY_RUN`). It can only make this
    module do less - every guard runs exactly as with the real sender."""

    def __init__(self) -> None:
        self.events: list[tuple[str, int, int, int]] = []
        self._position = (0, 0)

    def screen(self) -> tuple[int, int, int, int]:
        return (0, 0, 1920, 1080)

    def window_at(self, x: int, y: int) -> tuple[int, str, str]:
        return (DRY_RUN_PID, "Dry run", "DryRunWindow")

    def foreground(self) -> tuple[int, str, str]:
        return (DRY_RUN_PID, "Dry run", "DryRunWindow")

    def cursor(self) -> tuple[int, int]:
        return self._position

    def stop_pressed(self) -> bool:
        return False

    def mouse(self, dx: int, dy: int, flags: int, data: int = 0) -> None:
        self.events.append(("mouse", dx, dy, flags))
        if flags & MOUSEEVENTF_MOVE:
            _, _, width, height = self.screen()
            self._position = (round(dx * (width - 1) / 65535), round(dy * (height - 1) / 65535))

    def key(self, vk: int, *, up: bool) -> None:
        self.events.append(("key", vk, int(up), 0))


# ---- the guarded controller ----------------------------------------------------------------------


@dataclass
class Session:
    started: float
    until: float
    actions_left: int
    #: The only program whose windows get events (`program_name`).
    program: str
    #: Whether an event has gone out: from then on a window switch ends the session.
    acted: bool = False


Audit = Callable[[str, str, str], None]
Notice = Callable[[bool, str], None]


class ComputerUse:
    """Sessions and actions; every guard named in the module docstring lives here."""

    def __init__(
        self,
        *,
        enabled: Callable[[], bool],
        game_running: Callable[[], bool],
        game_in_foreground: Callable[[], bool],
        nox_pids: Callable[[], set[int]],
        sender: Callable[[], Sender],
        audit: Audit,
        notice: Notice = lambda _active, _reason: None,
        clock: Callable[[], float] = time.monotonic,
        nox_process: Callable[[int], bool] | None = None,
        confirmation_pending: Callable[[], bool] = lambda: False,
        terminal_nox: Callable[[int], bool] | None = None,
        lock_cause: Callable[[], str] = lambda: "",
        zone_of: Callable[[str, str], str | None] | None = None,
        process_name: Callable[[int], str] | None = None,
        window_class: Callable[[int], str] | None = None,
        focused_button: Callable[[], str | None] | None = None,
        focus_is_text: Callable[[], bool] | None = None,
        default_button: Callable[[], str | None] | None = None,
        runs_shell: Callable[[int], bool] | None = None,
        stop_pressed: Callable[[], bool] | None = None,
        stopped: Callable[[], bool] = lambda: False,
        on_primary: Callable[[int], bool] | None = None,
    ) -> None:
        self._enabled = enabled
        self._game_running = game_running
        self._game_in_foreground = game_in_foreground
        #: Why the game guard holds (plain words, empty when it does not or cannot say); only
        #: added to a refusal so the user learns the reason - never part of the decision.
        self._lock_cause = lock_cause
        self._nox_pids = nox_pids
        self._make_sender = sender
        self._sender: Sender | None = None
        self._audit = audit
        self._notice = notice
        self._clock = clock
        self._session: Session | None = None
        #: Whether a process id is one of Nox's (core, workers, shell) - by process, not title.
        self._nox_process = nox_process or (lambda pid: pid in self._nox_pids())
        self._confirmation_pending = confirmation_pending
        #: Whether the window's process is a terminal with Nox running in it (a node's own
        #: commands); None: not checked (the core's own terminals are not its windows).
        self._terminal_nox = terminal_nox
        #: The privacy zone of a window (title, process name); the shipped zones without one.
        self._zone_of = zone_of or _builtin_zone
        self._process_name = process_name or _process_name
        self._window_class = window_class or _window_class
        self._focused_button = focused_button or _focused_button
        self._focus_is_text = focus_is_text or _focus_is_text
        self._default_button = default_button or _default_button
        #: Whether an interactive shell runs beneath a window's process.
        self._runs_shell = runs_shell or _runs_shell
        #: The stop hotkey and the kill switch as typing reads them (it has no sender).
        self._stop_pressed = stop_pressed or (lambda: hotkey_down(DEFAULT_STOP_HOTKEY))
        self._stopped = stopped
        #: Whether a window typed into lies on the primary monitor.
        self._on_primary = on_primary or _window_on_primary
        self._typing = False
        self._halted = False
        self._last_event: float | None = None

    # -- sessions ------------------------------------------------------------------------------

    @property
    def active(self) -> bool:
        session = self._session
        return session is not None and self._clock() < session.until and session.actions_left > 0

    def seconds_left(self) -> float:
        """How long the open session still runs; 0 without one."""
        if self._session is None:
            return 0.0
        return max(0.0, self._session.until - self._clock())

    def start_session(self, *, minutes: int, max_actions: int, program: str) -> Session:
        game_running = self._game_running()
        if game_running:
            raise GameRunningError(
                "a game is running; Nox does not use the computer while it does" + self._because()
            )
        if not self._enabled():
            raise ComputerUseError(
                "computer use is switched off; it can be turned on in the settings (with the PIN)"
            )
        program = program_name(program)
        now = self._clock()
        self._session = Session(
            started=now, until=now + minutes * 60.0, actions_left=max_actions, program=program
        )
        self._audit("session.start", program, "ok")
        self._notice(True, f"for {minutes} minutes")
        log.warning("desktop.computer_use_started", minutes=minutes, max_actions=max_actions)
        return self._session

    def end_session(self, reason: str) -> bool:
        if self._session is None:
            return False
        self._session = None
        self._audit("session.end", reason, "ok")
        self._notice(False, reason)
        log.warning("desktop.computer_use_ended", reason=reason)
        return True

    @property
    def session(self) -> Session | None:
        return self._session

    def interrupted(self, session: Session) -> str | None:
        """Why the looking after a step of `session` stops now, or None: a stop, the end of the
        session, the kill switch or the hotkey. A used-up action budget does not count - the last
        step is checked like any other."""
        if self._session is not session:
            return "stopped: the session has ended"
        try:
            if self._clock() >= session.until:
                self.end_session("session over")
                return "the session's time is up"
            if self._stopped():
                return "stopped"
            if self._sender is None:
                self._sender = self._make_sender()
            if self._sender.stop_pressed():
                self.end_session("stop hotkey")
                return "stopped by the user's hotkey"
        except Exception:  # noqa: BLE001 - whether to stop cannot be read: stop
            return "whether to stop cannot be read"
        return None

    # -- guards --------------------------------------------------------------------------------

    def _guard(self) -> Sender:
        """Run before every single event. The game check comes first and depends on nothing."""
        game_running = self._game_running()
        if game_running:
            self.end_session("a game started")
            raise GameRunningError(
                "a game is running; Nox does not send input anywhere" + self._because()
            )
        if self._game_in_foreground():
            raise GameRunningError(self._locked("a game is in the foreground; nothing was sent"))
        if not self._enabled():
            self.end_session("switched off")
            raise ComputerUseError("computer use is switched off")
        if not self.active:
            self.end_session("session over")
            raise ComputerUseError(
                "no computer-use session is open; start one with computer.session_start"
            )
        if self._sender is None:
            self._sender = self._make_sender()
        if self._sender.stop_pressed():
            self.end_session("stop hotkey")
            raise ComputerUseError("stopped by the user's hotkey")
        if self._typing:
            raise ComputerUseError(_TYPING)
        return self._sender

    def _because(self) -> str:
        """` (<cause>)` for a refusal message, or nothing when the guard names no cause."""
        cause = self._lock_cause().strip()
        return f" ({cause})" if cause else ""

    def _locked(self, default: str) -> str:
        """The refusal for a locked machine: the guard's own cause when it names one (a full-screen
        film is not "a game in the foreground"), else `default`."""
        cause = self._lock_cause().strip()
        return f"{cause}, so Nox does not type or click" if cause else default

    def blocks_confirmation(self) -> bool:
        """True while a session is open and for `CONFIRMATION_QUIET_S` after Nox's last event:
        the core then refuses an "allow" answer and privileged dashboard requests, so no click
        Nox synthesised can count as the user's decision."""
        if self.active or self._typing:
            return True
        last = self._last_event
        return last is not None and self._clock() - last < CONFIRMATION_QUIET_S

    def typing_refusal(
        self,
        pid: int,
        title: str,
        handle: int | None = None,
        *,
        in_front: bool = False,
        press_enter: bool = False,
    ) -> str | None:
        """`desktop.type_text`'s half of the lock (`nox.desktop.tools.InputGuard`): typing is
        refused into Nox's windows by the same check as a click, while a confirmation waits, and -
        like a click - never while a game runs or is in front. `handle` is the window to type
        into; `in_front` says it now is the foreground window, so the focused control is where
        the text goes - a button gets none of it, nor does a dialog outside its text fields.
        `press_enter`: the typing contains an Enter, so the default button is checked too."""
        if self._game_running() or self._game_in_foreground():
            return self._locked("a game is running or in front; Nox does not send input anywhere")
        if self._confirmation_pending():
            return (
                "a Nox confirmation is waiting for your answer; nothing is typed until it is given"
            )
        window: tuple[Any, ...] = (pid, title)
        default: str | None = None
        stray = False
        try:
            if handle is not None:
                if not self._on_primary(handle):
                    return _OTHER_MONITOR
                if self._program(pid) == FRAME_HOST:
                    pid = _hosted(handle, pid)
                    if in_front and self._program(pid) == FRAME_HOST:
                        return "cannot tell which app is inside this window; nothing is typed"
                window = (pid, title, self._window_class(handle))
            if self._is_nox(window):
                return "that is a Nox window; Nox does not type into itself"
            # Typing may end in Enter, so a payment step is refused here as a whole.
            on_button = in_front and self._focused_button() is not None
            # In a dialog a character outside a text field is a button's shortcut.
            if in_front and not on_button and window[2:] == ("#32770",):
                stray = not self._focus_is_text()
            if in_front and press_enter:
                default = self._default_button()
        except ComputerUseError as exc:
            return str(exc)
        except Exception:  # noqa: BLE001 - what is there cannot be read: nothing is typed
            return _UNREADABLE
        klass = str(window[2]) if len(window) > 2 else ""
        refusal = self._off_limits(window) or commit_refusal(
            title, klass, default or "", process=self._program(pid)
        )
        if refusal is None and on_button:
            return _ON_BUTTON
        if refusal is None and stray:
            return _NOT_TEXT
        return refusal

    def mark_input(self) -> None:
        """Typed input counts as Nox's last event: `blocks_confirmation` holds after it too."""
        self._last_event = self._clock()

    def start_typing(self) -> str | None:
        """Claim the keyboard for one text: why not, or None."""
        if self._typing:
            return "Nox is already typing; wait until it is done"
        self._typing = True
        self._halted = False
        return None

    def typing_stopped(self) -> str | None:
        """Why a text under way stops now, or None: a stop, the kill switch or the hotkey."""
        try:
            if self._halted or self._stopped():
                return "stopped"
            if self._stop_pressed():
                self.end_session("stop hotkey")
                return "stopped by the user's hotkey"
        except Exception:  # noqa: BLE001 - whether to stop cannot be read: stop
            return "the stop hotkey cannot be read"
        return None

    def finish_typing(self) -> None:
        self._typing = False

    def halt(self) -> None:
        """A stop: whatever is being typed ends before its next block."""
        self._halted = True

    def _is_nox(self, window: tuple[Any, ...]) -> bool:
        pid, title = int(window[0]), str(window[1])
        klass = str(window[2]) if len(window) > 2 else ""
        if pid and (pid in self._nox_pids() or self._nox_process(pid)):
            return True
        if pid and self._terminal_nox is not None:
            try:
                if self._terminal_nox(pid):
                    return True
            except Exception:  # noqa: BLE001 - cannot tell: Nox's (fail closed)
                return True
        if "nox" in title.lower():
            return True  # Nox's dialogs, and the dashboard while it is the browser's active tab
        # A Qt window whose process could not be read is treated as Nox's shell.
        return klass.startswith("Qt") and not pid

    def _off_limits(self, window: tuple[Any, ...]) -> str | None:
        """Why nothing is sent to this window: a privacy zone or a terminal."""
        pid, title = int(window[0]), str(window[1])
        klass = str(window[2]) if len(window) > 2 else ""
        if len(window) > 2 and not klass:
            return _UNREADABLE
        unknown = "which program that window belongs to cannot be read; nothing was sent"
        try:
            if pid == DRY_RUN_PID and isinstance(self._sender, DryRunSender):
                process = "dry-run"
            else:
                process = self._process_name(pid).lower() if pid else ""
        except Exception:  # noqa: BLE001 - what it is cannot be read: off limits (fail closed)
            return unknown
        if not process:
            return unknown  # no window, or its program has ended
        zone = self._zone_of(title, process)
        if zone is not None:
            return f"that window is in your privacy zone {zone!r}; nothing was sent"
        terminal = "that is a terminal; commands run through the shell tool, not by typing"
        if klass.lower() in TERMINAL_CLASSES or process in TERMINALS:
            return terminal
        # Editors and the Explorer have shells beneath them without being one; a terminal
        # inside an editor is a known gap (docs/SECURITY.md).
        if process == "dry-run" or process in _CODE_EDITORS or process == "explorer.exe":
            return None
        try:
            return terminal if self._runs_shell(pid) else None
        except Exception:  # noqa: BLE001 - cannot tell: off limits (fail closed)
            return unknown

    def _refuse_off_limits(self, window: tuple[Any, ...]) -> None:
        refusal = self._off_limits(window)
        if refusal is not None:
            raise ComputerUseError(refusal)

    def _program(self, pid: int) -> str:
        """The window's executable name; "" when unknown, which excuses nothing."""
        try:
            return self._process_name(pid).lower() if pid else ""
        except Exception:  # noqa: BLE001 - unknown gets no exception
            return ""

    def _refuse_commit(self, window: tuple[Any, ...], label: str) -> None:
        klass = str(window[2]) if len(window) > 2 else ""
        process = self._program(int(window[0]))
        refusal = commit_refusal(str(window[1]), klass, label, process=process)
        if refusal is not None:
            raise ComputerUseError(refusal)

    def _in_program(self, window: tuple[Any, ...]) -> bool:
        """Whether a window is the session's program; one that cannot be told is not."""
        pid = int(window[0])
        if pid == DRY_RUN_PID and isinstance(self._sender, DryRunSender):
            return True
        return self._session is not None and self._program(pid) == self._session.program

    def _follow(self, front: tuple[Any, ...]) -> None:
        """Another program in front after the first action ends the session."""
        session = self._session
        if session is not None and session.acted and not self._in_program(front):
            self.end_session("another program came to the front")
            raise ComputerUseError(
                f"another program came to the front of {session.program}; the session has ended"
            )

    def _refuse_unbound(self, window: tuple[Any, ...]) -> None:
        if not self._in_program(window):
            program = self._session.program if self._session is not None else ""
            raise ComputerUseError(
                f"this session is for {program}; nothing goes into another program's window"
            )

    def _event_guard(self, *, pointer: bool) -> Sender:
        """Everything that must hold right before one single input event."""
        sender = self._guard()
        front = sender.foreground()
        self._follow(front)
        if self._confirmation_pending():
            raise ComputerUseError(
                "a Nox confirmation is waiting for your answer; nothing is sent until it is given"
            )
        if self._is_nox(front):
            raise ComputerUseError("a Nox window is in front; Nox does not click itself")
        self._refuse_off_limits(front)
        self._refuse_unbound(front)
        on_primary = getattr(sender, "front_on_primary", None)
        if on_primary is not None and not on_primary():
            raise ComputerUseError(_OTHER_MONITOR)
        if pointer:
            point = sender.cursor()
            if not _within(point, sender.screen()):
                raise ComputerUseError(_OTHER_MONITOR)
            under = sender.window_at(*point)
            if self._is_nox(under):
                raise ComputerUseError("the pointer is on a Nox window; Nox does not click itself")
            self._refuse_off_limits(under)
            self._refuse_unbound(under)
        self._last_event = self._clock()
        assert self._session is not None
        self._session.acted = True
        return sender

    def _spend(self) -> None:
        assert self._session is not None
        self._session.actions_left -= 1

    # -- actions -------------------------------------------------------------------------------

    def position(self) -> tuple[int, int] | None:
        """Where the pointer is, inside a session."""
        if not self.active:
            return None
        if self._sender is None:
            self._sender = self._make_sender()
        return self._sender.cursor()

    def aim(self, x: int, y: int) -> None:
        """Move the pointer there, with every guard of a click; nothing is pressed or counted."""
        sender = self._guard()
        self._follow(sender.foreground())
        screen = sender.screen()
        left, top, width, height = screen
        if not _within((x, y), screen):
            raise ComputerUseError(
                f"({x}, {y}) is outside the screen of the first (primary) monitor"
            )
        if self._is_nox(sender.window_at(x, y)):
            # Not even a move: a pointer resting on a Nox dialog is one click from "Allow".
            raise ComputerUseError("that point is on a Nox window; Nox does not click itself")
        self._refuse_off_limits(sender.window_at(x, y))
        self._refuse_unbound(sender.window_at(x, y))
        ax = round((x - left) * 65535 / max(1, width - 1))
        ay = round((y - top) * 65535 / max(1, height - 1))
        self._move_to(ax, ay, (x, y))

    def pointer(
        self, action: PointerAction, x: int | None = None, y: int | None = None, amount: int = 0
    ) -> str:
        if x is not None and y is not None:
            self.aim(x, y)
        else:
            self._follow(self._guard().foreground())
        steps: list[tuple[int, int]] = {
            "move": [],
            "click": [(MOUSEEVENTF_LEFTDOWN, 0), (MOUSEEVENTF_LEFTUP, 0)],
            "double_click": [(MOUSEEVENTF_LEFTDOWN, 0), (MOUSEEVENTF_LEFTUP, 0)] * 2,
            "right_click": [(MOUSEEVENTF_RIGHTDOWN, 0), (MOUSEEVENTF_RIGHTUP, 0)],
            "scroll": [(MOUSEEVENTF_WHEEL, max(-10, min(10, amount)) * WHEEL_DELTA)],
        }[action]
        held = 0  # the button-up that is still owed
        try:
            for flags, data in steps:
                # Before every down, up and wheel event: game, stop key, Nox under the cursor, Nox
                # in front, a confirmation waiting, a privacy zone or a terminal.
                guarded = self._event_guard(pointer=True)
                if flags == MOUSEEVENTF_LEFTDOWN:
                    point = guarded.cursor()
                    button = getattr(guarded, "button_at", None)
                    label = button(*point) if button is not None else ""
                    self._refuse_commit(guarded.window_at(*point), label)
                guarded.mouse(0, 0, flags, data)
                held = _BUTTON_UPS.get(flags, 0)
        finally:
            self._release_button(held)
        self._spend()
        target = "" if x is None else f"{x},{y}"
        self._audit(f"pointer.{action}", target, "ok")
        return action

    def _move_to(self, ax: int, ay: int, point: tuple[int, int]) -> None:
        """Move and see that the pointer got there; one more try, then nothing is clicked."""
        for _attempt in range(2):
            sender = self._event_guard(pointer=False)
            sender.mouse(ax, ay, MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE)
            if _arrived(sender, point):
                return
            time.sleep(ARRIVAL_WAIT_S)
            if _arrived(sender, point):
                return
        raise ComputerUseError(f"the pointer did not get to {point}; nothing was clicked")

    def keys(self, combo: str) -> str:
        mods, key = parse_combo(combo)
        sender = self._guard()
        front = sender.foreground()
        self._follow(front)
        nox_in_front = self._is_nox(front)
        refusal = combo_refusal(mods, key, nox_in_front=nox_in_front)
        if refusal is not None:
            self._audit("keys", "+".join([*mods, key]), "refused")
            raise ComputerUseError(refusal)
        if nox_in_front:
            raise ComputerUseError("a Nox window is in front; Nox does not send keys to itself")
        if len(key) == 1 and "alt" in mods and "ctrl" not in mods:
            raise ComputerUseError(_SHORTCUT)
        if key not in _SAFE_KEYS:
            focused = getattr(sender, "focused_button", None)
            # A character without Ctrl (or with AltGr, which is Ctrl+Alt) is typing; outside a
            # text field it can be a button's mnemonic.
            types = len(key) == 1 and (set(mods) <= {"shift"} or {"ctrl", "alt"} <= set(mods))
            reads = types or key in ("enter", "space")
            label = focused() if focused is not None and reads else None
            if types and label is not None:
                raise ComputerUseError(_ON_BUTTON)
            text_field = getattr(sender, "focus_is_text", None)
            if types and text_field is not None and not text_field():
                raise ComputerUseError(_NOT_TEXT)
            self._refuse_commit(sender.foreground(), label or "")
            default = getattr(sender, "default_button", None)
            if key == "enter" and default is not None:
                self._refuse_commit(sender.foreground(), default() or "")
        vks = [MODIFIERS[m] for m in mods] + [MODIFIERS.get(key) or KEYS[key]]
        pressed: list[int] = []
        try:
            for vk in vks:
                self._event_guard(pointer=False).key(vk, up=False)
                pressed.append(vk)
        finally:
            self._release(pressed)
        self._spend()
        name = "+".join([*mods, key])
        self._audit("keys", name, "ok")
        return name

    def _release_button(self, up: int) -> None:
        """Let a button go that is still down, so it does not stay held - never into a game."""
        if not up or self._sender is None:
            return
        game_running = self._game_running() or self._game_in_foreground()
        if game_running:
            log.warning("desktop.computer_use_button_up_skipped")
            self.end_session("a game came to the foreground")
            return
        self._last_event = self._clock()
        self._sender.mouse(0, 0, up)

    def _release(self, pressed: list[int]) -> None:
        """Release what was pressed - but never into a game (the rule holds for key-ups too)."""
        if not pressed or self._sender is None:
            return
        game_running = self._game_running() or self._game_in_foreground()
        if game_running:
            log.warning("desktop.computer_use_keyups_skipped", keys=len(pressed))
            self.end_session("a game came to the foreground")
            return
        for vk in reversed(pressed):
            self._sender.key(vk, up=True)


def _within(point: tuple[int, int], screen: tuple[int, int, int, int]) -> bool:
    x, y = point
    left, top, width, height = screen
    return left <= x < left + width and top <= y < top + height


def _arrived(sender: Sender, point: tuple[int, int]) -> bool:
    x, y = sender.cursor()
    return abs(x - point[0]) <= ARRIVAL_PX and abs(y - point[1]) <= ARRIVAL_PX


#: Console hosts, terminal emulators and shells: a window of one of these is Nox's when Nox runs
#: beneath it (`terminal_runs_nox`).
TERMINAL_HOSTS: frozenset[str] = frozenset(
    {
        "conhost.exe",
        "openconsole.exe",
        "windowsterminal.exe",
        "wt.exe",
        "cmd.exe",
        "powershell.exe",
        "pwsh.exe",
        "powershell_ise.exe",
        "mintty.exe",
        "alacritty.exe",
        "wezterm-gui.exe",
        "bash.exe",
        "wsl.exe",
    }
)


#: Further terminal programs: nothing is sent into their windows.
OTHER_TERMINALS: frozenset[str] = frozenset(
    {
        "conemu.exe",
        "conemu64.exe",
        "conemuc.exe",
        "conemuc64.exe",
        "cmder.exe",
        "hyper.exe",
        "tabby.exe",
        "terminus.exe",
        "putty.exe",
        "kitty.exe",
        "kitty_portable.exe",
        "rio.exe",
        "ghostty.exe",
        "wezterm.exe",
        "warp.exe",
        "waveterm.exe",
        "wave.exe",
        "fluentterminal.app.exe",
        "mobaxterm.exe",
        "securecrt.exe",
        "xshell.exe",
        "termius.exe",
        "git-bash.exe",
    }
)
TERMINALS: frozenset[str] = TERMINAL_HOSTS | OTHER_TERMINALS
_SHELLS: frozenset[str] = frozenset(
    {
        "cmd.exe",
        "powershell.exe",
        "pwsh.exe",
        "bash.exe",
        "sh.exe",
        "zsh.exe",
        "fish.exe",
        "nu.exe",
        "wsl.exe",
    }
)
#: Arguments of a shell that runs one command and ends (helpers programs start on their own).
_ONE_SHOT = frozenset({"/c", "-c", "-command", "-encodedcommand", "-file", "-lc"})


def _interactive_shell(process: Any) -> bool:
    if str(process.name()).lower() not in _SHELLS:
        return False
    arguments = {str(part).lower() for part in process.cmdline()[1:]}
    return "-noexit" in arguments or not arguments & _ONE_SHOT


def _runs_shell(pid: int) -> bool:
    """Whether an interactive shell runs beneath `pid`. A tree that cannot be read counts as one."""
    if not pid:
        return False
    import psutil  # noqa: PLC0415

    try:
        for child in psutil.Process(pid).children(recursive=True):
            try:
                if _interactive_shell(child):
                    return True
            except psutil.NoSuchProcess:
                continue
    except psutil.NoSuchProcess:
        return False
    except Exception:  # noqa: BLE001 - cannot tell: a shell (fail closed)
        return True
    return False


def _runs_nox(process: Any, is_nox: Callable[[int], bool]) -> bool:
    """Whether one process is Nox: by `is_nox`, by its name, or by its command line."""
    if is_nox(int(process.pid)):
        return True
    name = str(process.name()).lower()
    if name.startswith("nox"):
        return True
    # `nox ...`, `nox-node.cmd`, and the installed node's launcher (`start_node.pyw --cli node`).
    return any(
        "nox" in str(part).lower() or "start_node" in str(part).lower()
        for part in process.cmdline()
    )


def terminal_runs_nox(pid: int, *, is_nox: Callable[[int], bool]) -> bool:
    """Whether `pid` is a terminal window's process (`TERMINALS`) with Nox running in it -
    `nox-node allow` typed into PowerShell, say. Fail closed: a terminal whose process tree cannot
    be read counts as running Nox. A console host's shell is its parent, so that tree is read too.
    Any other process is no terminal (False)."""
    if not pid:
        return False
    import psutil  # noqa: PLC0415

    try:
        process = psutil.Process(pid)
        name = process.name().lower()
    except psutil.NoSuchProcess:
        return False  # the window is gone
    except Exception:  # noqa: BLE001 - what it is cannot be read: Nox's (fail closed)
        return True
    if name not in TERMINALS:
        return False
    try:
        roots = [process]
        if name in ("conhost.exe", "openconsole.exe"):
            parent = process.parent()
            if parent is not None:
                roots.append(parent)
        for root in roots:
            if _runs_nox(root, is_nox):
                return True
            for child in root.children(recursive=True):
                try:
                    if _runs_nox(child, is_nox):
                        return True
                except psutil.NoSuchProcess:
                    continue
    except psutil.NoSuchProcess:
        return False
    except Exception:  # noqa: BLE001 - a tree that cannot be read: Nox's (fail closed)
        return True
    return False


def zone_among(zones: Iterable[ZoneSpec], title: str, process: str) -> str | None:
    """The first of `zones` a window belongs to, by its title or program name."""
    for zone in zones:
        if (title and any(value_matches(title, p) for p in zone.window_titles)) or (
            process and any(value_matches(process, p) for p in zone.processes)
        ):
            return zone.id
    return None


def _builtin_zone(title: str, process: str) -> str | None:
    """The zone of a window by the shipped patterns, for a caller without a privacy service."""
    return zone_among(BUILTIN_ZONES.values(), title, process)


def _process_name(pid: int) -> str:
    """The executable name of a process; "" when it is gone, raises when it cannot be read."""
    import psutil  # noqa: PLC0415

    try:
        return str(psutil.Process(pid).name())
    except psutil.NoSuchProcess:
        return ""


def foreground_pid() -> int:
    """Process id of the foreground window (0 off Windows or when there is none)."""
    if sys.platform != "win32" or not hasattr(ctypes, "windll"):
        return 0
    user32 = ctypes.windll.user32
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(user32.GetForegroundWindow(), ctypes.byref(pid))
    return int(pid.value)


def stop_hotkey_vks(hotkey: str) -> list[int]:
    """Virtual-key codes of the stop hotkey, for `Win32Sender`."""
    mods, key = parse_combo(hotkey)
    return [MODIFIERS[m] for m in mods] + [MODIFIERS.get(key) or KEYS[key]]
