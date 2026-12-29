"""Put the built dashboard and pet of a `nox-ui-<tag>.tar.gz` into a checkout.

    python -I scripts/unpack_ui_bundle.py <bundle> --work <new folder outside the checkout>

The bundle was made by a job that ran third-party npm code, so it is not trusted to say where its
files go. Only plain files and folders under `ui/dashboard/dist` and `ui/pet/dist` are accepted
(no links, devices, absolute paths, `..`, or names Windows would read differently); the whole
bundle is checked before anything is written, it is unpacked into a new folder, and only those two
folders are copied into the checkout. Standard library only (.github/workflows/release-assets.yml).
"""

from __future__ import annotations

import argparse
import re
import shutil
import sys
import tarfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
DIST_FOLDERS = (("ui", "dashboard", "dist"), ("ui", "pet", "dist"))
#: A part of a path: no separator or drive colon, and no dot or space at its end (Windows drops
#: those, so `.. ` would be `..`).
_PART = re.compile(r'^[^\\/:*?"<>|\x00-\x1f]*[^\\/:*?"<>|\x00-\x1f. ]$')


class BundleError(Exception):
    """Stop with this message."""


def _checked(archive: tarfile.TarFile) -> list[tuple[tarfile.TarInfo, tuple[str, ...]]]:
    members = []
    seen: set[str] = set()
    for member in archive.getmembers():
        parts = tuple(member.name.split("/"))
        if (
            not (member.isreg() or member.isdir())
            or not all(_PART.match(part) for part in parts)
            or parts[:3] not in DIST_FOLDERS
            or "/".join(parts).casefold() in seen
        ):
            raise BundleError(f"the bundle may not hold {member.name!r}")
        seen.add("/".join(parts).casefold())
        members.append((member, parts))
    files = {parts for member, parts in members if member.isreg()}
    for folder in DIST_FOLDERS:
        if (*folder, "index.html") not in files:
            raise BundleError(f"the bundle has no {'/'.join(folder)}/index.html")
    return members


def unpack(bundle: Path, work: Path, repo: Path) -> None:
    if work.exists() or work.resolve().is_relative_to(repo.resolve()):
        raise BundleError("the work folder must be a new one outside the checkout")
    targets = [repo.joinpath(*folder) for folder in DIST_FOLDERS]
    for target in targets:
        if target.exists() or target.is_symlink():
            raise BundleError(f"{target} is already there")
    with tarfile.open(bundle, "r:gz") as archive:
        members = _checked(archive)
        work.mkdir(parents=True)
        for member, parts in members:
            path = work.joinpath(*parts)
            if member.isdir():
                path.mkdir(parents=True, exist_ok=True)
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            source = archive.extractfile(member)
            assert source is not None  # a regular file
            with source, path.open("xb") as handle:
                shutil.copyfileobj(source, handle)
    for folder, target in zip(DIST_FOLDERS, targets, strict=True):
        shutil.copytree(work.joinpath(*folder), target)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Unpack the UI bundle into a checkout.")
    parser.add_argument("bundle", type=Path)
    parser.add_argument("--work", required=True, type=Path, help="a new folder to unpack into")
    parser.add_argument("--repo", type=Path, default=REPO, help="the checkout")
    args = parser.parse_args(argv)
    try:
        unpack(args.bundle, args.work, args.repo)
    except (BundleError, tarfile.TarError, OSError) as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
