"""faster-whisper SttEngine on CPU int8 (model size decided by).

Language handling: a fixed language (the interface language by default) skips detection, which
halves the latency.
`auto` restricts detection to the configured languages with the first one preferred: the second is
taken only when Whisper is confident about it, because on short phrases plain detection flipped
German to English ("Hallo Nox" -> "Hello Nox") and the answer followed in English. A guess outside
the set forces the preferred language, so German with a few English words never comes back as
Dutch.

The vocabulary goes in as the initial prompt: the words Whisper should expect in a conversation
with Nox. Measured on eight German commands, it took `small` from 4/8 to 8/8 exact transcripts
("Lass uns striam" -> "Lass uns streamen"). Audio never leaves memory.

The model is never downloaded from here: a missing one raises `WhisperModelMissingError`, which
says how to install it (`nox voice setup`, after a yes). A model is loaded only when its files are
the pinned ones (SHA-256, `nox.voice.models.locate_whisper_model`): a size without a pin, a swapped
or damaged file raises `WhisperModelError` and nothing is loaded.
"""

from __future__ import annotations

import asyncio
import math
import os
import time
from pathlib import Path
from typing import Any

import numpy as np

from nox.core.events import HealthStatus
from nox.voice._logging import get_logger
from nox.voice.audio import resample_linear
from nox.voice.base import Transcript
from nox.voice.engine_status import loggable_error
from nox.voice.models import (
    WHISPER_HASH_MISMATCH,
    WHISPER_SIZES_MB,
    WhisperModelError,
    engine_models_dir,
    locate_verified_whisper,
    whisper_unchanged,
)

log = get_logger(__name__)

WHISPER_RATE = 16000

#: How sure Whisper must be before `auto` leaves the preferred language for another one.
SWITCH_CONFIDENCE = 0.8


class WhisperModelMissingError(FileNotFoundError):
    """The speech model is not on disk. Nox never fetches it by itself: it asks first."""


def initial_prompt_for(vocabulary: tuple[str, ...]) -> str | None:
    """The prompt that tells Whisper which words to expect, or None for no vocabulary."""
    words = list(dict.fromkeys(w.strip() for w in vocabulary if w.strip()))
    return f"Gespräch mit {words[0]} über {', '.join(words[1:])}." if len(words) > 1 else None


def initial_prompt_in(language: str, vocabulary: tuple[str, ...]) -> str | None:
    """`initial_prompt_for`, worded in the language being transcribed: a German sentence pulls
    Whisper towards German. Any other language gets the English one."""
    german = initial_prompt_for(vocabulary)
    if german is None or language == "de":
        return german
    words = list(dict.fromkeys(w.strip() for w in vocabulary if w.strip()))
    return f"A conversation with {words[0]} about {', '.join(words[1:])}."


