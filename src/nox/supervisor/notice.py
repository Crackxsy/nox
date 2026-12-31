"""What the supervisor says when Nox cannot say it itself (BEF-kern-K034, K035).

A core that is given up with no window to show it, or a window (and with it the tray icon) that
ended too often, leaves only a log nobody reads. `native_notice` puts up the operating system's own
box - on Linux a desktop notification where there is a desktop, else nothing but the log.

It blocks until the box is closed, so the supervisor calls it from a thread of its own: no restart,
no stop and no exit ever waits for it.
"""

from __future__ import annotations

import os
import shutil
import subprocess  # noqa: S404 - one fixed argv
import sys
from typing import Literal

__all__ = ["NoticeKind", "native_notice"]

#: `core`: Nox is in safe mode and no window can show it. `shell`: the window stays gone.
NoticeKind = Literal["core", "shell"]

_TEXT: dict[tuple[str, bool], str] = {
    ("core", False): (
        "Nox stopped working: it ended too often in a row and is now in safe mode.\n\n"
        "`nox resume` starts it again. supervisor.log and core.log in Nox's logs folder say what "
        "happened."
    ),
    ("core", True): (
        "Nox arbeitet nicht mehr: Er ist zu oft nacheinander beendet worden und jetzt im "
        "abgesicherten Modus.\n\n"
        "`nox resume` startet ihn wieder. supervisor.log und core.log im Protokollordner von Nox "
        "sagen, was passiert ist."
    ),
    ("shell", False): (
        "The Nox window and its tray icon ended too often and are not started again.\n\n"
        "Retry starts them now. After Cancel, Nox keeps running without them; `nox shell` opens "
        "the window later. shell.log in Nox's logs folder says what happened."
    ),
    ("shell", True): (
        "Das Nox-Fenster und sein Symbol neben der Uhr sind zu oft beendet worden und werden "
        "nicht mehr gestartet.\n\n"
        "„Wiederholen“ startet sie jetzt. Nach „Abbrechen“ läuft Nox ohne sie weiter; `nox shell` "
        "öffnet das Fenster später. shell.log im Protokollordner von Nox sagt, was passiert ist."
    ),
}

# MessageBoxW: buttons, icon, in front of other windows; the answer for "Retry".
_OK = 0x0
_RETRY_CANCEL = 0x5
_WARNING = 0x30
_FOREGROUND = 0x10000
_IDRETRY = 4


def _message_box(text: str, flags: int) -> int:
    import ctypes  # noqa: PLC0415 - only Windows shows one

    return int(ctypes.windll.user32.MessageBoxW(None, text, "Nox", flags))  # type: ignore[attr-defined,unused-ignore]


def native_notice(kind: NoticeKind, *, german: bool = False) -> bool:
    """Show the notice; True when the person asked for the window to be started again."""
    text = _TEXT[kind, german]
    if sys.platform == "win32":
        buttons = _RETRY_CANCEL if kind == "shell" else _OK
        answer = _message_box(text, buttons | _WARNING | _FOREGROUND)
        return kind == "shell" and answer == _IDRETRY
    tool = shutil.which("notify-send")
    if tool and (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        subprocess.run([tool, "--urgency=critical", "Nox", text], check=False, timeout=10)  # noqa: S603
    return False
