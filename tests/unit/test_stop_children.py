"""A program Nox started does not run on after a cancel, the kill switch or a time limit.

The stand-in program starts a child of its own, so every test checks the whole tree.
"""

from __future__ import annotations

import asyncio
import contextlib
import shutil
import subprocess
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import psutil
import pytest

_PROGRAM = """
import os, subprocess, sys, time
child = subprocess.Popen(
    [sys.executable, "-c", "import time; time.sleep(30)"],
    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
)
with open(sys.argv[1] + ".tmp", "w") as handle:
    handle.write(f"{os.getpid()} {child.pid}")
os.replace(sys.argv[1] + ".tmp", sys.argv[1])
time.sleep(30)
"""


class Tree:
    """A program with one child; both write down who they are."""

    def __init__(self, folder: Path) -> None:
        script = folder / "program.py"
        script.write_text(_PROGRAM, encoding="utf-8")
        self._pids = folder / "pids.txt"
        self.argv = [sys.executable, str(script), str(self._pids)]
        self._seen: list[psutil.Process] = []

    async def started(self) -> None:
        for _ in range(500):
            try:
                pids = self._pids.read_text().split()
            except OSError:  # not there yet, or (Windows) its rename into place is not over
                await asyncio.sleep(0.02)
                continue
            self._seen = [psutil.Process(int(p)) for p in pids]
            return
        raise AssertionError("the program never started")

    async def assert_ended(self, *, children: bool = True) -> None:
        expected = self._seen if children else self._seen[:1]
        _gone, alive = await asyncio.to_thread(psutil.wait_procs, expected, 3.0)
        for process in alive:  # our own stand-ins
            with contextlib.suppress(psutil.NoSuchProcess):
                process.kill()
        assert not alive, f"{len(alive)} of {len(expected)} processes run on"

    def cleanup(self) -> None:
        for process in self._seen:
            with contextlib.suppress(psutil.NoSuchProcess):
                process.kill()


@pytest.fixture
def tree(tmp_path: Path) -> Iterator[Tree]:
    program = Tree(tmp_path)
    yield program
    program.cleanup()


def redirect_spawn(monkeypatch: pytest.MonkeyPatch, argv: list[str]) -> None:
    """Whatever is started through asyncio starts the stand-in instead, with the same pipes."""
    real = asyncio.create_subprocess_exec

    async def spawn(*_args: Any, **kwargs: Any) -> asyncio.subprocess.Process:
        for key in ("cwd", "env", "creationflags"):
            kwargs.pop(key, None)
        return await real(*argv, **kwargs)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)


async def cancel(task: asyncio.Task[Any]) -> None:
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task


async def cancel_when_started(tree: Tree, call: Any) -> None:
    task = asyncio.ensure_future(call)
    await tree.started()
    await cancel(task)
    await tree.assert_ended()


# ---- preset actions -----------------------------------------------------------------------------


def _action(tree: Tree, **extra: Any) -> Any:
    from nox.core.config.presets import PresetActionConfig

    return PresetActionConfig(id="long", name="Long", command=tree.argv, **extra)


async def test_cancel_ends_a_preset_action(tree: Tree) -> None:
    from nox.presets.actions import run_action

    await cancel_when_started(tree, run_action(_action(tree)))


async def test_a_preset_action_over_time_ends_with_its_children(tree: Tree) -> None:
    from nox.presets.actions import run_action

    run = asyncio.ensure_future(run_action(_action(tree, timeout_s=3.0)))
    await tree.started()
    result = await run
    assert result.timed_out
    await tree.assert_ended()


async def test_a_second_cancel_does_not_keep_the_program_alive(tree: Tree) -> None:
    from nox.presets.actions import run_action

    run = asyncio.ensure_future(run_action(_action(tree)))
    await tree.started()
    run.cancel()
    await asyncio.sleep(0)
    await cancel(run)
    await tree.assert_ended()


