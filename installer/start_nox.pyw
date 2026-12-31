"""Start Nox from an installed copy: `pythonw.exe start_nox.pyw` (Start menu, desktop, autostart).

An installed Nox runs on an embedded Python whose `python313._pth` decides `sys.path` completely:
neither the working directory nor a script's folder is added on their own. Older installers did
not put the folder holding the `nox` package there, and `pythonw.exe -m nox.supervisor` then
failed on `import nox` - silently, because `pythonw` has no console to print the error to.

This launcher makes neither mistake possible again: it puts its own folder (the one holding
`nox/`, `config/` and `plugins/`) on `sys.path` itself, and if Nox cannot start it writes the
reason to `%LOCALAPPDATA%\\Nox\\startup-error.log` and says so in a message box, instead of doing
nothing at all. The same goes for a supervisor that gives up with an exit code ("already running",
a file it cannot protect): it leaves its sentence in `START_PROBLEM`.
"""

from __future__ import annotations

import os
import sys
import traceback
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
#: Set to "1" to skip the message box (used by tests, never by the shortcuts).
NO_DIALOG_ENV = "NOX_LAUNCH_NO_DIALOG"


def error_log_path() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / "Nox" / "startup-error.log"


def _tell(headline: str, detail: str) -> Path:
    """Write what happened where the user can find it, and tell them once."""
    path = error_log_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"Nox could not start.\npython: {sys.executable}\napp: {APP_DIR}\n\n{detail}",
        encoding="utf-8",
    )
    if os.environ.get(NO_DIALOG_ENV) != "1" and sys.platform == "win32":
        import ctypes

        ctypes.windll.user32.MessageBoxW(  # type: ignore[attr-defined]
            None,
            f"{headline}\n\nDetails: {path}",
            "Nox",
            0x10,  # MB_ICONERROR
        )
    return path


def report_failure(exc: BaseException) -> Path:
    """A start that ended with an exception: the traceback goes into the log."""
    return _tell(
        f"Nox konnte nicht starten / Nox could not start.\n\n{exc}",
        "".join(traceback.format_exception(exc)),
    )


def report_exit_code(code: int) -> int:
    """A start that ended with a code instead: never silent, `pythonw` shows nothing itself.
    0 is a normal end and 130 an interrupted one."""
    if code not in (0, 130):
        supervisor = sys.modules.get("nox.supervisor.main")
        why = str(getattr(supervisor, "START_PROBLEM", "") or "") or (
            f"Nox konnte nicht starten (Fehlercode {code}). Starte den Computer neu und versuche "
            f"es noch einmal.\nNox could not start (error code {code}). Restart the computer and "
            "try again."
        )
        _tell(why, f"{why}\nexit code: {code}\n")
    return code


def main() -> int:
    if str(APP_DIR) not in sys.path:
        sys.path.insert(0, str(APP_DIR))
    try:
        from nox.supervisor.main import main as supervisor_main

        return report_exit_code(int(supervisor_main() or 0))
    except KeyboardInterrupt:
        return 130
    except SystemExit as exc:
        if exc.code is None:
            return 0
        return report_exit_code(exc.code if isinstance(exc.code, int) else 1)
    except BaseException as exc:  # noqa: BLE001 - every failure must be reported, not lost
        report_failure(exc)
        return 1


if __name__ == "__main__":
    sys.exit(main())
