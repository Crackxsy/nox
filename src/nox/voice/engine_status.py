"""Whether the voice worker could load its engines, and how that is worded for the user.

The worker reports a word per engine in `worker.ready`, the core turns them into the `voice`
health code. The codes are fixed on purpose: `/health` needs no authentication, so an exception
text (which can carry a path) never gets in here - that is in the voice worker's log. The dashboard
words the codes (`nox.core.health_reasons`).
"""

from __future__ import annotations

import getpass
import os
import re
from pathlib import Path
from typing import Literal

from nox.core.events import HealthStatus
from nox.voice.models import WHISPER_REVISIONS, WHISPER_UNPINNED, WhisperModelError

SpeechState = Literal["ok", "fallback", "none"]
#: `missing`: the speech model is not on disk. `unverified`: it has no pinned SHA-256, so Nox does
#: not load it. `corrupt`: its files differ from the pinned ones or are incomplete, so Nox does not
#: load them. `none`: it could not be loaded for another reason.
HearingState = Literal["ok", "missing", "unverified", "corrupt", "none"]

#: The `voice` health codes for the engines (`nox.core.health_reasons`); the shell reacts to them.
CANNOT_SPEAK = "cannot_speak"
CANNOT_HEAR = "cannot_hear"
CANNOT_BOTH = "cannot_speak_or_hear"
WORKER_DOWN = "worker_not_running"
#: The speech model is not on disk: Nox can download it (`SPEECH_MODEL_MISSING`), or it cannot
#: because the configured size has no pinned revision (`SPEECH_MODEL_UNSUPPORTED`).
SPEECH_MODEL_MISSING = "speech_model_missing"
SPEECH_MODEL_UNSUPPORTED = "speech_model_unsupported"
#: The speech model has no recorded SHA-256 (`SPEECH_MODEL_UNVERIFIED`), or its files do not match
#: it or are incomplete (`SPEECH_MODEL_CORRUPT`): Nox does not load it either way.
SPEECH_MODEL_UNVERIFIED = "speech_model_unverified"
SPEECH_MODEL_CORRUPT = "speech_model_corrupt"
FALLBACK_VOICE = "fallback_voice"


#: Anything that looks like part of a path: a separator or a drive letter.
_PATH_MARK = re.compile(r"[\\/]|\b[A-Za-z]:")
_SEPARATORS = re.compile(r"[\\/]+")
#: What gives an *absolute* path away: a backslash, a drive letter, a `//` share, or a slash or
#: `~/` that opens a word. A relative name such as `onnx/vocoder.onnx` is not one.
_ABSOLUTE_MARK = re.compile(r"\\|\b[A-Za-z]:|(?<![:\w.])//|(?:^|[\s'\"(=,])(?:~?/)")
#: A file name has a short extension; the name of a folder (`mkdir`) usually has not.
_FILE_EXTENSION = re.compile(r"[^.]\.[A-Za-z0-9]{1,5}$")
_ERROR_TEXT_MAX = 200
#: The shortest user name that is compared against a message. Shorter ones match too much.
_PERSONAL_MIN = 3


def _personal_words() -> tuple[str, ...]:
    """What names the person at this computer: the user name and the home folder's name."""
    words = {os.environ.get(key, "") for key in ("USERNAME", "USER", "LOGNAME")}
    try:
        words.add(Path.home().name)
    except (RuntimeError, OSError):  # no home folder to ask for
        pass
    try:
        words.add(getpass.getuser())
    except (KeyError, OSError, ImportError):
        pass
    return tuple(sorted({w.casefold() for w in words if len(w) >= _PERSONAL_MIN}))


def _is_personal(text: str) -> bool:
    """Whether `text` holds the user's name - a message can name them without any path mark
    (`Access denied for Example`)."""
    folded = text.casefold()
    return any(word in folded for word in _personal_words())


def _file_name(path: object) -> str:
    """The last part of a path of either flavour (doubled backslashes, spaces, a UNC share and a
    drive letter included), or "" for something that is no path."""
    return _SEPARATORS.split(str(path))[-1] if isinstance(path, str | bytes | os.PathLike) else ""


