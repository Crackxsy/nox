"""The captures folder never leads Nox out of its own data: links and junctions are refused.

Real junctions on Windows and real symlinks elsewhere, inside `tmp_path` only. "Foreign" files
stand for pictures of the user that a planted or forgotten link points at.
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

import pytest

from nox.hands import senses as senses_mod
from nox.hands.browser import _prune
from nox.hands.senses import Senses
from nox.node.hub.world_routes import store_capture
from tests.unit.hands.test_senses import PNG, FakePrivacy, Recorder

#: A name of Nox's own shape: even such a file is not Nox's when it lies behind a link.
OWN = "screen-1-0123abcd.png"


def _link(target: Path, link: Path) -> None:
    link.parent.mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32":
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    else:
        os.symlink(target, link, target_is_directory=True)


def _old(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(PNG)
    stamp = time.time() - 7200
    os.utime(path, (stamp, stamp))
    return path


@pytest.fixture(params=["hands", "captures", "screen"])
def linked(request: pytest.FixtureRequest, tmp_path: Path) -> tuple[Path, Path, list[Path]]:
    """A data folder where one of hands/, captures/ or captures/screen/ is a link to elsewhere."""
    data = tmp_path / "data"
    captures = data / "hands" / "captures"
    outside = tmp_path / "outside"
    outside.mkdir()
    link, below = {
        "hands": (data / "hands", Path("captures") / "screen"),
        "captures": (captures, Path("screen")),
        "screen": (captures / "screen", Path()),
    }[request.param]
    foreign = [_old(outside / below / OWN), _old(outside / below / "holiday.png")]
    _link(outside, link)
    return data, captures, foreign


@pytest.fixture
def restricted(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    seen: list[Path] = []

    def restrict(path: Path, *, directory: bool = False, strict: bool = True) -> bool:
        seen.append(Path(os.path.realpath(path)))
        return True

    monkeypatch.setattr(senses_mod, "restrict_to_owner", restrict)
    return seen


def _senses(data: Path, captures: Path) -> Senses:
    return Senses(
        captures_root=captures, privacy=FakePrivacy(), screen=Recorder(), within=data, keep=1
    )


async def test_nothing_behind_a_link_is_listed_deleted_or_described(
    linked: tuple[Path, Path, list[Path]],
) -> None:
    data, captures, foreign = linked
    senses = _senses(data, captures)
    assert senses.captures() == []
    assert senses.delete() == 0
    assert senses.delete("", senses.max_age_s) == 0
    result = await senses.describe(str(captures / "screen" / OWN), "")
    assert result["error"] == "vision.not_a_capture"
    assert all(p.read_bytes() == PNG for p in foreign)


async def test_no_picture_goes_through_a_link_and_the_target_keeps_its_rights(
    linked: tuple[Path, Path, list[Path]], restricted: list[Path], tmp_path: Path
) -> None:
    data, captures, foreign = linked
    result = await _senses(data, captures).capture_screen()
    assert result["error"] == "capture.unavailable"
    assert sorted((tmp_path / "outside").rglob("*.png")) == sorted(foreign)  # noqa: ASYNC240
    assert not [p for p in restricted if p.is_relative_to((tmp_path / "outside").resolve())]


async def test_the_startup_sweep_does_not_restrict_a_link_target(
    linked: tuple[Path, Path, list[Path]], restricted: list[Path], tmp_path: Path
) -> None:
    data, captures, foreign = linked
    senses = _senses(data, captures)
    assert senses._restrict() is False or captures.resolve().is_relative_to(data.resolve())  # noqa: ASYNC240
    assert not [p for p in restricted if p.is_relative_to((tmp_path / "outside").resolve())]
    assert all(p.exists() for p in foreign)


def test_a_node_picture_is_not_stored_through_a_link(
    linked: tuple[Path, Path, list[Path]], tmp_path: Path
) -> None:
    data, captures, foreign = linked
    with pytest.raises(OSError, match="link"):
        store_capture(captures, "screen", PNG, keep=1, within=data)
    assert sorted((tmp_path / "outside").rglob("*.png")) == sorted(foreign)


def test_only_files_noxs_own_naming_are_removed(tmp_path: Path) -> None:
    captures = tmp_path / "data" / "hands" / "captures"
    folder = captures / "screen"
    foreign = [
        _old(folder / name)
        for name in ("holiday.png", "screen-old.png", "camera-1-0123abcd.png", "screen-1-a.png")
    ]
    own = _old(folder / OWN)
    senses = _senses(tmp_path / "data", captures)
    assert [p for _, _, p in senses.captures()] == [own]
    assert senses.delete() == 1 and not own.exists()
    store_capture(captures, "screen", PNG, keep=1, within=tmp_path / "data")
    assert all(p.exists() for p in foreign)


def test_the_browser_cleaner_stays_out_of_links_and_foreign_files(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    behind = [_old(outside / f"browser-{n}-0123abcd.png") for n in (1, 2, 3)]
    folder = tmp_path / "data" / "captures" / "browser"
    _link(outside, folder)
    _prune(folder, 1, tmp_path / "data")
    assert all(p.exists() for p in behind)

    real = tmp_path / "real" / "browser"
    own = [_old(real / f"browser-{n}-0123abcd.png") for n in (1, 2, 3)]
    foreign = _old(real / "browser-shot-of-mine.png")
    _prune(real, 1, tmp_path / "real")
    assert sum(p.exists() for p in own) == 1 and foreign.exists()
