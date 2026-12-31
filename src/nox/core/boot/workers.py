"""Spawning and tracking the worker processes, and speaking through the voice one.

A worker is a separate process that connects back to the hub with a one-time token and declares
the services it provides. `WorkerRestarter` starts one again whose process ended on
its own. The core tracks three things per worker: the process, the hub client id
it authenticated as, and whether it has finished loading. The last one matters for health: a
worker that has registered but is still loading its engines is `limited`, not `available`.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import subprocess
import time
from collections import deque
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from nox.core.events import HealthStatus
from nox.core.jobobject import JobObject
from nox.core.logging import get_logger
from nox.ipc.errors import IpcError
from nox.ipc.server import IpcHub
from nox.ipc.tokens import TokenStore
from nox.plugins.manager import worker_environment
from nox.util.proc import descendants_of, kill_processes, kill_with_children
from nox.voice.base import TtsRequest

log = get_logger(__name__)

__all__ = [
    "RESTART_DELAYS_S",
    "RESTART_WINDOW_S",
    "WorkerProcess",
    "WorkerRestarter",
    "WorkerSpeaker",
    "WorkerSupervisor",
]

#: How long a worker gets to exit after being asked to terminate, before it is killed.
TERMINATE_GRACE_S = 2.0
#: The wait before each restart of a worker that ended on its own; their number is how many
#: restarts there are within `RESTART_WINDOW_S`.
RESTART_DELAYS_S: tuple[float, ...] = (1.0, 5.0, 30.0)
RESTART_WINDOW_S = 600.0
WATCH_INTERVAL_S = 1.0
#: A report that takes longer is dropped, so it cannot hold the watch up.
REPORT_TIMEOUT_S = 10.0

#: What a worker inherits from the core besides `worker_environment`: where the configuration is,
#: the sound system, the graphics card and what the system says about itself. Nothing else of the
#: core's environment reaches it - keys and tokens of other programs included.
_WORKER_ENV = (
    "NOX_CONFIG_DEFAULTS",
    "NOX_REPO_ROOT",
    "PYTHON_KEYRING_BACKEND",
    "VIRTUAL_ENV",
    "USER",
    "USERNAME",
    "LOGNAME",
    "TZ",
    # sound and the session it runs in
    "PULSE_SERVER",
    "PULSE_COOKIE",
    "PULSE_RUNTIME_PATH",
    "PIPEWIRE_REMOTE",
    "PIPEWIRE_RUNTIME_DIR",
    "ALSA_CONFIG_PATH",
    "AUDIODEV",
    "DBUS_SESSION_BUS_ADDRESS",
    "DISPLAY",
    "WAYLAND_DISPLAY",
    "XAUTHORITY",
    # speech models and the hardware that runs them
    "CUDA_PATH",
    "CUDA_VISIBLE_DEVICES",
    "LD_LIBRARY_PATH",
    "OMP_NUM_THREADS",
    "HF_HOME",
    "HF_HUB_CACHE",
    "HF_HUB_OFFLINE",
    # Windows
    "WINDIR",
    "OS",
    "PROCESSOR_ARCHITECTURE",
    "NUMBER_OF_PROCESSORS",
    "PROGRAMFILES",
    "PROGRAMFILES(X86)",
    "PROGRAMW6432",
    "COMMONPROGRAMFILES",
    "PUBLIC",
)


def _inherited_environment() -> dict[str, str]:
    env = worker_environment()
    env.update({name: os.environ[name] for name in _WORKER_ENV if name in os.environ})
    return env


@dataclass
class WorkerProcess:
    """One worker.

    `process` is None when the worker connected without being spawned here; `client_id` is set
    once it has authenticated; `registered` fires when it reports itself ready.
    """

    service: str
    process: subprocess.Popen[bytes] | None
    client_id: str | None = None
    registered: asyncio.Event = field(default_factory=asyncio.Event)
    #: What the worker last said about its microphone (voice worker only): `(status, reason)`.
    capture: tuple[HealthStatus, str] | None = None
    #: A note about the input side that is not a failure (loudspeakers: "headphones recommended",
    #: the energy detector in use). Shown with the voice health line, never turns it `limited`.
    capture_hint: str = ""
    #: What the worker last said about the silence between sentences (voice worker only):
    #: `(95th percentile in ms, how many gaps it is over)`; None until there is a gap.
    speech_gap: tuple[float, int] | None = None
    #: Which engines the voice worker could load, as of its last `worker.ready`.
    speech: str = "ok"
    hearing: str = "ok"
    stt_model: str = ""


class WorkerSpeaker:
    """The orchestrator's speaker, forwarding text-to-speech to the voice worker over the hub."""

    def __init__(
        self,
        hub: IpcHub,
        client_id: Callable[[], str | None],
        *,
        screen: Callable[[TtsRequest], TtsRequest | None] | None = None,
    ) -> None:
        self._hub = hub
        self._client_id = client_id
        #: The stream guard (`nox.stream.outgoing`): every sentence passes it on its way out.
        self._screen = screen

    @property
    def ready(self) -> bool:
        """Whether a voice worker is there; without one `say` returns without a sound."""
        return self._client_id() is not None

    async def say(self, request: TtsRequest) -> None:
        client_id = self._client_id()
        if client_id is None:
            log.info("speaker.no_voice_worker", utterance_id=request.utterance_id)
            return
        if self._screen is not None:
            try:
                screened = self._screen(request)
            except Exception as exc:  # noqa: BLE001 - unchecked words are not said
                log.warning("speaker.screen_failed", error=type(exc).__name__)
                return
            if screened is None:
                return
            request = screened
        await self._hub.request(
            client_id, "tts.speak", request.model_dump(mode="json"), timeout=120.0
        )

    async def interrupt(self, *, reason: str) -> None:
        client_id = self._client_id()
        if client_id is None:
            return
        with contextlib.suppress(IpcError):
            await self._hub.request(client_id, "tts.stop", {"reason": reason}, timeout=2.0)


