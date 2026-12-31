"""Every tool that can be asked about has a plain sentence in both languages of the dashboard."""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]
SENTENCES = ROOT / "ui" / "dashboard" / "src" / "permissionSentences.ts"
#: Tools whose name or risk is not a literal at the registration, and `file.read`, which asks for
#: a sensitive file.
COMPUTED = (
    "file.read",
    "browser.open",
    "browser.read",
    "browser.screenshot",
    "browser.click",
    "browser.type",
    "browser.submit",
    "package.install",
    "package.uninstall",
    "desktop.window_focus",
    "desktop.window_minimize",
    "desktop.window_restore",
    "desktop.window_close",
    "home.cover.stop",
    "obs.scene.delete",
    "obs.scene.rename",
    "obs.source.delete",
)


def _registered() -> Iterator[str]:
    for path in (ROOT / "src" / "nox").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Call) or getattr(node.func, "id", "") != "ToolSpec":
                continue
            given = {keyword.arg: keyword.value for keyword in node.keywords}
            name, risk = given.get("name"), given.get("risk")
            if isinstance(name, ast.Constant) and risk is not None:
                if ast.unparse(risk) != "Risk.READ":
                    yield str(name.value)
    for manifest in (ROOT / "plugins").glob("*/manifest.yaml"):
        for row in yaml.safe_load(manifest.read_text(encoding="utf-8")).get("permissions") or []:
            if row["risk"] != "read":
                yield str(row["tool"])


def _key(tool: str) -> str:
    return tool.replace(".", "_")


def test_the_scan_finds_the_tools() -> None:
    assert {"shell.run", "file.delete", "home.script", "memory.write"} <= set(_registered())


@pytest.mark.parametrize("language", ["de", "en"])
def test_every_tool_that_can_be_asked_about_has_a_sentence(language: str) -> None:
    text = SENTENCES.read_text(encoding="utf-8")
    block = text.split(f"const {language}: Record<string, string> = {{")[1].split("\n};")[0]
    keys = set(re.findall(r"^  (\w+):", block, re.MULTILINE))
    wanted = {_key(tool) for tool in (*_registered(), *COMPUTED)} | {"obs_request", "unknown"}
    assert sorted(wanted - keys) == []
