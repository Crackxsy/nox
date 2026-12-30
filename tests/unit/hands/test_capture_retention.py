"""The one-hour limit on pictures holds whatever hands tools are switched on."""

from __future__ import annotations

import asyncio
import os
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from nox.core.config import NoxConfig
from nox.hands.install import install
from nox.tools.registry import ToolRegistry
from tests.unit.fakes import wait_until

KINDS = ("screen", "camera", "browser")


def _picture(captures: Path, kind: str, name: str, age_s: float) -> Path:
    path = captures / kind / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\x89PNG\r\n\x1a\n")
    stamp = time.time() - age_s
    os.utime(path, (stamp, stamp))
    return path


def _core(tmp_path: Path, *, senses: bool, browser: bool) -> SimpleNamespace:
    config = NoxConfig.model_validate(
        {
            "paths": {"data_dir": str(tmp_path), "runtime_dir": str(tmp_path / "runtime")},
            "hands": {
                "senses_enabled": senses,
                "browser_enabled": browser,
                "web_enabled": False,
                "packages_enabled": False,
            },
        }
    )
    privacy = SimpleNamespace(mode=None, match_zone=lambda *_a: None)
    security = SimpleNamespace(privacy=privacy, killswitch=None, egress=None, gate=None)
    return SimpleNamespace(config=config, tool_registry=ToolRegistry(), security=security, db=None)


@pytest.mark.parametrize("browser_on", [True, False])
async def test_old_pictures_are_deleted_with_the_senses_tools_off(
    tmp_path: Path, browser_on: bool
) -> None:
    captures = tmp_path / "runtime" / "hands" / "captures"
    old = [_picture(captures, kind, f"{kind}-1-0000000a.png", 2 * 3600) for kind in KINDS]
    fresh = _picture(captures, "screen", "screen-2-0000000b.png", 60)
    foreign = _picture(captures, "screen", "urlaub.png", 2 * 3600)

    core = _core(tmp_path, senses=False, browser=browser_on)
    runtime = install(core)
    try:
        await wait_until(lambda: not any(p.exists() for p in old), what="old pictures deleted")
        assert fresh.exists() and foreign.exists()
        names = core.tool_registry.names()
        assert "screen.capture" not in names and "captures.list" not in names
    finally:
        await runtime.stop()


async def test_stopping_ends_the_clean_up(tmp_path: Path) -> None:
    runtime = install(_core(tmp_path, senses=False, browser=False))
    await runtime.stop()
    await asyncio.sleep(0)

    left = [t for t in asyncio.all_tasks() if t.get_name() == "captures-retention"]
    assert all(task.done() for task in left)


@pytest.mark.parametrize("senses", [True, False])
async def test_there_is_exactly_one_clean_up(tmp_path: Path, senses: bool) -> None:
    runtime = install(_core(tmp_path, senses=senses, browser=False))
    try:
        running = [t for t in asyncio.all_tasks() if t.get_name() == "captures-retention"]
        assert len([t for t in running if not t.done()]) == 1
    finally:
        await runtime.stop()


async def test_a_clean_up_that_fails_is_tried_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import nox.hands.capture_files as files_mod

    captures = tmp_path / "runtime" / "hands" / "captures"
    old = _picture(captures, "screen", "screen-1-0000000a.png", 2 * 3600)
    working = files_mod.capture_files
    calls: list[int] = []

    def locked_once(*args: object) -> object:
        calls.append(1)
        if len(calls) == 1:
            raise OSError("locked")
        return working(*args)  # type: ignore[arg-type]

    monkeypatch.setattr(files_mod, "capture_files", locked_once)
    monkeypatch.setattr(files_mod, "_SWEEP_S", 0.01)

    runtime = install(_core(tmp_path, senses=False, browser=False))
    try:
        await wait_until(lambda: not old.exists(), what="old picture deleted on a later round")
    finally:
        await runtime.stop()
