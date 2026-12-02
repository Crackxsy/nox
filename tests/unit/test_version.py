"""The version is written in one place, `src/nox/__init__.py`, and everything else reads it.

It used to be declared in three files and drifted: `pyproject.toml` and `nox.__version__` said
`0.1.0.dev0` while the installer said `0.2.0` and the changelog's newest release was `0.2.0`.
Nothing broke, which is exactly why it drifted: a wrong version number is invisible until somebody
is trying to work out which build they are running. Now pyproject.toml reads it (dynamic version),
the Windows build writes it into the include `nox.iss` takes it from, and these tests keep a
second declaration from coming back.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path
from typing import Any

import nox
from nox.release import trusted_release_keys
from nox.release.manifest import Version

REPO = Path(__file__).resolve().parents[2]


def _toml(name: str) -> dict[str, Any]:
    return tomllib.loads((REPO / name).read_text(encoding="utf-8"))


def changelog_version() -> str:
    """The newest released section. `[Unreleased]` is deliberately skipped."""
    text = (REPO / "CHANGELOG.md").read_text(encoding="utf-8")
    for line in text.splitlines():
        found = re.match(r"^## \[(\d+\.\d+\.\d+)\]", line)
        if found:
            return found.group(1)
    raise AssertionError("the changelog has no released version")


def test_pyproject_reads_the_version_from_the_package() -> None:
    data = _toml("pyproject.toml")
    assert "version" not in data["project"]
    assert data["project"]["dynamic"] == ["version"]
    assert data["tool"]["hatch"]["version"] == {"path": "src/nox/__init__.py"}


def test_the_lock_does_not_repeat_the_version() -> None:
    """A version bump must leave uv.lock alone: a node takes a code-only update only while the
    lock it was built from is the one the node runs (nox.node.device.update)."""
    own = [entry for entry in _toml("uv.lock")["package"] if entry["name"] == "nox"]
    assert len(own) == 1 and "version" not in own[0]


def test_the_windows_installer_declares_no_version_of_its_own() -> None:
    text = (REPO / "installer" / "nox.iss").read_text(encoding="utf-8-sig")
    assert not re.search(r"^#define\s+MyAppVersion\b", text, re.MULTILINE)
    include = '#include "..\\build\\version\\version.iss"'
    assert text.index(include) < text.index("AppVersion={#MyAppVersion}")


def test_the_version_is_in_one_of_the_three_stages() -> None:
    assert re.fullmatch(r"\d+\.\d+\.\d+(?:rc\d+|\.dev\d+)?", nox.__version__), nox.__version__


def test_the_changelog_fits_the_stage() -> None:
    """A release nobody wrote down is a release nobody can read the notes for. Between releases
    (development, candidate) the newest section is an older one and the entries wait under
    Unreleased."""
    version = Version.parse_installed(nox.__version__)
    newest = Version.parse(changelog_version())
    if version.is_prerelease:
        assert newest < version
        assert "\n## [Unreleased]\n" in (REPO / "CHANGELOG.md").read_text(encoding="utf-8")
    else:
        assert newest == version


def test_no_document_says_the_release_keys_are_missing_while_some_are_trusted() -> None:
    if not trusted_release_keys():
        return
    stale = {
        "docs/RELEASES.md": ("Status: not configured yet", "The trust list in this repository is"),
        "README.md": ("the release key is not set up",),
        "src/nox/release/trusted_keys.py": ("Empty until the owner",),
    }
    for name, phrases in stale.items():
        text = (REPO / name).read_text(encoding="utf-8")
        for phrase in phrases:
            assert phrase not in text, f"{name} still says: {phrase}"
