"""A question answered somewhere else (dashboard, phone, timeout) takes the shell's dialog away."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QMessageBox

from nox.shell.app import ShellApp

#: A dialog still open after this long is closed by the test itself, so a failure cannot hang.
GIVE_UP_MS = 3000


def make_app(tmp_path: Path, factory: Any) -> ShellApp:
    (tmp_path / "session.token").write_text("session-token-1234567890", encoding="utf-8")
    (tmp_path / "ipc.json").write_text(json.dumps({"ws_port": 47800, "http_port": 47801}))
    return ShellApp(
        runtime_dir=tmp_path,
        config={"identity": {"ui_language": "en"}},
        bridge_factory=factory,
        enable_hotkeys=False,
        create_pet_window=False,
        open_url=lambda _url: None,
    )


def requested(request_id: str) -> dict[str, Any]:
    payload = {"request_id": request_id, "tool": "fs", "action": "delete", "risk": "high"}
    return {"name": "security.permission_requested", "payload": payload}


def decided(request_id: str) -> dict[str, Any]:
    payload = {"request_id": request_id, "decision": "allow", "by": "device:x"}
    return {"name": "security.permission_decided", "payload": payload}


def open_boxes() -> list[QMessageBox]:
    return [
        w for w in QApplication.topLevelWidgets() if isinstance(w, QMessageBox) and w.isVisible()
    ]


def replies(app: ShellApp) -> list[dict[str, Any]]:
    return [p for n, p in app.calls if n == "security.permission.reply"]


def give_up() -> None:
    for box in open_boxes():
        box.done(0)


def test_an_answer_elsewhere_closes_the_dialog_without_a_reply(
    qapp: Any, tmp_path: Path, fake_bridge_factory: Any
) -> None:
    factory, _created = fake_bridge_factory
    app = make_app(tmp_path, factory)
    app.start()
    seen: list[int] = []
    QTimer.singleShot(20, lambda: seen.append(len(open_boxes())))
    QTimer.singleShot(40, lambda: app.handle_event(decided("a")))
    guard = QTimer(singleShot=True)
    guard.timeout.connect(give_up)
    guard.start(GIVE_UP_MS)
    started = time.monotonic()
    app.handle_event(requested("a"))  # modal: returns once the dialog is gone
    took = time.monotonic() - started
    guard.stop()
    assert seen == [1]
    assert took < 1.0, "the dialog stayed open after the question was answered elsewhere"
    assert open_boxes() == []
    assert replies(app) == []
    app.quit()


def test_an_answer_to_another_question_leaves_the_dialog_open(
    qapp: Any, tmp_path: Path, fake_bridge_factory: Any
) -> None:
    factory, _created = fake_bridge_factory
    app = make_app(tmp_path, factory)
    app.start()
    still_open: list[int] = []
    QTimer.singleShot(20, lambda: app.handle_event(decided("other")))
    QTimer.singleShot(60, lambda: still_open.append(len(open_boxes())))
    QTimer.singleShot(80, give_up)
    app.handle_event(requested("a"))
    assert still_open == [1]
    assert [r["decision"] for r in replies(app)] == ["deny"]  # closed by hand means no
    app.quit()


def test_the_older_of_two_dialogs_disappears_when_answered(
    qapp: Any, tmp_path: Path, fake_bridge_factory: Any
) -> None:
    factory, _created = fake_bridge_factory
    app = make_app(tmp_path, factory)
    app.start()
    left: list[list[str]] = []
    QTimer.singleShot(20, lambda: app.handle_event(requested("b")))  # opens on top of "a"
    QTimer.singleShot(60, lambda: app.handle_event(decided("a")))
    QTimer.singleShot(80, lambda: left.append([b.windowTitle() for b in open_boxes()]))
    QTimer.singleShot(100, give_up)
    app.handle_event(requested("a"))
    assert left == [["May Nox delete something?"]]
    assert [r["grant_id"] for r in replies(app)] == ["b"]
    app.quit()
