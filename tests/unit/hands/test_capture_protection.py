"""Every way that creates the captures folder restricts it to the owner - also after the folder was
deleted while Nox runs - and a picture that cannot be protected is no success."""

from __future__ import annotations

import shutil
import subprocess
import sys
from collections.abc import Awaitable, Callable
from pathlib import Path

import pytest

import nox.hands.capture_files as files_mod
import nox.hands.senses as senses_mod
from nox.hands.browser import BrowserSession, BrowserSettings
from nox.hands.senses import Senses
from nox.node.hub.world_routes import store_capture
from nox.sandbox.netguard import NetGuard
from tests.unit.hands.test_senses import PNG, FakePrivacy, Recorder

#: One capture through one of the three ways: True when it was reported as a success.
Take = Callable[[], Awaitable[bool]]


class FakePage:
    url = "https://beispiel.test/"

    async def screenshot(self, *, path: str, full_page: bool = False) -> None:
        Path(path).write_bytes(PNG)  # noqa: ASYNC240 - a stand-in for Playwright


def _senses(data: Path) -> Senses:
    return Senses(
        captures_root=data / "captures", privacy=FakePrivacy(), screen=Recorder(), within=data
    )


def _take(way: str, data: Path) -> Take:
    captures = data / "captures"
    if way == "senses":
        senses = _senses(data)

        async def screen() -> bool:
            return (await senses.capture_screen())["ok"] is True

        return screen
    if way == "browser":
        settings = BrowserSettings(
            screenshots_dir=str(captures / "browser"), screenshots_within=str(data)
        )
        session = BrowserSession(lambda: settings, NetGuard())
        session._page = FakePage()

        async def page() -> bool:
            return (await session.screenshot(False))["ok"] is True

        return page

    async def node() -> bool:
        try:
            store_capture(captures, "screen", PNG, within=data)
        except OSError:
            return False
        return True

    return node


def _restrict_with(monkeypatch: pytest.MonkeyPatch, result: Callable[[Path], bool]) -> None:
    def restrict(path: Path, *, directory: bool = False, strict: bool = True) -> bool:
        return result(path)

    for module in (files_mod, senses_mod):
        monkeypatch.setattr(module, "restrict_to_owner", restrict, raising=False)


WAYS = ["senses", "browser", "node"]


@pytest.mark.parametrize("way", WAYS)
async def test_a_folder_deleted_while_running_is_restricted_again(
    way: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    restricted: list[Path] = []
    _restrict_with(monkeypatch, lambda path: restricted.append(path) is None)
    take = _take(way, tmp_path)

    assert await take()
    assert restricted == [tmp_path / "captures"]

    shutil.rmtree(tmp_path / "captures")
    restricted.clear()

    assert await take()
    assert restricted == [tmp_path / "captures"]


@pytest.mark.parametrize("way", WAYS)
async def test_a_picture_that_cannot_be_protected_is_no_success(
    way: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    allowed = [True]
    _restrict_with(monkeypatch, lambda _path: allowed[0])
    take = _take(way, tmp_path)
    assert await take()

    shutil.rmtree(tmp_path / "captures")
    allowed[0] = False

    assert not await take()
    assert not list(tmp_path.rglob("*.png"))  # noqa: ASYNC240 - a test reading a folder


@pytest.mark.parametrize("way", WAYS)
async def test_a_folder_that_cannot_be_created_is_no_success(way: str, tmp_path: Path) -> None:
    (tmp_path / "captures").write_bytes(b"a file where the folder belongs")

    assert not await _take(way, tmp_path)()


async def test_the_browser_keeps_no_screenshot_without_a_configured_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    session = BrowserSession(lambda: BrowserSettings(), NetGuard())
    session._page = FakePage()

    result = await session.screenshot(False)

    assert result["error"] == "capture.unavailable"
    assert not list(tmp_path.iterdir())  # noqa: ASYNC240 - a test reading a folder


def _inherited_entries(folder: Path) -> list[str]:
    shown = subprocess.run(  # noqa: S603, S607 - fixed argv
        ["icacls", str(folder)], capture_output=True, check=True
    )
    return [line for line in shown.stdout.decode("utf-8", "replace").splitlines() if "(I)" in line]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows access lists")
@pytest.mark.parametrize("way", WAYS)
async def test_the_real_access_list_is_set_again_after_a_delete(way: str, tmp_path: Path) -> None:
    take = _take(way, tmp_path)
    assert await take()
    shutil.rmtree(tmp_path / "captures")

    assert await take()

    assert _inherited_entries(tmp_path / "captures") == []
