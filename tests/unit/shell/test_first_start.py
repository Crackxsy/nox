"""The first start opens the dashboard by itself, and a mute or deaf Nox says so."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from nox.ipc.tokens import role_token
from nox.shell.app import ShellApp
from nox.shell.logic import WORKER_DOWN, tray_tooltip, voice_problem, voice_problem_text
from nox.shell.runtime import load_shell_state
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
    session = (runtime / "session.token").read_text(encoding="utf-8").strip()
    # The browser gets the dashboard's own token, never the one that is good for the shell.
    assert opened[0].endswith(f"/dashboard/#token={role_token(session, 'dashboard')}")
    assert session not in opened[0]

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
    ("reason", "problem"),
    [
        ("cannot_speak", "speak"),
        ("cannot_hear", "hear"),
        ("speech_model_missing", "hear"),
        ("speech_model_unsupported", "hear"),
        ("speech_model_unverified", "hear"),
        ("speech_model_corrupt", "hear"),
        ("cannot_speak_or_hear", "both"),
        (WORKER_DOWN, "both"),
    ],
)
def test_the_health_wording_is_understood(reason: str, problem: str) -> None:
    assert voice_problem(reason) == problem
    assert voice_problem_text(problem, "de") != voice_problem_text(problem, "en")


def test_a_working_or_switched_off_voice_is_no_problem() -> None:
    for reason in ("ok", "worker_starting", "disabled", "mic_no_input", "fallback_voice", ""):
        assert voice_problem(reason) == ""


def _report(reason: str) -> dict[str, Any]:
    return {"name": "health.report", "payload": {"components": {"voice": {"reason": reason}}}}


def test_a_mute_nox_is_announced_once_and_stays_in_the_tooltip(
    qapp: Any, tmp_path: Path, fake_bridge_factory: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _app(make_runtime(tmp_path), fake_bridge_factory[0], [])
    shown: list[str] = []
    monkeypatch.setattr(app.tray, "notify", lambda _t, text, **_k: shown.append(text))

    app.handle_event(_report("cannot_speak"))
    app.handle_event(_report("cannot_speak"))

    assert len(shown) == 1
    app.model.connected = True
    assert "cannot speak" in tray_tooltip(app.model, "en")

    app.handle_event(_report("ok"))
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


def test_a_browser_that_did_not_open_is_tried_again(
    qapp: Any, tmp_path: Path, fake_bridge_factory: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """BEF-erlebnis-E112: the first start is done only once the browser really opened."""
    runtime = make_runtime(tmp_path)
    answers = [False, True]
    opened: list[str] = []

    def open_url(url: str) -> bool:
        opened.append(url)
        return answers.pop(0)

    app = ShellApp(
        runtime_dir=runtime,
        config=CONFIG,
        bridge_factory=fake_bridge_factory[0],
        enable_hotkeys=False,
        create_pet_window=False,
        open_url=open_url,
    )
    shown: list[str] = []
    monkeypatch.setattr(app.tray, "notify", lambda _t, text, **_k: shown.append(text))

    app._set_connected(True)
    assert load_shell_state(runtime).first_start_pending
    assert len(shown) == 1 and "dashboard" in shown[0].lower()

    app._set_connected(False)
    app._set_connected(True)
    assert len(opened) == 2
    assert not load_shell_state(runtime).first_start_pending


def test_a_browser_that_raises_does_not_take_the_shell_down(
    qapp: Any, tmp_path: Path, fake_bridge_factory: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = make_runtime(tmp_path)

    def open_url(_url: str) -> None:
        raise OSError("no browser")

    app = ShellApp(
        runtime_dir=runtime,
        config=CONFIG,
        bridge_factory=fake_bridge_factory[0],
        enable_hotkeys=False,
        create_pet_window=False,
        open_url=open_url,
    )
    monkeypatch.setattr(app.tray, "notify", lambda *_a, **_k: None)

    app._set_connected(True)
    assert load_shell_state(runtime).first_start_pending
