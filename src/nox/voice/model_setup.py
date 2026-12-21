"""Getting the voice model files onto the machine once the user has said yes.

Three ways in, one set of rules:

* the "Voice" tile in the dashboard's settings: the core's `VoiceModelService`
  (`nox.voice.service`) runs `python -m nox.worker --download-supertonic --progress-json` as a
  subprocess and reads the JSON lines this module writes (`JsonProgress`) - the core itself may
  only reach the network through the egress guard, whose allow-lists do not include the model host;
* the optional step in `nox onboard`, and
* `nox voice setup`, both through `run_voice_setup` in this process.

Each one refuses in the privacy modes `offline` and `private` before anything is fetched, and a
switch to one of them stops a download that is already running (the core terminates the dashboard's
downloader process; an in-process run checks `privacy_mode_now` between chunks). None of them ever
runs without the user's go-ahead. Which files are meant is decided once, here: the
configured engine's when Nox can fetch them (Supertonic, Kokoro), otherwise Supertonic's - the
default engine, which is what a user looking at the tile with Piper configured would switch to.
"""

from __future__ import annotations

import json
import os
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from nox.voice.engine_status import loggable_error
from nox.voice.models import (
    DOWNLOADABLE_ENGINES,
    WHISPER_REVISIONS,
    WHISPER_SIZES_MB,
    CancelFn,
    DownloadProgress,
    ProgressFn,
    download_engine,
    download_whisper,
    engine_files,
    files_size,
    models_root,
    whisper_folder,
    whisper_installed,
    whisper_state,
    whisper_verified,
)

__all__ = [
    "BLOCKING_PRIVACY_MODES",
    "MODEL_LICENSES",
    "JsonProgress",
    "ModelStatus",
    "configured_models_root",
    "download_allowed",
    "download_with_json_progress",
    "model_engine",
    "model_status",
    "parse_progress_line",
    "privacy_cancel",
    "run_onboarding_voice_step",
    "run_voice_setup",
    "run_whisper_setup",
    "texts",
]

#: Privacy modes in which no model is downloaded (the same two that stop an Ollama pull).
BLOCKING_PRIVACY_MODES: frozenset[str] = frozenset({"offline", "private"})

#: The license each downloadable model comes under, as shown next to the download.
MODEL_LICENSES: dict[str, str] = {"supertonic": "OpenRAIL-M", "kokoro": "Apache-2.0"}


def download_allowed(privacy_mode: str) -> bool:
    return privacy_mode not in BLOCKING_PRIVACY_MODES


def privacy_cancel(privacy_mode: Callable[[], str]) -> CancelFn:
    """A `cancel` hook for `download_files` that stops the download as soon as the privacy mode
    no longer allows one."""

    def cancel() -> str | None:
        mode = privacy_mode()
        return None if download_allowed(mode) else f"privacy mode {mode!r} allows no downloads"

    return cancel


def model_engine(configured_engine: str) -> str:
    """The engine whose files the setup is about (see the module docstring)."""
    return configured_engine if configured_engine in DOWNLOADABLE_ENGINES else "supertonic"


def configured_models_root(models_dir: str, data_dir: str | os.PathLike[str] | None) -> Path:
    """The models root the core's voice worker will read: `voice.models_dir` when set, otherwise
    `<paths.data_dir>/models` - the core starts its workers with `NOX_DATA_DIR=<paths.data_dir>`."""
    if models_dir:
        return models_root(models_dir)
    if data_dir:
        return Path(os.path.expandvars(str(data_dir))).expanduser() / "models"
    return models_root(None)


@dataclass(frozen=True, slots=True)
class ModelStatus:
    """Which model files exist for one engine, and what is still missing."""

    engine: str
    configured_engine: str
    directory: Path
    files: int
    missing: tuple[str, ...]
    size_bytes: int
    missing_bytes: int
    license: str
    #: The files have the pinned sizes and are being hashed right now (off the event loop): not
    #: present yet, and not missing either. Only the speech model has this state.
    checking: bool = False

    @property
    def present(self) -> bool:
        return not self.missing

    def to_payload(self) -> dict[str, Any]:
        return {
            "engine": self.engine,
            "configured_engine": self.configured_engine,
            "directory": str(self.directory),
            "files": self.files,
            "missing": list(self.missing),
            "present": self.present,
            "size_bytes": self.size_bytes,
            "missing_bytes": self.missing_bytes,
            "license": self.license,
            "checking": self.checking,
        }


