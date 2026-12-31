"""Why an installed Nox did not start, kept from coming back:

* the embedded Python's `._pth` (its whole `sys.path`) did not name the folder holding `nox`, so
  `pythonw -m nox.supervisor` died on `import nox` without a word;
* `nox.paths` looked for `config/` one folder too high for the installed `app/nox` layout.

The launcher the shortcuts now start reports any failed start instead of failing silently.
Nothing here touches an installed copy; the layout is rebuilt in a temporary folder.
"""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

REPO = Path(__file__).resolve().parents[3]
LAUNCHER = REPO / "installer" / "start_nox.pyw"


def _load(path: Path, name: str) -> ModuleType:
    from importlib.machinery import SourceFileLoader

    loader = SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def test_pth_names_the_app_folder_and_site_packages() -> None:
    build = _load(REPO / "installer" / "build.py", "nox_installer_build")
    shipped = [
        "python313.zip",
        ".",
        "",
        "# Uncomment to run site.main() automatically",
        "#import site",
    ]
    fixed = build.fixed_pth_lines(shipped)
    assert "import site" in fixed and "#import site" not in fixed
    assert "Lib\\site-packages" in fixed
    assert "..\\app" in fixed  # {app}\runtime\..\app holds the nox package
    assert build.fixed_pth_lines(fixed) == fixed  # idempotent


def test_repo_root_finds_config_in_the_installed_layout(tmp_path: Path) -> None:
    app = tmp_path / "app"
    (app / "config").mkdir(parents=True)
    (app / "config" / "defaults.yaml").write_text("{}", encoding="utf-8")
    (app / "nox").mkdir()
    (app / "nox" / "paths.py").write_text(
        (REPO / "src" / "nox" / "paths.py").read_text(encoding="utf-8"), encoding="utf-8"
    )
    env = {k: v for k, v in os.environ.items() if k != "NOX_REPO_ROOT"}
    out = subprocess.run(
        [
            sys.executable,
            "-I",
            "-c",
            "import runpy; print(runpy.run_path('nox/paths.py')['REPO_ROOT'])",
        ],
        cwd=app,
        capture_output=True,
        text=True,
        check=True,
        env=env,
    )
    assert Path(out.stdout.strip()) == app


def _fake_app(tmp_path: Path, main_body: str) -> Path:
    app = tmp_path / "app"
    (app / "nox" / "supervisor").mkdir(parents=True)
    (app / "nox" / "__init__.py").write_text("", encoding="utf-8")
    (app / "nox" / "supervisor" / "__init__.py").write_text("", encoding="utf-8")
    (app / "nox" / "supervisor" / "main.py").write_text(main_body, encoding="utf-8")
    (app / "start_nox.pyw").write_text(LAUNCHER.read_text(encoding="utf-8"), encoding="utf-8")
    return app


def _launch(app: Path, local_appdata: Path) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "LOCALAPPDATA": str(local_appdata), "NOX_LAUNCH_NO_DIALOG": "1"}
    # `-I` mimics the embedded runtime: neither the script folder's parent nor the working
    # directory may be what makes `nox` importable - the launcher has to do it.
    return subprocess.run(
        [sys.executable, "-I", str(app / "start_nox.pyw")],
        cwd=app.parent,
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )


def test_launcher_starts_the_supervisor_from_its_own_folder(tmp_path: Path) -> None:
    app = _fake_app(tmp_path, "def main():\n    print('supervisor ran')\n    return 0\n")
    result = _launch(app, tmp_path / "lad")
    assert result.returncode == 0, result.stderr
    assert "supervisor ran" in result.stdout
    assert not (tmp_path / "lad" / "Nox" / "startup-error.log").exists()


def test_launcher_reports_a_failed_start(tmp_path: Path) -> None:
    app = _fake_app(tmp_path, "import a_dependency_that_is_missing\n\ndef main():\n    return 0\n")
    result = _launch(app, tmp_path / "lad")
    assert result.returncode == 1
    log = (tmp_path / "lad" / "Nox" / "startup-error.log").read_text(encoding="utf-8")
    assert "Nox could not start." in log and "a_dependency_that_is_missing" in log


@pytest.mark.parametrize("name", ["nox.iss"])
def test_every_shortcut_starts_the_launcher(name: str) -> None:
    script = (REPO / "installer" / name).read_text(encoding="utf-8")
    starts = [
        line for line in script.splitlines() if "pythonw.exe" in line and "Parameters" in line
    ]
    assert starts, "no shortcut found"
    # The core's launcher, or the node's (installer/start_node.pyw) - never `-m nox.supervisor`.
    launchers = ("start_nox.pyw", "start_node.pyw")
    assert all(
        any(launcher in line for launcher in launchers) and "-m nox.supervisor" not in line
        for line in starts
    )


def _section(script: str, name: str) -> list[str]:
    lines, inside = [], False
    for line in script.splitlines():
        if line.startswith("["):
            inside = line.strip() == f"[{name}]"
            continue
        if inside and line.strip() and not line.startswith(";"):
            lines.append(line)
    return lines


def test_nothing_from_the_user_writable_app_folder_runs_elevated() -> None:
    """#145: Setup may be elevated (the sandbox-rules step); code from {app}, which the user's
    account can change, must still run as the original, non-elevated user."""
    script = (REPO / "installer" / "nox.iss").read_text(encoding="utf-8")
    runs = [line for line in _section(script, "Run") if "{app}" in line]
    assert runs, "no [Run] entry found"
    for line in runs:
        assert "runasoriginaluser" in line, line
    code = script[script.index("\n[Code]\n") :]
    for call in (" Exec(ExpandConstant('{app}", "ShellExec('runas', ExpandConstant('{app}"):
        assert call not in code, call
    assert "ExecAsOriginalUser(ExpandConstant('{app}\\runtime\\python.exe')" in code
    # The node's launcher and the CLI run isolated (-I): no current folder, no PYTHON* variable.
    for line in runs + _section(script, "UninstallRun"):
        if "start_node.pyw" in line or "nox.cli" in line:
            assert 'Parameters: "-I ' in line, line


