"""The supervisor: an independent watchdog that owns the kill switch.

It spawns the core and the shell, listens on a localhost control port - the token is written to
`paths.runtime_dir/supervisor.token`, readable by the user alone, and passed to the core through an
environment variable, never on a command line - and applies three rules:

* five missed heartbeats -> a graceful restart request, which is a clean shutdown the supervisor
  answers by respawning, never the kill switch,
* ten missed heartbeats -> a hard restart: the process tree is terminated,
* more restarts than `restart_limit` inside `restart_window_s` -> safe mode, because something is
  wrong that restarting does not fix.

Missed-heartbeat accounting only starts `boot_grace_s` after a spawn. A cold boot legitimately
takes tens of seconds, and counting from spawn time restarted cores that were still importing.
Inside the grace only the hard liveness check applies: a process that exited is restarted.

The same grace covers each silence while the core reports `booting` in its heartbeat. Installing
the extensions does disk-bound work, and on a cold machine with a spinning data drive single steps
of it stalled the core's loop for 15 s - long enough for ten missed beats. Restarting a booting
core makes it start that disk-bound work again from the beginning, so the restart never helped;
it only repeated itself. Once the core reports itself started, the normal thresholds apply.

The kill switch - the global hotkey, or the tray over the control channel - sends `sup.kill` to
the core, waits for the acknowledgement and then for the report that the stop has been carried out,
and otherwise - no answer, a failed stop, a deadline missed - terminates the tree and relaunches the
shell in safe mode. A graceful shutdown (`sup.stop`) asks the core to run its own shutdown and
exit on its own inside `stop_timeout_s` before the supervisor terminates it.

Every connection authenticates once: the first frame must be `sup.auth {token, role, pid}`, and no
frame after that carries a token. Two things are bound to the process the supervisor actually
spawned rather than merely to the shared token: the `core` role, which is accepted only from the
core's own pid, and the heartbeat, which is accepted only on the core's own connection. Otherwise
any holder of the token - the shell reads it from the token file - could silence the watchdog by
impersonating the core. The core takes the token out of its environment once it has read it, and no
other child is handed it.

All children live in one job object, so nothing outlives the supervisor. The supervisor never
touches the models, the network or the database.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import subprocess
import sys
import threading
import time
from collections import deque
from collections.abc import Callable
from enum import StrEnum
from functools import partial
from pathlib import Path
from typing import Any, TextIO

import psutil
from pydantic import BaseModel, ConfigDict, Field

from nox.core.config import NoxConfig, load_config
from nox.core.jobobject import JobObject
from nox.core.logging import configure_logging, get_logger, shutdown_logging
from nox.ipc.protocol import Envelope, Kind, Source
from nox.ipc.tokens import (
    SecretFileBlockedError,
    SecretNotProtectedError,
    constant_time_equals,
    generate_token,
    write_secret_file,
)
from nox.paths import resolve_config_paths
from nox.security.constants import SECURITY_PATH_ORIGINS
from nox.security.killstate import KILL_STATE_FILE, KillStateStore
from nox.supervisor import messages as m
from nox.supervisor.client import MODE_RESTART
from nox.supervisor.notice import NoticeKind, native_notice

SRC = Source(role="supervisor", id="supervisor")

#: How long a connection has to send `sup.auth` before it is closed, and how many non-auth frames
#: it may send in the meantime. The hub applies the same two limits; without them an
#: unauthenticated connection could send frames forever and cost nothing but a single log line.
AUTH_TIMEOUT_S = 5.0
MAX_UNAUTHENTICATED_FRAMES = 3


class ControlPortBusyError(OSError):
    """The control port is taken: by Nox itself, already running, or by another program."""


class SupervisorState(StrEnum):
    STARTING = "starting"
    RUNNING = "running"
    RESTARTING = "restarting"
    SAFE_MODE = "safe_mode"
    STOPPED = "stopped"


def has_display() -> bool:
    """Whether this machine has a screen session a window and global hotkeys could use.

    Windows and macOS always do for an interactive user. On Linux it is the X11 or Wayland
    session variables; a systemd service on a headless Raspberry Pi has neither.
    """
    if sys.platform in ("win32", "darwin"):
        return True
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


class SupervisorSettings(BaseModel):
    model_config = ConfigDict(frozen=True)

    control_host: str = "127.0.0.1"
    control_port: int = 47799
    runtime_dir: Path
    #: Where the core keeps a stop across restarts; None (tests) writes nothing.
    data_dir: Path | None = None
    core_command: list[str]
    shell_command: list[str] | None = None
    heartbeat_interval_s: float = 2.0
    missed_for_graceful: int = 5
    missed_for_hard: int = 10
    boot_grace_s: float = 90.0
    restart_limit: int = 3
    restart_window_s: float = 300.0
    kill_ack_timeout_s: float = 2.0
    #: From the acknowledgement to `sup.done`. The core's stop hooks are bounded at 2 s each and run
    #: side by side.
    kill_done_timeout_s: float = 6.0
    stop_timeout_s: float = 6.0
    shutdown_grace_s: float = 10.0
    kill_switch_hotkey: str | None = "ctrl+alt+shift+k"
    hotkey_enabled: bool = True
    use_job_object: bool = True
    extra_env: dict[str, str] = Field(default_factory=dict)

    @classmethod
    def from_config(cls, cfg: NoxConfig, *, hotkey_enabled: bool = True) -> SupervisorSettings:
        sup = cfg.supervisor
        display = has_display()
        if not display:
            # A headless server (a Raspberry Pi with no screen): the pet window and the global
            # hotkeys have nowhere to go. Starting the shell anyway would only feed the restart
            # loop; every device in the network reaches Nox through the dashboard instead.
            get_logger(__name__).info("supervisor.headless", shell=False, hotkeys=False)
        hotkey_enabled = hotkey_enabled and display
        return cls(
            control_host=sup.control_host,
            control_port=sup.control_port,
            runtime_dir=cfg.paths.runtime_dir,
            data_dir=cfg.paths.data_dir,
            core_command=resolve_command(sup.core_command),
            shell_command=(
                resolve_command(sup.shell_command) if sup.shell_enabled and display else None
            ),
            heartbeat_interval_s=sup.heartbeat_interval_s,
            missed_for_graceful=sup.missed_for_graceful,
            missed_for_hard=sup.missed_for_hard,
            boot_grace_s=sup.boot_grace_s,
            restart_limit=sup.restart_limit,
            restart_window_s=sup.restart_window_s,
            kill_ack_timeout_s=sup.kill_ack_timeout_s,
            stop_timeout_s=sup.stop_timeout_s,
            kill_switch_hotkey=sup.kill_switch_hotkey or None,
            hotkey_enabled=hotkey_enabled,
        )


def resolve_command(command: list[str]) -> list[str]:
    """`python` means the interpreter running the supervisor (same venv)."""
    if command and command[0] in ("python", "python3", "python.exe"):
        return [sys.executable, *command[1:]]
    return list(command)


class SupervisorStatus(BaseModel):
    state: SupervisorState
    core_pid: int | None = None
    shell_pid: int | None = None
    core_connected: bool = False
    heartbeat_age_s: float | None = None
    missed_heartbeats: int = 0
    restarts_in_window: int = 0
    safe_mode_reason: str = ""
    shell_gave_up: bool = False
    kill_switch_engaged: bool = False


class _Child:
    def __init__(self, name: str, proc: subprocess.Popen[bytes]) -> None:
        self.name = name
        self.proc = proc
        self.started_at = time.monotonic()

    @property
    def pid(self) -> int:
        return self.proc.pid

    def alive(self) -> bool:
        return self.proc.poll() is None


_LIFT_SAFE_MODE = "`nox resume` lifts it; supervisor.log and core.log say what happened"


def _write_quietly(stream: TextIO, line: str) -> None:
    with contextlib.suppress(Exception):
        stream.write(line)
        stream.flush()


async def kill_tree(pid: int, *, grace_s: float = 1.0) -> list[int]:
    """`kill_process_tree` in a worker thread.

    Terminating a tree takes up to two seconds of waiting, and the watchdog's own event loop is
    the last thing that may block while a kill is in progress.
    """
    return await asyncio.to_thread(kill_process_tree, pid, grace_s=grace_s)


def kill_process_tree(pid: int, *, grace_s: float = 1.0) -> list[int]:
    """Terminate `pid` and all its descendants; returns the pids that were signalled."""
    try:
        root = psutil.Process(pid)
        # The process can exit between these two calls, and `children()` then raises for the
        # parent it was asked about. Nothing left to kill is a success, not an error.
        procs = [*root.children(recursive=True), root]
    except psutil.NoSuchProcess:
        return []
    for proc in procs:
        try:
            proc.terminate()
        except psutil.NoSuchProcess:
            pass
    _, alive = psutil.wait_procs(procs, timeout=grace_s)
    for proc in alive:
        try:
            proc.kill()
        except psutil.NoSuchProcess:
            pass
    psutil.wait_procs(alive, timeout=grace_s)
    return [p.pid for p in procs]


class Supervisor:
    def __init__(
        self,
        settings: SupervisorSettings,
        *,
        clock: Callable[[], float] = time.monotonic,
        notice: Callable[[NoticeKind], bool] | None = None,
    ) -> None:
        self._s = settings
        #: Shows a native box (`nox.supervisor.notice`); blocks, so it runs in its own thread.
        self._notice = notice
        self._notice_open = False
        self._clock = clock
        self._log = get_logger(__name__)
        self._token = generate_token()
        #: Whether the token file on disk is this instance's, to take away again.
        self._token_written = False
        self._server: asyncio.AbstractServer | None = None
        self._job = JobObject("nox-supervisor") if settings.use_job_object else None
        self._core: _Child | None = None
        self._shell: _Child | None = None
        self._core_writer: asyncio.StreamWriter | None = None
        self._last_heartbeat: float | None = None
        self._core_spawned_at: float = clock()
        self._core_ready = False  # authenticated *and* first heartbeat seen
        self._core_booting = False  # the last heartbeat said the core is still installing
        self._graceful_requested = False
        self._restarts: deque[float] = deque()
        self._shell_restarts: deque[float] = deque()
        #: The shell ended too often and is not started again until the window has passed.
        self._shell_gave_up = False
        self._state = SupervisorState.STARTING
        self._safe_mode_reason = ""
        self._kill_engaged = False
        self._pending_acks: dict[str, asyncio.Future[Envelope]] = {}
        self._pending_done: dict[str, asyncio.Future[Envelope]] = {}
        self._watch_task: asyncio.Task[None] | None = None
        self._stopped = asyncio.Event()
        self._hotkey: Any = None
        self._lock = asyncio.Lock()
        self._bg: set[asyncio.Task[Any]] = set()

    # ---- public API --------------------------------------------------------------------------

    @property
    def state(self) -> SupervisorState:
        return self._state

    @property
    def port(self) -> int:
        return self._s.control_port

    @property
    def token(self) -> str:
        return self._token

    def status(self) -> SupervisorStatus:
        now = self._clock()
        age = None if self._last_heartbeat is None else now - self._last_heartbeat
        self._prune_restarts(now)
        return SupervisorStatus(
            state=self._state,
            core_pid=self._core.pid if self._core and self._core.alive() else None,
            shell_pid=self._shell.pid if self._shell and self._shell.alive() else None,
            core_connected=self._core_writer is not None,
            heartbeat_age_s=age,
            missed_heartbeats=self._missed(now),
            restarts_in_window=len(self._restarts),
            safe_mode_reason=self._safe_mode_reason,
            kill_switch_engaged=self._kill_engaged,
            shell_gave_up=self._shell_gave_up,
        )

    async def start(self) -> None:
        self._s.runtime_dir.mkdir(parents=True, exist_ok=True)
        # The port first: it is what makes this the only instance. A second start must end here,
        # before it replaces the token the running one's shell reads.
        try:
            server = await asyncio.start_server(
                self._on_connection,
                self._s.control_host,
                self._s.control_port,
                limit=m.MAX_LINE,
                start_serving=False,
            )
        except OSError as exc:
            raise ControlPortBusyError(f"control port {self._s.control_port}: {exc}") from exc
        try:
            write_secret_file(m.token_path(self._s.runtime_dir), self._token)
            self._token_written = True
            await server.start_serving()  # nobody is answered before the token is there
        except BaseException:
            server.close()
            raise
        self._server = server
        self._start_hotkey()
        self._spawn_core()
        if self._s.shell_command:
            self._spawn_shell(safe_mode=False)
        self._state = SupervisorState.RUNNING
        self._watch_task = asyncio.create_task(self._watch(), name="nox-supervisor-watch")
        self._log.info(
            "supervisor.started",
            port=self._s.control_port,
            core_pid=self._core.pid if self._core else None,
            job_object=bool(self._job and self._job.available),
        )

    async def run(self) -> None:
        await self.start()
        try:
            await self._stopped.wait()
        finally:
            await self.stop()

    async def stop(self) -> None:
        """Orderly shutdown: ask core to stop, wait, then kill everything; close job and server."""
        if self._state == SupervisorState.STOPPED:
            return
        self._state = SupervisorState.STOPPED
        self._stopped.set()
        if self._watch_task is not None:
            self._watch_task.cancel()
            try:
                await self._watch_task
            except asyncio.CancelledError:
                pass
        self._stop_hotkey()
        if self._core and self._core.alive():
            exited = await self._send_stop_and_wait(reason="supervisor_stop")
            if not exited and self._core.alive():
                self._log.error("supervisor.stop_timeout", timeout_s=self._s.stop_timeout_s)
        for child in (self._core, self._shell):
            if child is not None and child.alive():
                await kill_tree(child.pid)
        if self._job is not None:
            self._job.close()
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None
        await self._close_core_writer()
        if self._token_written:
            m.token_path(self._s.runtime_dir).unlink(missing_ok=True)
        self._log.info("supervisor.stopped")

    def request_stop(self) -> None:
        self._stopped.set()

    async def kill_switch(self, *, by: str, reason: str = "") -> bool:
        """P1 path. True when the core carried the stop out, False when it had to be terminated."""
        async with self._lock:
            self._log.warning("supervisor.kill_switch", by=by, reason=reason)
            self._kill_engaged = True
            self._enter_safe_mode(f"kill switch by {by}: {reason}".strip())
            # A core that hangs is terminated below and writes nothing down itself.
            self._keep_stop(by, reason or "kill_switch")
            stopped = await self._send_kill_and_wait(
                reason=reason or "kill_switch", mode="safe_mode", by=by
            )
            if not stopped:
                self._log.error("supervisor.kill_not_confirmed")
                for child in (self._core, self._shell):
                    if child is not None and child.alive():
                        await kill_tree(child.pid)
                self._core = None
                await self._close_core_writer()
                if self._s.shell_command:
                    self._spawn_shell(safe_mode=True)
            self._say_safe_mode()
            return stopped

    def _keep_stop(self, by: str, reason: str) -> None:
        data_dir = self._s.data_dir
        if data_dir is None:
            return
        try:
            KillStateStore(data_dir / KILL_STATE_FILE).keep(
                by, reason, security_path=by in SECURITY_PATH_ORIGINS
            )
        except Exception as exc:  # noqa: BLE001 - the kill itself must go on
            self._log.error("supervisor.stop_not_written", error=type(exc).__name__)

    async def resume(self, *, by: str) -> bool:
        """Leave safe mode on explicit user action: restart the core (and a non-safe-mode shell)."""
        async with self._lock:
            if self._state != SupervisorState.SAFE_MODE:
                return False
            # The kept stop is not touched: the new core starts stopped, and the owner resumes it
            # there, where the PIN and the audit log are.
            self._log.info("supervisor.resume", by=by)
            self._kill_engaged = False
            self._safe_mode_reason = ""
            self._restarts.clear()
            self._shell_restarts.clear()
            if self._core is not None and self._core.alive():
                await kill_tree(self._core.pid)
            await self._close_core_writer()
            self._spawn_core()
            if self._s.shell_command:
                if self._shell is not None and self._shell.alive():
                    await kill_tree(self._shell.pid)
                self._spawn_shell(safe_mode=False)
            self._state = SupervisorState.RUNNING
            return True

    async def graceful_stop(self, *, reason: str = "", by: str = "shell") -> bool:
        """`sup.stop` from an authenticated client. Core, shell and the supervisor all stop.

        Sends `sup.stop {reason}` to the core and gives it `stop_timeout_s` to run `NoxCore.stop()`
        and exit 0 on its own; a core that misses the budget is terminated via the job object.
        Returns True when the core exited on its own, False when it had to be terminated.
        """
        async with self._lock:
            self._log.warning("supervisor.graceful_stop", by=by, reason=reason)
            exited = await self._send_stop_and_wait(reason=reason or "shutdown")
            if not exited and self._core is not None and self._core.alive():
                self._log.error("supervisor.stop_timeout", timeout_s=self._s.stop_timeout_s)
                await kill_tree(self._core.pid)
            self._core = None
            await self._close_core_writer()
            if self._shell is not None and self._shell.alive():
                await kill_tree(self._shell.pid)
            self._shell = None
            self.request_stop()
            return exited

    # ---- children ----------------------------------------------------------------------------

    def _child_env(self, name: str, *, safe_mode: bool = False) -> dict[str, str]:
        env = dict(os.environ)
        env.update(self._s.extra_env)
        env[m.ENV_HOST] = self._s.control_host
        env[m.ENV_PORT] = str(self._s.control_port)
        if name == "core":
            env[m.ENV_TOKEN] = self._token
        else:
            env.pop(m.ENV_TOKEN, None)
        if safe_mode:
            env[m.ENV_SAFE_MODE] = "1"
        else:
            env.pop(m.ENV_SAFE_MODE, None)
        return env

    def _spawn(self, name: str, command: list[str], *, safe_mode: bool = False) -> _Child | None:
        try:
            proc: subprocess.Popen[bytes] = subprocess.Popen(  # noqa: S603 - fixed argv from config
                command, env=self._child_env(name, safe_mode=safe_mode)
            )
        except OSError as exc:
            self._log.error("supervisor.spawn_failed", child=name, error=str(exc))
            return None
        if self._job is not None and self._job.available:
            self._job.assign(proc.pid)
        self._log.info("supervisor.spawned", child=name, pid=proc.pid, safe_mode=safe_mode)
        return _Child(name, proc)

    def _spawn_core(self) -> None:
        self._core = self._spawn("core", self._s.core_command)
        self._core_spawned_at = self._clock()
        self._last_heartbeat = None  # nothing is counted before the first real heartbeat
        self._core_ready = False
        self._core_booting = False
        self._graceful_requested = False

    def _spawn_shell(self, *, safe_mode: bool) -> None:
        assert self._s.shell_command is not None
        self._shell_gave_up = False
        self._shell = self._spawn("shell", self._s.shell_command, safe_mode=safe_mode)

    async def _wait_exit(self, child: _Child, timeout_s: float) -> bool:
        deadline = self._clock() + timeout_s
        while child.alive() and self._clock() < deadline:  # noqa: ASYNC110 - polling a subprocess
            await asyncio.sleep(0.05)
        return not child.alive()

    # ---- watchdog ----------------------------------------------------------------------------

    def _missed(self, now: float) -> int:
        """Missed heartbeats, counted from the first heartbeat the core sent - and never before
        `boot_grace_s` has passed since it was spawned. A cold boot takes tens of seconds (imports,
        vault index), so counting from spawn time restarted a core that was merely still booting.
        The grace only delays accounting: a core that never reports is counted from the grace's end
        and is restarted like any other silent core. While the core's last heartbeat said it is
        still booting, a silence is counted only once it has outlasted the grace as well."""
        grace = self._s.boot_grace_s
        if self._last_heartbeat is None:
            silent_since = self._core_spawned_at + grace
        elif self._core_booting:
            silent_since = self._last_heartbeat + grace
        else:
            silent_since = max(self._last_heartbeat, self._core_spawned_at + grace)
        if now < silent_since:
            return 0
        return int((now - silent_since) // self._s.heartbeat_interval_s)

    def _prune_restarts(self, now: float) -> None:
        for window in (self._restarts, self._shell_restarts):
            while window and now - window[0] > self._s.restart_window_s:
                window.popleft()

    async def _watch(self) -> None:
        tick = min(self._s.heartbeat_interval_s / 2, 0.5)
        while True:
            await asyncio.sleep(tick)
            try:
                await self._tick()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - the watchdog must survive anything
                self._log.error("supervisor.watch_failed", error=f"{type(exc).__name__}: {exc}")

    async def _tick(self) -> None:
        if self._state in (SupervisorState.STOPPED, SupervisorState.STARTING):
            return
        now = self._clock()
        if self._shell is not None and not self._shell.alive() and self._s.shell_command:
            self._prune_restarts(now)
            if len(self._shell_restarts) < self._s.restart_limit:
                self._shell_restarts.append(now)
                self._log.warning("supervisor.shell_exited", code=self._shell.proc.returncode)
                self._spawn_shell(safe_mode=self._state == SupervisorState.SAFE_MODE)
                if self._shell is None:  # it cannot be started at all: nothing tries again
                    self._give_up_shell(code=None)
            elif not self._shell_gave_up:
                self._give_up_shell(code=self._shell.proc.returncode)
        if self._state == SupervisorState.SAFE_MODE:
            # Nothing restarts the core in safe mode, but an exited one still has to be collected:
            # `alive()` polls, which reaps it - on Linux it would otherwise stay as a zombie.
            if self._core is not None and not self._core.alive():
                self._log.info(
                    "supervisor.core_exited_in_safe_mode", code=self._core.proc.returncode
                )
                self._core = None
            return
        async with self._lock:
            if self._state != SupervisorState.RUNNING:
                return
            if self._core is None or not self._core.alive():
                code = None if self._core is None else self._core.proc.returncode
                await self._restart_core(reason=f"core exited (code {code})", hard=False)
                return
            missed = self._missed(now)
            if missed >= self._s.missed_for_hard:
                await self._restart_core(reason=f"{missed} heartbeats missed", hard=True)
            elif missed >= self._s.missed_for_graceful and not self._graceful_requested:
                self._graceful_requested = True
                self._log.warning("supervisor.graceful_restart_requested", missed=missed)
                acked = await self._send_kill_and_wait(
                    reason="heartbeats missed", mode=MODE_RESTART
                )
                if acked:
                    await self._wait_exit(self._core, self._s.shutdown_grace_s)
                    await self._restart_core(reason="graceful restart", hard=False)

    async def _restart_core(self, *, reason: str, hard: bool) -> None:
        now = self._clock()
        self._prune_restarts(now)
        self._restarts.append(now)
        self._log.warning(
            "supervisor.core_restart", reason=reason, hard=hard, count=len(self._restarts)
        )
        if self._core is not None and self._core.alive():
            await kill_tree(self._core.pid)
        self._core = None
        await self._close_core_writer()
        if len(self._restarts) > self._s.restart_limit:
            self._enter_safe_mode(f"restart limit exceeded ({reason})")
            if self._s.shell_command and self._shell is not None and self._shell.alive():
                await kill_tree(self._shell.pid)
            if self._s.shell_command:
                self._spawn_shell(safe_mode=True)
            self._say_safe_mode()
            if self._shell is None:  # no window shows the safe mode
                self._tell("core")
            return
        self._state = SupervisorState.RESTARTING
        self._spawn_core()
        self._state = SupervisorState.RUNNING

    def _give_up_shell(self, *, code: int | None) -> None:
        self._shell_gave_up = True
        self._log.error(
            "supervisor.shell_gave_up", code=code, how="the tray icon is gone; restart Nox"
        )
        self._tell("shell")

    def _tell(self, kind: NoticeKind) -> None:
        """Put up the notice beside everything else: one at a time, never awaited."""
        notice = self._notice
        if notice is None or self._notice_open:
            return
        loop = asyncio.get_running_loop()

        def answered(restart: bool) -> None:
            self._notice_open = False
            if restart and not self._stopped.is_set():
                task = loop.create_task(self.restart_shell())
                self._bg.add(task)
                task.add_done_callback(self._bg.discard)

        def show() -> None:
            restart = False
            try:
                restart = notice(kind)
            except Exception as exc:  # noqa: BLE001 - a box that cannot open changes nothing
                self._log.warning("supervisor.notice_failed", error=type(exc).__name__)
            with contextlib.suppress(RuntimeError):  # the loop is gone: Nox has ended
                loop.call_soon_threadsafe(answered, restart)

        self._notice_open = True
        try:
            threading.Thread(target=show, name="nox-supervisor-notice", daemon=True).start()
        except RuntimeError:  # no new thread: the log has it
            self._notice_open = False

    async def restart_shell(self) -> bool:
        """Start a shell that was given up again, on the person's word. False when there is
        nothing to start: none configured, one is running, or Nox is stopping."""
        async with self._lock:
            if self._stopped.is_set() or self._state == SupervisorState.STOPPED:
                return False
            if not self._s.shell_command or (self._shell is not None and self._shell.alive()):
                return False
            self._shell_restarts.clear()
            self._spawn_shell(safe_mode=self._state == SupervisorState.SAFE_MODE)
            if self._shell is None:
                self._give_up_shell(code=None)
                return False
            return True

    def _enter_safe_mode(self, reason: str) -> None:
        self._state = SupervisorState.SAFE_MODE
        self._safe_mode_reason = reason
        self._log.error("supervisor.safe_mode", reason=reason, how=_LIFT_SAFE_MODE)

    def _say_safe_mode(self) -> None:
        """Without a shell this and the log are all there is to see. A side note only: called once
        the stop is carried out, written off the event loop, and whatever stderr does - a closed
        or a full pipe - keeps nothing running."""
        if self._s.shell_command is not None or sys.stderr is None:
            return
        line = f"Nox is in safe mode: {self._safe_mode_reason}. {_LIFT_SAFE_MODE}.\n"
        with contextlib.suppress(RuntimeError):  # no new thread: the log has it
            threading.Thread(
                target=_write_quietly,
                args=(sys.stderr, line),
                name="nox-supervisor-say",
                daemon=True,
            ).start()

    # ---- control channel ---------------------------------------------------------------------

    async def _on_connection(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        """The first frame must be `sup.auth`; no frame after that carries a token."""
        peer = writer.get_extra_info("peername")
        is_core = False
        authed = False
        unauthenticated_frames = 0
        try:
            while True:
                timeout = None if authed else AUTH_TIMEOUT_S
                try:
                    envelope = await asyncio.wait_for(m.read_envelope(reader), timeout)
                except TimeoutError:
                    self._log.warning("supervisor.auth_timeout", peer=str(peer))
                    break
                except m.ProtocolError as exc:
                    await self._reply_error(writer, None, "validation.failed", str(exc))
                    break
                if envelope is None:
                    break
                if not authed:
                    if envelope.name != m.NAME_AUTH:
                        unauthenticated_frames += 1
                        self._log.warning(
                            "supervisor.unauthenticated_frame",
                            peer=str(peer),
                            name=envelope.name,
                            count=unauthenticated_frames,
                        )
                        if unauthenticated_frames >= MAX_UNAUTHENTICATED_FRAMES:
                            break
                        continue
                    token = envelope.payload.get("token")
                    if not isinstance(token, str) or not constant_time_equals(token, self._token):
                        self._log.warning("supervisor.auth_failed", peer=str(peer))
                        await self._reply_error(writer, envelope, "auth.denied", "invalid token")
                        break
                    role = str(envelope.payload.get("role") or envelope.src.role)
                    if role == "core" and not self._is_spawned_core(envelope):
                        self._log.warning(
                            "supervisor.core_role_rejected",
                            peer=str(peer),
                            claimed_pid=envelope.payload.get("pid"),
                            core_pid=self._core.pid if self._core else None,
                        )
                        await self._reply_error(
                            writer, envelope, "auth.denied", "only the spawned core may claim it"
                        )
                        break
                    authed = True
                    await self._send(writer, envelope.reply(m.NAME_AUTH_OK, {"ok": True}, SRC))
                    self._log.info("supervisor.client_authed", peer=str(peer), role=role)
                    if role == "core" and not is_core:
                        is_core = True
                        await self._close_core_writer()
                        self._core_writer = writer
                        self._log.info("supervisor.core_connected", peer=str(peer))
                    continue
                await self._handle(envelope, writer, is_core=is_core)
        except (OSError, asyncio.IncompleteReadError):
            pass
        finally:
            if is_core and self._core_writer is writer:
                self._core_writer = None
                self._log.info("supervisor.core_disconnected")
            try:
                writer.close()
                await writer.wait_closed()
            except OSError:
                pass

    def _is_spawned_core(self, envelope: Envelope) -> bool:
        """Whether this connection really is the core process the supervisor started.

        The control token is shared with the shell, so possessing it proves nothing about which
        process is on the other end. The pid in `sup.auth` is checked against the process the
        supervisor spawned - or one of its descendants, because `supervisor.core_command` may name
        a launcher that execs the real core. The shell is a sibling, never a descendant, so it
        still cannot claim the role.

        Without this check a shell could become the core connection, take over `sup.kill`, and
        keep the watchdog quiet with forged heartbeats.
        """
        core = self._core
        if core is None:
            return False
        claimed = envelope.payload.get("pid")
        if not isinstance(claimed, int):
            return False
        if claimed == core.pid:
            return True
        return self._is_descendant_of(claimed, core.pid)

    @staticmethod
    def _is_descendant_of(pid: int, ancestor_pid: int) -> bool:
        try:
            ancestors = {p.pid for p in psutil.Process(pid).parents()}
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            return False
        return ancestor_pid in ancestors

    async def _handle(
        self, envelope: Envelope, writer: asyncio.StreamWriter, *, is_core: bool = False
    ) -> None:
        name = envelope.name
        if name == m.NAME_HEARTBEAT:
            if not is_core or writer is not self._core_writer:
                self._log.warning("supervisor.heartbeat_from_non_core", name=name)
                return
            now = self._clock()
            if not self._core_ready:
                self._core_ready = True
                self._log.info(
                    "supervisor.core_ready", boot_s=round(now - self._core_spawned_at, 1)
                )
            self._last_heartbeat = now
            self._core_booting = envelope.payload.get("booting") is True
            self._graceful_requested = False
        elif name == m.NAME_ACK:
            fut = self._pending_acks.pop(envelope.corr or "", None)
            if fut is not None and not fut.done():
                fut.set_result(envelope)
        elif name == m.NAME_DONE:
            if not is_core or writer is not self._core_writer:
                self._log.warning("supervisor.done_from_non_core")
                return
            fut = self._pending_done.pop(envelope.corr or "", None)
            if fut is not None and not fut.done():
                fut.set_result(envelope)
        elif name == m.NAME_KILL:
            reason = str(envelope.payload.get("reason", ""))
            by = str(
                envelope.payload.get("origin") or envelope.payload.get("by") or envelope.src.role
            )
            await self._send(
                writer, envelope.reply(m.NAME_ACK, {"ok": True, "accepted": True}, SRC)
            )
            self._spawn_bg(self.kill_switch(by=by, reason=reason))
        elif name == m.NAME_STATUS:
            await self._send(
                writer, envelope.reply(m.NAME_STATUS, self.status().model_dump(mode="json"), SRC)
            )
        elif name == m.NAME_RESUME:
            ok = await self.resume(by=str(envelope.payload.get("by") or envelope.src.role))
            await self._send(writer, envelope.reply(m.NAME_ACK, {"ok": ok}, SRC))
        elif name == m.NAME_STOP:
            reason = str(envelope.payload.get("reason", ""))
            by = str(envelope.payload.get("origin") or envelope.src.role)
            await self._send(
                writer, envelope.reply(m.NAME_ACK, {"ok": True, "accepted": True}, SRC)
            )
            self._spawn_bg(self.graceful_stop(by=by, reason=reason))
        else:
            await self._reply_error(writer, envelope, "not_found", f"unknown message {name}")

    def _spawn_bg(self, coro: Any) -> None:
        task: asyncio.Task[None] = asyncio.create_task(coro)
        self._bg.add(task)
        task.add_done_callback(self._bg.discard)

    async def _send_stop_and_wait(self, *, reason: str) -> bool:
        """Send `sup.stop` to the connected core and wait `stop_timeout_s` for it to exit on its
        own. True when it did; False when the caller must terminate it."""
        writer, core = self._core_writer, self._core
        if core is None or not core.alive():
            return True
        if writer is None:
            return False
        request = m.make(m.NAME_STOP, {"reason": reason}, SRC, kind=Kind.EVENT)
        try:
            await self._send(writer, request)
        except OSError:
            return not core.alive()
        return await self._wait_exit(core, self._s.stop_timeout_s)

    async def _send_kill_and_wait(self, *, reason: str, mode: str, by: str = "supervisor") -> bool:
        """Send `sup.kill` to the connected core and wait `kill_ack_timeout_s` for `sup.ack`.

        A restart request ends there. A kill also has `kill_done_timeout_s` to report, with
        `sup.done`, that the stop has been carried out; True only if it says so.
        """
        writer = self._core_writer
        if writer is None:
            return False
        request = m.make(
            m.NAME_KILL, {"reason": reason, "mode": mode, "by": by}, SRC, kind=Kind.REQUEST
        )
        loop = asyncio.get_running_loop()
        acked: asyncio.Future[Envelope] = loop.create_future()
        done: asyncio.Future[Envelope] = loop.create_future()
        self._pending_acks[request.id] = acked
        self._pending_done[request.id] = done
        try:
            await self._send(writer, request)
            await asyncio.wait_for(acked, self._s.kill_ack_timeout_s)
            if mode == MODE_RESTART:
                return True
            report = await asyncio.wait_for(done, self._s.kill_done_timeout_s)
        except (TimeoutError, OSError):
            return False
        finally:
            self._pending_acks.pop(request.id, None)
            self._pending_done.pop(request.id, None)
        return report.payload.get("ok") is True

    async def _send(self, writer: asyncio.StreamWriter, envelope: Envelope) -> None:
        try:
            writer.write(m.encode(envelope))
            await writer.drain()
        except (OSError, ConnectionError) as exc:
            self._log.debug("supervisor.send_failed", name=envelope.name, error=str(exc))
            raise OSError(str(exc)) from exc

    async def _reply_error(
        self, writer: asyncio.StreamWriter, envelope: Envelope | None, code: str, message: str
    ) -> None:
        payload = {"code": code, "message": message}
        reply = (
            envelope.reply(m.NAME_ERROR, payload, SRC, kind=Kind.ERROR)
            if envelope is not None
            else m.make(m.NAME_ERROR, payload, SRC, kind=Kind.ERROR)
        )
        try:
            await self._send(writer, reply)
        except OSError:
            pass

    async def _close_core_writer(self) -> None:
        writer, self._core_writer = self._core_writer, None
        if writer is None:
            return
        try:
            writer.close()
            await writer.wait_closed()
        except OSError:
            pass

    # ---- hotkey ------------------------------------------------------------------------------

    def _start_hotkey(self) -> None:
        if not self._s.hotkey_enabled or not self._s.kill_switch_hotkey:
            return
        try:
            from pynput import keyboard  # noqa: PLC0415 - optional dependency
        except ImportError:
            self._log.warning("supervisor.hotkey_unavailable", reason="pynput not installed")
            return
        loop = asyncio.get_running_loop()
        combo = hotkey_to_pynput(self._s.kill_switch_hotkey)

        def _fire() -> None:
            loop.call_soon_threadsafe(
                lambda: self._spawn_bg(self.kill_switch(by="hotkey", reason="global hotkey"))
            )

        try:
            self._hotkey = keyboard.GlobalHotKeys({combo: _fire})
            self._hotkey.start()
            self._log.info("supervisor.hotkey_registered", hotkey=combo)
        except Exception as exc:  # noqa: BLE001 - hotkey failure never blocks the watchdog
            self._log.warning("supervisor.hotkey_failed", error=str(exc))
            self._hotkey = None

    def _stop_hotkey(self) -> None:
        if self._hotkey is not None:
            try:
                self._hotkey.stop()
            except Exception:  # noqa: BLE001, S110 - best effort
                pass
            self._hotkey = None


def hotkey_to_pynput(hotkey: str) -> str:
    """`ctrl+alt+shift+k` -> `<ctrl>+<alt>+<shift>+k` (pynput GlobalHotKeys syntax)."""
    modifiers = {"ctrl", "control", "alt", "shift", "cmd", "win", "super"}
    parts = []
    for raw in hotkey.lower().split("+"):
        key = raw.strip()
        if key in ("control",):
            key = "ctrl"
        if key in ("win", "super"):
            key = "cmd"
        parts.append(f"<{key}>" if key in modifiers or len(key) > 1 else key)
    return "+".join(parts)


# ---- entry point ---------------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    """Console entry (`python -m nox.supervisor`, `nox supervisor`). Returns the exit code."""
    defaults, user = resolve_config_paths()
    cfg = load_config(defaults, user)
    configure_logging(
        cfg.paths.logs_dir,
        level=cfg.logging.level,
        json_file=cfg.logging.json_output,
        pii=cfg.logging.pii_filter,
        retention_days=cfg.log_retention_days,
        filename="supervisor.log",
    )
    log = get_logger(__name__)
    for warning in cfg.warnings:
        log.warning(
            "config.warning", layer=warning.layer, source=warning.source, message=warning.message
        )
    settings = SupervisorSettings.from_config(cfg)
    german = cfg.identity.ui_language.lower().startswith("de")
    supervisor = Supervisor(settings, notice=partial(native_notice, german=german))
    try:
        asyncio.run(supervisor.run())
    except KeyboardInterrupt:
        return 130
    except ControlPortBusyError as exc:
        log.warning("supervisor.control_port_busy", error=str(exc))
        return _did_not_start(
            "Nox läuft schon - sein Symbol findest du unten rechts neben der Uhr. Wenn nicht, "
            f"benutzt ein anderes Programm den Anschluss {settings.control_port}: Starte den "
            "Computer neu und versuche es noch einmal.",
            "it is already running - look for its icon near the clock. If it is not, another "
            f"program uses port {settings.control_port}: close it (or restart the computer) and "
            "start Nox again.",
        )
    except SecretNotProtectedError:
        log.error("supervisor.token_not_protected")
        return _did_not_start(
            "Eine wichtige Datei von Nox ließ sich nicht so schützen, dass nur dein Konto sie "
            "lesen kann. Lege über die Umgebungsvariable NOX_HOME einen Ordner auf einem lokalen "
            "NTFS-Laufwerk fest und starte Nox noch einmal.",
            "it could not protect its control token file so that only your account can read it. "
            "Set the environment variable NOX_HOME to a folder on a local NTFS drive and start "
            "Nox again.",
        )
    except SecretFileBlockedError:
        log.error("supervisor.token_file_blocked")
        return _did_not_start(
            "Eine alte Datei von Nox ist noch in einem anderen Programm geöffnet oder "
            "schreibgeschützt. Starte den Computer neu und versuche es noch einmal.",
            "its old control token file is held open by another program or is read-only. Close "
            "that program (or restart the computer) and start Nox again.",
        )
    finally:
        shutdown_logging()
    return 0


#: Why the last `main()` gave up, German and English. The installed launcher runs under
#: `pythonw`, which has no console: it puts this sentence into a message box.
START_PROBLEM = ""


def _did_not_start(warum: str, why: str) -> int:
    """Say why in plain words - no path, no account name - and give the exit code."""
    global START_PROBLEM  # noqa: PLW0603 - read once by the launcher after `main` returned
    START_PROBLEM = f"Nox wurde nicht gestartet: {warum}\n\nNox did not start: {why}"
    if sys.stderr is not None:  # none under pythonw: the launcher shows START_PROBLEM
        sys.stderr.write(f"Nox did not start: {why}\n")
    return 1
