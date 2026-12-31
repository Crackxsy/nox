"""The process is DPI aware from its start. Only fakes: nothing here touches the real process."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from nox import entrypoints
from nox.desktop.dpi import set_dpi_aware
from nox.node.device.cli import serve


def test_per_monitor_awareness_is_asked_for() -> None:
    asked: list[Any] = []
    windll = SimpleNamespace(shcore=SimpleNamespace(SetProcessDpiAwareness=asked.append))
    assert set_dpi_aware(windll) is True and asked == [2]


def test_an_older_windows_gets_the_older_call() -> None:
    asked: list[str] = []
    windll = SimpleNamespace(
        user32=SimpleNamespace(SetProcessDPIAware=lambda: asked.append("aware"))
    )
    assert set_dpi_aware(windll) is True and asked == ["aware"]


def test_tests_never_change_the_real_process() -> None:
    assert set_dpi_aware() is False


class Started(Exception):  # noqa: N818 - a signal for this test
    pass


@pytest.mark.parametrize("start", ["core", "dev"])
async def test_the_core_asks_before_it_builds_anything(
    start: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    order: list[str] = []

    def core(*_args: Any, **_kwargs: Any) -> Any:
        order.append("core")
        raise Started

    monkeypatch.setattr(entrypoints, "set_dpi_aware", lambda: order.append("dpi"))
    monkeypatch.setattr(entrypoints, "protect_on_nox_os", lambda: None)
    monkeypatch.setattr(entrypoints, "build_config", lambda *_a: SimpleNamespace())
    monkeypatch.setattr(entrypoints, "NoxCore", core)
    run = entrypoints.run_core() if start == "core" else entrypoints.run_dev(shell=False)
    with pytest.raises(Started):
        await run
    assert order == ["dpi", "core"]


def test_the_node_asks_before_it_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    def asked() -> None:
        raise Started

    monkeypatch.setattr(serve, "set_dpi_aware", asked)
    with pytest.raises(Started):
        serve.run(None)  # type: ignore[arg-type]
