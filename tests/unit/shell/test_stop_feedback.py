"""A stop that did not work is said in the person's language, with a way out."""

from __future__ import annotations

from concurrent.futures import Future
from pathlib import Path
from typing import Any

import pytest

from nox.shell.app import ShellApp
from nox.shell.ipc_bridge import BridgeUnavailableError
from nox.shell.supervisor_client import SupervisorUnavailableError

from .test_app import make_runtime


def _offline(*_a: Any) -> Any:
    raise BridgeUnavailableError("no client")


def _down(host: str, port: int, token: str) -> dict[str, Any]:
    raise SupervisorUnavailableError("down")


def _refused(host: str, port: int, token: str) -> dict[str, Any]:
    return {"name": "error", "payload": {"ok": False}}


def _accepted(host: str, port: int, token: str) -> dict[str, Any]:
    return {"name": "sup.ack", "payload": {"ok": True, "accepted": True}}


def _app(tmp_path: Path, language: str, factory: Any, **kw: Any) -> tuple[ShellApp, list[str]]:
    app = ShellApp(
        runtime_dir=tmp_path,
        config={"identity": {"ui_language": language}},
        bridge_factory=factory,
        enable_hotkeys=False,
        create_pet_window=False,
        open_url=lambda _url: None,
        **kw,
    )
    said: list[str] = []
    app.tray.notify = lambda _title, text, critical=False: said.append(text)  # type: ignore[method-assign]
    app.start()
    return app, said


@pytest.mark.parametrize(
    ("language", "headline", "way_out"),
    [("de", "Stopp fehlgeschlagen", "Rechner neu"), ("en", "Stop failed", "restart")],
)
@pytest.mark.parametrize(
    ("supervisor", "with_token"), [(_down, True), (_refused, True), (_down, False)]
)
def test_a_failed_stop_is_said_in_the_language_of_the_person(
    qapp: Any,
    tmp_path: Path,
    language: str,
    headline: str,
    way_out: str,
    supervisor: Any,
    with_token: bool,
) -> None:
    app, said = _app(
        make_runtime(tmp_path, with_sup=with_token), language, _offline, supervisor_kill=supervisor
    )

    assert app.kill_switch("tray") == "failed"

    box = app.stop_failure_box
    assert box is not None and box.isVisible()
    for text in (said[-1], box.text()):
        assert text.startswith(headline) and way_out in text
    app.quit()
    assert not box.isVisible()


def test_a_second_failure_reuses_the_dialog(qapp: Any, tmp_path: Path) -> None:
    app, _ = _app(make_runtime(tmp_path), "de", _offline, supervisor_kill=_down)
    app.kill_switch("tray")
    first = app.stop_failure_box
    app.kill_switch("hotkey")
    assert app.stop_failure_box is first
    app.quit()


def test_a_stop_by_the_supervisor_is_confirmed_and_closes_the_failure(
    qapp: Any, tmp_path: Path
) -> None:
    answers = [_down, _accepted]
    app, said = _app(
        make_runtime(tmp_path), "de", _offline, supervisor_kill=lambda *a: answers.pop(0)(*a)
    )
    assert app.kill_switch("tray") == "failed"
    assert app.kill_switch("tray") == "supervisor"
    assert said[-1].startswith("Gestoppt")
    assert app.stop_failure_box is not None and not app.stop_failure_box.isVisible()
    app.quit()


class _Answers:
    """A bridge whose `security.kill` comes back with `reply`."""

    def __init__(self, factory: Any, reply: dict[str, Any]) -> None:
        self.factory, self.reply = factory, reply

    def __call__(self, *a: Any) -> Any:
        bridge = self.factory(*a)
        call = bridge.call

        def answering(name: str, payload: dict[str, Any]) -> Future[Any]:
            if name != "security.kill":
                return call(name, payload)
            future: Future[Any] = Future()
            future.set_result(self.reply)
            return future

        bridge.call = answering
        return bridge


@pytest.mark.parametrize(
    "report",
    [
        {"hooks": {"plugins.stop": "timeout"}, "partial_failure": ""},
        {"hooks": {"voice.stop": "ok"}, "partial_failure": "OSError: not written down"},
    ],
)
@pytest.mark.parametrize(
    ("language", "headline"), [("de", "Stopp unvollständig"), ("en", "Stop incomplete")]
)
def test_an_incomplete_stop_is_said(
    qapp: Any,
    tmp_path: Path,
    fake_bridge_factory: Any,
    report: dict[str, Any],
    language: str,
    headline: str,
) -> None:
    factory, _ = fake_bridge_factory
    bridge = _Answers(factory, {"ok": True, "report": report})
    app, said = _app(make_runtime(tmp_path), language, bridge)
    qapp.processEvents()

    assert app.kill_switch("tray") == "core"
    qapp.processEvents()

    assert said[-1].startswith(headline)
    assert app.stop_failure_box is not None and app.stop_failure_box.text() == said[-1]
    app.quit()


def test_a_complete_stop_shows_no_failure(
    qapp: Any, tmp_path: Path, fake_bridge_factory: Any
) -> None:
    factory, _ = fake_bridge_factory
    report = {"hooks": {"voice.stop": "ok"}, "partial_failure": ""}
    app, _said = _app(
        make_runtime(tmp_path), "de", _Answers(factory, {"ok": True, "report": report})
    )
    qapp.processEvents()
    app.kill_switch("tray")
    qapp.processEvents()
    assert app.stop_failure_box is None
    app.quit()


def test_a_stop_the_core_did_not_take_is_said_in_english(
    qapp: Any, tmp_path: Path, fake_bridge_factory: Any
) -> None:
    factory, created = fake_bridge_factory
    app, said = _app(make_runtime(tmp_path), "en", factory, supervisor_kill=_accepted)
    qapp.processEvents()
    created[0].fail_calls = True
    app.kill_switch("tray")
    qapp.processEvents()
    assert said[0] == "Stop not sent: ConnectionError"
    assert said[-1].startswith("Stopped")
    app.quit()
