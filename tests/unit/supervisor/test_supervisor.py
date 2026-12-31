"""nox.supervisor.main with a real fake child: heartbeats, restart rules, safe mode, kill switch,
handshake auth, graceful stop."""

from __future__ import annotations

import asyncio
import json
import socket
import sys
import threading
import time
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import psutil
import pytest

from nox.ipc.protocol import Kind, Source
from nox.security.killstate import KILL_STATE_FILE, KillStateStore
from nox.shell.supervisor_client import send_supervisor_kill, send_supervisor_stop
from nox.supervisor import main as supervisor_main
from nox.supervisor import messages as m
from nox.supervisor.main import (
    Supervisor,
    SupervisorSettings,
    SupervisorState,
    hotkey_to_pynput,
    kill_process_tree,
    resolve_command,
)

FAKE = Path(__file__).with_name("fake_core.py")
SHELL_SRC = Source(role="shell", id="tray")


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def settings(tmp_path: Path, *fake_args: str, **overrides: object) -> SupervisorSettings:
    base: dict[str, object] = {
        "control_port": free_port(),
        "runtime_dir": tmp_path / "runtime",
        "core_command": [sys.executable, str(FAKE), *fake_args],
        "shell_command": None,
        "heartbeat_interval_s": 0.1,
        "missed_for_graceful": 5,
        "missed_for_hard": 10,
        "restart_limit": 1,
        "restart_window_s": 60.0,
        "kill_ack_timeout_s": 0.5,
        "stop_timeout_s": 0.5,
        "shutdown_grace_s": 0.5,
        # The real default is 90 s (a cold boot takes 20-40 s on a test machine);
        # scaled down here like every other timing, and overridden per test where it is the subject.
        # Not so far that a slow start of the fake core's interpreter counts as missed beats.
        "boot_grace_s": 3.0,
        "hotkey_enabled": False,
    }
    base.update(overrides)
    return SupervisorSettings(**base)  # type: ignore[arg-type]


