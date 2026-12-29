"""While Nox controls mouse and keyboard the desktop says so, on top, with a stop button."""

from __future__ import annotations

import json
from concurrent.futures import Future
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QWidget

from nox.shell.app import ShellApp

NODE = "a" * 32


def write_runtime(tmp_path: Path, token: str = "session-token-1234567890") -> None:
    (tmp_path / "session.token").write_text(token, encoding="utf-8")
    (tmp_path / "ipc.json").write_text(json.dumps({"ws_port": 47800, "http_port": 47801}))
    (tmp_path / "supervisor.token").write_text("sup-token", encoding="utf-8")


def make_app(tmp_path: Path, factory: Any, **kw: Any) -> ShellApp:
    write_runtime(tmp_path)
    app = ShellApp(
        runtime_dir=tmp_path,
        config={"identity": {"ui_language": "en"}},
        bridge_factory=factory,
        enable_hotkeys=False,
        create_pet_window=False,
        open_url=lambda _url: None,
        **kw,
    )
    app.start()
    return app


def control(app: ShellApp, active: bool, **extra: Any) -> None:
    payload = {"active": active, "reason": "test", "stop": "ctrl+alt+shift+k", **extra}
    app.handle_event({"name": "desktop.computer_use", "payload": payload})


def banners() -> list[QWidget]:
    return [
        w
        for w in QApplication.topLevelWidgets()
        if w.objectName() == "noxControlBanner" and w.isVisible()
    ]


def banner_text() -> str:
    (banner,) = banners()
    return " ".join(label.text() for label in banner.findChildren(QLabel))


def stop_button() -> QPushButton:
    (banner,) = banners()
    (button,) = banner.findChildren(QPushButton)
    return button


def test_a_session_on_this_pc_is_shown_on_top_without_taking_focus(
    qapp: Any, tmp_path: Path, fake_bridge_factory: Any
) -> None:
    app = make_app(tmp_path, fake_bridge_factory[0])
    assert banners() == []
    control(app, True)
    (banner,) = banners()
    assert banner_text() == "Nox is controlling mouse and keyboard."
    assert banner.windowFlags() & Qt.WindowType.WindowStaysOnTopHint
    assert banner.windowFlags() & Qt.WindowType.WindowDoesNotAcceptFocus
    assert banner.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
    assert "controlling" in app.tray.tray.toolTip()
    control(app, False)
    assert banners() == []
    assert "controlling" not in app.tray.tray.toolTip()
    app.quit()


def test_a_session_on_another_pc_is_shown_and_named_as_such(
    qapp: Any, tmp_path: Path, fake_bridge_factory: Any
) -> None:
    app = make_app(tmp_path, fake_bridge_factory[0])
    control(app, True, device_id=NODE)
    assert banner_text() == "Nox is controlling mouse and keyboard on another PC."
    control(app, True)
    assert banner_text() == "Nox is controlling mouse and keyboard here and on another PC."
    control(app, False, device_id=NODE)
    assert banner_text() == "Nox is controlling mouse and keyboard."
    control(app, False)
    assert banners() == []
    app.quit()


def test_the_stop_button_stops_nox_everywhere(
    qapp: Any, tmp_path: Path, fake_bridge_factory: Any
) -> None:
    app = make_app(tmp_path, fake_bridge_factory[0])
    qapp.processEvents()
    control(app, True)
    assert stop_button().text() == "Stop (everywhere)"
    stop_button().click()
    assert ("security.kill", {"reason": "user", "origin": "banner"}) in app.calls
    app.quit()


def test_the_notice_stays_while_the_core_does_not_answer_and_stop_uses_the_supervisor(
    qapp: Any, tmp_path: Path, fake_bridge_factory: Any
) -> None:
    factory, created = fake_bridge_factory
    killed: list[str] = []
    app = make_app(tmp_path, factory, supervisor_kill=lambda *_a: killed.append("kill") or {})
    qapp.processEvents()
    control(app, True)
    created[0].fail_calls = True
    app._ping()
    qapp.processEvents()
    assert app.model.connected is False
    assert len(banners()) == 1, "nobody said the session ended"
    stop_button().click()
    assert killed == ["kill"]
    assert banners() == [], "the core that held the session is stopped"
    app.quit()


def test_a_restarted_core_has_no_session_left(
    qapp: Any, tmp_path: Path, fake_bridge_factory: Any
) -> None:
    app = make_app(tmp_path, fake_bridge_factory[0])
    control(app, True)
    app._drop_bridge()
    app._retry_bridge()  # same core, same token: the session may well still run
    assert len(banners()) == 1
    write_runtime(tmp_path, "another-token-0987654321")
    app._drop_bridge()
    app._retry_bridge()
    assert banners() == []
    app.quit()


def test_quit_takes_the_notice_away(qapp: Any, tmp_path: Path, fake_bridge_factory: Any) -> None:
    app = make_app(tmp_path, fake_bridge_factory[0], supervisor_stop=lambda *_a: {})
    control(app, True)
    app.quit()
    assert banners() == []


def answering(factory: Any, status: dict[str, Any]) -> Any:
    """Bridges whose core answers the local session status with `status` as it is at that time."""

    def build(*args: Any) -> Any:
        bridge = factory(*args)
        plain = bridge.call

        def call(name: str, payload: dict[str, Any]) -> Any:
            future = plain(name, payload)
            if name != "desktop.computer.status":
                return future
            answer: Future[Any] = Future()
            answer.set_result(dict(status))
            return answer

        bridge.call = call
        return bridge

    return build


def test_a_shell_that_starts_during_a_session_shows_it(
    qapp: Any, tmp_path: Path, fake_bridge_factory: Any
) -> None:
    app = make_app(tmp_path, answering(fake_bridge_factory[0], {"active": True}))
    qapp.processEvents()
    assert banner_text() == "Nox is controlling mouse and keyboard."
    app.quit()


def test_a_reconnect_takes_the_cores_word_for_the_session(
    qapp: Any, tmp_path: Path, fake_bridge_factory: Any
) -> None:
    status = {"active": False}
    app = make_app(tmp_path, answering(fake_bridge_factory[0], status))
    qapp.processEvents()
    assert banners() == []
    status["active"] = True  # it started while nobody was listening
    app._drop_bridge()
    app._retry_bridge()
    qapp.processEvents()
    assert len(banners()) == 1
    status["active"] = False  # and ended the same way
    app._drop_bridge()
    app._retry_bridge()
    qapp.processEvents()
    assert banners() == []
    app.quit()