def model_status(configured_engine: str, root: Path) -> ModelStatus:
    engine = model_engine(configured_engine)
    files = engine_files(engine)
    directory = root / engine
    missing = {
        name: source
        for name, source in files.items()
        if not ((directory / name).is_file() and (directory / name).stat().st_size > 0)
    }
    return ModelStatus(
        engine=engine,
        configured_engine=configured_engine,
        directory=directory,
        files=len(files),
        missing=tuple(missing),
        size_bytes=files_size(files),
        missing_bytes=files_size(missing),
        license=MODEL_LICENSES.get(engine, ""),
    )


def hearing_status(
    stt_model: str, root: Path, *, verify: bool = True, fresh: bool = False
) -> ModelStatus:
    """The speech-recognition model, as `voice.hearing.status` shows it. It counts as present only
    when its files are the pinned ones (SHA-256): a damaged or swapped copy is shown as missing, so
    the dashboard offers the download again. A size without a pinned revision cannot be
    downloaded (or loaded): it has no files to offer (`files` 0).

    `verify=True` hashes what has not been judged yet and so blocks for seconds on a large model:
    a thread or a process only. `verify=False` never reads a file's content; a folder that would
    need hashing is reported as `checking` (not present, not offered for download) and the caller
    starts `verify=True` elsewhere - its verdict is remembered, so the next ask is answered."""
    directory = root / "faster-whisper"
    if verify:
        present = whisper_verified(directory, stt_model, fresh=fresh)
        checking = False
    else:
        state = whisper_state(directory, stt_model)
        present = state == "verified"
        checking = state == "unchecked"
    size = WHISPER_SIZES_MB.get(stt_model, 0) * 1_000_000
    return ModelStatus(
        engine=stt_model,
        configured_engine=stt_model,
        directory=whisper_folder(directory, stt_model),
        files=1 if present or stt_model in WHISPER_REVISIONS else 0,
        missing=() if present else ("model.bin",),
        size_bytes=size,
        missing_bytes=0 if present else size,
        license="MIT",
        checking=checking,
    )


# ---- the worker side of a dashboard download ----------------------------------------------------


def _stdout_line(line: str) -> None:
    sys.stdout.write(line + "\n")
    sys.stdout.flush()


@dataclass(slots=True)
class JsonProgress:
    """Writes one JSON object per line for the core: `log`, `progress` (at most every
    `min_interval_s`, and always for a file's last chunk) and a closing `result`."""

    write: Callable[[str], Any] = _stdout_line
    min_interval_s: float = 0.25
    clock: Callable[[], float] = time.monotonic
    _last: float = field(default=float("-inf"))

    def _emit(self, payload: dict[str, Any]) -> None:
        self.write(json.dumps(payload, ensure_ascii=False))

    def log(self, text: str) -> None:
        self._emit({"type": "log", "text": text})

    def progress(self, p: DownloadProgress) -> None:
        now = self.clock()
        if now - self._last < self.min_interval_s and p.file_done < p.file_total:
            return
        self._last = now
        self._emit(
            {
                "type": "progress",
                "file": p.file,
                "file_done": p.file_done,
                "file_total": p.file_total,
                "done": p.done,
                "total": p.total,
                "index": p.index,
                "count": p.count,
            }
        )

    def result(self, code: int) -> None:
        self._emit({"type": "result", "code": code})


def download_whisper_with_json_progress(
    model: str,
    directory: Path,
    out: JsonProgress,
    *,
    download: WhisperDownloadFn = download_whisper,
) -> int:
    """`python -m nox.worker --download-whisper <size> --progress-json`. The downloader library
    reports no progress of its own, so there are only log and result lines."""
    out.log(f"downloading whisper {model}")
    try:
        download(model, directory)
    except Exception as exc:  # noqa: BLE001 - the tile shows the reason
        out.log(f"failed {loggable_error(exc)}")
        out.result(1)
        return 1
    out.result(0)
    return 0


