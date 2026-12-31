"""`install-linux.sh --uninstall` removes a server again; the data stays unless asked for.

The function runs for real in throw-away folders, with `systemctl` and the user commands only
recording what they were asked. Nothing on the system is touched.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "install-linux.sh"
needs_bash = pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")


def _source() -> str:
    return SCRIPT.read_text(encoding="utf-8")


def _function(name: str) -> str:
    match = re.search(rf"^{name}\(\) \{{\n.*?^\}}$", _source(), re.M | re.S)
    assert match is not None, f"{name}() not found"
    return match.group(0)


def _line(start: str) -> str:
    """One top-level line of the script."""
    match = re.search(rf"^{re.escape(start)}.*$", _source(), re.M)
    assert match is not None, f"{start} not found"
    return match.group(0)


def _bash(
    *argv: str, stdin: str | None = None, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - fixed argv
        [str(shutil.which("bash")), *argv],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
        check=False,
        input=stdin,
        env=env,
    )


def _uninstall(
    root: Path,
    *,
    delete_data: bool,
    foreign: bool = False,
    script: Path | None = None,
    piped: bool = False,
) -> tuple[int, str]:
    paths = {
        "PREFIX": root / "opt",
        "SRC": root / "opt" / "src",
        "CURRENT": root / "opt" / "current",
        "NOX_HOME_DIR": root / "home",
        "BACKUP_DIR": root / "backups",
        "SERVER_UNIT": root / "nox.service",
        "SERVER_COMMAND": root / "nox",
    }
    for folder in ("PREFIX", "NOX_HOME_DIR", "BACKUP_DIR"):
        paths[folder].mkdir()
        (paths[folder] / "file").write_text("x", encoding="utf-8")
    if not foreign:
        (paths["SRC"] / ".git").mkdir(parents=True)
    paths["SERVER_UNIT"].write_text("unit", encoding="utf-8")
    paths["SERVER_COMMAND"].write_text("command", encoding="utf-8")
    lines = [
        "set -euo pipefail",
        _line("SCRIPT_FILE="),
        *(f"{name}='{path.as_posix()}'" for name, path in paths.items()),
        "SERVICE_USER=nox",
        f'DELETE_DATA="${{DELETE:-{"1" if delete_data else ""}}}"',
        # To a file: the script silences what these two print.
        f"calls='{(root / 'calls.txt').as_posix()}'",
        'systemctl() { echo "systemctl $*" >>"$calls"; }',
        'userdel() { echo "userdel $*" >>"$calls"; }',
        # Git Bash writes `C:/...`, whose colon would split the passwd line.
        'if command -v cygpath >/dev/null; then NOX_HOME_DIR=$(cygpath -u "$NOX_HOME_DIR"); fi',
        'getent() { echo "nox:x:999:999::$NOX_HOME_DIR:/bin/false"; }',
        'say() { echo "$*"; }',
        'msg() { echo "$*"; }',
        'fail() { echo "FAIL $*"; exit 1; }',
        "remove_nox_bwrap() { echo 'remove_nox_bwrap'; }",
        _function("server_uninstall"),
        "server_uninstall",
    ]
    text = "\n".join(lines) + "\n"
    if piped:
        result = _bash("-s", stdin=text)
    else:
        script = script or root / "run.sh"
        script.parent.mkdir(parents=True, exist_ok=True)
        script.write_text(text, encoding="utf-8", newline="\n")
        result = _bash(script.as_posix())
    calls = root / "calls.txt"
    recorded = calls.read_text("utf-8") if calls.exists() else ""
    return result.returncode, result.stdout + result.stderr + recorded


@needs_bash
def test_the_server_is_removed_and_the_data_stays(tmp_path: Path) -> None:
    code, output = _uninstall(tmp_path, delete_data=False)

    assert code == 0, output
    assert "systemctl disable --now nox" in output and "remove_nox_bwrap" in output
    for gone in ("opt", "nox.service", "nox"):
        assert not (tmp_path / gone).exists(), gone
    assert (tmp_path / "home" / "file").is_file()
    assert (tmp_path / "backups" / "file").is_file()
    assert "userdel" not in output


@needs_bash
def test_delete_data_removes_data_snapshots_and_the_service_user(tmp_path: Path) -> None:
    code, output = _uninstall(tmp_path, delete_data=True)

    assert code == 0, output
    assert not (tmp_path / "home").exists() and not (tmp_path / "backups").exists()
    assert "userdel nox" in output


@needs_bash
def test_the_data_can_still_be_deleted_after_the_program_is_gone(tmp_path: Path) -> None:
    # The documented command runs the installed script, which goes together with the program.
    installed = tmp_path / "opt" / "current" / "scripts" / "install-linux.sh"
    code, output = _uninstall(tmp_path, delete_data=False, script=installed)
    kept = tmp_path / "backups" / "uninstall.sh"

    assert code == 0, output
    assert not installed.exists()
    assert f"server_delete_later {kept.as_posix()}" in output

    second = _bash(kept.as_posix(), env={**os.environ, "DELETE": "1"})

    assert second.returncode == 0, second.stdout + second.stderr
    assert not (tmp_path / "home").exists() and not (tmp_path / "backups").exists()


@needs_bash
def test_piped_without_an_installed_script_it_says_to_download_one(tmp_path: Path) -> None:
    code, output = _uninstall(tmp_path, delete_data=False, piped=True)

    assert code == 0, output
    assert "server_delete_download" in output
    assert not (tmp_path / "backups" / "uninstall.sh").exists()


@needs_bash
def test_a_folder_nox_did_not_create_is_left_alone(tmp_path: Path) -> None:
    code, output = _uninstall(tmp_path, delete_data=True, foreign=True)

    assert code == 1
    assert "prefix_foreign" in output
    assert (tmp_path / "opt" / "file").is_file() and (tmp_path / "home" / "file").is_file()


def _options(*arguments: str) -> int:
    """Only the option parsing: the script up to where it starts to define paths."""
    head = _source().split('REPO_URL="https://github.com/Crackxsy/nox"', 1)[0]
    return subprocess.run(  # noqa: S603 - fixed argv
        [str(shutil.which("bash")), "-s", "--", *arguments],
        input=head,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    ).returncode


@needs_bash
def test_the_options_that_belong_to_uninstalling_a_server() -> None:
    assert _options("--uninstall") == 0
    assert _options("--uninstall", "--delete-data") == 0
    assert _options("--delete-data") == 2
    assert _options("--node", "--uninstall", "--delete-data") == 2
    assert _options("--image", "--uninstall") == 2


@needs_bash
def test_the_script_still_parses() -> None:
    result = subprocess.run(  # noqa: S603 - fixed argv
        [str(shutil.which("bash")), "-n", str(SCRIPT)], capture_output=True, text=True, timeout=60
    )
    assert result.returncode == 0, result.stderr
