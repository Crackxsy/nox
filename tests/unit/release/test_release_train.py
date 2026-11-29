"""The release train (docs/RELEASES.md): three stages, ordered the same way by everything that
compares versions - Nox, the Linux installer's own checker, the node's launcher - with a
development version never counting as a release, and the tools that cut a version and the
changelog (`scripts/release_train.py`)."""

from __future__ import annotations

import ast
import importlib.util
import itertools
import json
import re
import shutil
import subprocess
import sys
from collections.abc import Callable
from importlib.machinery import SourceFileLoader
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

import nox
from nox.release.manifest import ManifestError, Version, asset_for_file, build_manifest
from nox.release.verify import ReleaseVerificationError, verify_release
from tests.unit.release.conftest import COMMIT, ThrowawayKey

REPO = Path(__file__).resolve().parents[3]
INSTALLER = (REPO / "scripts" / "install-linux.sh").read_text("utf-8")


def _load(name: str, path: Path) -> ModuleType:
    loader = SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


train = _load("nox_release_train", REPO / "scripts" / "release_train.py")
launcher = _load("nox_start_node_for_train", REPO / "installer" / "start_node.pyw")


def _installer_helper() -> str:
    match = re.search(r"python3 -I - \"\$@\" <<'PY'\n(.*?)^PY$", INSTALLER, re.M | re.S)
    assert match is not None
    return match.group(1)


def _installer_order() -> Callable[[str], Any]:
    """`order()` of the installer's checker, with what it needs and nothing else."""
    tree = ast.parse(_installer_helper())
    wanted = [
        node
        for node in tree.body
        if (isinstance(node, ast.FunctionDef) and node.name in {"order", "is_dev"})
        or (
            isinstance(node, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == "VERSION" for t in node.targets)
        )
    ]
    assert len(wanted) == 3
    namespace: dict[str, Any] = {"re": re}
    exec(compile(ast.Module(wanted, []), "install-linux.sh", "exec"), namespace)  # noqa: S102
    order: Callable[[str], Any] = namespace["order"]
    return order


#: Oldest first, spelled as a copy of Nox states them or as a release is named.
LADDER = [
    "0.5.9",
    "0.6.0.dev0",
    "0.6.0.dev2",
    "0.6.0.dev10",
    "0.6.0-alpha",
    "0.6.0rc1",
    "0.6.0-rc2",
    "0.6.0rc10",
    "0.6.0",
    "0.6.1.dev0",
    "0.6.1-rc1",
    "0.6.1",
    "0.10.0.dev0",
    "0.10.0",
]


def _release_spelling(version: str) -> str:
    return str(Version.parse_installed(version))


@pytest.mark.parametrize(
    "key",
    [
        pytest.param(Version.parse_installed, id="nox"),
        pytest.param(launcher.order_of, id="node-launcher-installed-spelling"),
        pytest.param(
            lambda v: launcher.order_of(_release_spelling(v)), id="node-launcher-release-spelling"
        ),
        pytest.param(lambda v: _installer_order()(_release_spelling(v)), id="linux-installer"),
    ],
)
def test_every_comparison_orders_development_below_candidates_below_the_release(
    key: Callable[[str], Any],
) -> None:
    for lower, higher in itertools.combinations(LADDER, 2):
        assert key(lower) < key(higher), (lower, higher)
        assert not key(higher) <= key(lower), (lower, higher)


@pytest.mark.parametrize(
    "development", ["0.7.0.dev0", "0.7.0.dev999", "0.7.0-dev", "0.7.0-dev.5", "0.7.0-dev1"]
)
def test_a_development_version_never_counts_as_its_release_or_a_candidate(
    development: str,
) -> None:
    dev = Version.parse_installed(development)
    assert dev.is_development
    for release in ("0.7.0", "0.7.0-rc.1", "0.7.0-rc1", "0.7.0-alpha"):
        other = Version.parse(release)
        assert dev < other and not dev >= other and dev != other
    assert Version.parse("0.6.99") < dev


@pytest.mark.parametrize(
    ("installed", "release"),
    [("0.7.0", "0.7.0"), ("0.7.0rc3", "0.7.0-rc3"), ("0.7.0.dev4", "0.7.0-dev.4")],
)
def test_what_a_copy_says_about_itself_has_one_release_spelling(
    installed: str, release: str
) -> None:
    assert str(Version.parse_installed(installed)) == release
    assert Version.parse_installed(release) == Version.parse_installed(installed)


