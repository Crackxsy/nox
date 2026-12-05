"""The first start opens the dashboard by itself, and a mute or deaf Nox says so."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from nox.shell.app import ShellApp
from nox.shell.logic import tray_tooltip, voice_problem, voice_problem_text
from nox.shell.runtime import load_shell_state
from nox.voice.engine_status import WORKER_DOWN, engine_health
from tests.unit.shell.test_app import CONFIG, make_runtime


def _app(runtime: Path, factory: Any, opened: list[str]) -> ShellApp:
    return ShellApp(
        runtime_dir=runtime,
        config=CONFIG,
        bridge_factory=factory,
        enable_hotkeys=False,
        create_pet_window=False,
        open_url=opened.append,
    )


def test_the_dashboard_opens_once_with_the_token(
    qapp: Any, tmp_path: Path, fake_bridge_factory: Any
) -> None:
    factory, _ = fake_bridge_factory
    runtime = make_runtime(tmp_path)
    opened: list[str] = []

    app = _app(runtime, factory, opened)
    app._set_connected(True)
    app._set_connected(False)
    app._set_connected(True)

    assert len(opened) == 1
    assert "/dashboard/#token=" in opened[0]

    again = _app(runtime, factory, opened)
    again._set_connected(True)
    assert len(opened) == 1


def test_a_start_that_never_reached_the_core_still_counts_as_first(
    qapp: Any, tmp_path: Path, fake_bridge_factory: Any
) -> None:
    runtime = make_runtime(tmp_path)
    app = _app(runtime, fake_bridge_factory[0], [])
    app._persist_state()

    assert load_shell_state(runtime).first_start_pending


def test_an_existing_installation_is_not_a_first_start(tmp_path: Path) -> None:
    (tmp_path / "shell.json").write_text('{"visible": true}', encoding="utf-8")

    assert not load_shell_state(tmp_path).first_start_pending


@pytest.mark.parametrize(
    ("speech", "hearing", "problem"),
    [("none", "ok", "speak"), ("ok", "none", "hear"), ("none", "none", "both")],
)
def test_the_health_wording_is_understood(speech: str, hearing: str, problem: str) -> None:
    result = engine_health(speech, hearing)
    assert result is not None
    assert voice_problem(result[1]) == problem
    assert voice_problem_text(problem, "de") != voice_problem_text(problem, "en")


def test_a_working_or_switched_off_voice_is_no_problem() -> None:
    for reason in ("worker registered", "worker starting", "disabled", ""):
        assert voice_problem(reason) == ""


def _report(reason: str) -> dict[str, Any]:
    return {"name": "health.report", "payload": {"components": {"voice": {"reason": reason}}}}


def test_a_mute_nox_is_announced_once_and_stays_in_the_tooltip(
    qapp: Any, tmp_path: Path, fake_bridge_factory: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _app(make_runtime(tmp_path), fake_bridge_factory[0], [])
    shown: list[str] = []
    monkeypatch.setattr(app.tray, "notify", lambda _t, text, **_k: shown.append(text))
    result = engine_health("none", "ok")
    assert result is not None

    app.handle_event(_report(result[1]))
    app.handle_event(_report(result[1]))

    assert len(shown) == 1
    app.model.connected = True
    assert "cannot speak" in tray_tooltip(app.model, "en")

    app.handle_event(_report("worker registered"))
    assert app.model.voice_problem == ""


def test_a_worker_that_is_down_counts_only_the_second_time(
    qapp: Any, tmp_path: Path, fake_bridge_factory: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _app(make_runtime(tmp_path), fake_bridge_factory[0], [])
    shown: list[str] = []
    monkeypatch.setattr(app.tray, "notify", lambda _t, text, **_k: shown.append(text))

    app.handle_event(_report(WORKER_DOWN))
    assert shown == []
    app.handle_event(_report(WORKER_DOWN))
    assert len(shown) == 1