def test_a_preset_action_gets_its_own_time_limit_from_the_executor(tree: Tree) -> None:
    from nox.core.config.presets import PresetsConfig
    from nox.presets.tools import _build_run_action

    config = PresetsConfig(actions=[_action(tree, timeout_s=200.0)])
    spec = _build_run_action(lambda: config)

    assert spec.call_timeout_s is not None
    limit = spec.call_timeout_s({"action": "long"})
    assert limit is not None and limit > 200.0
    assert spec.call_timeout_s({"action": "unknown"}) is None


async def test_the_kill_switch_ends_an_action_tried_from_the_dashboard(tree: Tree) -> None:
    from nox.core.config.presets import PresetsConfig
    from nox.ipc.errors import IpcError
    from nox.presets.ipc import ActionTestInput, register_preset_ipc

    handlers: dict[str, Any] = {}
    registry = SimpleNamespace(register=lambda name, _model, fn, **_kw: handlers.update({name: fn}))
    config = PresetsConfig(actions=[_action(tree)])
    stop = register_preset_ipc(registry, None, lambda: config)  # type: ignore[arg-type]

    request = asyncio.ensure_future(
        handlers["presets.test_action"](None, ActionTestInput(action="long"))
    )
    await tree.started()
    assert stop is not None, "nothing for the kill switch to call"
    await stop()
    with pytest.raises(IpcError):
        await request
    await tree.assert_ended()


# ---- extend -------------------------------------------------------------------------------------


def _runner(config: Any) -> Any:
    from nox.extend.runner import ProposalRunner
    from tests._fake_sandbox import StandInSandbox

    return ProposalRunner(
        settings=lambda: config,
        call_tool=None,
        tool_known=lambda _n: True,
        sandbox=StandInSandbox,
    )


def _checkout(folder: Path) -> Path:
    place = folder / "checkout"
    place.mkdir()
    git = ["git", "-C", str(place), "-c", "user.name=Test", "-c", "user.email=t@example.invalid"]
    subprocess.run(["git", "init", "-q", str(place)], check=True, capture_output=True)
    subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "start"], check=True)
    return place


async def test_cancel_ends_the_test_run_of_a_proposal(tree: Tree, tmp_path: Path) -> None:
    from nox.core.config.extend import ExtendConfig

    config = ExtendConfig(test_command=tree.argv)
    await cancel_when_started(tree, _runner(config)._tests(config, _checkout(tmp_path)))


async def test_a_test_run_over_time_ends_with_its_children(tree: Tree, tmp_path: Path) -> None:
    from nox.core.config.extend import ExtendConfig

    config = ExtendConfig(test_command=tree.argv, test_timeout_s=3.0)
    run = asyncio.ensure_future(_runner(config)._tests(config, _checkout(tmp_path)))
    await tree.started()
    _, passed = await run
    assert not passed
    await tree.assert_ended()