@pytest.mark.parametrize(
    "text", ["0.7.0rc1.dev0", "0.7.0.post1", "0.7.0a1", "0.7.0rc01", "0.7.0.dev", "v0.7.0rc1"]
)
def test_other_spellings_are_not_versions(text: str) -> None:
    with pytest.raises(ManifestError):
        Version.parse_installed(text)


def test_a_tag_is_read_strictly_by_the_manifest_parser() -> None:
    # The package spelling is for what a copy states about itself, never for a tag.
    with pytest.raises(ManifestError):
        Version.parse("0.7.0rc1")


# ---- a development version is never released --------------------------------------------------


def _manifest(tmp_path: Path, tag: str) -> bytes:
    asset = tmp_path / "install-linux.sh"
    asset.write_bytes(b"#!/usr/bin/env bash\n")
    return build_manifest(tag=tag, source_commit=COMMIT, assets=[asset_for_file(asset)])


def _renamed(manifest: bytes, version: str) -> bytes:
    """A manifest that names `version`, as someone holding the key could write it by hand."""
    document = json.loads(manifest)
    document.update(version=version, tag=f"v{version}", channel="prerelease")
    return json.dumps(document).encode()


@pytest.mark.parametrize("tag", ["v0.7.0-dev", "v0.7.0-dev.1", "v0.7.0-rc.1.dev2", "v0.7.0-DEV3"])
def test_no_manifest_is_built_for_a_development_version(tmp_path: Path, tag: str) -> None:
    with pytest.raises(ManifestError, match="development version"):
        _manifest(tmp_path, tag)


def test_a_signed_manifest_of_a_development_version_is_refused(
    tmp_path: Path, release_key: ThrowawayKey
) -> None:
    forged = _renamed(_manifest(tmp_path, "v0.7.0-rc1"), "0.7.0-dev.1")
    signature = json.dumps(
        {
            "schema": "nox-release-signature/1",
            "algorithm": "ed25519",
            "key_id": release_key.trusted.key_id,
            "signature": __import__("base64").b64encode(release_key.private.sign(forged)).decode(),
        }
    ).encode()
    with pytest.raises(ReleaseVerificationError) as excinfo:
        verify_release(forged, signature, trusted_keys=[release_key.trusted])
    assert excinfo.value.code == "bad_manifest"
    assert "development version" in str(excinfo.value)


def test_the_signer_refuses_a_development_tag(tmp_path: Path) -> None:
    asset = tmp_path / "install-linux.sh"
    asset.write_bytes(b"x")
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            str(REPO / "scripts" / "sign_release.py"),
            "--allow-unsigned",
            "--tag",
            "v0.7.0-dev.1",
            "--commit",
            COMMIT,
            "--out",
            str(tmp_path / "out"),
            str(asset),
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert result.returncode == 1
    assert "development version" in result.stderr
    assert not (tmp_path / "out").exists()