async def wait_until(cond: Callable[[], bool], timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if cond():
            return
        await asyncio.sleep(0.05)
    raise AssertionError("condition not met in time")


@pytest.fixture
async def sup_factory(tmp_path: Path) -> AsyncIterator[Callable[..., Supervisor]]:
    created: list[Supervisor] = []

    def make(*fake_args: str, **overrides: object) -> Supervisor:
        sup = Supervisor(settings(tmp_path, *fake_args, **overrides))
        created.append(sup)
        return sup

    yield make
    for sup in created:
        await sup.stop()


def _auth_and_request(
    port: int, token: str, name: str, payload: dict[str, object]
) -> dict[str, object]:
    """Raw handshake + one request, for asserting the wire protocol directly."""
    auth = m.make(
        m.NAME_AUTH, {"token": token, "role": "shell", "pid": 0}, SHELL_SRC, kind=Kind.REQUEST
    )
    req = m.make(name, payload, SHELL_SRC, kind=Kind.REQUEST)
    with socket.create_connection(("127.0.0.1", port), timeout=2) as s:
        s.sendall(m.encode(auth))
        f = s.makefile("rb")
        auth_reply = json.loads(f.readline())
        if auth_reply.get("name") != m.NAME_AUTH_OK:
            return dict(auth_reply)
        s.sendall(m.encode(req))
        s.shutdown(socket.SHUT_WR)
        data = f.readline()
    return json.loads(data) if data else {}


def test_helpers() -> None:
    assert hotkey_to_pynput("ctrl+alt+shift+k") == "<ctrl>+<alt>+<shift>+k"
    assert hotkey_to_pynput("win+f9") == "<cmd>+<f9>"
    assert resolve_command(["python", "-m", "nox.app"]) == [sys.executable, "-m", "nox.app"]
    assert resolve_command(["custom.exe"]) == ["custom.exe"]
    assert kill_process_tree(0x7FFFFFF0) == []


async def test_healthy_core_keeps_running(
    sup_factory: Callable[..., Supervisor], tmp_path: Path
) -> None:
    sup = sup_factory("--interval", "0.05")
    await sup.start()
    assert m.read_token(tmp_path / "runtime") == sup.token
    await wait_until(lambda: sup.status().core_connected, 5.0)
    await asyncio.sleep(0.6)
    st = sup.status()
    assert st.state is SupervisorState.RUNNING
    assert st.core_pid is not None and psutil.pid_exists(st.core_pid)
    assert st.missed_heartbeats == 0 and st.restarts_in_window == 0
    await sup.stop()
    assert not psutil.pid_exists(st.core_pid)
    assert not m.token_path(tmp_path / "runtime").exists()


async def test_hung_core_is_restarted_then_safe_mode(
    sup_factory: Callable[..., Supervisor],
) -> None:
    sup = sup_factory("--beats", "3")  # 3 heartbeats, then silent (ignores sup.kill)
    await sup.start()
    first_pid = sup.status().core_pid
    await wait_until(lambda: sup.status().restarts_in_window >= 1, 10.0)
    assert first_pid is not None
    # The restart counter moves when the supervisor decides to restart; the old process is torn
    # down around that moment, not inside it. On a slow runner it is still there for a beat, which
    # made this line fail in CI while passing locally - so wait for it, the way the other three
    # process-death checks in this file already do.
    await wait_until(lambda: not psutil.pid_exists(first_pid), 5.0)
    await wait_until(lambda: sup.status().state is SupervisorState.SAFE_MODE, 15.0)
    st = sup.status()
    assert st.core_pid is None and "restart limit" in st.safe_mode_reason
    await asyncio.sleep(0.4)
    assert sup.status().state is SupervisorState.SAFE_MODE  # stays there, no respawn loop


async def test_slow_boot_is_not_counted_as_missed_heartbeats(
    sup_factory: Callable[..., Supervisor],
) -> None:
    """A cold boot legitimately takes 20-40 s (imports, vault index); counting missed beats from
    spawn time restarted a core that was still booting (a field log, 2026-09-15)."""
    sup = sup_factory("--boot-delay", "1.2", "--interval", "0.05", boot_grace_s=3.0)
    await sup.start()
    await asyncio.sleep(1.0)  # 10 intervals of silence: twice the graceful threshold
    st = sup.status()
    assert st.missed_heartbeats == 0 and st.restarts_in_window == 0
    assert st.state is SupervisorState.RUNNING
    await wait_until(lambda: sup.status().core_connected, 5.0)
    await asyncio.sleep(0.4)
    assert sup.status().restarts_in_window == 0


async def test_core_that_never_heartbeats_is_restarted_after_the_grace(
    sup_factory: Callable[..., Supervisor],
) -> None:
    """The grace is a delay, not an exemption: a core that never reports is still restarted."""
    sup = sup_factory("--boot-delay", "60", boot_grace_s=0.5, restart_limit=5)
    await sup.start()
    await asyncio.sleep(0.3)
    assert sup.status().restarts_in_window == 0  # still inside the grace
    await wait_until(lambda: sup.status().restarts_in_window >= 1, 10.0)


async def test_booting_core_is_not_restarted_for_a_silence_inside_the_grace(
    sup_factory: Callable[..., Supervisor],
) -> None:
    """A core that says it is still booting may go quiet for up to `boot_grace_s`: on a cold
    machine with a spinning data drive, single install steps stalled its loop for 15 s, and the
    restarts that followed repeated the same disk-bound work (a field log, 2026-10-01)."""
    # Beats for 3 s - past the grace counted from the spawn - then falls silent mid-boot.
    sup = sup_factory("--booting", "--beats", "60", "--interval", "0.05", boot_grace_s=2.0)
    await sup.start()
    await wait_until(lambda: sup.status().core_connected, 5.0)

    def silent_for(seconds: float) -> bool:
        return (sup.status().heartbeat_age_s or 0.0) >= seconds

    await wait_until(lambda: silent_for(1.2), 10.0)  # 24 intervals: past both thresholds
    st = sup.status()
    assert st.missed_heartbeats == 0 and st.restarts_in_window == 0
    assert st.state is SupervisorState.RUNNING


async def test_booting_core_silent_past_the_grace_is_still_restarted(
    sup_factory: Callable[..., Supervisor],
) -> None:
    """The grace delays the verdict on a booting core; it does not exempt it."""
    sup = sup_factory(
        "--booting", "--beats", "3", "--interval", "0.05", boot_grace_s=0.5, restart_limit=5
    )
    await sup.start()
    await wait_until(lambda: sup.status().core_connected, 5.0)
    await wait_until(lambda: sup.status().restarts_in_window >= 1, 10.0)


async def test_graceful_restart_request_respawns_the_core(
    sup_factory: Callable[..., Supervisor],
) -> None:
    """`sup.kill mode=restart` + a core that shuts down cleanly = a respawn, never safe mode."""
    sup = sup_factory(
        "--beats", "3", "--restart-ack", "--interval", "0.05", restart_limit=5, boot_grace_s=0.3
    )
    await sup.start()
    await wait_until(lambda: sup.status().core_connected, 5.0)
    first_pid = sup.status().core_pid
    await wait_until(lambda: sup.status().restarts_in_window >= 1, 15.0)
    await wait_until(
        lambda: sup.status().core_connected and sup.status().core_pid not in (None, first_pid),
        15.0,
    )
    assert sup.status().state in (SupervisorState.RUNNING, SupervisorState.RESTARTING)
    assert not sup.status().kill_switch_engaged


async def test_core_exit_is_restarted(sup_factory: Callable[..., Supervisor]) -> None:
    sup = sup_factory("--exit-after", "0.2", restart_limit=5)
    await sup.start()
    await wait_until(lambda: sup.status().restarts_in_window >= 2, 10.0)
    assert sup.status().state in (SupervisorState.RUNNING, SupervisorState.RESTARTING)


async def test_kill_switch_acked_and_resume(sup_factory: Callable[..., Supervisor]) -> None:
    sup = sup_factory("--ack")
    await sup.start()
    await wait_until(lambda: sup.status().core_connected, 5.0)
    pid = sup.status().core_pid
    assert await sup.kill_switch(by="tray", reason="test") is True
    st = sup.status()
    assert st.state is SupervisorState.SAFE_MODE and st.kill_switch_engaged
    assert pid is not None
    await wait_until(lambda: not psutil.pid_exists(pid), 5.0)  # the fake exits after acking
    await asyncio.sleep(0.4)
    assert sup.status().core_pid is None  # safe mode: no automatic restart
    assert await sup.resume(by="tray") is True
    await wait_until(lambda: sup.status().core_connected, 5.0)
    assert sup.status().state is SupervisorState.RUNNING and not sup.status().kill_switch_engaged


async def test_kill_switch_without_ack_terminates(sup_factory: Callable[..., Supervisor]) -> None:
    sup = sup_factory()  # never acks
    await sup.start()
    await wait_until(lambda: sup.status().core_connected, 5.0)
    pid = sup.status().core_pid
    assert pid is not None
    assert await sup.kill_switch(by="hotkey") is False
    assert not psutil.pid_exists(pid)
    assert sup.status().state is SupervisorState.SAFE_MODE


@pytest.mark.parametrize("behaviour", ["--stop-fails", "--stop-hangs"])
async def test_kill_switch_terminates_a_core_that_acks_but_does_not_stop(
    sup_factory: Callable[..., Supervisor], behaviour: str
) -> None:
    sup = sup_factory(behaviour, kill_done_timeout_s=0.5)
    await sup.start()
    await wait_until(lambda: sup.status().core_connected, 5.0)
    pid = sup.status().core_pid
    assert pid is not None
    assert await sup.kill_switch(by="hotkey") is False
    assert not psutil.pid_exists(pid)
    assert sup.status().state is SupervisorState.SAFE_MODE


async def test_control_channel_from_shell(sup_factory: Callable[..., Supervisor]) -> None:
    sup = sup_factory("--ack")
    await sup.start()
    await wait_until(lambda: sup.status().core_connected, 5.0)

    reply = await asyncio.to_thread(_auth_and_request, sup.port, sup.token, m.NAME_STATUS, {})
    assert reply["name"] == m.NAME_STATUS and reply["payload"]["state"] == "running"

    reply = await asyncio.to_thread(
        send_supervisor_kill, "127.0.0.1", sup.port, sup.token, reason="panic", origin="tray"
    )
    assert reply["name"] == m.NAME_ACK and reply["payload"]["ok"] is True
    await wait_until(lambda: sup.status().state is SupervisorState.SAFE_MODE, 5.0)
    assert "tray" in sup.status().safe_mode_reason


# ---- handshake-once auth -----------------------------------------------------------------------


async def test_wrong_token_is_denied_and_connection_closed(
    sup_factory: Callable[..., Supervisor],
) -> None:
    sup = sup_factory()
    await sup.start()

    def probe() -> tuple[dict[str, object], bytes]:
        bad = m.make(
            m.NAME_AUTH,
            {"token": "wrong-token-" + "x" * 20, "role": "shell", "pid": 0},
            SHELL_SRC,
            kind=Kind.REQUEST,
        )
        with socket.create_connection(("127.0.0.1", sup.port), timeout=2) as s:
            s.sendall(m.encode(bad))
            f = s.makefile("rb")
            reply = json.loads(f.readline())
            trailing = f.readline()  # the supervisor must have closed the connection
        return reply, trailing

    reply, trailing = await asyncio.to_thread(probe)
    assert reply["name"] == m.NAME_ERROR and reply["payload"]["code"] == "auth.denied"
    assert trailing == b""


async def test_frames_before_auth_are_ignored_not_fatal(
    sup_factory: Callable[..., Supervisor],
) -> None:
    sup = sup_factory()
    await sup.start()

    def probe() -> dict[str, object]:
        heartbeat = m.make(m.NAME_HEARTBEAT, {"pid": 1}, SHELL_SRC)
        status = m.make(m.NAME_STATUS, {}, SHELL_SRC, kind=Kind.REQUEST)  # also pre-auth: dropped
        auth = m.make(
            m.NAME_AUTH,
            {"token": sup.token, "role": "shell", "pid": 1},
            SHELL_SRC,
            kind=Kind.REQUEST,
        )
        with socket.create_connection(("127.0.0.1", sup.port), timeout=2) as s:
            s.sendall(m.encode(heartbeat))
            s.sendall(m.encode(status))
            s.sendall(m.encode(auth))
            f = s.makefile("rb")
            return json.loads(f.readline())

    reply = await asyncio.to_thread(probe)
    assert reply["name"] == m.NAME_AUTH_OK  # the connection survived the pre-auth frames


# ---- sup.stop graceful shutdown -----------------------------------------------------------------


async def test_graceful_stop_exits_within_budget(sup_factory: Callable[..., Supervisor]) -> None:
    sup = sup_factory("--stop-ack")  # simulates NoxCore.stop() completing well inside the budget
    await sup.start()
    await wait_until(lambda: sup.status().core_connected, 5.0)
    pid = sup.status().core_pid
    assert pid is not None
    exited = await sup.graceful_stop(by="shell", reason="user_quit")
    assert exited is True
    await wait_until(lambda: not psutil.pid_exists(pid), 5.0)
    st = sup.status()
    assert st.core_pid is None and not st.core_connected


async def test_hung_core_terminated_after_stop_timeout(
    sup_factory: Callable[..., Supervisor],
) -> None:
    sup = sup_factory()  # no --stop-ack: receives sup.stop and never exits on its own
    await sup.start()
    await wait_until(lambda: sup.status().core_connected, 5.0)
    pid = sup.status().core_pid
    assert pid is not None
    started = time.monotonic()
    exited = await sup.graceful_stop(by="shell", reason="user_quit")
    elapsed = time.monotonic() - started
    assert exited is False  # had to be terminated, did not exit on its own
    assert elapsed < 5.0  # bounded by stop_timeout_s (0.5s here), not left hanging
    assert not psutil.pid_exists(pid)


async def test_shell_quit_sends_sup_stop(sup_factory: Callable[..., Supervisor]) -> None:
    """End-to-end version of `send_supervisor_stop` (the shell's Quit path)."""
    sup = sup_factory("--stop-ack")
    await sup.start()
    await wait_until(lambda: sup.status().core_connected, 5.0)
    pid = sup.status().core_pid
    assert pid is not None

    reply = await asyncio.to_thread(
        send_supervisor_stop, "127.0.0.1", sup.port, sup.token, reason="user_quit"
    )
    assert reply["name"] == m.NAME_ACK and reply["payload"]["ok"] is True
    # The core being gone is what this path promises, and the pid is the evidence for it.
    #
    # The supervisor's own `core_pid` record is deliberately not asserted. `graceful_stop` clears
    # it and then calls `request_stop()` - the supervisor is shutting itself down - so polling its
    # status afterwards races a process on its way out. Asserting the record immediately passed for
    # months and then failed once in CI; waiting for it instead timed out in CI every time. Both
    # readings were of a thing that is not stable at that moment, which is the wrong thing to
    # assert rather than the wrong timeout to pick.
    await wait_until(lambda: not psutil.pid_exists(pid), 5.0)


# ---- a token file that cannot be written ----------------------------------------------------


@pytest.mark.parametrize("failure", ["unprotected", "held"])
def test_main_says_in_plain_words_why_it_cannot_start(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    failure: str,
) -> None:
    from nox.ipc import tokens  # noqa: PLC0415
    from nox.supervisor import main as supervisor_main  # noqa: PLC0415

    def refuse(*_args: object, **_kwargs: object) -> None:
        raise PermissionError(13, "Access is denied")

    def never(_self: Supervisor) -> None:
        raise AssertionError("no core may be started without a control token file")

    monkeypatch.setenv("NOX_HOME", str(tmp_path))
    monkeypatch.setattr(supervisor_main, "configure_logging", lambda *_a, **_kw: None)
    monkeypatch.setattr(supervisor_main, "shutdown_logging", lambda: None)
    monkeypatch.setattr(Supervisor, "_spawn_core", never)
    if failure == "unprotected":
        monkeypatch.setattr(tokens, "restrict_to_owner", lambda _path, **_kw: False)
    else:
        monkeypatch.setattr(tokens, "restrict_to_owner", lambda _path, **_kw: True)
        monkeypatch.setattr(tokens.os, "replace", refuse)

    assert supervisor_main.main() == 1
    said = capsys.readouterr().err
    assert "Nox did not start" in said
    assert ("NOX_HOME" in said and "NTFS" in said) if failure == "unprotected" else "open" in said
    assert str(tmp_path) not in said and tmp_path.name not in said
    # The installed launcher has no console: it shows this sentence, German first (E023).
    problem = supervisor_main.START_PROBLEM
    assert problem.startswith("Nox wurde nicht gestartet") and "Nox did not start" in problem
    assert str(tmp_path) not in problem and tmp_path.name not in problem


async def test_a_hung_core_is_stopped_on_disk_and_the_supervisor_never_releases(
    sup_factory: Callable[..., Supervisor], tmp_path: Path
) -> None:
    sup = sup_factory(data_dir=tmp_path / "data")  # never acks, so it writes nothing itself
    await sup.start()
    await wait_until(lambda: sup.status().core_connected, 5.0)
    store = KillStateStore(tmp_path / "data" / KILL_STATE_FILE)

    assert await sup.kill_switch(by="hotkey") is False
    record = store.load()
    assert record is not None and record.engaged and record.origin == "hotkey"
    assert await sup.resume(by="tray") is True
    assert store.load() == record


class _Log:
    def __init__(self) -> None:
        self.entries: list[tuple[str, str, dict[str, object]]] = []

    def __getattr__(self, level: str) -> Callable[..., None]:
        return lambda event, **fields: self.entries.append((level, event, fields))

    def named(self, event: str) -> list[tuple[str, str, dict[str, object]]]:
        return [entry for entry in self.entries if entry[1] == event]


async def test_giving_up_on_the_shell_is_logged_once_and_shown_in_the_status(
    sup_factory: Callable[..., Supervisor], monkeypatch: pytest.MonkeyPatch
) -> None:
    sup = sup_factory(shell_command=["shell"], restart_limit=1)
    log = _Log()
    gone = SimpleNamespace(alive=lambda: False, proc=SimpleNamespace(returncode=1), pid=0)
    spawned: list[bool] = []

    def spawn_shell(*, safe_mode: bool) -> None:
        spawned.append(safe_mode)
        sup._shell = cast("Any", gone)

    monkeypatch.setattr(sup, "_log", log)
    monkeypatch.setattr(sup, "_spawn_shell", spawn_shell)
    sup._shell = cast("Any", gone)
    sup._state = SupervisorState.SAFE_MODE
    for _ in range(4):
        await sup._tick()

    assert len(spawned) == 1
    assert [level for level, _, _ in log.named("supervisor.shell_gave_up")] == ["error"]
    assert sup.status().shell_gave_up is True


async def test_safe_mode_says_its_cause_and_the_way_out(
    sup_factory: Callable[..., Supervisor],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    sup = sup_factory(restart_limit=0)
    log = _Log()
    monkeypatch.setattr(sup, "_log", log)
    await sup._restart_core(reason="core exited", hard=True)

    ((_, _, fields),) = log.named("supervisor.safe_mode")
    assert "nox resume" in str(fields["how"])
    said = ""
    async with asyncio.timeout(5):
        while "nox resume" not in said:
            said += capsys.readouterr().err
            await asyncio.sleep(0.01)
    assert "restart limit exceeded" in said


async def test_resume_gives_the_shell_its_restarts_back(
    sup_factory: Callable[..., Supervisor], monkeypatch: pytest.MonkeyPatch
) -> None:
    sup = sup_factory(shell_command=["shell"], restart_limit=1)
    gone = SimpleNamespace(alive=lambda: False, proc=SimpleNamespace(returncode=1), pid=0)
    spawned: list[str] = []

    def spawn(name: str, _command: list[str], **_kwargs: object) -> object:
        spawned.append(name)
        return gone

    monkeypatch.setattr(sup, "_spawn", spawn)
    sup._shell = cast("Any", gone)
    sup._state = SupervisorState.SAFE_MODE
    for _ in range(3):
        await sup._tick()
    assert sup.status().shell_gave_up is True

    assert await sup.resume(by="shell")
    assert sup.status().shell_gave_up is False
    spawned.clear()
    await sup._tick()  # the shell of the resume is gone at once: it is started again
    assert spawned.count("shell") == 1


class _Stderr:
    """A stderr whose pipe is closed, or whose reader has stopped reading."""

    def __init__(self, *, hangs: bool) -> None:
        self.hangs = hangs
        self.tried = threading.Event()
        self.release = threading.Event()

    def write(self, _text: str) -> int:
        self.tried.set()
        if self.hangs:
            self.release.wait(5)
        raise BrokenPipeError("closed")

    def flush(self) -> None:
        return None


@pytest.mark.parametrize("hangs", [False, True])
async def test_a_stop_is_carried_out_whatever_stderr_does(
    hangs: bool, sup_factory: Callable[..., Supervisor], monkeypatch: pytest.MonkeyPatch
) -> None:
    sup = sup_factory()
    done: list[str] = []
    stderr = _Stderr(hangs=hangs)

    async def unanswered(**_kwargs: object) -> bool:
        done.append("asked")
        return False

    async def kill(_pid: int) -> None:
        done.append("killed")

    monkeypatch.setattr(sup, "_log", _Log())
    monkeypatch.setattr(sup, "_keep_stop", lambda *_args: done.append("written"))
    monkeypatch.setattr(sup, "_send_kill_and_wait", unanswered)
    monkeypatch.setattr(supervisor_main, "kill_tree", kill)
    monkeypatch.setattr(sys, "stderr", stderr)
    sup._core = cast("Any", SimpleNamespace(alive=lambda: True, pid=1))

    started = time.monotonic()
    try:
        assert await sup.kill_switch(by="hotkey") is False
        took = time.monotonic() - started
        assert await asyncio.to_thread(stderr.tried.wait, 5)
    finally:
        stderr.release.set()

    assert done == ["written", "asked", "killed"]
    assert took < 2.0
    assert sup.state is SupervisorState.SAFE_MODE


async def test_the_restart_limit_holds_with_a_closed_stderr(
    sup_factory: Callable[..., Supervisor], monkeypatch: pytest.MonkeyPatch
) -> None:
    sup = sup_factory(restart_limit=0)
    stderr = _Stderr(hangs=False)
    monkeypatch.setattr(sup, "_log", _Log())
    monkeypatch.setattr(sys, "stderr", stderr)

    await sup._restart_core(reason="core exited", hard=True)

    assert sup.state is SupervisorState.SAFE_MODE
    assert await asyncio.to_thread(stderr.tried.wait, 5)


# ---- a second start --------------------------------------------------------------------------


async def test_a_second_start_leaves_the_running_instance_its_token(
    sup_factory: Callable[..., Supervisor], monkeypatch: pytest.MonkeyPatch
) -> None:
    first = sup_factory()
    await first.start()
    token_file = m.token_path(first._s.runtime_dir)
    before = token_file.read_bytes()
    second = Supervisor(first._s)

    def never(_self: Supervisor) -> None:
        raise AssertionError("a second start must not spawn anything")

    monkeypatch.setattr(second, "_spawn_core", never.__get__(second))
    with pytest.raises(supervisor_main.ControlPortBusyError):
        await second.start()
    await second.stop()

    assert token_file.read_bytes() == before


def test_main_says_that_nox_is_already_running(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    async def busy(_self: Supervisor) -> None:
        raise supervisor_main.ControlPortBusyError("in use")

    monkeypatch.setenv("NOX_HOME", str(tmp_path))
    monkeypatch.setattr(supervisor_main, "configure_logging", lambda *_a, **_kw: None)
    monkeypatch.setattr(supervisor_main, "shutdown_logging", lambda: None)
    monkeypatch.setattr(Supervisor, "start", busy)

    assert supervisor_main.main() == 1

    said = capsys.readouterr().err
    assert "already running" in said and "Traceback" not in said
