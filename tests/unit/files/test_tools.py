"""The `file.*` specs: what the permission check sees, and when a call asks first."""

from __future__ import annotations

import contextvars
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from nox.core.config.files import FilesConfig
from nox.files.install import install
from nox.files.tools import register_file_tools
from nox.security.model import Risk
from nox.security.privacy import PrivacyService
from nox.tools.registry import ToolRegistry, ToolSpec


@pytest.fixture
def root(tmp_path: Path) -> Path:
    inside = tmp_path / "files"
    (inside / "eins").mkdir(parents=True)
    (inside / "zwei").mkdir()
    (inside / "eins" / "a.txt").write_text("harmlos", encoding="utf-8")
    (inside / "zwei" / "a.txt").write_text("anderes", encoding="utf-8")
    return inside


def specs(root: Path) -> ToolRegistry:
    registry = ToolRegistry()
    register_file_tools(registry, lambda: FilesConfig(roots=[str(root)]))
    return registry


def spec(registry: ToolRegistry, name: str) -> ToolSpec:
    found = registry.get(name)
    assert found is not None
    return found


def payload(**values: Any) -> dict[str, Any]:
    return dict(values)


@pytest.mark.parametrize("name", ["file.list", "file.read", "file.write", "file.delete"])
def test_the_target_is_the_resolved_path(root: Path, name: str) -> None:
    tool = spec(specs(root), name)
    assert tool.targets is not None

    raw = str(root / "eins" / ".." / "zwei" / "a.txt")

    assert tool.targets(payload(path=raw)) == str(root / "zwei" / "a.txt")


async def test_the_shown_arguments_are_resolved(root: Path) -> None:
    tool = spec(specs(root), "file.move")
    assert tool.prepare is not None
    call = payload(path=str(root / "zwei" / ".." / "eins" / "a.txt"), to=str(root / "zwei" / "b"))

    await tool.prepare(call)

    assert call["path"] == str(root / "eins" / "a.txt")


async def test_a_path_that_leads_elsewhere_after_the_check_is_refused(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tool = spec(specs(root), "file.read")
    assert tool.targets is not None
    raw = "${NOX_TEST_FOLDER}/a.txt"
    monkeypatch.setenv("NOX_TEST_FOLDER", str(root / "eins"))
    tool.targets(payload(path=raw))
    monkeypatch.setenv("NOX_TEST_FOLDER", str(root / "zwei"))

    answer = await tool.handler(payload(path=raw))

    assert answer["ok"] is False and "changed" in answer["error"]


def test_a_move_into_a_folder_is_checked_under_the_name_it_gets(root: Path) -> None:
    tool = spec(specs(root), "file.move")
    assert tool.scope is not None
    (root / "eins" / "sub").mkdir()
    call = payload(path=str(root / "eins" / "sub" / ".."), to=str(root / "zwei"))

    assert tool.scope(call).other_targets == (str(root / "zwei" / "eins"),)


async def test_a_move_whose_destination_changed_after_the_check_is_refused(root: Path) -> None:
    tool = spec(specs(root), "file.move")
    assert tool.scope is not None
    call = payload(path=str(root / "eins" / "a.txt"), to=str(root / "zwei" / "neu"))
    tool.scope(call)
    (root / "zwei" / "neu").mkdir()

    answer = await tool.handler(dict(call))

    assert answer["ok"] is False and "changed" in answer["error"]
    assert (root / "eins" / "a.txt").exists()


async def test_a_move_without_a_checked_destination_is_refused(root: Path) -> None:
    tool = spec(specs(root), "file.move")
    call = payload(path=str(root / "eins" / "a.txt"), to=str(root / "zwei" / "neu"))

    answer = await tool.handler(call)

    assert answer["ok"] is False and "checked" in answer["error"]
    assert (root / "eins" / "a.txt").exists()


async def test_the_checked_destination_belongs_to_one_call(root: Path) -> None:
    tool = spec(specs(root), "file.move")
    assert tool.scope is not None
    call = payload(path=str(root / "eins" / "a.txt"), to=str(root / "zwei" / "neu"))
    contextvars.copy_context().run(tool.scope, dict(call))  # another call's check

    answer = await tool.handler(call)

    assert answer["ok"] is False and (root / "eins" / "a.txt").exists()


@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("passwoerter.txt", "Rechner: blau"),
        ("zugangsdaten.md", "Rechner: blau"),
        ("notiz.txt", "password = hunter2hunter2"),
        ("notiz.txt", "-----BEGIN OPENSSH PRIVATE KEY-----"),
        ("notiz.txt", "DE00 1234 5678 9012 3456 78"),
        ("notiz.txt", "ghp_" + "a1B2" * 9),
        ("lohnzettel.txt", "Betrag"),
    ],
)
async def test_reading_something_sensitive_asks_first(root: Path, name: str, text: str) -> None:
    (root / name).write_text(text, encoding="utf-8")
    tool = spec(specs(root), "file.read")
    assert tool.prepare is not None and tool.scope is not None
    call = payload(path=str(root / name))

    await tool.prepare(call)
    scope = tool.scope(call)

    assert (scope.action, scope.risk, scope.rememberable) == ("read", Risk.HIGH, False)


def test_reading_ordinary_text_does_not_ask(root: Path) -> None:
    tool = spec(specs(root), "file.read")
    assert tool.scope is not None

    assert tool.scope(payload(path=str(root / "eins" / "a.txt"))).risk is Risk.READ


async def test_a_file_that_turned_sensitive_after_the_check_is_not_returned(root: Path) -> None:
    tool = spec(specs(root), "file.read")
    assert tool.scope is not None
    call = payload(path=str(root / "eins" / "a.txt"))
    tool.scope(call)
    (root / "eins" / "a.txt").write_text("password = hunter2hunter2", encoding="utf-8")

    answer = await tool.handler(call)

    assert answer["ok"] is False and "hunter2" not in str(answer)


@pytest.mark.parametrize(("overwrite", "risk"), [(False, Risk.MEDIUM), (True, Risk.HIGH)])
def test_replacing_by_a_move_is_high_risk(root: Path, overwrite: bool, risk: Risk) -> None:
    tool = spec(specs(root), "file.move")
    assert tool.scope is not None

    scope = tool.scope(payload(path="a", to="b", overwrite=overwrite))

    assert (scope.action, scope.risk) == ("move", risk)


async def test_the_configured_privacy_zones_reach_the_file_tools(root: Path) -> None:
    registry = ToolRegistry()
    privacy = PrivacyService(zones=[{"id": "tagebuch", "paths": ["*/eins/*"]}])
    config = SimpleNamespace(
        files=FilesConfig(roots=[str(root)]),
        paths=SimpleNamespace(data_dir=root / "zwei", vault_dir=root / "zwei" / "vault"),
    )
    (root / "zwei" / "vault").mkdir()
    (root / "zwei" / "vault" / "n.txt").write_text("offen", encoding="utf-8")
    core: Any = SimpleNamespace(
        config=config, tool_registry=registry, security=SimpleNamespace(privacy=privacy)
    )
    install(core)
    read = spec(registry, "file.read")

    zoned = await read.handler(payload(path=str(root / "eins" / "a.txt")))
    data = await read.handler(payload(path=str(root / "zwei" / "a.txt")))
    vault = await read.handler(payload(path=str(root / "zwei" / "vault" / "n.txt")))

    assert zoned["ok"] is False and "tagebuch" in zoned["error"]
    assert data["ok"] is False
    assert vault["ok"] is True
