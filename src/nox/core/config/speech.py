"""Which language speech recognition listens for when the user did not pick one.

`voice.stt.language: ui` (the default) follows the interface language chosen at setup, so
nobody is transcribed in a language they never asked for. `de`, `en` and `auto` override it.
Where there is no interface language to follow - the setup's first question, the voice worker's
self-test - the operating system's language decides.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, Literal

__all__ = [
    "STT_FOLLOWS_INTERFACE",
    "resolve_stt_language",
    "system_language",
    "voice_section_for_worker",
]

#: The configured value that means "the language of the interface".
STT_FOLLOWS_INTERFACE = "ui"

InterfaceLanguage = Literal["de", "en"]

#: Learned pause lengths in the data directory: a list of numbers and nothing else.
PATIENCE_FILENAME = "voice_patience.json"

#: The primary language id Windows uses for German, in every country.
_WINDOWS_GERMAN = 0x07
#: POSIX locale variables, in the order the C library lets them win.
_LOCALE_VARIABLES = ("LC_ALL", "LC_MESSAGES", "LANG")


def _windows_language_id() -> int:
    import ctypes  # noqa: PLC0415 - Windows only

    windll: Any = getattr(ctypes, "windll")  # noqa: B009 - not there on other systems
    return int(windll.kernel32.GetUserDefaultUILanguage())


def system_language(
    *,
    platform: str | None = None,
    environ: Mapping[str, str] | None = None,
    windows_language_id: Callable[[], int] = _windows_language_id,
) -> InterfaceLanguage:
    """The operating system's language as far as Nox speaks it: German, otherwise English."""
    if (platform or sys.platform) == "win32":
        try:
            return "de" if windows_language_id() & 0x3FF == _WINDOWS_GERMAN else "en"
        except (AttributeError, OSError):
            return "en"
    variables = os.environ if environ is None else environ
    chosen = next((variables[v] for v in _LOCALE_VARIABLES if variables.get(v)), "")
    return "de" if chosen.lower().startswith("de") else "en"


def resolve_stt_language(configured: str, interface_language: str | None = None) -> str:
    """The language handed to speech recognition: `de`, `en` or `auto`, never `ui`.

    An explicit choice stays. `ui` becomes the interface language, or - without one - the
    system's.
    """
    if configured != STT_FOLLOWS_INTERFACE:
        return configured
    if interface_language in ("de", "en"):
        return interface_language
    return system_language()


def voice_section_for_worker(config: Any) -> dict[str, Any]:
    """The `voice` section as the voice worker receives it. The worker never sees the interface
    language, so `ui` is resolved here."""
    section: dict[str, Any] = config.voice.model_dump(mode="json")
    section["stt"]["language"] = resolve_stt_language(
        config.voice.stt.language, config.identity.ui_language
    )
    section["patience"]["store"] = str(Path(config.paths.data_dir) / PATIENCE_FILENAME)
    return section