class WorkerSupervisor:
    """Owns the worker processes of one core: spawn, look up, register, terminate."""

    def __init__(
        self,
        *,
        job: JobObject,
        command: Sequence[str],
        cwd: Path,
        hub_url: Callable[[], str],
        data_dir: Path,
    ) -> None:
        self._tokens: TokenStore | None = None
        self._job = job
        self._command = list(command)
        self._cwd = cwd
        self._hub_url = hub_url
        self._data_dir = data_dir
        self._workers: dict[str, WorkerProcess] = {}

    @property
    def job(self) -> JobObject:
        """The job object every spawned worker is assigned to, so none outlives the core."""
        return self._job

    def use_tokens(self, tokens: TokenStore) -> None:
        """Hand over the token store once the hub exists; no worker can be spawned before that."""
        self._tokens = tokens

    def __contains__(self, service: str) -> bool:
        return service in self._workers

    def get(self, service: str) -> WorkerProcess | None:
        return self._workers.get(service)

    def all(self) -> Iterable[WorkerProcess]:
        return list(self._workers.values())

    def client_id(self, service: str) -> str | None:
        """The hub client id of a worker that is registered *and* ready, else None."""
        worker = self._workers.get(service)
        return worker.client_id if worker and worker.registered.is_set() else None

    def note_capture(self, worker: WorkerProcess, status: str, reason: str, hint: str = "") -> bool:
        """Record the microphone state from a heartbeat; True when it differs from the last one.

        An empty or unknown status clears it: the worker is not reporting one (it has no
        microphone, or has not started capturing), which is not a failure. The hint is kept only
        alongside a status.
        """
        try:
            report = (HealthStatus(status), reason) if status else None
        except ValueError:
            report = None
        note = hint if report is not None else ""
        if report == worker.capture and note == worker.capture_hint:
            return False
        worker.capture = report
        worker.capture_hint = note
        return True

    def note_speech_gap(self, worker: WorkerProcess, p95_ms: float | None, gaps: int) -> None:
        """Record the sentence-gap summary from a heartbeat (nothing to report: None)."""
        worker.speech_gap = None if p95_ms is None or gaps <= 0 else (p95_ms, gaps)

    def exit_code(self, service: str) -> int | None:
        """The exit code of a worker spawned here whose process has ended, else None."""
        worker = self._workers.get(service)
        return None if worker is None or worker.process is None else worker.process.poll()

    def forget(self, service: str) -> None:
        """Drop the entry of a worker whose process has ended."""
        self._workers.pop(service, None)

    def spawn(self, service: str) -> bool:
        """Make sure there is a worker process; False when it could not be started.

        One that runs, or is connected, is left as it is: there is never a second one."""
        if self._tokens is None:
            log.error("worker.spawn_before_ipc", service=service)
            return False
        if self._alive(service):
            log.info("worker.already_running", service=service)
            return True
        env = _inherited_environment()
        env.update(self._tokens.worker_env(f"worker:{service}"))
        env["NOX_HUB_URL"] = self._hub_url()
        env["NOX_DATA_DIR"] = str(self._data_dir)  # the model files live below it
        command = [*self._command, "--service", service]
        try:
            process = subprocess.Popen(  # noqa: S603 - fixed argv, never a shell
                command, env=env, cwd=str(self._cwd)
            )
        except OSError as exc:
            log.error("worker.spawn_failed", service=service, error=str(exc))
            return False
        self._job.assign(process.pid)
        self._workers[service] = WorkerProcess(service=service, process=process)
        log.info("worker.spawned", service=service, pid=process.pid)
        return True

    def _alive(self, service: str) -> bool:
        worker = self._workers.get(service)
        if worker is None:
            return False
        if worker.process is None:  # not spawned here: it is there while it is connected
            return worker.client_id is not None
        return worker.process.poll() is None

    def attach(self, service: str, client_id: str) -> WorkerProcess:
        """Record the hub connection a worker authenticated on."""
        worker = self._workers.get(service)
        if worker is None:
            worker = WorkerProcess(service=service, process=None)
            self._workers[service] = worker
        worker.client_id = client_id
        return worker

    def detach(self, client_id: str) -> WorkerProcess | None:
        """Forget a hub connection that closed.

        The worker is unavailable until it registers again; without this the core kept routing
        speech and push-to-talk to a dead client id.
        """
        for worker in self._workers.values():
            if worker.client_id == client_id:
                worker.client_id = None
                worker.registered.clear()
                worker.capture = None
                worker.capture_hint = ""
                worker.speech_gap = None
                log.warning("worker.disconnected", service=worker.service, client=client_id)
                return worker
        return None

    async def terminate_all(self) -> None:
        workers = list(self._workers.values())
        running = [
            (worker.service, worker.process, descendants_of(worker.process.pid))
            for worker in workers
            if worker.process is not None and worker.process.poll() is None
        ]
        # Every worker is asked at once, so a cancelled stop has left none out.
        for _service, process, _children in running:
            process.terminate()
        try:
            for service, process, _children in running:
                try:
                    await asyncio.wait_for(
                        asyncio.to_thread(process.wait), timeout=TERMINATE_GRACE_S
                    )
                except TimeoutError:
                    log.warning("worker.kill_after_timeout", service=service)
                    kill_with_children(process)
        finally:
            for _service, process, children in running:
                if process.poll() is None:
                    kill_with_children(process)
                kill_processes(children)
        for worker in workers:
            worker.registered.clear()
            worker.client_id = None
            # Only what was ended here goes: one started while this waited stays known.
            if self._workers.get(worker.service) is worker:
                del self._workers[worker.service]


