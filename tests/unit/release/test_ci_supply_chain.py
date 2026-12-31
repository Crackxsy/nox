"""What CI, the installer build and the developer setup run is pinned: actions, uv and uv.lock."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).parents[3]
WORKFLOWS = sorted((ROOT / ".github" / "workflows").glob("*.y*ml"))
SCRIPTS = [*WORKFLOWS, ROOT / "scripts" / "setup.ps1"]


def _code(path: Path) -> list[str]:
    lines = path.read_text(encoding="utf-8-sig").splitlines()
    return [line for line in lines if not line.lstrip().startswith("#")]


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda path: path.name)
def test_every_action_is_pinned_to_a_commit(path: Path) -> None:
    uses = [line.split("uses:", 1)[1].strip() for line in _code(path) if "uses:" in line]
    loose = [
        entry
        for entry in uses
        if not entry.startswith("./") and not re.fullmatch(r"\S+@[0-9a-f]{40} # v\S+", entry)
    ]

    assert not loose


@pytest.mark.parametrize("path", SCRIPTS, ids=lambda path: path.name)
def test_uv_is_only_installed_from_the_hashed_requirements(path: Path) -> None:
    text = "\n".join(_code(path))
    # A command may be folded over several lines.
    installs = re.findall(r"pip install(?:[^\n]*\n\s+-)*[^\n]*", text)
    loose = [
        command
        for command in installs
        if re.search(r"\buv\b", command) and "--require-hashes" not in command
    ]

    assert not loose


@pytest.mark.parametrize("path", SCRIPTS, ids=lambda path: path.name)
def test_every_uv_sync_refuses_a_stale_lock(path: Path) -> None:
    loose = [
        line.strip()
        for line in _code(path)
        if re.search(r"\buv sync\b", line) and not re.search(r"--(locked|frozen)\b", line)
    ]

    assert not loose


def test_the_setup_script_stops_at_store_python() -> None:
    script = (ROOT / "scripts" / "setup.ps1").read_text(encoding="utf-8-sig")
    block = script.split("-like '*WindowsApps*'", 1)[1].split("\n}", 1)[0]

    assert "exit 1" in block
    assert "Nox will run" not in block


def test_the_installer_readme_names_the_trusted_release_keys() -> None:
    """Somebody checking a first download needs a key that did not come with the download."""
    from nox.release.trusted_keys import TRUSTED_KEYS

    readme = (ROOT / "installer" / "README.md").read_text(encoding="utf-8")

    for key in TRUSTED_KEYS:
        assert key.key_id in readme
    assert "src/nox/release/trusted_keys.py" in readme


def test_dependabot_updates_the_python_lock_it_installs_from() -> None:
    """The `pip` ecosystem raises floors in pyproject.toml and leaves uv.lock as it was."""
    config = yaml.safe_load((ROOT / ".github" / "dependabot.yml").read_text(encoding="utf-8"))
    at_root = [
        entry["package-ecosystem"]
        for entry in config["updates"]
        if entry["directory"] == "/" and entry["package-ecosystem"] in {"pip", "uv"}
    ]

    assert (ROOT / "uv.lock").is_file()
    assert at_root == ["uv"]
