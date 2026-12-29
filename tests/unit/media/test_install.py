"""Which computers get the tools."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from nox.media import install as media_install
from nox.tools.registry import ToolRegistry


def _core() -> SimpleNamespace:
    return SimpleNamespace(
        tool_registry=ToolRegistry(),
        tool_executor=None,
        security=SimpleNamespace(engine=SimpleNamespace(mark_tainted=lambda _c, _t: None)),
        state=None,
        orchestrator=SimpleNamespace(music_gate=None),
    )


def test_windows_gets_the_tools_and_the_spoken_commands(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(media_install.sys, "platform", "win32")
    core = _core()

    media_install.install(core)

    assert core.tool_registry.names() == ["media.control", "media.now_playing"]
    assert core.orchestrator.music_gate is not None


def test_elsewhere_nothing_is_registered(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(media_install.sys, "platform", "linux")
    core = _core()

    media_install.install(core)

    assert not core.tool_registry.names()
    assert core.orchestrator.music_gate is None