class WorkerRestarter:
    """Starts a worker again whose process ended without Nox ending it.

    Only an ended process counts, not a lost connection. Each restart waits longer than the one
    before; after `len(RESTART_DELAYS_S)` of them within `RESTART_WINDOW_S` the worker stays down.
    While `may_start` says no - Nox is stopped - nothing is started. `report` hears `"exited"`
    once when restarts begin and `"gave_up"` when they end.
    """

    def __init__(
        self,
        workers: WorkerSupervisor,
        service: str,
        *,
        may_start: Callable[[], bool],
        report: Callable[[str], Awaitable[None]],
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._workers = workers
        self._service = service
        self._may_start = may_start
        self._report = report
        self._clock = clock
        self._sleep = sleep
        #: When each restart within the window was made.
        self._restarted: deque[float] = deque()
        #: When the next one is due; None: none is.
        self._due: float | None = None

    def reset(self) -> None:
        """The person asked for the worker: it gets its full number of restarts again."""
        self._restarted.clear()
        self._due = None

    async def run(self) -> None:
        while True:
            await self._sleep(WATCH_INTERVAL_S)
            try:
                await self.check()
            except Exception as exc:  # noqa: BLE001 - the watch must outlive one failed report
                log.warning("worker.watch_failed", error=type(exc).__name__)

    async def check(self) -> None:
        # Deciding and starting happen without an await, so no stop comes in between.
        what = self._step()
        if what is not None:
            async with asyncio.timeout(REPORT_TIMEOUT_S):
                await self._report(what)

    def _step(self) -> str | None:
        now = self._clock()
        code = self._workers.exit_code(self._service)
        if code is not None:
            self._workers.forget(self._service)
            log.warning("worker.exited", service=self._service, code=code)
            if not self._may_start():  # a stop ends workers, and a resume starts them again
                self._due = None
                return None
            return self._plan(now)
        if self._due is None or now < self._due:
            return None
        if self._service in self._workers:  # started elsewhere meanwhile
            self._due = None
            return None
        if not self._may_start():
            return None
        self._due = None
        self._restarted.append(now)
        return None if self._workers.spawn(self._service) else self._plan(now)

    def _plan(self, now: float) -> str | None:
        while self._restarted and now - self._restarted[0] > RESTART_WINDOW_S:
            self._restarted.popleft()
        count = len(self._restarted)
        if count >= len(RESTART_DELAYS_S):
            self._due = None
            log.error("worker.restart_gave_up", service=self._service, restarts=count)
            return "gave_up"
        self._due = now + RESTART_DELAYS_S[count]
        return "exited" if count == 0 else None