def _installer_manifest_check(
    tmp_path: Path, manifest: bytes, tag: str, floor: str
) -> tuple[int, str]:
    """The installer's `release_check manifest ...` on this manifest."""
    (tmp_path / "release-manifest.json").write_bytes(manifest)
    script = tmp_path / "release_check.py"
    script.write_text(_installer_helper(), "utf-8")
    arguments = ["manifest", str(tmp_path), tag, COMMIT, floor, "0", "x"]
    result = subprocess.run(
        [sys.executable, "-I", str(script), *arguments],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    return result.returncode, result.stdout.strip()


def test_the_linux_installer_refuses_a_development_manifest(tmp_path: Path) -> None:
    forged = _renamed(_manifest(tmp_path, "v0.7.0-rc1"), "0.7.0-dev.1")
    assert _installer_manifest_check(tmp_path, forged, "v0.7.0-dev.1", "-") == (1, "bad_manifest")


@pytest.mark.parametrize(
    ("tag", "floor", "accepted"),
    [
        ("v0.7.0-rc10", "0.7.0-rc2", True),
        ("v0.7.0-rc2", "0.7.0-rc10", False),
        ("v0.7.0", "0.7.0-rc10", True),
        ("v0.7.0-rc1", "0.7.0", False),
    ],
)
def test_the_installers_rollback_protection_counts_candidate_numbers(
    tmp_path: Path, tag: str, floor: str, accepted: bool
) -> None:
    code, output = _installer_manifest_check(tmp_path, _manifest(tmp_path, tag), tag, floor)
    assert (code == 0) is accepted, output
    if not accepted:
        assert output == f"downgrade {floor}"


def test_a_floor_may_be_spelled_as_a_copy_states_itself(
    tmp_path: Path, release_key: ThrowawayKey
) -> None:
    from nox.release.sign import sign_manifest

    manifest = _manifest(tmp_path, "v0.7.0")
    signature = sign_manifest(manifest, release_key.private)
    trusted = [release_key.trusted]
    verify_release(manifest, signature, trusted_keys=trusted, min_version="0.7.0.dev3")
    with pytest.raises(ReleaseVerificationError) as excinfo:
        verify_release(
            manifest, signature, trusted_keys=[release_key.trusted], min_version="v0.7.1.dev0"
        )
    assert excinfo.value.code == "downgrade"


# ---- scripts/release_train.py -------------------------------------------------------------------


def _checkout(tmp_path: Path, version: str) -> Path:
    package = tmp_path / "repo" / "src" / "nox"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text(f'"""Nox."""\n\n__version__ = "{version}"\n', "utf-8")
    return tmp_path / "repo"


@pytest.mark.parametrize(
    ("version", "tag", "prerelease"),
    [("0.7.0", "v0.7.0", False), ("0.7.0rc1", "v0.7.0-rc1", True)],
)
def test_a_matching_release_tag_passes(
    tmp_path: Path, version: str, tag: str, prerelease: bool
) -> None:
    assert train.check_tag(_checkout(tmp_path, version), tag, prerelease) == version


@pytest.mark.parametrize(
    ("version", "tag", "prerelease", "why"),
    [
        # A candidate not marked as one would become `releases/latest`.
        ("0.7.0rc1", "v0.7.0-rc1", False, "must be marked"),
        ("0.7.0", "v0.7.0", True, "must not be marked"),
        ("0.7.0rc1", "v0.7.0", False, "does not match"),
        ("0.7.0", "v0.7.1", False, "does not match"),
        ("0.7.0rc2", "v0.7.0-rc1", True, "does not match"),
        ("0.7.0.dev0", "v0.7.0", False, "development version"),
        ("0.7.0rc0", "v0.7.0-rc0", True, "start at 1"),
        ("0.7.0rc1", "v0.7.0-rc.1", True, "not a release tag"),
        ("0.7.0rc1", "v0.7.0rc1", True, "not a release tag"),
        ("0.7.0", "0.7.0", False, "not a release tag"),
    ],
)
def test_a_tag_that_must_not_be_released_is_refused(
    tmp_path: Path, version: str, tag: str, prerelease: bool, why: str
) -> None:
    with pytest.raises(train.TrainError, match=why):
        train.check_tag(_checkout(tmp_path, version), tag, prerelease)


def test_the_command_line_says_no_with_its_exit_status(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = str(_checkout(tmp_path, "0.7.0rc1"))
    assert train.main(["--repo", repo, "check-tag", "v0.7.0-rc1", "--prerelease", "true"]) == 0
    assert train.main(["--repo", repo, "check-tag", "v0.7.0-rc1", "--prerelease", "false"]) == 1
    assert "refused:" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("version", "rehearsed", "tag"),
    [
        ("0.7.0.dev3", "0.7.0rc0", "v0.7.0-rc0"),
        ("0.7.0rc2", "0.7.0rc2", "v0.7.0-rc2"),
        ("0.7.0", "0.7.0", "v0.7.0"),
    ],
)
def test_what_a_dry_run_pretends_to_cut(version: str, rehearsed: str, tag: str) -> None:
    assert train.rehearsal_version(version) == rehearsed
    assert train.tag_of(rehearsed) == tag


def test_this_checkout_can_be_rehearsed(tmp_path: Path) -> None:
    tag = train.tag_of(train.rehearsal_version(nox.__version__))
    assert _manifest(tmp_path, tag)


def test_set_writes_only_the_version_and_only_a_known_spelling(tmp_path: Path) -> None:
    repo = _checkout(tmp_path, "0.7.0.dev0")
    train.set_version(repo, "0.7.0rc1")
    path = repo / "src" / "nox" / "__init__.py"
    assert path.read_bytes() == b'"""Nox."""\n\n__version__ = "0.7.0rc1"\n'
    for bad in ("0.7", "0.7.0-rc1", "v0.7.0", '0.7.0"\nimport os', "0.7.0.post1"):
        with pytest.raises(train.TrainError):
            train.set_version(repo, bad)
    assert train.read_version(repo) == "0.7.0rc1"


# ---- the changelog -------------------------------------------------------------------------------

CHANGELOG = """# Changelog

## [Unreleased]

### Added
- A thing.

### Fixed
- A bug.

## [0.6.0] - 2026-11-01

### Added
- Older.

Notes about the links.

[Unreleased]: https://github.com/Crackxsy/nox/compare/v0.6.0...HEAD
[0.6.0]: https://github.com/Crackxsy/nox/releases/tag/v0.6.0
"""

CUT = """# Changelog

## [Unreleased]

## [0.7.0] - 2026-11-15

### Added
- A thing.

### Fixed
- A bug.

## [0.6.0] - 2026-11-01

### Added
- Older.

Notes about the links.

[Unreleased]: https://github.com/Crackxsy/nox/compare/v0.7.0...HEAD
[0.7.0]: https://github.com/Crackxsy/nox/compare/v0.6.0...v0.7.0
[0.6.0]: https://github.com/Crackxsy/nox/releases/tag/v0.6.0
"""


def test_cutting_moves_the_unreleased_entries_into_the_release() -> None:
    assert train.cut_changelog(CHANGELOG, "0.7.0", "2026-11-15") == CUT


def test_a_cut_changelog_cannot_be_cut_again() -> None:
    with pytest.raises(train.TrainError, match="already has a section"):
        train.cut_changelog(CUT, "0.7.0", "2026-11-16")
    with pytest.raises(train.TrainError, match="nothing under Unreleased"):
        train.cut_changelog(CUT, "0.7.1", "2026-11-16")


@pytest.mark.parametrize(
    ("version", "date", "why"),
    [
        ("0.7.0rc1", "2026-11-15", "cut for a release"),
        ("0.7.0.dev0", "2026-11-15", "cut for a release"),
        ("0.5.0", "2026-11-15", "not newer"),
        ("0.7.0", "15.11.2026", "not a date"),
        ("0.7.0", "2026-02-30", "not a date"),
    ],
)
def test_a_cut_that_would_be_wrong_is_refused(version: str, date: str, why: str) -> None:
    with pytest.raises(train.TrainError, match=why):
        train.cut_changelog(CHANGELOG, version, date)


def test_the_dry_run_cuts_only_when_there_is_something_to_cut(tmp_path: Path) -> None:
    assert train.changelog_is_due(CHANGELOG, "0.7.0")
    assert not train.changelog_is_due(CUT, "0.7.0")  # already cut
    assert not train.changelog_is_due(CUT, "0.7.1")  # nothing new yet
    repo = _checkout(tmp_path, "0.7.0")
    (repo / "CHANGELOG.md").write_text(CUT, "utf-8", newline="\n")
    assert train.main(["--repo", str(repo), "cut-changelog", "--if-due"]) == 0
    assert (repo / "CHANGELOG.md").read_bytes() == CUT.encode()
    assert train.main(["--repo", str(repo), "cut-changelog"]) == 1
    (repo / "CHANGELOG.md").write_text(CHANGELOG, "utf-8", newline="\n")
    assert train.main(["--repo", str(repo), "cut-changelog", "--date", "2026-11-15"]) == 0
    assert (repo / "CHANGELOG.md").read_bytes() == CUT.encode()


def test_the_real_changelog_can_be_cut(tmp_path: Path) -> None:
    shutil.copy2(REPO / "CHANGELOG.md", tmp_path / "CHANGELOG.md")
    text = (tmp_path / "CHANGELOG.md").read_text("utf-8")
    version = train.base_of(nox.__version__)
    if not train.changelog_is_due(text, version):
        pytest.skip("nothing to cut right now")
    cut = train.cut_changelog(text, version, "2027-01-01")
    assert f"## [Unreleased]\n\n## [{version}] - 2027-01-01\n" in cut
    assert f"compare/v{version}...HEAD" in cut
    # No line of text is lost or changed: only the new heading and the two links differ.
    before = {line for line in text.splitlines() if line.strip()}
    after = {line for line in cut.splitlines() if line.strip()}
    assert [line for line in before - after] == [
        line for line in before if line.startswith("[Unreleased]: ")
    ]
    added = {line.split(": ")[0] for line in after - before}
    assert added == {f"## [{version}] - 2027-01-01", "[Unreleased]", f"[{version}]"}
