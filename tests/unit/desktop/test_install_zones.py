"""The installed window tools use the privacy zones of this machine."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from nox.desktop import install
from nox.desktop.win32 import WindowInfo
from nox.tools.registry import ToolRegistry

BANK = WindowInfo(handle=1, title="My Bank", process_name="browser.exe", pid=10, minimized=False)
NOTES = WindowInfo(handle=2, title="notes", process_name="editor.exe", pid=11, minimized=False)


class Probe:
    def windows(self) -> list[WindowInfo]:
        return [BANK, NOTES]


async def test_zoned_windows_are_not_listed_by_the_installed_tool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(install.sys, "platform", "win32")
    monkeypatch.setattr(install, "RealWindowProbe", Probe)
    monkeypatch.setattr(install, "_install_computer_use", lambda _core: None)
    monkeypatch.setattr(install, "_game_pids", lambda _core: set())
    privacy = SimpleNamespace(
        match_zone=lambda title, process: "banking" if "Bank" in title else None
    )
    registry = ToolRegistry()
    core = SimpleNamespace(tool_registry=registry, security=SimpleNamespace(privacy=privacy))

    install.install(core)  # type: ignore[arg-type]

    spec = registry.get("desktop.windows")
    assert spec is not None
    listed = await spec.handler({})
    assert [window["title"] for window in listed["windows"]] == ["notes"]
