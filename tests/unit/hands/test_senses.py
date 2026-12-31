"""screen.capture / camera.snapshot / vision.describe against fake grabbers and models.

No real screen, camera or model is touched. The negative tests fail if their control is removed:
a capture in PRIVATE or under a privacy zone, a camera picture without the capture flag, a camera
or screen image sent to the cloud where privacy forbids it, a file outside the captures folder.
"""

from __future__ import annotations

import asyncio
import os
import sys
import time
from pathlib import Path

import httpx
import pytest
import yaml

from nox.core.config.security import CaptureConfig
from nox.core.state import PrivacyMode
from nox.hands import senses as senses_mod
from nox.hands.senses import CaptureUnavailable, Senses, cloud_refusal, register_sense_tools
from nox.security.model import Risk
from nox.tools.registry import ToolRegistry

PNG = b"\x89PNG\r\n\x1a\nfake"


class FakePrivacy:
    def __init__(
        self,
        mode: PrivacyMode = PrivacyMode.BALANCED,
        *,
        zone: str | None = None,
        screen: bool = True,
        camera: bool = False,
        panic: bool = False,
    ) -> None:
        self.mode = mode
        self.active_zone = zone
        self.flags = {"screen": screen, "camera": camera, "microphone": True}
        self.panic = panic

    def allows_capture(self, kind: str) -> bool:
        return self.flags[kind] and not self.panic and self.active_zone is None

    def match_zone(self, window_title: str = "", process_name: str = "") -> str | None:
        return "banking" if "bank" in window_title.lower() else None

    def allows_cloud(self) -> bool:
        return self.mode in (PrivacyMode.FULL, PrivacyMode.BALANCED) and not self.panic

    def allows_screenshot_to_cloud(self) -> bool:
        return self.mode is PrivacyMode.FULL and self.allows_cloud() and self.active_zone is None


class Recorder:
    def __init__(self, result: bytes = PNG, error: Exception | None = None) -> None:
        self.calls = 0
        self.result = result
        self.error = error

    async def __call__(self) -> bytes:
        self.calls += 1
        if self.error is not None:
            raise self.error
        return self.result


class FakeModel:
    def __init__(self, name: str) -> None:
        self.name = name
        self.images: list[bytes] = []
        self.prompts: list[str] = []

    async def describe(self, png: bytes, prompt: str, still_allowed: object = None) -> str:
        self.images.append(png)
        self.prompts.append(prompt)
        return f"described by {self.name}"


def _senses(tmp_path: Path, privacy: FakePrivacy, **kw: object) -> Senses:
    return Senses(captures_root=tmp_path / "captures", privacy=privacy, **kw)  # type: ignore[arg-type]


# ---- screen.capture --------------------------------------------------------------------------


@pytest.mark.parametrize("mode", [PrivacyMode.PRIVATE, PrivacyMode.OFFLINE])
async def test_screen_capture_refused_in_private_and_offline(tmp_path: Path, mode) -> None:  # noqa: ANN001
    grab = Recorder()
    result = await _senses(tmp_path, FakePrivacy(mode), screen=grab).capture_screen()
    assert result["ok"] is False and result["error"] == "capture.refused"
    assert grab.calls == 0


async def test_screen_capture_refused_under_a_privacy_zone(tmp_path: Path) -> None:
    grab = Recorder()
    result = await _senses(tmp_path, FakePrivacy(zone="banking"), screen=grab).capture_screen()
    assert result["error"] == "capture.refused" and "zone" in result["detail"]
    assert grab.calls == 0


async def test_screen_capture_refused_when_the_flag_is_off_or_panic(tmp_path: Path) -> None:
    for privacy in (FakePrivacy(screen=False), FakePrivacy(panic=True)):
        grab = Recorder()
        result = await _senses(tmp_path, privacy, screen=grab).capture_screen()
        assert result["error"] == "capture.refused" and grab.calls == 0


async def test_screen_capture_stores_locally_and_returns_only_a_path(tmp_path: Path) -> None:
    flags: list[tuple[str, bool]] = []

    async def indicator(kind: str, active: bool) -> None:
        flags.append((kind, active))

    senses = _senses(tmp_path, FakePrivacy(), screen=Recorder(), indicator=indicator)
    result = await senses.capture_screen()
    assert result["ok"] is True and result["stays_local"] is True
    path = Path(result["path"])
    assert path.parent == tmp_path / "captures" / "screen"
    assert path.read_bytes() == PNG  # noqa: ASYNC240 - a test reading a file
    assert PNG.decode("latin-1") not in str(result)  # the image itself is never in the result
    assert result["cloud_allowed"] is False  # BALANCED: a screen capture stays local
    assert flags == [("screen", True), ("screen", False)]
    full = await _senses(
        tmp_path, FakePrivacy(PrivacyMode.FULL), screen=Recorder()
    ).capture_screen()
    assert full["cloud_allowed"] is True