def _loggable_file_name(path: object) -> str:
    """The name of a *file* in `path`, or "" when it is more likely a folder (no extension: the
    last part of a `mkdir` is the folder the user chose) or it holds the user's name."""
    name = _file_name(path)
    if not _FILE_EXTENSION.search(name) or _is_personal(name):
        return ""
    return name


def _clean(text: str, mark: re.Pattern[str] = _PATH_MARK) -> bool:
    """Whether `text` may be written to a log or shown: no path, no user name."""
    return bool(text) and not mark.search(text) and not _is_personal(text)


def loggable_error(exc: BaseException) -> str:
    """An exception as the voice worker's log - and a tile's `detail` - may carry it: its class,
    for an `OSError` the system's own words and the *file name* (never the folder: it says where
    the user keeps things; and no name that is more likely a folder), and for any other exception
    its message only when that message holds nothing path-like and not the user's name. A refused
    speech model is its fixed code and nothing else. At most 200 characters.

    The message of an `OSError` is not parsed for paths - it repeats the path (doubled backslashes
    on Windows, spaces in a folder name) in ways a pattern does not cut reliably - it is dropped."""
    name = type(exc).__name__
    if isinstance(exc, WhisperModelError):
        return f"{name}: {exc.code}"
    parts: list[str] = []
    if isinstance(exc, OSError) and (exc.strerror or exc.filename):
        if exc.strerror and _clean(str(exc.strerror)):
            parts.append(str(exc.strerror))
        file = _loggable_file_name(exc.filename)
        if file:
            parts.append(file)
    else:
        text = str(exc)
        if _clean(text):
            parts.append(text)
    return f"{name}: {': '.join(parts)}"[:_ERROR_TEXT_MAX] if parts else name


_EXCEPTION_CLASS = re.compile(r"\b[A-Z][A-Za-z0-9]*(?:Error|Exception|Timeout|Exit)(?=:)")


def safe_detail(text: str, *, fallback: str = "failed") -> str:
    """A line of text that came from another process (the model download) as a tile may show it:
    unchanged when it holds no absolute path and not the user's name, otherwise only the first
    exception class in it (`PermissionError: ...`), and `fallback` when there is none."""
    text = text.strip()
    if _clean(text, _ABSOLUTE_MARK):
        return text
    match = _EXCEPTION_CLASS.search(text)
    return match.group(0) if match is not None and _clean(match.group(0)) else fallback


def hearing_state_for(exc: BaseException) -> HearingState:
    """The `worker.ready` word for a speech model that did not load."""
    from nox.voice.stt.faster_whisper_engine import WhisperModelMissingError  # noqa: PLC0415

    if isinstance(exc, WhisperModelMissingError):
        return "missing"
    if isinstance(exc, WhisperModelError):
        return "unverified" if exc.code == WHISPER_UNPINNED else "corrupt"
    return "none"


def _hearing_code(hearing: str, stt_model: str) -> str:
    if hearing == "unverified":
        return SPEECH_MODEL_UNVERIFIED
    if hearing == "corrupt":
        return SPEECH_MODEL_CORRUPT
    if hearing != "missing":
        return CANNOT_HEAR
    return SPEECH_MODEL_MISSING if stt_model in WHISPER_REVISIONS else SPEECH_MODEL_UNSUPPORTED


def engine_health(
    speech: str, hearing: str, stt_model: str = ""
) -> tuple[HealthStatus, str] | None:
    """The `voice` health code for what the engines can do; None when there is nothing to say.

    Why an engine did not load is in the voice worker's log and in `nox doctor`."""
    deaf = hearing != "ok"
    if speech == "none":
        if deaf:
            return HealthStatus.UNAVAILABLE, CANNOT_BOTH
        return HealthStatus.LIMITED, CANNOT_SPEAK
    if deaf:
        return HealthStatus.LIMITED, _hearing_code(hearing, stt_model)
    if speech == "fallback":
        return HealthStatus.LIMITED, FALLBACK_VOICE
    return None