class FasterWhisperStt:
    id = "faster-whisper"

    def __init__(
        self,
        *,
        model_size: str = "small",
        device: str = "cpu",
        compute_type: str = "int8",
        models_dir: str = "",
        languages: tuple[str, ...] = ("de", "en"),
        cpu_threads: int = 0,
        beam_size: int = 1,
        vocabulary: tuple[str, ...] = (),
    ) -> None:
        self.model_size = model_size
        self.device = device
        self.compute_type = compute_type
        self.models_dir = models_dir or str(engine_models_dir("faster-whisper"))
        self.languages = languages
        #: ctranslate2's default under-uses a modern 8-core CPU; physical cores (capped at 8) were
        # 35 % faster than the default and SMT threads (16) brought nothing.
        self.cpu_threads = cpu_threads or max(1, min(8, (os.cpu_count() or 2) // 2))
        self.beam_size = beam_size
        self.vocabulary = vocabulary
        self._model: Any = None
        self.load_time_ms: float = 0.0
        self._error: str = ""

    async def health(self) -> tuple[HealthStatus, str]:
        if self._model is not None:
            return HealthStatus.AVAILABLE, f"{self.model_size}/{self.compute_type} on {self.device}"
        if self._error:
            return HealthStatus.UNAVAILABLE, self._error
        return HealthStatus.UNAVAILABLE, "not loaded"

    def _load_sync(self) -> None:
        from faster_whisper import WhisperModel

        Path(self.models_dir).mkdir(parents=True, exist_ok=True)
        t0 = time.perf_counter()
        # A model fetched by `nox voice setup` lies in a plain folder (a pinned revision); a cache
        # from an older install (faster-whisper's own layout under `models_dir`) is still found.
        # Either one is loaded only after its files match their pinned SHA-256 (fail closed:
        # `WhisperModelError` for an unpinned size or a file that differs). This runs in a thread
        # of the voice worker (never the core's event loop) and hashes afresh - the worker is a
        # new process, so no earlier verdict is trusted - then looks at the files once more after
        # faster-whisper has read them: a file replaced in between is noticed and the model
        # dropped. What this cannot see is a replacement that keeps size and modification time.
        located = locate_verified_whisper(Path(self.models_dir), self.model_size, fresh=True)
        missing = WhisperModelMissingError(
            f"the speech model {self.model_size!r} is not installed in {self.models_dir}; "
            "install it with `nox voice setup` (it asks first, about "
            f"{WHISPER_SIZES_MB.get(self.model_size, '?')} MB)"
        )
        if located is None:
            raise missing
        source, stamp = located
        try:
            # Never a download from here: the model arrives through `nox voice setup`, after the
            # user's yes and outside the privacy modes that allow nothing.
            self._model = WhisperModel(
                str(source),
                device=self.device,
                compute_type=self.compute_type,
                download_root=self.models_dir,
                cpu_threads=self.cpu_threads,
                local_files_only=True,
            )
        except FileNotFoundError as exc:
            raise missing from exc
        if not whisper_unchanged(source, self.model_size, stamp):
            self._model = None
            raise WhisperModelError(WHISPER_HASH_MISMATCH)
        self.load_time_ms = (time.perf_counter() - t0) * 1000.0

    async def load(self) -> None:
        try:
            await asyncio.to_thread(self._load_sync)
        except Exception as exc:
            self._error = loggable_error(exc)
            log.error("stt.load_failed", model=self.model_size, error=self._error)
            raise
        log.info("stt.loaded", model=self.model_size, load_ms=round(self.load_time_ms))

    def _transcribe_sync(self, audio: np.ndarray, language: str | None) -> tuple[str, str, float]:
        model = self._model
        if model is None:
            raise RuntimeError("model not loaded")
        segments, info = model.transcribe(
            audio,
            language=language,
            beam_size=self.beam_size,
            initial_prompt=initial_prompt_in(language or self.languages[0], self.vocabulary),
            vad_filter=False,
            condition_on_previous_text=False,
            without_timestamps=True,
        )
        texts: list[str] = []
        probs: list[float] = []
        for seg in segments:  # generator: decoding happens here
            texts.append(seg.text.strip())
            probs.append(math.exp(min(seg.avg_logprob, 0.0)))
        detected = str(info.language)
        if language is None:
            preferred = self.languages[0]
            if detected not in self.languages:
                all_probs = dict(info.all_language_probs or [])
                best = max(self.languages, key=lambda lang: all_probs.get(lang, 0.0))
                log.debug("stt.language_forced", detected=detected, forced=best)
                return self._transcribe_sync(audio, best)
            if detected != preferred and float(info.language_probability) < SWITCH_CONFIDENCE:
                log.debug("stt.language_kept", detected=detected, kept=preferred)
                return self._transcribe_sync(audio, preferred)
        confidence = float(sum(probs) / len(probs)) if probs else 0.0
        return " ".join(t for t in texts if t), detected, min(max(confidence, 0.0), 1.0)

    async def transcribe(
        self, audio: np.ndarray, sample_rate: int, *, language: str = "auto"
    ) -> Transcript:
        if self._model is None:
            raise RuntimeError("FasterWhisperStt.load() not called")
        pcm = audio.astype(np.float32, copy=False)
        if pcm.ndim > 1:
            pcm = pcm.mean(axis=1).astype(np.float32)
        pcm = resample_linear(pcm, sample_rate, WHISPER_RATE)
        duration_ms = int(round(pcm.size * 1000 / WHISPER_RATE))
        lang: str | None = None if language in ("", "auto") else language
        t0 = time.perf_counter()
        text, detected, confidence = await asyncio.to_thread(self._transcribe_sync, pcm, lang)
        latency_ms = int(round((time.perf_counter() - t0) * 1000))
        log.debug(
            "stt.transcribed", latency_ms=latency_ms, duration_ms=duration_ms, language=detected
        )
        return Transcript(
            text=text,
            language=detected,
            confidence=confidence,
            duration_ms=duration_ms,
            latency_ms=latency_ms,
        )

    async def unload(self) -> None:
        self._model = None