async def test_unavailable_screen_is_reported_not_faked(tmp_path: Path) -> None:
    grab = Recorder(error=CaptureUnavailable("no display: this machine runs headless"))
    result = await _senses(tmp_path, FakePrivacy(), screen=grab).capture_screen()
    assert result == {
        "ok": False,
        "error": "capture.unavailable",
        "detail": "no display: this machine runs headless",
    }


def test_headless_linux_has_no_screen(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.delenv("XDG_SESSION_TYPE", raising=False)
    assert "headless" in (senses_mod.screen_support() or "")
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    assert (senses_mod.screen_support() or "").startswith("wayland_unsupported")
    # GNOME on Wayland sets DISPLAY too (XWayland): still refused, never a black picture.
    monkeypatch.delenv("WAYLAND_DISPLAY")
    monkeypatch.setenv("DISPLAY", ":0")
    monkeypatch.setenv("XDG_SESSION_TYPE", "wayland")
    assert (senses_mod.screen_support() or "").startswith("wayland_unsupported")


# ---- camera.snapshot -------------------------------------------------------------------------


async def test_camera_refused_while_the_camera_flag_is_off(tmp_path: Path) -> None:
    grab = Recorder()
    result = await _senses(tmp_path, FakePrivacy(camera=False), camera=grab).snapshot_camera()
    assert result["error"] == "capture.refused" and grab.calls == 0


async def test_camera_snapshot_shows_the_indicator_and_stays_local(tmp_path: Path) -> None:
    flags: list[tuple[str, bool]] = []

    async def indicator(kind: str, active: bool) -> None:
        flags.append((kind, active))

    grab = Recorder()
    senses = _senses(tmp_path, FakePrivacy(camera=True), camera=grab, indicator=indicator)
    result = await senses.snapshot_camera()
    assert result["ok"] is True and result["cloud_allowed"] is False
    assert flags == [("camera", True), ("camera", False)]
    assert set(result) == {"ok", "path", "stays_local", "cloud_allowed"}  # no embeddings, no ids


async def test_the_camera_indicator_turns_off_even_when_capture_fails(tmp_path: Path) -> None:
    flags: list[tuple[str, bool]] = []

    async def indicator(kind: str, active: bool) -> None:
        flags.append((kind, active))

    grab = Recorder(error=CaptureUnavailable("no camera found"))
    senses = _senses(tmp_path, FakePrivacy(camera=True), camera=grab, indicator=indicator)
    assert (await senses.snapshot_camera())["error"] == "capture.unavailable"
    assert flags == [("camera", True), ("camera", False)]


# ---- vision.describe -------------------------------------------------------------------------


async def _capture(tmp_path: Path, kind: str) -> str:
    folder = tmp_path / "captures" / kind
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{kind}-1-abc.png"
    path.write_bytes(PNG)
    return str(path)


async def test_describe_refuses_a_file_that_is_not_a_capture(tmp_path: Path) -> None:
    secret = tmp_path / "secret.png"
    secret.write_bytes(PNG)
    await _capture(tmp_path, "screen")
    cloud = FakeModel("claude")
    senses = _senses(tmp_path, FakePrivacy(PrivacyMode.FULL), cloud_vision=cloud.describe)
    for raw in (
        str(secret),
        str(tmp_path / "captures" / "screen" / ".." / ".." / "secret.png"),
        str(tmp_path / "captures" / "screen-1.png"),
        str(tmp_path / "captures" / "other" / "x.png"),
    ):
        result = await senses.describe(raw, "")
        assert result["error"] == "vision.not_a_capture", raw
    assert cloud.images == []


async def test_a_local_model_is_used_first_even_when_the_cloud_is_allowed(tmp_path: Path) -> None:
    path = await _capture(tmp_path, "browser")
    local, cloud = FakeModel("llava"), FakeModel("claude")

    async def model() -> str | None:
        return "llava"

    senses = _senses(
        tmp_path,
        FakePrivacy(PrivacyMode.FULL),
        local_vision=local.describe,
        local_model=model,
        cloud_vision=cloud.describe,
    )
    result = await senses.describe(path, "what is this?")
    assert result["processed"] == "local" and result["model"] == "llava"
    assert cloud.images == []
    assert "Do not identify" in local.prompts[0]


@pytest.mark.parametrize(
    ("kind", "privacy", "allowed"),
    [
        ("screen", FakePrivacy(PrivacyMode.FULL), True),
        ("screen", FakePrivacy(PrivacyMode.BALANCED), False),
        ("screen", FakePrivacy(PrivacyMode.FULL, zone="banking"), False),
        ("browser", FakePrivacy(PrivacyMode.BALANCED), True),
        ("browser", FakePrivacy(PrivacyMode.BALANCED, zone="email"), False),
        ("browser", FakePrivacy(PrivacyMode.PRIVATE), False),
        ("browser", FakePrivacy(PrivacyMode.OFFLINE), False),
        ("browser", FakePrivacy(PrivacyMode.FULL, panic=True), False),
        ("camera", FakePrivacy(PrivacyMode.FULL, camera=True), False),
    ],
)
async def test_where_an_image_may_go_without_a_local_model(
    tmp_path: Path, kind: str, privacy: FakePrivacy, allowed: bool
) -> None:
    path = await _capture(tmp_path, kind)
    cloud = FakeModel("claude")

    async def no_model() -> str | None:
        return None

    senses = _senses(tmp_path, privacy, local_model=no_model, cloud_vision=cloud.describe)
    result = await senses.describe(path, "")
    assert (cloud_refusal(kind, privacy) is None) is allowed
    if allowed:
        assert result["processed"] == "cloud" and "Anthropic" in result["image_sent_to"]
        assert cloud.images == [PNG]
    else:
        assert result["error"] == "vision.unavailable"
        assert cloud.images == [], "the image must not leave the machine"


async def test_a_failing_local_model_falls_back_only_where_the_cloud_is_allowed(
    tmp_path: Path,
) -> None:
    path = await _capture(tmp_path, "camera")
    cloud = FakeModel("claude")

    async def broken(_png: bytes, _prompt: str) -> str:
        raise CaptureUnavailable("model unloaded")

    async def model() -> str | None:
        return "llava"

    senses = _senses(
        tmp_path,
        FakePrivacy(PrivacyMode.FULL, camera=True),
        local_vision=broken,
        local_model=model,
        cloud_vision=cloud.describe,
    )
    assert (await senses.describe(path, ""))["error"] == "vision.unavailable"
    assert cloud.images == []


def test_registration_risks_and_rememberability(tmp_path: Path) -> None:
    registry = ToolRegistry()
    register_sense_tools(registry, _senses(tmp_path, FakePrivacy()))
    screen, camera, vision = (
        registry.get(n) for n in ("screen.capture", "camera.snapshot", "vision.describe")
    )
    assert screen is not None and screen.risk is Risk.MEDIUM and screen.rememberable
    assert camera is not None and camera.risk is Risk.MEDIUM and not camera.rememberable
    assert vision is not None and vision.risk is Risk.LOW


async def test_old_captures_are_pruned(tmp_path: Path) -> None:
    senses = _senses(tmp_path, FakePrivacy(), screen=Recorder(), keep=2)
    paths = []
    for i in range(4):
        result = await senses.capture_screen()
        paths.append(Path(result["path"]))
        stamp = time.time() - 100 + i
        os.utime(paths[-1], (stamp, stamp))
    left = sorted((tmp_path / "captures" / "screen").glob("*.png"))
    assert len(left) == 2 and paths[-1] in left


# ---- windows of protected zones --------------------------------------------------------------


def test_windows_of_a_protected_zone_are_blanked_in_the_picture() -> None:
    rgb = bytearray(b"\xff" * (4 * 2 * 3))
    windows = [
        ("Meine Bank", "chrome.exe", (102, 50, 104, 51)),
        ("Editor", "notepad.exe", (100, 50, 102, 52)),
        ("Bank off screen", "chrome.exe", (500, 500, 600, 600)),
    ]
    rects = senses_mod.protected_areas(windows, FakePrivacy().match_zone)
    senses_mod.blank_areas(rgb, (4, 2), (100, 50), rects)
    black = [i // 3 for i in range(0, len(rgb), 3) if rgb[i : i + 3] == b"\0\0\0"]
    assert black == [2, 3] and len(rgb) == 24


async def test_the_screen_grab_checks_every_window_not_only_the_foreground(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[object] = []

    async def grab(protected: object = None) -> bytes:
        seen.append(protected)
        return PNG

    monkeypatch.setattr(senses_mod, "grab_screen", grab)
    privacy = FakePrivacy()
    assert (await _senses(tmp_path, privacy).capture_screen())["ok"] is True
    assert seen == [privacy.match_zone]


# ---- how long a picture stays ----------------------------------------------------------------


def _aged(tmp_path: Path, kind: str, name: str, age_s: float) -> Path:
    folder = tmp_path / "captures" / kind
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_bytes(PNG)
    stamp = time.time() - age_s
    os.utime(path, (stamp, stamp))
    return path


async def test_pictures_older_than_the_limit_are_deleted(tmp_path: Path) -> None:
    old = [
        _aged(tmp_path, k, f"{k}-1-0000000a.png", 2 * 3600) for k in ("screen", "camera", "browser")
    ]
    fresh = _aged(tmp_path, "screen", "screen-2-0000000b.png", 60)
    senses = _senses(tmp_path, FakePrivacy())
    result = await senses.describe(str(old[0]), "")
    assert result["error"] == "vision.missing"
    assert not any(p.exists() for p in old) and fresh.exists()


async def test_the_limit_holds_without_any_further_call(tmp_path: Path) -> None:
    old = _aged(tmp_path, "camera", "camera-1-0000000a.png", 2 * 3600)
    senses = _senses(tmp_path, FakePrivacy())
    register_sense_tools(ToolRegistry(), senses)
    try:
        for _ in range(200):
            if not old.exists():
                break
            await asyncio.sleep(0.01)
        assert not old.exists()
    finally:
        senses.close()


async def test_the_captures_folder_is_restricted_to_the_owner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    restricted: list[tuple[Path, bool]] = []

    def restrict(path: Path, *, directory: bool = False, strict: bool = True) -> bool:
        restricted.append((path, directory))
        return True

    monkeypatch.setattr(senses_mod, "restrict_to_owner", restrict)
    await _senses(tmp_path, FakePrivacy(), screen=Recorder()).capture_screen()
    assert restricted == [(tmp_path / "captures", True)]


async def test_no_picture_is_written_where_it_cannot_be_restricted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(senses_mod, "restrict_to_owner", lambda *_a, **_k: False)
    result = await _senses(tmp_path, FakePrivacy(), screen=Recorder()).capture_screen()
    assert result["error"] == "capture.unavailable"
    assert not list(tmp_path.rglob("*.png"))  # noqa: ASYNC240 - a test reading a folder


# ---- looking at and deleting what was captured -----------------------------------------------


async def test_captures_can_be_listed_and_deleted(tmp_path: Path) -> None:
    screen = _aged(tmp_path, "screen", "screen-1-0000000a.png", 60)
    camera = _aged(tmp_path, "camera", "camera-1-0000000a.png", 30)
    other = tmp_path / "keep.png"
    other.write_bytes(PNG)
    registry = ToolRegistry()
    senses = _senses(tmp_path, FakePrivacy(PrivacyMode.PRIVATE))
    register_sense_tools(registry, senses)
    listing, delete = registry.get("captures.list"), registry.get("captures.delete")
    assert listing is not None and listing.risk is Risk.READ
    assert delete is not None and delete.side_effects
    try:
        shown = await listing.handler({})
        assert [c["path"] for c in shown["captures"]] == [str(camera), str(screen)]
        assert await delete.handler({"kind": "camera"}) == {"ok": True, "deleted": 1}
        assert screen.exists() and not camera.exists()
        assert await delete.handler({}) == {"ok": True, "deleted": 1}
        assert not screen.exists() and other.exists()
    finally:
        senses.close()


# ---- the vision model and the default --------------------------------------------------------


async def test_a_newly_installed_vision_model_is_found_at_once() -> None:
    installed: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": n} for n in installed]})
        return httpx.Response(200, json={"capabilities": ["vision"]})

    vision = senses_mod.OllamaVision(
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(answer)),
        base_url="http://ollama.invalid",
    )
    assert await vision.model() is None
    installed.append("llava")
    assert await vision.model() == "llava"


def test_a_fresh_installation_does_not_capture_the_screen() -> None:
    shipped = yaml.safe_load(
        (Path(__file__).resolve().parents[3] / "config" / "defaults.yaml").read_text("utf-8")
    )
    assert CaptureConfig().screen is False
    assert shipped["privacy"]["capture"]["screen"] is False


# ---- "looked again" ------------------------------------------------------------------------------


async def test_only_a_newer_screen_picture_that_was_described_counts_as_a_look(
    tmp_path: Path,
) -> None:
    cloud = FakeModel("claude")
    senses = _senses(
        tmp_path,
        FakePrivacy(PrivacyMode.FULL, camera=True),
        cloud_vision=cloud.describe,
        screen=Recorder(),
        camera=Recorder(),
    )
    old = (await senses.capture_screen())["path"]
    looked = senses.look_mark()
    assert (await senses.describe(old, ""))["ok"] and not looked()  # taken before the mark
    camera = (await senses.snapshot_camera())["path"]
    await senses.describe(camera, "")
    new = (await senses.capture_screen())["path"]
    assert not looked()  # taken, but not looked at
    assert (await senses.describe(new, ""))["ok"] and looked()