def test_a_full_install_has_the_nox_command() -> None:
    """The messages and the guide say `nox resume` and `nox pin reset`."""
    command = (REPO / "installer" / "nox.cmd").read_text(encoding="utf-8")
    assert '"%~dp0runtime\\python.exe" -I -m nox.cli %*' in command
    script = (REPO / "installer" / "nox.iss").read_text(encoding="utf-8")
    assert any('"nox.cmd"' in line and "IsCoreMode" in line for line in _section(script, "Files"))
    # The way back for a forgotten PIN needs no typed command: a Start menu entry.
    reset = [line for line in _section(script, "Icons") if "pin reset" in line]
    assert len(reset) == 1 and "nox.cmd" in reset[0] and "IsCoreMode" in reset[0]
    path = [line for line in _section(script, "Registry") if 'ValueName: "Path"' in line]
    assert len(path) == 1 and "NeedsUserPath" in path[0] and "IsNodeMode" not in path[0]


# ---- uninstalling and the data -------------------------------------------------------------------


def _data_step() -> str:
    text = (REPO / "installer" / "nox.iss").read_text(encoding="utf-8-sig")
    start = text.index("procedure OfferDataRemoval();")
    return text[start : text.index("procedure RemoveSandboxMarker", start)]


def test_uninstalling_asks_about_the_data_and_keeping_is_the_default() -> None:
    step = _data_step()
    # A silent or an elevated uninstall never asks and never removes.
    assert "if UninstallSilent() or RunsElevated() then" in step
    # The first button - the focused one, and the answer when nobody is there - keeps.
    assert "Labels[0] := CustomMessage('DataKeep');" in step
    assert "Labels, 0, IDYES) <> IDNO then" in step
    assert step.index("<> IDNO then") < step.index("uninstall-data --remove")


def test_only_the_program_itself_decides_what_of_the_data_goes() -> None:
    step = _data_step()
    assert "nox.data.backup_cli uninstall-data --remove" in step
    for forbidden in ("DelTree", "{userappdata}", "vault"):
        assert forbidden not in step
    text = (REPO / "installer" / "nox.iss").read_text(encoding="utf-8-sig")
    deleted = text[text.index("[UninstallDelete]") : text.index("[CustomMessages]")]
    assert "{userappdata}" not in deleted and "vault" not in deleted.split("\nType:", 1)[1]


# -- newcomers (BEF-erlebnis-E023, E003, E113, E009) ----------------------------------------------


def _start_log(local_appdata: Path) -> str:
    return (local_appdata / "Nox" / "startup-error.log").read_text(encoding="utf-8")


def test_launcher_says_why_the_supervisor_gave_up(tmp_path: Path) -> None:
    body = (
        "START_PROBLEM = ''\n\n"
        "def main():\n"
        "    global START_PROBLEM\n"
        "    START_PROBLEM = 'Nox laeuft schon.'\n"
        "    return 1\n"
    )
    app = _fake_app(tmp_path, body)
    result = _launch(app, tmp_path / "lad")
    assert result.returncode == 1
    assert "Nox laeuft schon." in _start_log(tmp_path / "lad")


@pytest.mark.parametrize(
    "body",
    ["def main():\n    return 3\n", "def main():\n    raise SystemExit(3)\n"],
)
def test_launcher_never_ends_silently_with_an_error_code(tmp_path: Path, body: str) -> None:
    app = _fake_app(tmp_path, body)
    result = _launch(app, tmp_path / "lad")
    assert result.returncode == 3
    assert "3" in _start_log(tmp_path / "lad")


@pytest.mark.parametrize(
    "body",
    ["def main():\n    return 130\n", "def main():\n    raise SystemExit(0)\n"],
)
def test_launcher_stays_quiet_when_nothing_went_wrong(tmp_path: Path, body: str) -> None:
    app = _fake_app(tmp_path, body)
    _launch(app, tmp_path / "lad")
    assert not (tmp_path / "lad" / "Nox" / "startup-error.log").exists()


def _iss() -> str:
    return (REPO / "installer" / "nox.iss").read_text(encoding="utf-8-sig")


def test_finishing_the_setup_starts_nox_unless_unticked() -> None:
    lines = [
        line
        for line in _section(_iss(), "Run")
        if "start_nox.pyw" in line and "postinstall" in line
    ]
    assert len(lines) == 1
    assert "unchecked" not in lines[0]
    assert "skipifsilent" in lines[0]  # a silent install still starts nothing


def test_the_finished_page_says_where_nox_is() -> None:
    script = _iss()
    for language in ("english", "german"):
        assert f"\n{language}.WhereIsNox=" in script
    assert "wpFinished" in script and "CustomMessage('WhereIsNox')" in script


def test_the_sandbox_message_points_nowhere_that_does_not_exist() -> None:
    lines = [line for line in _iss().splitlines() if ".SandboxRulesFailed=" in line]
    assert len(lines) == 2
    for line in lines:
        assert "weaker sandbox" not in line and "Sandbox in den Einstellungen" not in line
        assert "settings" not in line.lower() and "Einstellungen" not in line
