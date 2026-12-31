"""`scripts/setup.ps1` and `scripts/uninstall.ps1` run for real, with stand-ins that install
nothing, in a throw-away copy of the checkout wherever something could be written or removed."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from nox.settings.layers import write_user_config

SCRIPTS = Path(__file__).parents[3] / "scripts"

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="the scripts are for Windows")


def _system32() -> Path:
    return Path(os.environ["SystemRoot"]) / "System32"


def _powershell(
    script: Path, args: list[str], env: dict[str, str]
) -> subprocess.CompletedProcess[str]:
    powershell = _system32() / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    assert shutil.which(powershell)
    argv = [str(powershell), "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)]
    return subprocess.run(  # noqa: S603 - fixed argv
        [*argv, *args],
        capture_output=True,
        text=True,
        errors="replace",
        env=env,
        stdin=subprocess.DEVNULL,
        timeout=120,
        check=False,
    )


def _stand_ins(
    folder: Path, platform: str, *, version: str = "3.13", node: str = "v22.12.0", pip: int = 1
) -> dict[str, str]:
    """`python`, `node` and `npm` that only record what they were asked."""
    answer = f"echo {platform} {version}\r\n  exit /b 0" if platform else "exit /b 9"
    commands = {
        "python": f'if "%~1"=="-c" (\r\n  {answer}\r\n)\r\n'
        f'echo %~1 %~2 %~3>>"%~dp0calls.txt"\r\n'
        f"echo getaddrinfo ENOTFOUND files.example 1>&2\r\nexit /b {pip}\r\n",
        "node": f"echo {node}\r\n",
        "npm": 'echo npm %*>>"%~dp0calls.txt"\r\nexit /b 0\r\n',
    }
    for name, body in commands.items():
        if name == "node" and not node:
            continue
        (folder / f"{name}.cmd").write_text("@echo off\r\n" + body, encoding="ascii", newline="")
    return {
        **os.environ,
        "PATH": f"{folder};{_system32()}",
        "PATHEXT": ".EXE;.CMD",
        "TEMP": str(folder),
    }


def _calls(folder: Path) -> list[str]:
    calls = folder / "calls.txt"
    return [c.strip() for c in calls.read_text("ascii").splitlines()] if calls.exists() else []


def _setup(
    tmp_path: Path, env: dict[str, str], *args: str, language: str = "en"
) -> subprocess.CompletedProcess[str]:
    """The script of this checkout; it only ever gets as far as the stand-ins let it."""
    fixed = ["-Language", language, "-NoShortcut", "-NoStart"]
    return _powershell(SCRIPTS / "setup.ps1", [*fixed, *args], env)


def test_an_arm64_python_is_refused_before_anything_is_installed(tmp_path: Path) -> None:
    result = _setup(tmp_path, _stand_ins(tmp_path, "win-arm64"))

    assert result.returncode == 1
    assert "ARM64" in result.stdout and "x86-64" in result.stdout
    assert "python.org" in result.stdout
    assert _calls(tmp_path) == []


def test_a_python_that_does_not_start_is_said_so(tmp_path: Path) -> None:
    result = _setup(tmp_path, _stand_ins(tmp_path, ""))

    assert result.returncode == 1
    assert "could not be started" in result.stdout
    assert _calls(tmp_path) == []


@pytest.mark.parametrize(
    ("version", "node", "said"),
    [
        ("3.12", "v22.12.0", "Python 3.12 is too old"),
        ("3.13", "", "Node.js is missing"),
        ("3.13", "v18.19.0", "Node.js v18.19.0 is too old"),
    ],
)
def test_every_missing_prerequisite_is_named_before_the_first_download(
    tmp_path: Path, version: str, node: str, said: str
) -> None:
    result = _setup(tmp_path, _stand_ins(tmp_path, "win-amd64", version=version, node=node))

    assert result.returncode == 1
    assert said in result.stdout
    assert "winget install" in result.stdout
    assert _calls(tmp_path) == []


def test_a_failed_step_names_the_cause_and_the_log(tmp_path: Path) -> None:
    log = tmp_path / "setup.log"
    result = _setup(tmp_path, _stand_ins(tmp_path, "win-amd64"), "-LogFile", str(log))

    assert _calls(tmp_path) == ["-m pip install"]
    assert result.returncode == 1
    assert "failed: uv" in result.stdout
    assert "Network problem" in result.stdout
    assert str(log) in result.stdout
    assert "ENOTFOUND" in log.read_text("utf-8-sig")


def test_a_german_windows_reads_german(tmp_path: Path) -> None:
    env = _stand_ins(tmp_path, "win-amd64", node="")

    result = _setup(tmp_path, env, language="de")

    assert result.returncode == 1
    assert "Node.js fehlt" in result.stdout


def _checkout(tmp_path: Path) -> Path:
    """A throw-away checkout with the two scripts and an environment that only looks like one."""
    repo = tmp_path / "repo"
    (repo / "scripts").mkdir(parents=True)
    for name in ("setup.ps1", "uninstall.ps1", "uv-requirements.txt"):
        shutil.copy(SCRIPTS / name, repo / "scripts" / name)
    shutil.copy(SCRIPTS.parent / "pyproject.toml", repo / "pyproject.toml")
    for ui in ("pet", "dashboard"):
        (repo / "ui" / ui / "dist").mkdir(parents=True)
    (repo / ".venv" / "Scripts").mkdir(parents=True)
    (repo / ".venv" / "Scripts" / "pythonw.exe").write_bytes(b"")
    return repo


def test_a_finished_setup_leaves_a_shortcut_and_uninstall_takes_it_away(tmp_path: Path) -> None:
    repo = _checkout(tmp_path)
    nox = repo / ".venv" / "Scripts" / "nox.exe"
    # `doctor` and `sandbox reset` must succeed: cmd.exe ends quietly without input.
    shutil.copy(_system32() / "cmd.exe", nox)
    desktop, startup = tmp_path / "desktop", tmp_path / "startup"
    desktop.mkdir()
    startup.mkdir()
    env = _stand_ins(tmp_path, "win-amd64", pip=0)
    env["APPDATA"] = str(tmp_path / "appdata")

    done = _powershell(
        repo / "scripts" / "setup.ps1",
        ["-Language", "en", "-NoStart", "-ShortcutDirectory", str(desktop)],
        env,
    )

    assert done.returncode == 0, done.stdout + done.stderr
    assert (desktop / "Nox.lnk").is_file()

    nox.unlink()  # `sandbox reset` needs a real nox
    removed = _powershell(
        repo / "scripts" / "uninstall.ps1",
        ["-Language", "en", "-ShortcutDirectory", str(desktop), "-StartupDirectory", str(startup)],
        env,
    )

    assert removed.returncode == 0, removed.stdout + removed.stderr
    assert not (desktop / "Nox.lnk").exists()
    assert not (repo / ".venv").exists()
    assert not (repo / "ui" / "pet" / "dist").exists()
    assert (repo / "scripts" / "setup.ps1").is_file()


def _appdata(tmp_path: Path) -> Path:
    # A user name with an umlaut and a space: the script has to read user.yaml as UTF-8.
    return tmp_path / "J\u00fcrgen Muster" / "Roaming"


def _data(tmp_path: Path, settings: str = "language: en\n") -> Path:
    data = _appdata(tmp_path) / "Nox"
    (data / "vault").mkdir(parents=True)
    (data / "database").mkdir()
    (data / "vault" / "note.md").write_text("a made-up note", encoding="utf-8")
    (data / "user.yaml").write_text(settings, encoding="utf-8")
    return data


def _uninstall(tmp_path: Path, *args: str) -> subprocess.CompletedProcess[str]:
    repo = _checkout(tmp_path)
    env = {**os.environ, "APPDATA": str(_appdata(tmp_path))}
    env.pop("NOX_HOME", None)
    folders = ["-ShortcutDirectory", str(tmp_path), "-StartupDirectory", str(tmp_path)]
    return _powershell(
        repo / "scripts" / "uninstall.ps1", ["-Language", "en", *folders, *args], env
    )


def test_uninstall_keeps_the_data_unless_asked(tmp_path: Path) -> None:
    data = _data(tmp_path)

    result = _uninstall(tmp_path)

    assert result.returncode == 0, result.stdout + result.stderr
    assert (data / "database").is_dir() and (data / "user.yaml").is_file()


def test_deleting_the_data_never_deletes_the_vault(tmp_path: Path) -> None:
    data = _data(tmp_path)

    result = _uninstall(tmp_path, "-DeleteData", "-Yes")

    assert result.returncode == 0, result.stdout + result.stderr
    assert not (data / "database").exists() and not (data / "user.yaml").exists()
    assert (data / "vault" / "note.md").is_file()


def test_the_folders_onboarding_writes_by_default_do_not_block_deleting(tmp_path: Path) -> None:
    data = _data(tmp_path)
    paths = {"data_dir": str(data), "vault_dir": str(data / "vault")}
    write_user_config(data / "user.yaml", {"paths": paths})

    result = _uninstall(tmp_path, "-DeleteData", "-Yes")

    assert result.returncode == 0, result.stdout + result.stderr
    assert not (data / "database").exists() and not (data / "user.yaml").exists()
    assert (data / "vault" / "note.md").is_file()


@pytest.mark.parametrize(
    "lines",
    [
        "  data_dir: ${NOX_HOME}\n  vault_dir: ${NOX_HOME}/vault\n",
        "  data_dir: '%APPDATA%/Nox/'\n  vault_dir: \"${APPDATA}/Nox/Vault\"  # default\n",
    ],
)
def test_other_spellings_of_the_default_folders_count_as_default(
    tmp_path: Path, lines: str
) -> None:
    data = _data(tmp_path, "paths:\n" + lines)

    result = _uninstall(tmp_path, "-DeleteData", "-Yes")

    assert result.returncode == 0, result.stdout + result.stderr
    assert not (data / "database").exists()


@pytest.mark.parametrize(
    "settings",
    [
        "paths:\n  vault_dir: ${NOX_HOME}/notes\n",
        "paths:\n  data_dir: D:\\Temp\\nox-data\n",
        "paths:\n  data_dir: ${NOX_HOME}\n  vault_dir: C:\\Users\\Alex\\Notes\n",
        "paths: {vault_dir: '${NOX_HOME}/notes'}\n",
        'paths:\n  "vault_dir": ${NOX_HOME}/notes\n',
    ],
)
def test_nothing_is_deleted_where_the_folders_were_moved(tmp_path: Path, settings: str) -> None:
    data = _data(tmp_path, settings)

    result = _uninstall(tmp_path, "-DeleteData", "-Yes")

    assert result.returncode == 1, result.stdout + result.stderr
    assert (data / "database").is_dir() and (data / "user.yaml").is_file()


def test_nothing_is_deleted_outside_a_nox_checkout(tmp_path: Path) -> None:
    data = _data(tmp_path)
    other = _checkout(tmp_path)
    (other / "pyproject.toml").write_text('[project]\nname = "something-else"\n', "utf-8")
    env = {**os.environ, "APPDATA": str(_appdata(tmp_path))}
    folders = ["-ShortcutDirectory", str(tmp_path), "-StartupDirectory", str(tmp_path)]

    result = _powershell(
        other / "scripts" / "uninstall.ps1",
        ["-Language", "en", *folders, "-DeleteData", "-Yes"],
        env,
    )

    assert result.returncode == 1, result.stdout + result.stderr
    assert (other / ".venv").is_dir() and (other / "ui" / "dashboard" / "dist").is_dir()
    assert (data / "database").is_dir()