def download_with_json_progress(engine: str, target_dir: Path, out: JsonProgress) -> int:
    """`python -m nox.worker --download-<engine> --progress-json`."""
    code = download_engine(engine, target_dir, echo=out.log, progress=out.progress)
    out.result(code)
    return code


def parse_progress_line(line: str) -> dict[str, Any] | None:
    """One line from the worker -> its JSON object, or None for anything else (a stray print)."""
    line = line.strip()
    if not line.startswith("{"):
        return None
    try:
        value = json.loads(line)
    except ValueError:
        return None
    return value if isinstance(value, dict) and isinstance(value.get("type"), str) else None


# ---- `nox voice setup` and the step in `nox onboard` --------------------------------------------

TEXTS: dict[str, dict[str, str]] = {
    "de": {
        "intro": "Sprachmodell {engine}: {files} Dateien, etwa {mb} MB, nach {dir}",
        "license_supertonic": (
            "Lizenz der Modelldateien: OpenRAIL-M. Sie verlangt, offenzulegen, dass die Stimme "
            "KI-erzeugt ist - Nox sagt das im Stream von sich aus (stream.ai_voice_disclosure)."
        ),
        "license_kokoro": "Lizenz der Modelldateien: Apache-2.0.",
        "present": "Die Modelldateien sind schon da ({dir}).",
        "not_downloadable": (
            "Für die Engine „{engine}“ lädt Nox keine Dateien herunter; "
            "sie gehören zur Installation."
        ),
        "blocked": (
            "Nicht heruntergeladen: Im Privatsphäre-Modus „{mode}“ lädt Nox nichts aus dem Netz."
        ),
        "ask": "Jetzt herunterladen (etwa {mb} MB)?",
        "declined": (
            "Nicht heruntergeladen. Später: im Dashboard (Einstellungen -> Stimme) oder mit "
            "`nox voice setup`. Ohne sie bleibt Nox stumm."
        ),
        "progress": "  {pct:>3} %  ({done} von {total} MB)",
        "done": "Fertig. Nox spricht mit der neuen Stimme ab dem nächsten Start.",
        "failed": (
            "Der Download ist fehlgeschlagen (Code {code}). Ohne die Dateien bleibt Nox stumm."
        ),
        "whisper_intro": (
            "Spracherkennung (Whisper {model}): etwa {mb} MB von Hugging Face "
            "(Revision {revision}), nach {dir}"
        ),
        "whisper_unpinned": (
            "Für das Modell „{model}“ lädt Nox nichts herunter und lädt auch keine vorhandenen "
            "Dateien: Es gibt keine festgelegte Revision und keine SHA-256-Prüfsumme dafür. "
            "Wähle tiny, base oder small (Dashboard: Einstellungen -> Stimme)."
        ),
        "whisper_present": "Das Whisper-Modell ist schon da ({dir}).",
        "whisper_corrupt": (
            "Die vorhandenen Whisper-Dateien stimmen nicht mit den festgelegten SHA-256-"
            "Prüfsummen überein oder sind unvollständig. Nox nutzt sie nicht und lädt die "
            "festgelegten Dateien neu."
        ),
        "whisper_blocked": (
            "Whisper nicht heruntergeladen: Im Privatsphäre-Modus „{mode}“ lädt Nox nichts aus "
            "dem Netz. Ohne dieses Modell versteht Nox nichts."
        ),
        "whisper_ask": "Whisper jetzt herunterladen (etwa {mb} MB)?",
        "whisper_declined": (
            "Whisper nicht heruntergeladen. Ohne dieses Modell versteht Nox nichts; "
            "später mit `nox voice setup`."
        ),
        "whisper_done": "Whisper ist da.",
        "whisper_failed": "Der Whisper-Download ist fehlgeschlagen: {error}",
    },
    "en": {
        "intro": "Voice model {engine}: {files} files, about {mb} MB, into {dir}",
        "license_supertonic": (
            "Model license: OpenRAIL-M. It requires disclosing that the voice is AI-generated - "
            "Nox does so on stream by default (stream.ai_voice_disclosure)."
        ),
        "license_kokoro": "Model license: Apache-2.0.",
        "present": "The model files are already there ({dir}).",
        "not_downloadable": (
            "Nox does not download files for the {engine!r} engine; they come with the install."
        ),
        "blocked": "Not downloaded: privacy mode {mode!r} allows no downloads.",
        "ask": "Download now (about {mb} MB)?",
        "declined": (
            "Not downloaded. Later: in the dashboard (Settings -> Voice) or with `nox voice "
            "setup`. Without them Nox stays silent."
        ),
        "progress": "  {pct:>3} %  ({done} of {total} MB)",
        "done": "Done. Nox speaks with the new voice from its next start.",
        "failed": "The download failed (code {code}). Without the files Nox stays silent.",
        "whisper_intro": (
            "Speech recognition (Whisper {model}): about {mb} MB from Hugging Face "
            "(revision {revision}), into {dir}"
        ),
        "whisper_unpinned": (
            "Nox downloads nothing for the model {model!r} and does not load files that are "
            "already there: it has no pinned revision and no SHA-256 on record. Choose tiny, "
            "base or small (dashboard: Settings -> Voice)."
        ),
        "whisper_present": "The Whisper model is already there ({dir}).",
        "whisper_corrupt": (
            "The Whisper files on disk do not match the pinned SHA-256 values or are incomplete. "
            "Nox does not use them and fetches the pinned files again."
        ),
        "whisper_blocked": (
            "Whisper not downloaded: privacy mode {mode!r} allows no downloads. Without this "
            "model Nox cannot understand speech."
        ),
        "whisper_ask": "Download Whisper now (about {mb} MB)?",
        "whisper_declined": (
            "Whisper not downloaded. Without this model Nox cannot understand speech; "
            "later with `nox voice setup`."
        ),
        "whisper_done": "Whisper is in place.",
        "whisper_failed": "The Whisper download failed: {error}",
    },
}


