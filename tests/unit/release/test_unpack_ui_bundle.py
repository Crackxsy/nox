"""scripts/unpack_ui_bundle.py: the dashboard and pet built in another job enter the checkout the
installer is built from only as plain files of exactly two folders."""

from __future__ import annotations

import importlib.util
import io
import tarfile
from pathlib import Path
from types import ModuleType

import pytest

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "unpack_ui_bundle.py"
GOOD = {
    "ui/dashboard/dist/index.html": b"<dashboard>",
    "ui/dashboard/dist/assets/app.js": b"app",
    "ui/pet/dist/index.html": b"<pet>",
}


def _script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("unpack_ui_bundle", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _member(name: str, kind: bytes = tarfile.REGTYPE, link: str = "") -> tarfile.TarInfo:
    info = tarfile.TarInfo(name)
    info.type = kind
    info.linkname = link
    return info


def _bundle(folder: Path, extra: list[tarfile.TarInfo], files: dict[str, bytes] = GOOD) -> Path:
    path = folder / "nox-ui.tar.gz"
    with tarfile.open(path, "w:gz") as archive:
        archive.addfile(_member("ui/dashboard/dist", tarfile.DIRTYPE))
        for name, data in files.items():
            info = _member(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
        for info in extra:
            archive.addfile(info, io.BytesIO(b""))
    return path


def _checkout(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    (repo / "ui" / "dashboard").mkdir(parents=True)
    (repo / "ui" / "pet").mkdir()
    return repo


def _tree(folder: Path) -> set[str]:
    return {p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file()}


def test_a_plain_bundle_lands_in_the_two_dist_folders(tmp_path: Path) -> None:
    repo = _checkout(tmp_path)
    _script().unpack(_bundle(tmp_path, []), tmp_path / "work", repo)
    assert _tree(repo) == set(GOOD)
    assert (repo / "ui" / "pet" / "dist" / "index.html").read_bytes() == b"<pet>"


@pytest.mark.parametrize(
    "member",
    [
        _member("ui/pet/dist/link", tarfile.SYMTYPE, "../../../installer/nox.iss"),
        _member("ui/pet/dist/hard", tarfile.LNKTYPE, "ui/pet/dist/index.html"),
        _member("ui/pet/dist/device", tarfile.CHRTYPE),
        _member("ui/pet/dist/pipe", tarfile.FIFOTYPE),
        _member("/ui/pet/dist/absolute"),
        _member("C:/ui/pet/dist/drive"),
        _member("ui/pet/dist/../../../installer/nox.iss"),
        _member("ui/pet/dist\\..\\..\\..\\installer\\nox.iss"),
        _member("ui/pet/dist/.. /escape"),
        _member("ui/pet/dist/trailing./file"),
        _member("ui/pet/dist/name:stream"),
        _member("ui/pet/dist/INDEX.HTML"),
        _member("installer/nox.iss"),
        _member("ui/pet/package.json"),
        _member("ui/pet/distant/file"),
        _member("ui/other", tarfile.DIRTYPE),
    ],
    ids=lambda member: f"{member.type!r}-{member.name}",
)
def test_anything_else_is_refused_and_nothing_is_written(
    tmp_path: Path, member: tarfile.TarInfo
) -> None:
    script = _script()
    repo = _checkout(tmp_path)
    with pytest.raises(script.BundleError):
        script.unpack(_bundle(tmp_path, [member]), tmp_path / "work", repo)
    assert _tree(repo) == set()
    assert not (tmp_path / "work").exists()


@pytest.mark.parametrize("missing", ["ui/dashboard/dist/index.html", "ui/pet/dist/index.html"])
def test_a_bundle_without_an_interface_is_refused(tmp_path: Path, missing: str) -> None:
    script = _script()
    repo = _checkout(tmp_path)
    files = {name: data for name, data in GOOD.items() if name != missing}
    with pytest.raises(script.BundleError, match="index.html"):
        script.unpack(_bundle(tmp_path, [], files), tmp_path / "work", repo)
    assert _tree(repo) == set()


def test_the_work_folder_must_be_new_and_outside_the_checkout(tmp_path: Path) -> None:
    script = _script()
    repo = _checkout(tmp_path)
    bundle = _bundle(tmp_path, [])
    (tmp_path / "used").mkdir()
    for work in (tmp_path / "used", repo / "work"):
        with pytest.raises(script.BundleError, match="work folder"):
            script.unpack(bundle, work, repo)
    assert _tree(repo) == set()


def test_an_existing_dist_folder_is_not_written_into(tmp_path: Path) -> None:
    script = _script()
    repo = _checkout(tmp_path)
    (repo / "ui" / "pet" / "dist").mkdir()
    with pytest.raises(script.BundleError, match="already"):
        script.unpack(_bundle(tmp_path, []), tmp_path / "work", repo)
    assert _tree(repo) == set()


def test_the_command_line_says_why_and_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _checkout(tmp_path)
    bundle = _bundle(tmp_path, [_member("installer/nox.iss")])
    code = _script().main([str(bundle), "--work", str(tmp_path / "w"), "--repo", str(repo)])
    assert code == 1
    assert "installer/nox.iss" in capsys.readouterr().err
