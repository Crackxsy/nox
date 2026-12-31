"""Voice worker process: hosts STT + TTS + audio devices and talks to the core hub over IPC.

The worker side of the process model: `worker.register`, a heartbeat every two seconds (which also
says whether the microphone works), the inbound requests `tts.speak`, `tts.stop`,
`stt.transcribe`, `voice.ptt`, `voice.mute` and `voice.latency`, and a subscription to
`security.*` and `privacy.*` so capture stops or re-gates when the core says so. The microphone
stays closed until the core has said it is allowed: the `worker.register` reply carries the
capture state in force, on the first connection and after every reconnect.
`--service stt|tts|voice` selects which engines are loaded; the shipped configuration runs
everything in one `voice` worker. The worker token comes from the environment (`NOX_WORKER_TOKEN`),
never from the command line, and is never logged.

`--selftest` validates devices, models, playback and a three-second microphone transcription
without a hub; `--download-kokoro` / `--download-supertonic` fetch TTS model files, always
user-initiated (by hand, or by the core after the user clicked "download" in the dashboard - then
with `--progress-json`, one JSON object per line on stdout).
`--plugin <id>` runs this process as a plugin worker instead (`nox.worker.plugin`); it shares only
token and hub-url handling with the voice path.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import os
import sys
import time
import wave
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

import numpy as np
import typer
from pydantic import BaseModel, ValidationError

from nox.core.capture_state import CaptureState
from nox.core.config import VoiceConfig
from nox.core.config.speech import resolve_stt_language
from nox.core.events import E
from nox.ipc.errors import IpcError
from nox.ipc.protocol import Envelope
from nox.voice._logging import get_logger
from nox.voice.base import Transcript, TtsRequest, VoicePipeline
from nox.voice.capture_chain import build_capture_chain
from nox.voice.engine_status import HearingState, SpeechState, hearing_state_for, loggable_error
from nox.voice.patience import Patience
from nox.voice.pipeline import DefaultVoicePipeline, Emit, PipelineConfig
from nox.voice.prefetch import ResourceGate, SystemLoad
from nox.voice.stt.wake_gate import WakeGate
from nox.voice.tones import CUES
from nox.worker.heartbeat import heartbeat_loop
from nox.worker.link import Link, register_first

log = get_logger(__name__)

DEFAULT_HUB_URL = "ws://127.0.0.1:47800/ws"
CONNECT_DEADLINE_S = 60.0
HEARTBEAT_S = 2.0
#: How often a failed `worker.register` after a reconnect is tried again (deaf in between), and
#: the first wait; each wait doubles, capped at `REREGISTER_BACKOFF_MAX_S`.
REREGISTER_ATTEMPTS = 5
REREGISTER_BACKOFF_S = 0.5
REREGISTER_BACKOFF_MAX_S = 8.0
SERVICES: dict[str, tuple[str, ...]] = {
    "stt": ("stt", "voice"),
    "tts": ("tts", "voice"),
    "voice": ("stt", "tts", "voice"),
}


class WorkerClient(Protocol):
    """The subset of nox.ipc.client.IpcClient the worker relies on (structural; fakes in tests)."""

    async def connect(self) -> Any: ...
    async def close(self) -> None: ...
    async def request(
        self, name: str, payload: Mapping[str, Any] | None = None, *, timeout: float | None = None
    ) -> dict[str, Any]: ...
    async def send_event(
        self, name: str, payload: Mapping[str, Any] | None = None, *, corr: str | None = None
    ) -> None: ...
    async def subscribe(self, patterns: Iterable[str], handler: Any = None) -> list[str]: ...
    def on(self, name_glob: str, handler: Callable[[Envelope], Awaitable[None] | None]) -> Any: ...
    def handle(self, name: str, handler: Any) -> None: ...


PipelineFactory = Callable[[Emit, Callable[[], bool], VoiceConfig], VoicePipeline]
ComponentLoader = Callable[[VoiceConfig], Awaitable[tuple[Any, Any]]]


class WorkerStatus(BaseModel):
    service: str
    status: str = "starting"  # starting | running | safe_mode | stopping
    #: Off until the core said otherwise: the `capture` state in the `worker.register` reply (on
    #: every connection) or a later `privacy.capture_changed`. Off again while disconnected.
    microphone_allowed: bool = False
    killed: bool = False


def decode_audio_ref(payload: Mapping[str, Any]) -> tuple[np.ndarray, int]:
    """`stt.transcribe` payload -> (float32 mono, sample_rate): a WAV path or base64 PCM16.

    Blocking: reads the whole file, so callers on the event loop go through `asyncio.to_thread`.
    """
    ref = str(payload.get("audio_ref", "") or "")
    if ref:
        path = Path(ref)
        if path.suffix.lower() != ".wav" or not path.is_file():
            raise FileNotFoundError(f"audio_ref must point to an existing .wav file: {ref}")
        with wave.open(str(path), "rb") as wf:
            rate, channels, width = wf.getframerate(), wf.getnchannels(), wf.getsampwidth()
            raw = wf.readframes(wf.getnframes())
        if width != 2:
            raise ValueError("only 16-bit PCM WAV is supported")
        samples = np.frombuffer(raw, dtype=np.int16).astype(np.float32)
        if channels > 1:
            samples = samples.reshape(-1, channels).mean(axis=1)
        return samples / 32768.0, rate
    b64 = payload.get("audio_b64")
    if not b64:
        raise ValueError("payload needs audio_ref or audio_b64")
    rate = int(payload.get("sample_rate", 16000))
    pcm = np.frombuffer(base64.b64decode(b64), dtype=np.int16)
    return pcm.astype(np.float32) / 32768.0, rate


class VoiceWorker:
    def __init__(
        self,
        *,
        client: WorkerClient,
        service: str,
        pipeline_factory: PipelineFactory,
        stt: Any = None,
        tts: Any = None,
        heartbeat_s: float = HEARTBEAT_S,
        load_fn: Callable[[], float | None] | None = None,
        default_config: VoiceConfig | None = None,
        component_loader: ComponentLoader | None = None,
        connect_deadline_s: float = CONNECT_DEADLINE_S,
        connect_backoff_s: float = 0.5,
        reregister_backoff_s: float = REREGISTER_BACKOFF_S,
    ) -> None:
        if service not in SERVICES:
            raise ValueError(f"unknown service {service!r}")
        self.client = client
        #: The audio output the pipeline plays through, once built (`run_worker` sets it); the
        #: live device switch in `voice.devices.set` acts on it.
        self.audio_output: Any = None
        #: Which engines loaded (`load_engines`), sent along with `worker.ready`.
        self.engine_report: dict[str, str] = {}
        #: The input side (speech detector, echo rule) the pipeline factory built; None until then.
        self.capture_chain: Any = None
        #: Sets the process priority; a test replaces it.
        self.priority_setter: Callable[[str], bool] = apply_priority
        self.connect_deadline_s = connect_deadline_s
        self.connect_backoff_s = connect_backoff_s
        self._ran_once = False
        self._reregister_task: asyncio.Task[None] | None = None
        self._link = Link()
        self.reregister_backoff_s = reregister_backoff_s
        #: The core's capture state as far as this worker knows: closed until the registration
        #: reply, ordered by `seq` after it (`nox.core.capture_state`).
        self._capture = CaptureState()
        self.service = service
        self.capabilities = SERVICES[service]
        self.stt = stt
        self.tts = tts
        self.heartbeat_s = heartbeat_s
        self._load_fn = load_fn or (lambda: None)
        self.status = WorkerStatus(service=service)
        self._stop = asyncio.Event()
        self._heartbeat_task: asyncio.Task[None] | None = None
        self._say_tasks: set[asyncio.Task[None]] = set()
        self._emit_tasks: set[asyncio.Task[None]] = set()
        self._pipeline_factory = pipeline_factory
        self._component_loader = component_loader
        self.default_config = default_config or VoiceConfig()
        self.voice_config: VoiceConfig = self.default_config
        # Built only inside run(), after `worker.register` has returned the core's merged config:
        # register first, apply the config, only then build and load engines - never before.
        self.pipeline: VoicePipeline | None = None
        #: How many `voice.mute` requests arrived, and what the last one asked for.
        self._mute_requests = 0
        self._mute_wanted: bool | None = None
        self._pipeline_started = False
        self.register_response: dict[str, Any] = {}

    # ---- gate + emit -----------------------------------------------------------------------------

    def capture_allowed(self) -> bool:
        return self.status.microphone_allowed and not self.status.killed

    async def emit(self, name: str, payload: dict[str, Any]) -> None:
        if name == E.VOICE_KILL_PHRASE:
            # Local kill phrase: stop everything here first, then tell the core (never via LLM).
            self.status.killed = True
            self.status.status = "safe_mode"
        try:
            await self.client.send_event(name, payload)
        except Exception as exc:  # noqa: BLE001 - IPC hiccups must not break the audio path
            log.warning("worker.emit_failed", name=name, error=loggable_error(exc))

    # ---- inbound requests ------------------------------------------------------------------------

    def _register_handlers(self) -> None:
        if "tts" in self.capabilities:
            self.client.handle("tts.speak", self._on_tts_speak)
            self.client.handle("tts.stop", self._on_tts_stop)
        if "stt" in self.capabilities:
            self.client.handle("stt.transcribe", self._on_stt_transcribe)
        self.client.handle("voice.ptt", self._on_voice_ptt)
        self.client.handle("voice.mute", self._on_voice_mute)
        self.client.handle("voice.language.set", self._on_language_set)
        self.client.handle("voice.latency", self._on_voice_latency)
        self.client.handle("voice.patience.set", self._on_patience_set)
        if "tts" in self.capabilities:
            self.client.handle("voice.cue", self._on_cue)
        if "tts" in self.capabilities:
            self.client.handle("voice.devices.list", self._on_devices_list)
            self.client.handle("voice.devices.set", self._on_devices_set)
        self.client.on(E.SECURITY_KILL_SWITCH, self._on_kill_switch)
        self.client.on(E.SECURITY_PANIC, self._on_panic)
        self.client.on(E.PRIVACY_CAPTURE_CHANGED, self._on_capture_changed)
        self.client.on(E.SYSTEM_STOPPING, self._on_system_stopping)
        self.client.on(E.SYSTEM_MODE_CHANGED, self._on_mode_changed)

    def _pipeline_ready(self) -> VoicePipeline:
        """The pipeline is only built in `run`, after `worker.register`/config are settled."""
        if self.pipeline is None:
            raise RuntimeError("voice pipeline not ready (worker has not finished registering)")
        return self.pipeline

    async def _on_tts_speak(self, payload: dict[str, Any], _req: Any = None) -> dict[str, Any]:
        try:
            request = TtsRequest.model_validate(payload)
        except ValidationError as exc:
            raise ValueError(f"invalid TtsRequest: {exc.errors()[0]['msg']}") from exc
        if self.status.killed:
            return {"ok": False, "utterance_id": request.utterance_id, "reason": "safe_mode"}
        pipeline = self._pipeline_ready()
        task = asyncio.create_task(pipeline.say(request), name=f"say-{request.utterance_id}")
        self._say_tasks.add(task)
        task.add_done_callback(self._say_tasks.discard)
        task.add_done_callback(lambda done: self._say_task_done(request.utterance_id, done))
        return {"ok": True, "utterance_id": request.utterance_id, "accepted": True}

    def _say_task_done(self, utterance_id: str, task: asyncio.Task[None]) -> None:
        """Report a say-task that died before the pipeline could emit its own terminal event.

        `tts.speak` answers `accepted` immediately, so the caller waits for `tts.finished`. A
        crashed task that never emits one leaves it waiting forever.
        """
        if task.cancelled():
            return
        exc = task.exception()
        if exc is None:
            return
        log.error("worker.say_failed", utterance_id=utterance_id, error=loggable_error(exc))
        self._spawn_emit(
            E.TTS_FINISHED,
            {"utterance_id": utterance_id, "ok": False, "reason": type(exc).__name__},
        )

    def _spawn_emit(self, name: str, payload: dict[str, Any]) -> None:
        """Emit from a done-callback, which cannot await."""
        task = asyncio.get_running_loop().create_task(self.emit(name, payload), name="worker-emit")
        self._emit_tasks.add(task)
        task.add_done_callback(self._emit_tasks.discard)

    async def _on_tts_stop(self, payload: dict[str, Any], _req: Any = None) -> dict[str, Any]:
        """Stop what is playing *and* every sentence already accepted for this turn.

        `tts.speak` answers at once and plays from a task, so by the time the core stops a turn
        several of its sentences may sit in the pipeline waiting for the one that is playing. The
        pipeline's interruption ends that whole generation; sentences the core sends afterwards
        (the next turn) are a new generation and play.
        """
        await self._pipeline_ready().interrupt(reason=str(payload.get("reason", "stop")))
        return {"ok": True}

    async def _on_stt_transcribe(self, payload: dict[str, Any], _req: Any = None) -> dict[str, Any]:
        if self.stt is None:
            raise RuntimeError("stt engine not loaded")
        # Reading and decoding a WAV file is blocking I/O; the worker's loop also carries the
        # audio path, so it never does that itself.
        audio, rate = await asyncio.to_thread(decode_audio_ref, payload)
        language = str(payload.get("language", "auto") or "auto")
        transcript: Transcript = await self.stt.transcribe(audio, rate, language=language)
        return transcript.model_dump(mode="json")

    async def _on_voice_ptt(self, payload: dict[str, Any], _req: Any = None) -> dict[str, Any]:
        await self._pipeline_ready().push_to_talk(bool(payload.get("pressed", False)))
        return {"ok": True}

    async def _on_voice_mute(self, payload: dict[str, Any], _req: Any = None) -> dict[str, Any]:
        self._mute_requests += 1
        self._mute_wanted = bool(payload.get("muted", True))
        if self.pipeline is not None:  # still loading: `run` applies it before the start
            await self.pipeline.set_muted(self._mute_wanted)
        return {"ok": True}

    async def _on_voice_latency(self, _payload: dict[str, Any], _req: Any = None) -> dict[str, Any]:
        """P50/P95 of the last turns, from the end of the utterance to the first audio chunk."""
        summary = self._pipeline_ready().latency_summary()
        return {"ok": True, **summary.model_dump(mode="json")}

    async def _on_devices_list(self, _payload: dict[str, Any], _req: Any = None) -> dict[str, Any]:
        """The output devices Settings offers; enumerated here, where the audio stack lives."""
        from nox.voice.audio import output_device_names

        return {"outputs": await asyncio.to_thread(output_device_names)}

    async def _on_devices_set(self, payload: dict[str, Any], _req: Any = None) -> dict[str, Any]:
        """Switch the private/stream output devices live (Settings -> Voice)."""
        output = self.audio_output
        if output is None or not hasattr(output, "set_devices"):
            return {"ok": False, "reason": "no audio output in this worker"}
        private = str(payload.get("private_device", ""))
        output.set_devices(
            private_device=private, stream_device=str(payload.get("stream_device", ""))
        )
        if self.capture_chain is not None:
            self.capture_chain.guard.set_device(private)
        return {"ok": True}

    async def _on_language_set(self, payload: dict[str, Any], _req: Any = None) -> dict[str, Any]:
        """Listen for another language from the next utterance on (the interface language
        changed while recognition follows it)."""
        language = payload.get("language")
        config = getattr(self.pipeline, "config", None)
        if language not in ("de", "en") or not isinstance(config, PipelineConfig):
            return {"ok": False}
        config.language = language
        return {"ok": True}

    async def _on_patience_set(self, payload: dict[str, Any], _req: Any = None) -> dict[str, Any]:
        """How long to wait at a pause changed: apply it to the running microphone."""
        apply = getattr(self.pipeline, "set_patience", None)
        learn, adjust_ms = payload.get("learn"), payload.get("adjust_ms")
        if apply is None or not isinstance(learn, bool) or type(adjust_ms) is not int:
            return {"ok": False}
        return {"ok": bool(apply(learn=learn, adjust_ms=adjust_ms))}

    async def _on_cue(self, payload: dict[str, Any], _req: Any = None) -> dict[str, Any]:
        """Play one of the short tones; the core decides whether one is wanted at all."""
        play = getattr(self.pipeline, "play_cue", None)
        cue = payload.get("cue")
        if play is None or cue not in CUES or self.status.killed:
            return {"ok": False}
        return {"ok": bool(await play(cue))}

    # ---- inbound events --------------------------------------------------------------------------

    async def _on_kill_switch(self, _env: Envelope) -> None:
        self.status.killed = True
        self.status.status = "safe_mode"
        if self.pipeline is not None:
            await self.pipeline.interrupt(reason="kill_switch")
            await self.pipeline.stop()
        log.warning("worker.kill_switch")

    async def _on_panic(self, _env: Envelope) -> None:
        self.status.microphone_allowed = False
        if self.pipeline is not None:
            await self.pipeline.interrupt(reason="panic")
            await self.pipeline.refresh_gate()

    async def _on_capture_changed(self, env: Envelope) -> None:
        # An event that a newer state (a later event, or the registration reply) has already
        # overtaken is ignored: "allowed" arriving after a newer "not allowed" must not reopen it.
        if not self._capture.apply_event(env.payload):
            log.info("worker.capture_event_overtaken", seq=env.payload.get("seq"))
            return
        self.status.microphone_allowed = self._capture.allows("microphone")
        if self.pipeline is not None:
            await self.pipeline.refresh_gate()

    async def _on_system_stopping(self, _env: Envelope) -> None:
        self._stop.set()

    async def _on_mode_changed(self, env: Envelope) -> None:
        """A game came to the foreground or left it: step back from it, or return to normal."""
        perf = self.voice_config.performance
        game = bool(env.payload.get("game_running", False))
        level = perf.game_priority if game else perf.priority
        if self.priority_setter(level):
            log.info("worker.priority", priority=level, game=game)

    # ---- lifecycle -------------------------------------------------------------------------------

    async def register(self) -> dict[str, Any]:
        payload = {
            "service": self.service,
            "capabilities": list(self.capabilities),
            "pid": os.getpid(),
        }
        asked_on = self._link.generation
        response = await self.client.request("worker.register", payload)
        self._link.ensure_current(asked_on)  # a reply of a lost connection opens nothing
        self.register_response = response
        # Not necessarily applied before every event: the reply resumes this waiting request while
        # each event runs as its own task, so an event sent right after the reply may already have
        # been applied. `CaptureState` keeps both in order by their stamp (epoch, seq): an older
        # reply cannot undo a newer event, and events before the reply could only close.
        self._apply_capture(self.register_response.get("capture"))
        return self.register_response

    def _apply_capture(self, capture: Any) -> None:
        """The core's capture state from `worker.register`. Only an explicit `true` allows the
        microphone; a missing or malformed answer keeps it off. It is the new baseline for the
        order of later events (a restarted core counts from the beginning again)."""
        self._capture.apply_registration(capture)
        allowed = self._capture.allows("microphone")
        self.status.microphone_allowed = allowed
        if not allowed:
            log.info("worker.microphone_not_allowed", answered=isinstance(capture, Mapping))

    def _resolve_config(self, raw: Any) -> VoiceConfig:
        """Validate the `config` the core returned from `worker.register` into a `VoiceConfig`.

        Falls back to the worker's local defaults (with a warning) if the core sent nothing or
        something that fails validation - a malformed config must never crash the worker.
        """
        if not raw:
            return self.default_config
        try:
            return VoiceConfig.model_validate(raw)
        except ValidationError as exc:
            log.warning("worker.config_invalid", error=loggable_error(exc))
            return self.default_config

    async def _heartbeat_loop(self) -> None:
        await heartbeat_loop(
            self.client,
            self._stop,
            status=lambda: self.status.status,
            interval_s=self.heartbeat_s,
            load=self._load_fn,
            extra=self._capture_report,
            service=self.service,
        )

    def _capture_report(self) -> dict[str, Any]:
        """The microphone's state for the heartbeat, so the core's voice health can show it.

        Only once the pipeline has started and while the worker is running: in safe mode (kill
        switch, kill phrase) the pipeline is stopped on purpose, which is not a failing microphone.
        """
        pipeline = self.pipeline
        if pipeline is None or not self._pipeline_started or self.status.status != "running":
            return {}
        status, reason = pipeline.capture_health()
        report: dict[str, Any] = {"capture": str(status), "capture_reason": reason}
        chain = self.capture_chain
        if chain is not None:
            report["capture_hint"] = chain.notes()
        gap = pipeline.latency_summary()
        # Only the gaps health may judge on: recent ones, and none behind a sentence that was
        # deliberately not prepared ahead (a game keeping the machine busy is not a fault).
        if gap.judged_gap_ms is not None:
            report["speech_gap_p95_ms"] = gap.judged_gap_ms.p95
            report["speech_gaps"] = gap.judged_gaps
        return report

    async def run(self) -> None:
        # connect -> worker.register -> apply the core's config -> only then build and load the
        # engines -> worker.ready. Health reports us `limited` ("worker starting") in between.
        self._register_handlers()
        await self._connect_with_retry()
        await self.client.subscribe(
            ["security.*", "privacy.*", "system.stopping", "system.mode_changed"]
        )
        await register_first(
            self._link,
            self.register,
            attempts=REREGISTER_ATTEMPTS,
            backoff_s=self.reregister_backoff_s,
            backoff_max_s=REREGISTER_BACKOFF_MAX_S,
        )
        self._ran_once = True
        self._heartbeat_task = asyncio.create_task(self._heartbeat_loop(), name="worker-heartbeat")
        self.voice_config = self._resolve_config(self.register_response.get("config"))
        if self._component_loader is not None:
            self.stt, self.tts = await self._component_loader(self.voice_config)
        self.pipeline = self._pipeline_factory(self.emit, self.capture_allowed, self.voice_config)
        self.status.status = "running"
        # A `voice.mute` that came while the engines loaded is newer than the registration reply,
        # and either must be in force before the start opens the microphone.
        await self._apply_mute(self.register_response, 0)
        if self._mute_wanted is not None:
            await self.pipeline.set_muted(self._mute_wanted)
        await self.pipeline.start()
        self._pipeline_started = True
        await self._report_ready()
        log.info("worker.running", service=self.service, capabilities=list(self.capabilities))
        try:
            await self._stop.wait()
        finally:
            await self.shutdown()

    def on_connection_change(self, connected: bool) -> None:
        """IpcClient reconnect hook (sync, called from the client's loop). After the core dropped
        us (restart, stalled hub) the new session knows nothing about this worker: register again
        and, if the pipeline already runs, report ready again.

        Without a core nobody can say whether the microphone is still allowed (the user may have
        switched it off while the core restarted), so a lost connection closes it until the new
        registration answers."""
        self._link.changed(connected)
        if not connected:
            self._close_capture_while_disconnected()
            return
        if not self._ran_once:
            return
        pending = self._reregister_task
        if pending is not None and not pending.done():
            # Rapid reconnects would otherwise race two `worker.register` calls against each
            # other; the one already in flight covers this reconnect too.
            return
        self._reregister_task = asyncio.get_running_loop().create_task(
            self._reregister(), name="worker-reregister"
        )

    def _close_capture_while_disconnected(self) -> None:
        self._capture.close()
        self.status.microphone_allowed = False
        pipeline = self.pipeline
        if pipeline is None:
            return
        # The hook is synchronous; the task is tracked with the emit tasks so shutdown awaits it.
        task = asyncio.get_running_loop().create_task(
            pipeline.refresh_gate(), name="worker-gate-close"
        )
        self._emit_tasks.add(task)
        task.add_done_callback(self._emit_tasks.discard)

    async def _report_ready(self) -> None:
        asked = self._mute_requests
        answer = await self.client.request(
            "worker.ready", {"service": self.service, **self.engine_report}
        )
        await self._apply_mute(answer, asked)

    async def _apply_mute(self, reply: Mapping[str, Any], asked: int) -> None:
        """The core's mute state from a `worker.register` or `worker.ready` reply. A `voice.mute`
        that arrived since `asked` is newer than the reply and stays."""
        muted = reply.get("muted")
        if isinstance(muted, bool) and self.pipeline is not None and asked == self._mute_requests:
            await self.pipeline.set_muted(muted)

    async def _reregister(self) -> None:
        """Register again after a reconnect, a few times with backoff if the core does not answer.

        The microphone stays closed until a registration succeeds (and the heartbeat says so,
        `mic_not_allowed`). After the last attempt the worker stays deaf until the next reconnect
        instead of retrying forever against a core that keeps refusing."""
        delay = self.reregister_backoff_s
        attempt, seen = 0, self._link.generation
        while True:
            attempt += 1
            asked_on = self._link.generation
            try:
                await self.client.subscribe(
                    ["security.*", "privacy.*", "system.stopping", "system.mode_changed"]
                )
                await self.register()
            except Exception as exc:  # noqa: BLE001 - retried below, deaf meanwhile
                if seen != self._link.generation:
                    # This task also covers the newer connection, which gets its own tries.
                    seen, attempt = self._link.generation, 0
                last = attempt == REREGISTER_ATTEMPTS
                log.warning(
                    "worker.reregister_failed",
                    error=loggable_error(exc),
                    attempt=attempt,
                    retry_in_s=None if last else delay,
                )
                if last:
                    return
                await asyncio.sleep(delay)
                delay = min(delay * 2, REREGISTER_BACKOFF_MAX_S)
                continue
            try:
                if self.pipeline is not None:
                    await self._apply_mute(self.register_response, self._mute_requests)
                    await self.pipeline.refresh_gate()  # the capture state the new session sent
                if self.status.status == "running":
                    await self._report_ready()
                log.info("worker.reregistered", service=self.service, attempt=attempt)
            except Exception as exc:  # noqa: BLE001 - registered; the next reconnect reports again
                log.warning("worker.ready_after_reregister_failed", error=loggable_error(exc))
            if self._link.generation == asked_on:
                return
            # The connection changed meanwhile, and this task covers the new one too.
            seen, attempt = self._link.generation, 0

    async def _connect_with_retry(self) -> None:
        """The core spawns us while it is still booting (extensions import OpenCV and friends
        synchronously), so a hub that does not answer yet is retried with backoff until
        `connect_deadline_s`; non-retryable errors (bad token, protocol) surface at once."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.connect_deadline_s
        delay = self.connect_backoff_s
        while True:
            try:
                await self.client.connect()
                return
            except IpcError as exc:
                if not exc.retryable or loop.time() + delay > deadline:
                    raise
                log.warning("worker.connect_retry", error=loggable_error(exc), retry_in_s=delay)
            await asyncio.sleep(delay)
            delay = min(delay * 2, 5.0)

    def request_stop(self) -> None:
        self._stop.set()

    async def shutdown(self) -> None:
        self.status.status = "stopping"
        self._stop.set()
        if self.pipeline is not None:
            await self.pipeline.stop()
        # Awaited, not just cancelled: a playback task still writing to the IPC channel while it
        # closes underneath produces exactly the kind of shutdown error nobody can reproduce.
        outstanding = [*self._say_tasks, *self._emit_tasks]
        if self._reregister_task is not None and not self._reregister_task.done():
            outstanding.append(self._reregister_task)
        for task in outstanding:
            task.cancel()
        if outstanding:
            await asyncio.gather(*outstanding, return_exceptions=True)
        if self._heartbeat_task is not None:
            self._heartbeat_task.cancel()
            await asyncio.gather(self._heartbeat_task, return_exceptions=True)
            self._heartbeat_task = None
        output = self.audio_output
        if output is not None and hasattr(output, "close"):
            try:
                await output.close()  # the output streams that were kept open between sentences
            except Exception as exc:  # noqa: BLE001 - the process is ending; the system closes them
                log.debug("worker.output_close_failed", error=loggable_error(exc))
        await self.client.close()


# ---- process wiring ----------------------------------------------------------------------------


def apply_priority(level: str) -> bool:
    """Set this process's Windows priority class (`below_normal`, `normal`, `above_normal`).

    Never touches other processes; elsewhere (and on any error) it does nothing and says False.
    """
    if sys.platform != "win32":
        return False
    try:
        import psutil

        classes = {
            "below_normal": psutil.BELOW_NORMAL_PRIORITY_CLASS,
            "normal": psutil.NORMAL_PRIORITY_CLASS,
            "above_normal": psutil.ABOVE_NORMAL_PRIORITY_CLASS,
        }
        psutil.Process().nice(classes[level])
    except Exception as exc:  # noqa: BLE001 - priority is best effort
        log.warning("worker.priority_failed", priority=level, error=loggable_error(exc))
        return False
    return True


def process_load() -> float | None:
    """This process's CPU load as a fraction, or None when psutil cannot measure it.

    None omits the field from the heartbeat. Returning 0.0 instead would report a broken worker
    as a perfectly idle one.
    """
    try:
        import psutil

        return float(psutil.Process().cpu_percent(interval=None)) / 100.0
    except Exception as exc:  # noqa: BLE001 - load is diagnostic, never a reason to fail
        log.info("worker.load_unavailable", error=loggable_error(exc))
        return None


def pipeline_config_from(voice: VoiceConfig) -> PipelineConfig:
    return PipelineConfig(
        wake_word=voice.stt.wake_word,
        language=resolve_stt_language(voice.stt.language),
        barge_in=voice.barge_in,
        listening_mode=voice.stt.listening_mode,
        prefetch_sentences=voice.tts.prefetch_sentences,
        prefetch_buffer_s=voice.tts.prefetch_buffer_s,
        edge_fade_ms=voice.tts.edge_fade_ms,
        trim_silence=voice.tts.trim_silence,
        silence_threshold_db=voice.tts.silence_threshold_db,
        normalize_text=voice.tts.normalize_text,
        barge_in_min_ms=voice.barge_in_min_ms,
        barge_in_min_db=voice.barge_in_min_db,
        echo_tail_ms=voice.echo.tail_ms,
        end_silence_ms=voice.vad.end_silence_ms,
    )


def build_wake_gate(voice: VoiceConfig) -> WakeGate:
    """The acoustic gate in front of Whisper; degrades to text matching on its own."""
    from nox.voice.models import engine_models_dir
    from nox.voice.stt.wake_gate import WakeGateConfig, build_detector

    detector = build_detector(
        engine=voice.stt.wake_word_engine,
        models_dir=engine_models_dir("openwakeword", voice.models_dir),
        model=voice.stt.wake_word_model,
    )
    return WakeGate(
        detector=detector,
        config=WakeGateConfig(
            threshold=voice.stt.wake_word_threshold,
            wake_window_s=voice.stt.wake_window_s,
            conversation_window_s=voice.stt.conversation_window_s,
            kill_watchdog=voice.stt.kill_phrase_watchdog,
            kill_watchdog_max_ms=voice.stt.kill_watchdog_max_ms,
        ),
    )


def build_components(voice: VoiceConfig, *, service: str) -> dict[str, Any]:
    """Instantiate engines and devices for a service (models are loaded later, asynchronously)."""
    from nox.voice.audio import SoundDeviceInput, SoundDeviceOutput
    from nox.voice.models import engine_models_dir
    from nox.voice.stt.faster_whisper_engine import FasterWhisperStt

    caps = SERVICES[service]
    components: dict[str, Any] = {
        "audio_in": SoundDeviceInput(),
        "audio_out": SoundDeviceOutput(
            private_device=voice.channels.private_device,
            stream_device=voice.channels.stream_device,
            volume=voice.tts.volume,
        ),
        "stt": None,
        "tts": None,
    }
    if "stt" in caps:
        components["stt"] = FasterWhisperStt(
            model_size=voice.stt.model,
            device=voice.stt.device,
            models_dir=str(engine_models_dir("faster-whisper", voice.models_dir)),
            vocabulary=(voice.stt.wake_word, *voice.stt.vocabulary),
            cpu_threads=voice.performance.cpu_threads,
        )
    if "tts" in caps:
        if voice.tts.engine == "kokoro":
            from nox.voice.tts.kokoro_engine import DEFAULT_VOICES as KOKORO_VOICES
            from nox.voice.tts.kokoro_engine import KokoroTts

            voices = dict.fromkeys(KOKORO_VOICES, voice.tts.voice) if voice.tts.voice else None
            components["tts"] = KokoroTts(
                voices=voices,
                models_dir=engine_models_dir("kokoro", voice.models_dir),
                rate=voice.tts.rate,
            )
        elif voice.tts.engine == "supertonic":
            from nox.voice.tts.supertonic_engine import DEFAULT_VOICES as SUPERTONIC_VOICES
            from nox.voice.tts.supertonic_engine import SupertonicTts

            voices = dict.fromkeys(SUPERTONIC_VOICES, voice.tts.voice) if voice.tts.voice else None
            components["tts"] = SupertonicTts(
                voices=voices,
                models_dir=engine_models_dir("supertonic", voice.models_dir),
                rate=voice.tts.rate,
                steps=voice.tts.steps,
            )
        else:
            components["tts"] = build_piper(voice)
    return components


def build_piper(voice: VoiceConfig, *, configured_voice: bool = True) -> Any:
    """Piper, the default engine and the fallback for every other one.

    As a fallback (`configured_voice=False`) it ignores `voice.tts.voice`: that names a voice of the
    engine that failed, which Piper would not have either.
    """
    from nox.voice.models import engine_models_dir
    from nox.voice.tts.piper_engine import PiperTts

    voices = {"de": voice.tts.voice} if configured_voice and voice.tts.voice else None
    return PiperTts(
        voices=voices,
        models_dir=engine_models_dir("piper", voice.models_dir),
        rate=voice.tts.rate,
    )


async def load_tts(tts: Any, voice: VoiceConfig) -> Any:
    """Load the configured TTS engine; if it is not Piper and cannot load, speak with Piper.

    A missing model, a missing optional extra or an unknown voice must not leave Nox mute. The
    fallback reports `limited` with the reason (`FallbackTts`); if Piper cannot load either, the
    original error is raised.
    """
    try:
        await tts.load()
        return tts
    except Exception as exc:
        if tts.id in ("piper", "none"):
            raise
        reason = loggable_error(exc)
        log.warning("tts.fallback", wanted=tts.id, using="piper", reason=reason)
        from nox.voice.tts.fallback import FallbackTts

        piper = build_piper(voice, configured_voice=False)
        try:
            await piper.load()
        except Exception:
            log.warning("tts.fallback_failed", wanted=tts.id, using="piper")
            raise exc from None
        return FallbackTts(piper, wanted=tts.id, reason=reason)


class _NoEngine:
    """Placeholder for a capability this worker does not host; fails loudly if used."""

    id = "none"
    sample_rate = 16000

    async def health(self) -> tuple[Any, str]:
        from nox.core.events import HealthStatus

        return HealthStatus.UNAVAILABLE, "not hosted by this worker"

    async def load(self) -> None:
        return None

    async def unload(self) -> None:
        return None

    async def transcribe(
        self, audio: Any, sample_rate: int, *, language: str = "auto"
    ) -> Transcript:
        raise RuntimeError("stt is not hosted by this worker")

    def synthesize(self, request: TtsRequest) -> Any:
        raise RuntimeError("tts is not hosted by this worker")


async def load_engines(stt: Any, tts: Any, voice: VoiceConfig) -> tuple[Any, Any, dict[str, str]]:
    """Load both engines, and stay up without the one that will not load.

    A worker that died here took the working half with it - a missing speech model left Nox mute
    as well - and nothing starts it again. The third value goes to the core in `worker.ready`, so
    the health line can say what is missing (`nox.voice.engine_status`).
    """
    from nox.voice.tts.fallback import FallbackTts

    speech: SpeechState = "ok"
    hearing: HearingState = "ok"
    try:
        await stt.load()
    except Exception as exc:  # noqa: BLE001 - reported to the user instead of ending the worker
        hearing = hearing_state_for(exc)
        log.error("worker.cannot_hear", role="stt", error=loggable_error(exc))
        stt = _NoEngine()
    try:
        tts = await load_tts(tts, voice)
        if isinstance(tts, FallbackTts):
            speech = "fallback"
    except Exception as exc:  # noqa: BLE001 - same
        speech = "none"
        log.error("worker.cannot_speak", error=loggable_error(exc))
        tts = _NoEngine()
    report: dict[str, str] = {"speech": speech, "hearing": hearing}
    if hearing != "ok":
        report["stt_model"] = voice.stt.model
    return stt, tts, report


@dataclass(slots=True)
class _Devices:
    """The audio devices `load_components` built, handed to the pipeline factory that follows it.

    The two run at different points of the worker's boot (devices before `worker.register`
    resolves, the pipeline after), so the factory needs somewhere to pick them up.
    """

    audio_in: Any = None
    audio_out: Any = None


async def run_worker(service: str, hub_url: str, token: str, voice_cfg: VoiceConfig) -> int:
    """`connect -> worker.register -> apply config -> build and load engines -> worker.ready`.

    Engines are built from whatever `VoiceConfig` the core hands back on `worker.register`
    (falling back to `voice_cfg`, the local default, if that config is missing or invalid) - never
    from `voice_cfg` directly - so devices and models always reflect the core's merged config.

    Returns 0 for a clean stop and 1 when the worker ended abnormally, so the supervisor can tell
    a requested shutdown from a crash.
    """
    from nox.ipc.client import IpcClient
    from nox.voice.audio import input_device_names

    devices = _Devices()

    async def load_components(cfg: VoiceConfig) -> tuple[Any, Any]:
        components = build_components(cfg, service=service)
        stt, tts, worker.engine_report = await load_engines(
            components["stt"] or _NoEngine(), components["tts"] or _NoEngine(), cfg
        )
        devices.audio_in = components["audio_in"]
        devices.audio_out = components["audio_out"]
        worker.audio_output = devices.audio_out
        return stt, tts

    def factory(emit: Emit, capture_allowed: Callable[[], bool], cfg: VoiceConfig) -> VoicePipeline:
        if devices.audio_in is None or devices.audio_out is None:
            raise RuntimeError("pipeline factory called before the audio devices were built")
        pipeline_config = pipeline_config_from(cfg)
        chain = build_capture_chain(
            cfg,
            sample_rate=devices.audio_in.sample_rate,
            end_silence_ms=pipeline_config.end_silence_ms,
            max_utterance_ms=pipeline_config.max_utterance_ms,
            min_utterance_ms=pipeline_config.min_utterance_ms,
            frame_ms=getattr(devices.audio_in, "frame_ms", 30),
        )
        pipeline = DefaultVoicePipeline(
            audio_in=devices.audio_in,
            audio_out=devices.audio_out,
            stt=worker.stt,
            tts=worker.tts,
            emit=emit,
            capture_allowed=capture_allowed,
            config=pipeline_config,
            segmenter=chain.segmenter,
            barge_threshold=chain.guard.barge_threshold,
            echo_possible=chain.echo_possible,
            wake_gate=build_wake_gate(cfg),
            patience=Patience(
                base_ms=pipeline_config.end_silence_ms,
                learn=cfg.patience.learn,
                adjust_ms=cfg.patience.adjust_ms,
                store=Path(cfg.patience.store) if cfg.patience.store else None,
                kill_watchdog_max_ms=cfg.stt.kill_watchdog_max_ms,
            ),
            input_devices=input_device_names,
            prefetch_allowed=ResourceGate(cfg.tts.prefetch_cpu_ceiling, SystemLoad()).free,
        )
        worker.capture_chain = chain
        return pipeline

    client = IpcClient(
        hub_url,
        token,
        "worker",
        f"worker:{service}",
        client_version="0.1.0",
        reconnect=True,
        on_connection_change=lambda connected: worker.on_connection_change(connected),
    )
    worker = VoiceWorker(
        client=client,
        service=service,
        pipeline_factory=factory,
        load_fn=process_load,
        default_config=voice_cfg,
        component_loader=load_components,
    )
    try:
        await worker.run()
    except (KeyboardInterrupt, asyncio.CancelledError):
        await worker.shutdown()
        return 1
    return 0


async def run_selftest(voice_cfg: VoiceConfig, *, seconds: float = 3.0) -> int:
    """Manual validation: devices, model load, TTS to the default device, 3 s mic transcription."""
    from nox.voice.audio import list_devices

    echo = typer.echo
    echo("== devices ==")
    for dev in list_devices():
        if dev["hostapi"] != "Windows WASAPI":
            continue
        flags = ("IN " if dev["inputs"] != "0" else "   ") + (
            "OUT" if dev["outputs"] != "0" else "   "
        )
        default = (
            " (default)"
            if dev["default_input"] == "True" or dev["default_output"] == "True"
            else ""
        )
        echo(f"  [{dev['index']:>2}] {flags} {dev['name']}{default}")
    components = build_components(voice_cfg, service="voice")
    stt, tts = components["stt"], components["tts"]
    audio_in, audio_out = components["audio_in"], components["audio_out"]
    echo("== models ==")
    t0 = time.perf_counter()
    await stt.load()
    echo(f"  stt {stt.id} {stt.model_size}: {stt.load_time_ms:.0f} ms")
    tts = await load_tts(tts, voice_cfg)
    echo(
        f"  tts {tts.id} {tts.loaded_voices}: {tts.load_time_ms:.0f} ms "
        f"(total {time.perf_counter() - t0:.1f} s)"
    )
    for name, engine in (("stt", stt), ("tts", tts)):
        status, reason = await engine.health()
        echo(f"  {name} health: {status} ({reason})")
    gate = build_wake_gate(voice_cfg)
    gate_status, gate_reason = gate.health()
    echo(f"  wake gate: {gate.detector.id} -> {gate_status} ({gate_reason})")
    echo(f"  listening mode: {voice_cfg.stt.listening_mode}")

    events: list[tuple[str, dict[str, Any]]] = []

    async def emit(name: str, payload: dict[str, Any]) -> None:
        events.append((name, payload))
        echo(f"  event {name} {payload if name != E.VOICE_TRANSCRIPT_READY else payload['text']!r}")

    selftest_config = pipeline_config_from(voice_cfg)
    chain = build_capture_chain(
        voice_cfg,
        sample_rate=audio_in.sample_rate,
        end_silence_ms=selftest_config.end_silence_ms,
        max_utterance_ms=selftest_config.max_utterance_ms,
        min_utterance_ms=selftest_config.min_utterance_ms,
    )
    echo(f"  speech detection: {chain.vad.health()[1]}")
    pipeline = DefaultVoicePipeline(
        audio_in=audio_in,
        audio_out=audio_out,
        stt=stt,
        tts=tts,
        emit=emit,
        capture_allowed=lambda: True,
        config=selftest_config,
        segmenter=chain.segmenter,
        barge_threshold=chain.guard.barge_threshold,
        echo_possible=chain.echo_possible,
        wake_gate=gate,
    )
    echo("== tts ==")
    t0 = time.perf_counter()
    await pipeline.say(
        TtsRequest(utterance_id="selftest", text="Hallo, ich bin Nox.", language="de")
    )
    echo(f"  spoken in {time.perf_counter() - t0:.2f} s")
    echo(f"== stt: speak now ({seconds:.0f} s) ==")
    await audio_in.start()
    await audio_in.set_enabled(True)
    frames: list[np.ndarray] = []
    deadline = time.perf_counter() + seconds
    async for frame in audio_in.frames():
        frames.append(frame)
        if time.perf_counter() >= deadline:
            break
    await audio_in.stop()
    audio = np.concatenate(frames) if frames else np.zeros(0, dtype=np.float32)
    heard_in = resolve_stt_language(voice_cfg.stt.language)
    transcript = await stt.transcribe(audio, audio_in.sample_rate, language=heard_in)
    echo(
        f"  {transcript.duration_ms} ms audio -> {transcript.latency_ms} ms, "
        f"lang={transcript.language}, "
        f"conf={transcript.confidence:.2f}: {transcript.text!r}"
    )
    await stt.unload()
    await tts.unload()
    return 0


#: Mounted by the top-level CLI as `nox voice ...` (`app.add_typer(voice_app, name="voice")`).
voice_app = typer.Typer(help="Voice models and self-test.", no_args_is_help=True)


@voice_app.command("download-kokoro")
def voice_download_kokoro(
    models_dir: str = typer.Option("", help="override voice.models_dir"),
    force: bool = typer.Option(False, "--force", help="re-download even if the files exist"),
) -> None:
    """Download the Kokoro v1.0 TTS model files (~354 MB). Never happens automatically."""
    from nox.voice.models import download_kokoro, engine_models_dir

    code = download_kokoro(engine_models_dir("kokoro", models_dir), echo=typer.echo, force=force)
    raise typer.Exit(code)


@voice_app.command("download-supertonic")
def voice_download_supertonic(
    models_dir: str = typer.Option("", help="override voice.models_dir"),
    force: bool = typer.Option(False, "--force", help="re-download even if the files exist"),
) -> None:
    """Download the Supertonic 3 TTS model files (~400 MB, OpenRAIL-M). Never automatic."""
    from nox.voice.models import download_supertonic, engine_models_dir

    target = engine_models_dir("supertonic", models_dir)
    raise typer.Exit(download_supertonic(target, echo=typer.echo, force=force))


@voice_app.command("setup")
def voice_setup(
    yes: bool = typer.Option(False, "--yes", "-y", help="do not ask before the download"),
) -> None:
    """Download the speech-recognition model and the configured TTS engine's files (asks first)."""
    from nox.entrypoints import build_config
    from nox.voice.model_setup import configured_models_root, run_voice_setup, run_whisper_setup

    config = build_config(None, None)
    root = configured_models_root(config.voice.models_dir, config.paths.data_dir)
    ask = None if yes else (lambda question: typer.confirm(question, default=True))
    whisper_code = run_whisper_setup(
        model=str(config.voice.stt.model),
        directory=root / "faster-whisper",
        privacy_mode=config.privacy.mode,
        language=config.identity.ui_language,
        echo=typer.echo,
        confirm=ask,
    )
    code = run_voice_setup(
        configured_engine=config.voice.tts.engine,
        root=root,
        privacy_mode=config.privacy.mode,
        language=config.identity.ui_language,
        echo=typer.echo,
        confirm=ask,
    )
    raise typer.Exit(whisper_code or code)


@voice_app.command("selftest")
def voice_selftest() -> None:
    """Devices, model load, TTS playback and a 3 s microphone transcription (no hub)."""
    raise typer.Exit(asyncio.run(run_selftest(VoiceConfig())))


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(prog="python -m nox.worker", description="Nox voice worker")
    ap.add_argument("--service", choices=sorted(SERVICES), default="voice")
    ap.add_argument("--hub-url", default=os.environ.get("NOX_HUB_URL", DEFAULT_HUB_URL))
    ap.add_argument(
        "--selftest", action="store_true", help="devices, models, TTS + 3 s mic; no hub"
    )
    ap.add_argument(
        "--download-kokoro",
        action="store_true",
        help="download the Kokoro TTS model files (~354 MB) into <models_dir>/kokoro",
    )
    ap.add_argument(
        "--download-supertonic",
        action="store_true",
        help="download the Supertonic 3 TTS model files (~400 MB) into <models_dir>/supertonic",
    )
    ap.add_argument(
        "--download-whisper",
        default=None,
        metavar="SIZE",
        help="download the pinned speech-recognition model into <models_dir>/faster-whisper",
    )
    ap.add_argument(
        "--progress-json",
        action="store_true",
        help="with --download-*: one JSON object per line (log, progress, result) for the core",
    )
    ap.add_argument("--models-dir", default=None, help="override voice.models_dir for this run")
    ap.add_argument("--plugin", default=None, help="run as the worker of plugins/<id>")
    ap.add_argument("--stt-model", default=None, help="override voice.stt.model (base|small|...)")
    ap.add_argument("--tts-engine", default=None, choices=["piper", "kokoro", "supertonic"])
    return ap.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if os.environ.get("NOX_WORKER_TOKEN"):
        # Spawned by a core: never outlive it (the job object does this on Windows).
        from nox.core.jobobject import die_with_parent

        die_with_parent()
    if args.plugin:
        # Plugin mode: no audio devices, no priority change, nothing of the voice path is touched.
        from nox.worker.plugin import run_plugin_worker

        plugin_token = os.environ.get("NOX_WORKER_TOKEN", "")
        if len(plugin_token) < 16:
            typer.echo("NOX_WORKER_TOKEN missing (plugins are spawned by the core)", err=True)
            return 2
        return asyncio.run(run_plugin_worker(args.plugin, args.hub_url, plugin_token))
    voice_cfg = VoiceConfig()
    if args.models_dir:
        voice_cfg = voice_cfg.model_copy(update={"models_dir": args.models_dir})
    if args.download_whisper:
        # Started by the core after the click in the dashboard, like the voice files below.
        from nox.voice.model_setup import JsonProgress, download_whisper_with_json_progress
        from nox.voice.models import engine_models_dir

        directory = engine_models_dir("faster-whisper", voice_cfg.models_dir)
        return download_whisper_with_json_progress(args.download_whisper, directory, JsonProgress())
    if args.download_kokoro or args.download_supertonic:
        # User-initiated download from the worker process: no core, no egress guard involved. The
        # core starts it with `--progress-json` after the user clicked "download" in the dashboard.
        from nox.voice.models import download_engine, engine_models_dir

        engine = "kokoro" if args.download_kokoro else "supertonic"
        target = engine_models_dir(engine, voice_cfg.models_dir)
        if args.progress_json:
            from nox.voice.model_setup import JsonProgress, download_with_json_progress

            return download_with_json_progress(engine, target, JsonProgress())
        return download_engine(engine, target, echo=typer.echo)
    if args.stt_model:
        voice_cfg = voice_cfg.model_copy(
            update={"stt": voice_cfg.stt.model_copy(update={"model": args.stt_model})}
        )
    if args.tts_engine:
        voice_cfg = voice_cfg.model_copy(
            update={"tts": voice_cfg.tts.model_copy(update={"engine": args.tts_engine})}
        )
    apply_priority(voice_cfg.performance.priority)
    if args.selftest:
        return asyncio.run(run_selftest(voice_cfg))
    token = os.environ.get("NOX_WORKER_TOKEN", "")
    if len(token) < 16:
        typer.echo("NOX_WORKER_TOKEN missing (workers are spawned by the core)", err=True)
        return 2
    return asyncio.run(run_worker(args.service, args.hub_url, token, voice_cfg))