def texts(language: str | None) -> dict[str, str]:
    lang = (language or "de").lower()[:2]
    return TEXTS.get(lang, TEXTS["en"])


class _Printer:
    """A progress line every `step` percent, so a terminal is not flooded."""

    def __init__(self, t: dict[str, str], echo: Callable[[str], None], step: int = 10) -> None:
        self._t = t
        self._echo = echo
        self._step = step
        self._next = step

    def __call__(self, p: DownloadProgress) -> None:
        pct = int(p.fraction * 100)
        if pct < self._next:
            return
        self._next = (pct // self._step + 1) * self._step
        self._echo(
            self._t["progress"].format(
                pct=pct, done=round(p.done / 1e6), total=round(p.total / 1e6)
            )
        )


DownloadFn = Callable[..., int]


def run_voice_setup(
    *,
    configured_engine: str,
    root: Path,
    privacy_mode: str,
    language: str | None,
    echo: Callable[[str], None],
    confirm: Callable[[str], bool] | None = None,
    download: DownloadFn = download_engine,
    privacy_mode_now: Callable[[], str] | None = None,
) -> int:
    """Download the configured engine's model files with progress lines. Returns an exit code:
    0 when the files are there afterwards (or already were), 1 when the download failed or was
    refused by the privacy mode, 0 when the user declined (an honest "no" is not an error).

    `privacy_mode_now`, when given, is read again after every received chunk: a switch to `offline`
    or `private` while the download runs stops it and keeps nothing of the file in progress.
    """
    t = texts(language)
    if configured_engine not in DOWNLOADABLE_ENGINES:
        echo(t["not_downloadable"].format(engine=configured_engine))
        return 0
    status = model_status(configured_engine, root)
    mb = round(status.missing_bytes / 1e6)
    echo(
        t["intro"].format(
            engine=status.engine,
            files=status.files,
            mb=round(status.size_bytes / 1e6),
            dir=status.directory,
        )
    )
    license_key = f"license_{status.engine}"
    if license_key in t:
        echo(t[license_key])
    if status.present:
        echo(t["present"].format(dir=status.directory))
        return 0
    if not download_allowed(privacy_mode):
        echo(t["blocked"].format(mode=privacy_mode))
        return 1
    if confirm is not None and not confirm(t["ask"].format(mb=mb)):
        echo(t["declined"])
        return 0
    progress: ProgressFn = _Printer(t, echo)
    if privacy_mode_now is None:
        code = download(status.engine, status.directory, echo=echo, progress=progress)
    else:
        code = download(
            status.engine,
            status.directory,
            echo=echo,
            progress=progress,
            cancel=privacy_cancel(privacy_mode_now),
        )
    echo(t["done"] if code == 0 else t["failed"].format(code=code))
    return 0 if code == 0 else 1


WhisperDownloadFn = Callable[[str, Path], None]


def run_whisper_setup(
    *,
    model: str,
    directory: Path,
    privacy_mode: str,
    language: str | None,
    echo: Callable[[str], None],
    confirm: Callable[[str], bool] | None = None,
    download: WhisperDownloadFn = download_whisper,
) -> int:
    """Fetch the speech-recognition model, pinned to a revision, only after a yes.

    `directory` is the faster-whisper models folder. 0 when the model is there afterwards, was
    already, or the user said no (an honest "no" is not an error); 1 when a privacy mode forbids
    the download or it failed. The download itself cannot be stopped half way, so the privacy mode
    is checked before it starts, not during.
    """
    t = texts(language)
    if model not in WHISPER_REVISIONS:
        echo(t["whisper_unpinned"].format(model=model))
        return 0
    if whisper_verified(directory, model):
        echo(t["whisper_present"].format(dir=directory))
        return 0
    if whisper_installed(directory, model):
        echo(t["whisper_corrupt"])
    mb = WHISPER_SIZES_MB[model]
    echo(
        t["whisper_intro"].format(
            model=model, mb=mb, revision=WHISPER_REVISIONS[model][:10], dir=directory
        )
    )
    if not download_allowed(privacy_mode):
        echo(t["whisper_blocked"].format(mode=privacy_mode))
        return 1
    if confirm is not None and not confirm(t["whisper_ask"].format(mb=mb)):
        echo(t["whisper_declined"])
        return 0
    try:
        download(model, directory)
    except Exception as exc:  # noqa: BLE001 - reported, nothing half-claimed
        echo(t["whisper_failed"].format(error=loggable_error(exc)))
        return 1
    echo(t["whisper_done"])
    return 0


def run_onboarding_voice_step(
    language: str | None,
    user_config_path: Path,
    *,
    echo: Callable[[str], None] | None = None,
    ask: Callable[[str, bool], bool] | None = None,
    download: DownloadFn = download_engine,
    whisper_download: WhisperDownloadFn = download_whisper,
) -> int:
    """The optional step in `nox onboard`: offer the configured voice's model files, then the
    speech-recognition model - each only after its own question.

    Reads the configuration the wizard has just written (models root, privacy mode, engine,
    speech model). The voice question defaults to yes for Supertonic - the default voice, which
    is not part of the install - and to no for Kokoro; Piper needs nothing from here. The Whisper
    question defaults to yes when the microphone is switched on.
    """
    import typer  # noqa: PLC0415 - the CLI's own dependency, only for the defaults below

    from nox.entrypoints import build_config  # noqa: PLC0415 - heavy import, one use

    config = build_config(None, user_config_path if user_config_path.is_file() else None)
    engine = str(config.voice.tts.engine)
    say = echo or typer.echo
    question = ask or (lambda text, default: typer.confirm(text, default=default))
    root = configured_models_root(config.voice.models_dir, config.paths.data_dir)
    privacy_mode = str(config.privacy.mode)
    code = 0
    if engine in DOWNLOADABLE_ENGINES:
        say("")
        code = run_voice_setup(
            configured_engine=engine,
            root=root,
            privacy_mode=privacy_mode,
            language=language,
            echo=say,
            confirm=lambda text: question(text, engine == "supertonic"),
            download=download,
        )
    say("")
    whisper_code = run_whisper_setup(
        model=str(config.voice.stt.model),
        directory=root / "faster-whisper",
        privacy_mode=privacy_mode,
        language=language,
        echo=say,
        confirm=lambda text: question(text, bool(config.privacy.capture.microphone)),
        download=whisper_download,
    )
    return code or whisper_code
