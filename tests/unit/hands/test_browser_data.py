"""`browserdata.*`: what Nox's own browser keeps can be seen and deleted (BEF-werkzeuge-W091).
No browser is started: the profile is a folder with made-up files."""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

import pytest

from nox.hands.browser import BrowserSession, BrowserSettings, register_browser_data_tools
from nox.sandbox.netguard import NetGuard
from nox.security.model import Decision, Risk
from nox.security.permissions import (
    DefaultPermissionEngine,
    PermissionRequest,
    PrivacySnapshot,
)
from nox.security.profiles import YamlProfileProvider
from nox.tools.registry import ToolRegistry


def _session(profile: Path | str) -> BrowserSession:
    return BrowserSession(lambda: BrowserSettings(profile_dir=str(profile)), NetGuard())


def _filled(tmp_path: Path) -> Path:
    profile = tmp_path / "browser" / "profile"
    (profile / "Default" / "Local Storage").mkdir(parents=True)
    (profile / "Default" / "Cookies").write_bytes(b"c" * 1000)
    (profile / "Default" / "Local Storage" / "site").write_bytes(b"s" * 500)
    return profile


def _tools(session: BrowserSession) -> ToolRegistry:
    registry = ToolRegistry()
    register_browser_data_tools(registry, session)
    return registry


async def _call(registry: ToolRegistry, name: str) -> dict[str, object]:
    spec = registry.get(name)
    assert spec is not None
    payload: dict[str, object] = {}
    if spec.prepare is not None:
        await spec.prepare(payload)
    return await spec.handler(payload)


def test_looking_is_free_and_deleting_is_asked_every_time(tmp_path: Path) -> None:
    registry = _tools(_session(tmp_path / "profile"))
    size, delete = registry.get("browserdata.size"), registry.get("browserdata.delete")
    assert size is not None and delete is not None
    assert size.risk == Risk.READ and not size.side_effects
    assert delete.risk == Risk.MEDIUM and delete.side_effects and not delete.rememberable
    assert not delete.network  # deleting works in every privacy mode


async def test_the_size_is_shown_and_deleting_leaves_nothing(tmp_path: Path) -> None:
    profile = _filled(tmp_path)
    registry = _tools(_session(profile))

    assert (await _call(registry, "browserdata.size"))["bytes"] == 1500
    spec = registry.get("browserdata.delete")
    assert spec is not None and spec.prepare is not None
    asked: dict[str, object] = {}
    await spec.prepare(asked)
    assert asked["stored_bytes"] == 1500  # the confirmation says how much goes

    result = await _call(registry, "browserdata.delete")

    assert result == {"ok": True, "bytes": 1500}
    assert list(profile.parent.iterdir()) == []
    assert (await _call(registry, "browserdata.size"))["bytes"] == 0


async def test_deleting_waits_for_the_page_action_that_runs(tmp_path: Path) -> None:
    profile = _filled(tmp_path)
    session = _session(profile)
    async with session._lock:  # a page action
        deleting = asyncio.create_task(session.delete_data())
        await asyncio.sleep(0.05)
        assert profile.exists() and not deleting.done()
    assert await deleting == 1500
    assert not profile.exists()


async def test_a_profile_that_leads_elsewhere_is_left_alone(tmp_path: Path) -> None:
    outside = tmp_path / "Dokumente"
    outside.mkdir()
    (outside / "brief.txt").write_text("Entwurf", encoding="utf-8")
    profile = tmp_path / "browser" / "profile"
    profile.parent.mkdir()
    if sys.platform == "win32":
        import _winapi  # noqa: PLC0415

        _winapi.CreateJunction(str(outside), str(profile))
    else:
        os.symlink(outside, profile)

    result = await _call(_tools(_session(profile)), "browserdata.delete")

    assert result["ok"] is False
    assert (outside / "brief.txt").exists()


async def test_a_link_inside_the_profile_is_not_followed(tmp_path: Path) -> None:
    profile = _filled(tmp_path)
    outside = tmp_path / "Dokumente"
    outside.mkdir()
    (outside / "brief.txt").write_text("Entwurf", encoding="utf-8")
    if sys.platform == "win32":
        import _winapi  # noqa: PLC0415

        _winapi.CreateJunction(str(outside), str(profile / "link"))
    else:
        os.symlink(outside, profile / "link")

    session = _session(profile)
    assert await session.stored_bytes() == 1500
    await session.delete_data()

    assert (outside / "brief.txt").exists() and not profile.exists()


async def test_a_profile_still_in_use_is_reported_and_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    profile = _filled(tmp_path)

    def held(_self: Path, _target: Path) -> Path:
        raise PermissionError("in use")

    monkeypatch.setattr(Path, "rename", held)
    result = await _call(_tools(_session(profile)), "browserdata.delete")

    assert result["ok"] is False
    assert (profile / "Default" / "Cookies").exists()


@pytest.mark.parametrize("profile", ["", "profile"])
async def test_without_a_full_profile_path_nothing_is_deleted(profile: str) -> None:
    result = await _call(_tools(_session(profile)), "browserdata.delete")
    assert result["ok"] is False


class _Offline:
    def snapshot(self) -> PrivacySnapshot:
        return PrivacySnapshot(mode="offline")


@pytest.mark.parametrize(
    ("tool", "action", "risk", "decision"),
    [
        ("browserdata", "size", Risk.READ, Decision.ALLOW),
        ("browserdata", "delete", Risk.MEDIUM, Decision.CONFIRM),
        ("browser", "open", Risk.LOW, Decision.DENY),  # the browser itself stays off
    ],
)
def test_the_stored_data_can_be_seen_and_deleted_while_offline(
    tool: str, action: str, risk: Risk, decision: Decision
) -> None:
    profiles = Path(__file__).resolve().parents[3] / "config" / "profiles"
    engine = DefaultPermissionEngine(profiles=YamlProfileProvider(profiles), privacy=_Offline())
    engine.set_profile("offline", by="test")
    request = PermissionRequest(
        agent="companion", tool=tool, action=action, mode="companion", risk=risk
    )
    assert engine.check(request).decision == decision