async def test_cancel_ends_a_git_command(
    tree: Tree, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from nox.extend.repo import run_git

    redirect_spawn(monkeypatch, tree.argv)
    await cancel_when_started(tree, run_git(tmp_path, "status"))


async def test_a_git_command_over_time_ends_with_its_children(
    tree: Tree, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from nox.extend.repo import GitError, run_git

    redirect_spawn(monkeypatch, tree.argv)
    run = asyncio.ensure_future(run_git(tmp_path, "status", timeout_s=3.0))
    await tree.started()
    with pytest.raises(GitError):
        await run
    await tree.assert_ended()


# ---- clips, packages, vision, cloud ------------------------------------------------------------


async def test_cancel_ends_a_clip_trim(
    tree: Tree, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from nox.clips.trim import TrimBackend

    redirect_spawn(monkeypatch, tree.argv)
    backend = TrimBackend(ffmpeg_path=sys.executable)
    await cancel_when_started(
        tree, backend.trim(tmp_path / "in.mp4", tmp_path / "out.mp4", in_s=0, out_s=1)
    )


async def test_cancel_ends_a_package_command(tree: Tree) -> None:
    from nox.hands import install

    task = asyncio.ensure_future(install._real_package_runner(tree.argv))
    await tree.started()
    await cancel(task)
    # Windows: the whole tree. Elsewhere only the started program is asked to end - it is `sudo`
    # there, which passes the request on; the stand-in does not.
    await tree.assert_ended(children=install.sys.platform == "win32")


async def test_on_linux_a_package_command_is_asked_to_end_not_killed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`sudo` passes a termination request on to apt-get; a kill would leave apt-get running."""
    from nox.hands import install

    class Sudo:
        pid = 0
        returncode: int | None = None
        calls: list[str] = []

        async def communicate(self) -> tuple[bytes, bytes]:
            await asyncio.sleep(30)
            return b"", b""

        def terminate(self) -> None:
            self.calls.append("terminate")

        def kill(self) -> None:
            self.calls.append("kill")

        async def wait(self) -> int:
            return 0

    sudo = Sudo()

    async def spawn(*_args: Any, **_kwargs: Any) -> Sudo:
        return sudo

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    monkeypatch.setattr(install.sys, "platform", "linux")
    run = asyncio.ensure_future(install._real_package_runner(["sudo", "-n", "apt-get"]))
    await asyncio.sleep(0.05)
    await cancel(run)

    assert sudo.calls == ["terminate"]


def test_a_package_command_has_time_to_finish() -> None:
    """The time limit now ends the installer, so it has to be long enough for one."""
    from nox.hands.packages import register_package_tools
    from nox.tools.registry import ToolRegistry

    registry = ToolRegistry()

    async def never(_argv: list[str]) -> tuple[int, str, str]:
        return 0, "", ""

    register_package_tools(registry, never)

    for name in ("package.install", "package.remove"):
        limit = registry.get(name).timeout_s
        assert limit is not None and limit >= 600


async def test_cancel_ends_the_cloud_vision_call(
    tree: Tree, monkeypatch: pytest.MonkeyPatch
) -> None:
    from nox.hands.senses import ClaudeVision

    redirect_spawn(monkeypatch, tree.argv)
    vision = ClaudeVision(lambda: ["claude"])
    await cancel_when_started(tree, vision.describe(b"png", "what is there"))


async def test_cancel_ends_a_one_shot_claude_call(tree: Tree) -> None:
    from nox.ai.providers import claude_code

    async def call() -> None:
        proc = await asyncio.create_subprocess_exec(*tree.argv)
        try:
            await proc.wait()
        finally:
            await claude_code._kill(proc)

    await cancel_when_started(tree, call())


# ---- node tools ---------------------------------------------------------------------------------


async def test_cancel_ends_a_notification(tree: Tree, monkeypatch: pytest.MonkeyPatch) -> None:
    from nox.node.device.tools import PlatformNotifier

    redirect_spawn(monkeypatch, tree.argv)
    # Without notify-send nothing is started on Linux; the stand-in replaces it anyway.
    monkeypatch.setattr(shutil, "which", lambda *_args, **_kwargs: sys.executable)
    await cancel_when_started(tree, PlatformNotifier().show("Title", "Text"))


async def test_cancel_ends_a_media_command(tree: Tree) -> None:
    from nox.node.device.world.media import run_quietly

    await cancel_when_started(tree, run_quietly(tree.argv, {}))


# ---- long-running processes ---------------------------------------------------------------------


async def test_stopping_an_mcp_server_ends_its_children(tree: Tree) -> None:
    from nox.mcp.launch import _Process

    process = await asyncio.create_subprocess_exec(
        *tree.argv,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    server = _Process(process)
    await tree.started()
    await server.terminate(1.0)
    await tree.assert_ended()


class _Stubborn:
    """A process that ignores the request to end; only a kill ends it."""

    def __init__(self) -> None:
        self.pid = 0
        self.returncode: int | None = None
        self.stdout = self.stdin = object()
        self.stderr = None
        self.killed = False
        self._killed_event = asyncio.Event()

    def terminate(self) -> None:
        pass

    def kill(self) -> None:
        self.killed = True
        self._killed_event.set()

    async def wait(self) -> int:
        await self._killed_event.wait()
        return -9


async def test_a_cancelled_mcp_stop_still_kills_the_server() -> None:
    from nox.mcp.launch import _Process

    process = _Stubborn()
    stop = asyncio.ensure_future(_Process(process).terminate(5.0))  # type: ignore[arg-type]
    await asyncio.sleep(0.05)
    await cancel(stop)

    assert process.killed


async def test_an_mcp_stop_cancelled_while_closing_still_ends_the_server() -> None:
    from nox.mcp.servers import McpServerManager

    ended: list[float] = []

    class Client:
        async def close(self) -> None:
            await asyncio.sleep(30)

    class Process:
        async def terminate(self, timeout_s: float) -> None:
            ended.append(timeout_s)

        async def wait(self) -> int:
            return 0

    server = SimpleNamespace(monitor=None, client=Client(), process=Process())
    manager = object.__new__(McpServerManager)
    manager._unregister = lambda _server: None  # type: ignore[method-assign]
    teardown = asyncio.ensure_future(McpServerManager._teardown(manager, server))  # type: ignore[arg-type]
    await asyncio.sleep(0.05)
    await cancel(teardown)

    assert ended, "the server's process was never told to end"


def _plugin_terminate(process: Any, timeout_s: float) -> Any:
    from nox.plugins.manager import PluginManager

    manager = SimpleNamespace(settings=SimpleNamespace(terminate_timeout_s=timeout_s))
    record = SimpleNamespace(process=process, plugin_id="example")
    return PluginManager._terminate(manager, record)  # type: ignore[arg-type]


async def test_ending_a_plugin_ends_its_children(tree: Tree) -> None:
    process = await asyncio.to_thread(subprocess.Popen, tree.argv)
    await tree.started()
    await _plugin_terminate(process, 2.0)
    await tree.assert_ended()


class _StubbornPopen:
    def __init__(self) -> None:
        self.pid = 0
        self.asked = False
        self.killed = False

    def poll(self) -> int | None:
        return -9 if self.killed else None

    def terminate(self) -> None:
        self.asked = True

    def kill(self) -> None:
        self.killed = True

    def wait(self, timeout: float | None = None) -> int:
        import time

        deadline = time.monotonic() + 2.0
        while not self.killed and time.monotonic() < deadline:
            time.sleep(0.01)
        return -9


async def test_a_cancelled_plugin_stop_still_kills_the_worker() -> None:
    process = _StubbornPopen()
    stop = asyncio.ensure_future(_plugin_terminate(process, 5.0))
    await asyncio.sleep(0.05)
    await cancel(stop)

    assert process.killed


async def test_a_cancelled_worker_stop_still_kills_every_worker() -> None:
    from nox.core.boot.workers import WorkerSupervisor

    processes = [_StubbornPopen(), _StubbornPopen()]
    workers = {
        str(i): SimpleNamespace(
            service=str(i), process=p, registered=asyncio.Event(), client_id=None
        )
        for i, p in enumerate(processes)
    }
    supervisor = SimpleNamespace(_workers=workers)
    stop = asyncio.ensure_future(WorkerSupervisor.terminate_all(supervisor))  # type: ignore[arg-type]
    await asyncio.sleep(0.05)
    await cancel(stop)

    assert [p.killed for p in processes] == [True, True]


def _download_service(tree: Tree, tmp_path: Path) -> Any:
    from nox.voice.service import VoiceModelService

    async def spawn(_argv: Any) -> Any:
        return await asyncio.create_subprocess_exec(*tree.argv, stdout=asyncio.subprocess.PIPE)

    return VoiceModelService(
        engine=lambda: "piper",
        models_root=lambda: tmp_path,
        privacy_mode=lambda: "full",
        spawn=spawn,
    )


async def test_a_cancelled_model_download_ends_its_process(tree: Tree, tmp_path: Path) -> None:
    service = _download_service(tree, tmp_path)
    await cancel_when_started(tree, service._run([], "piper"))


async def test_the_kill_switch_stops_a_model_download(tree: Tree, tmp_path: Path) -> None:
    service = _download_service(tree, tmp_path)
    service._task = asyncio.ensure_future(service._run([], "piper"))
    await tree.started()

    stop = getattr(service, "cancel_download", None)
    assert stop is not None, "nothing for the kill switch to call"
    await stop()

    await tree.assert_ended()
    assert not service.running


async def test_a_cancelled_sandbox_stop_still_kills_the_process() -> None:
    from nox.sandbox.process import ProcessIo, SandboxProcess

    dead = asyncio.Event()

    async def read(_n: int) -> bytes:
        await dead.wait()
        return b""

    async def write(_data: bytes) -> None:
        return None

    async def wait() -> int | None:
        await dead.wait()
        return -9

    async def cleanup() -> None:
        return None

    process = SandboxProcess(
        ProcessIo(
            pid=0,
            read_out=read,
            read_err=read,
            write_in=write,
            close_in=lambda: None,
            wait=wait,
            kill=dead.set,
            cleanup=cleanup,
        ),
        max_message_bytes=1024,
        stderr_bytes=1024,
    )
    stop = asyncio.ensure_future(process.stop(grace_s=5.0))
    await asyncio.sleep(0.05)
    await cancel(stop)

    try:
        await asyncio.wait_for(dead.wait(), 1.0)
    finally:
        dead.set()


@pytest.mark.parametrize("entry", ["run", "start"])
async def test_a_cancel_while_the_forwarder_starts_releases_it(entry: str, tmp_path: Path) -> None:
    import threading

    from nox.sandbox.model import EgressDecl, Limits
    from nox.sandbox.windows import WindowsSandbox

    release, released = threading.Event(), threading.Event()
    forwarder = SimpleNamespace(close=released.set)

    def start_forwarder(*_args: Any) -> Any:
        release.wait(5.0)
        return forwarder, 1, (0, 0.0), range(1, 2)

    async def ready(*_args: Any) -> None:
        return None

    sandbox: Any = object.__new__(WindowsSandbox)
    sandbox._check_egress = lambda *_args: None
    sandbox.container_sid_for = lambda _workload: "sid"
    sandbox._ensure_runtime = ready
    sandbox._prepare_workdir = lambda *_args: (tmp_path, False)
    sandbox._start_forwarder = start_forwarder
    call = asyncio.ensure_future(
        getattr(sandbox, entry)(
            ["program"],
            cwd=None,
            egress=EgressDecl(hosts=("example.org:443",)),
            limits=Limits(),
            proxy_port=None,
            proxy_socket="pipe",
        )
    )
    await asyncio.sleep(0.05)
    await cancel(call)
    release.set()

    assert await asyncio.to_thread(released.wait, 3.0), "the forwarder runs on"


def test_the_kill_switch_closes_the_browser(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from nox.core.config import NoxConfig
    from nox.hands import install
    from nox.sandbox import SandboxUnavailable
    from nox.tools.registry import ToolRegistry

    def no_sandbox(**_kwargs: Any) -> Any:
        raise SandboxUnavailable("not in this test")

    monkeypatch.setattr(install, "make_sandbox", no_sandbox)
    monkeypatch.setattr(install, "resolve_all", lambda *_args: [])
    config = NoxConfig()
    config.hands.browser_enabled = True
    hooks: dict[str, Callable[[], Any]] = {}
    killswitch = SimpleNamespace(register_stop_hook=lambda name, hook: hooks.update({name: hook}))
    core = SimpleNamespace(
        config=config,
        tool_registry=ToolRegistry(),
        security=SimpleNamespace(killswitch=killswitch),
        db=None,
        registry=None,
        bus=None,
    )

    runtime: Any = install.install(core)  # type: ignore[arg-type]

    assert hooks.get("hands.browser") == runtime.browser.close
