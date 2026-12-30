"""A privacy choice made while Nox runs is still in force after the next start."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest

from nox.app import DEFAULTS_PATH, PROFILES_DIR, NoxCore
from nox.core.config import load_config
from nox.core.logging import set_private_logging
from nox.core.state import PrivacyMode
from nox.ipc.errors import IpcError
from nox.ipc.handlers.core import CoreHandlers, PrivacySet, StateGet
from nox.private.install import PrivateSet, install
from tests._ports import free_port_base


@pytest.fixture(autouse=True)
def _plain_logging() -> Iterator[None]:
    yield
    set_private_logging(False)


def _config(tmp_path: Path):
    base = free_port_base()
    overrides = {
        "paths": {
            name: str(tmp_path / name)
            for name in (
                "data_dir",
                "vault_dir",
                "index_dir",
                "database_dir",
                "cache_dir",
                "backups_dir",
                "runtime_dir",
                "logs_dir",
            )
        },
        "ipc": {"port": base, "http_port": base + 1},
        "health": {"check_interval_s": 3600},
        "logging": {"level": "WARNING"},
    }
    (tmp_path / "vault_dir").mkdir(exist_ok=True)
    return load_config(DEFAULTS_PATH, None, None, overrides)


def _core(tmp_path: Path) -> NoxCore:
    return NoxCore(_config(tmp_path), voice=False, profiles_dir=PROFILES_DIR, extensions=False)


async def test_a_stricter_mode_and_a_closed_microphone_survive_a_restart(tmp_path: Path) -> None:
    core = _core(tmp_path)
    await core.start()
    try:
        await CoreHandlers(core).privacy_set(
            SimpleNamespace(role="dashboard"),  # type: ignore[arg-type]
            PrivacySet(mode=PrivacyMode.OFFLINE, microphone=False),
        )
    finally:
        await core.stop()

    restarted = _core(tmp_path)
    await restarted.start()
    try:
        assert restarted.security is not None and restarted.state is not None
        assert restarted.security.privacy.mode is PrivacyMode.OFFLINE
        assert restarted.security.privacy.capture_flags["microphone"] is False
        assert restarted.state.get("privacy.mode") == "offline"
    finally:
        await restarted.stop()


async def test_private_mode_stays_on_across_a_restart(tmp_path: Path) -> None:
    core = _core(tmp_path)
    await core.start()
    try:
        runtime = install(core)
        assert runtime.reset is not None
        await runtime.reset
        await runtime.session.set(True, by="dashboard", language="en")
    finally:
        await core.stop()

    restarted = _core(tmp_path)
    await restarted.start()
    try:
        assert restarted.security is not None and restarted.state is not None
        assert restarted.orchestrator is not None
        privacy = restarted.security.privacy
        assert privacy.private_session is True
        assert privacy.allows_cloud() is False
        assert privacy.allows_memory_write() is False
        assert restarted.orchestrator.private_session() is True
        assert restarted.state.get("privacy.private_session") is True
        runtime = install(restarted)
        assert runtime.reset is not None
        await runtime.reset
        assert restarted.state.get("privacy.private_session") is True
        await runtime.session.set(False, by="dashboard", language="en")
    finally:
        await restarted.stop()

    third = _core(tmp_path)
    await third.start()
    try:
        assert third.security is not None
        assert third.security.privacy.private_session is False
    finally:
        await third.stop()


class _Proactive:
    def __init__(self) -> None:
        self.notices: list[tuple[str, str, str]] = []
        self.service = self

    async def notify(self, kind: str, priority: str, text: str) -> None:
        self.notices.append((kind, priority, text))

    async def stop(self) -> None:
        pass


async def _seen_by_a_late_dashboard(core: NoxCore) -> bool:
    """What a dashboard that connects after the start reads (`state.get`)."""
    dashboard = SimpleNamespace(role="dashboard")
    reply = await CoreHandlers(core).state_get(
        dashboard,  # type: ignore[arg-type]
        StateGet(path="privacy.kept_choice_unreadable"),
    )
    return reply["value"]


async def test_a_late_dashboard_learns_of_an_unreadable_choice_until_one_is_saved(
    tmp_path: Path,
) -> None:
    (tmp_path / "data_dir").mkdir()
    (tmp_path / "data_dir" / "privacy.json").write_bytes(b"{")  # noqa: ASYNC240

    core = _core(tmp_path)
    await core.start()
    try:
        assert core.security is not None
        assert await _seen_by_a_late_dashboard(core) is True
        # A write Nox makes on its own is not the owner's new choice.
        await core.security.privacy.set_capture(screen=True, by="system")
        await core.security.privacy.flush()
        assert await _seen_by_a_late_dashboard(core) is True
    finally:
        await core.stop()

    restarted = _core(tmp_path)
    await restarted.start()
    try:
        assert await _seen_by_a_late_dashboard(restarted) is True
        await CoreHandlers(restarted).privacy_set(
            SimpleNamespace(role="dashboard"),  # type: ignore[arg-type]
            PrivacySet(mode=PrivacyMode.BALANCED, confirmed=True),
        )
        assert await _seen_by_a_late_dashboard(restarted) is False
    finally:
        await restarted.stop()

    third = _core(tmp_path)
    await third.start()
    try:
        assert await _seen_by_a_late_dashboard(third) is False
    finally:
        await third.stop()


async def test_screenshots_allowed_with_privacy_set_survive_a_restart(
    tmp_path: Path,
) -> None:
    core = _core(tmp_path)
    await core.start()
    try:
        assert core.security is not None
        assert core.security.privacy.capture_flags["screen"] is False  # as shipped
        await CoreHandlers(core).privacy_set(
            SimpleNamespace(role="dashboard"),  # type: ignore[arg-type]
            PrivacySet(screen=True),
        )
    finally:
        await core.stop()

    restarted = _core(tmp_path)
    await restarted.start()
    try:
        assert restarted.security is not None
        flags = restarted.security.privacy.capture_flags
        assert flags["screen"] is True and flags["camera"] is False
    finally:
        await restarted.stop()


@pytest.mark.parametrize("ready", [True, False])
async def test_an_unreadable_choice_is_spoken_only_to_a_ready_voice_worker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ready: bool
) -> None:
    proactive = _Proactive()
    monkeypatch.setattr("nox.app.VOICE_READY_TIMEOUT_S", 0.05)
    (tmp_path / "data_dir").mkdir()
    (tmp_path / "data_dir" / "privacy.json").write_bytes(b"{")  # noqa: ASYNC240

    core = _core(tmp_path)
    await core.start()
    try:
        worker = SimpleNamespace(registered=asyncio.Event())
        if ready:
            worker.registered.set()
        core.extensions = {"proactive": proactive}
        with monkeypatch.context() as patched:
            patched.setattr(core.workers, "get", lambda _service: worker)
            await core._announce_unreadable_choice()
    finally:
        core.extensions = {}
        await core.stop()

    if not ready:
        assert proactive.notices == []
        return
    [(kind, priority, text)] = proactive.notices
    assert (kind, priority) == ("urgent", "data_loss")
    assert "Privatsphäre" in text and "Einstellungen" in text


async def test_a_readable_choice_is_not_announced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proactive = _Proactive()

    async def installed(_core: object, _names: object) -> dict[str, object]:
        return {"proactive": proactive}

    monkeypatch.setattr("nox.app.install_extensions", installed)

    core = NoxCore(_config(tmp_path), voice=False, profiles_dir=PROFILES_DIR)
    await core.start()
    await core.stop()

    assert proactive.notices == []


@pytest.mark.parametrize("caller", ["privacy.set", "privacy.private_session", "voice"])
async def test_a_caller_is_told_when_the_choice_could_not_be_saved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caller: str
) -> None:
    core = _core(tmp_path)
    await core.start()
    try:
        assert core.orchestrator is not None and core.registry is not None
        runtime = install(core)
        assert runtime.reset is not None
        await runtime.reset

        def refuse(*_args: object) -> None:
            raise PermissionError("held by another program")

        dashboard = SimpleNamespace(role="dashboard")
        with monkeypatch.context() as patched:
            patched.setattr("nox.security.privacy._replace_file", refuse)
            if caller == "voice":
                assert core.orchestrator.private_command is not None
                answer = await core.orchestrator.private_command("private mode on", "en", True)
                assert answer is not None and "could not be saved" in answer
            else:
                with pytest.raises(IpcError, match="could not be saved"):
                    if caller == "privacy.set":
                        await CoreHandlers(core).privacy_set(
                            dashboard,  # type: ignore[arg-type]
                            PrivacySet(mode=PrivacyMode.OFFLINE),
                        )
                    else:
                        handler = core.registry.get(caller).handler
                        await handler(dashboard, PrivateSet(active=True))
                for task in list(runtime.speaking):
                    await task
    finally:
        await core.stop()
