"""`file.search` and `file.open`: finding a file in the configured folders and showing it.
Nothing is opened here; the launcher is a stand-in. All file contents are made up."""

from __future__ import annotations

import asyncio
import os
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from nox.core.config.files import FilesConfig
from nox.files import search as search_module
from nox.files.roots import Protection
from nox.files.tools import register_file_tools
from nox.security.model import Risk
from nox.tools.registry import ToolRegistry, ToolSpec


def put(path: Path, text: str = "made up", *, day: str = "2026-05-10") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    stamp = datetime.fromisoformat(f"{day}T12:00:00").timestamp()
    os.utime(path, (stamp, stamp))
    return path


@pytest.fixture
def root(tmp_path: Path) -> Path:
    inside = tmp_path / "files"
    put(inside / "bills" / "Invoice_Garden.txt", "hedge trimming", day="2027-03-04")
    put(inside / "bills" / "invoice_roof.txt", "roof tiles", day="2026-11-20")
    put(inside / "notes" / "shopping.txt", "bread and hedge clippers", day="2027-03-09")
    put(inside / "notes" / "passwords.txt", "hedge", day="2027-03-09")
    put(inside / ".ssh" / "invoice_key.txt", "hedge")
    put(inside / "secretzone" / "invoice_hidden.txt", "hedge")
    put(tmp_path / "outside" / "invoice_outside.txt", "hedge")
    return inside


def specs(root: Path, opened: list[str] | None = None, *, show: bool = True) -> ToolRegistry:
    registry = ToolRegistry()
    zone = (root / "secretzone").as_posix()
    register_file_tools(
        registry,
        lambda: FilesConfig(roots=[str(root)]),
        lambda: Protection(zone_of=lambda path: "test" if path.startswith(zone) else None),
        show=(opened if opened is not None else []).append if show else None,
    )
    return registry


def spec(registry: ToolRegistry, name: str) -> ToolSpec:
    found = registry.get(name)
    assert found is not None
    return found


async def call(tool: ToolSpec, **arguments: Any) -> dict[str, Any]:
    payload = tool.input_model.model_validate(arguments).model_dump()
    if tool.prepare is not None:
        await tool.prepare(payload)
    if tool.scope is not None:
        tool.scope(payload)
    return await tool.handler(payload)


def names(answer: dict[str, Any]) -> list[str]:
    assert answer["ok"], answer
    return [Path(row["path"]).name for row in answer["files"]]


async def test_a_file_is_found_by_words_of_its_name_newest_first(root: Path) -> None:
    answer = await call(spec(specs(root), "file.search"), name="invoice")

    assert names(answer) == ["Invoice_Garden.txt", "invoice_roof.txt"]


async def test_a_pattern_and_a_time_span_narrow_the_search(root: Path) -> None:
    tool = spec(specs(root), "file.search")

    march = await call(tool, name="*.txt", since="2027-03-01", until="2027-03-04")

    assert names(march) == ["Invoice_Garden.txt"]


async def test_words_inside_a_file_are_found_but_not_in_one_that_looks_secret(root: Path) -> None:
    answer = await call(spec(specs(root), "file.search"), text="Hedge")

    assert names(answer) == ["shopping.txt", "Invoice_Garden.txt"]
    assert answer["sensitive_skipped"] == 1
    assert "clippers" not in str(answer)  # a path, never a line of the file


async def test_a_search_stays_inside_the_folders_and_out_of_protected_ones(root: Path) -> None:
    tool = spec(specs(root), "file.search")

    found = await call(tool, name="invoice")
    refused = await call(tool, name="invoice", folder=str(root.parent / "outside"))

    assert not {"invoice_key.txt", "invoice_hidden.txt", "invoice_outside.txt"} & set(names(found))
    assert not refused["ok"]


async def test_a_folder_narrows_the_search(root: Path) -> None:
    answer = await call(spec(specs(root), "file.search"), name="txt", folder=str(root / "bills"))

    assert len(names(answer)) == 2


async def test_every_configured_folder_is_put_to_the_profile_rules(root: Path) -> None:
    tool = spec(specs(root), "file.search")
    assert tool.scope is not None

    everywhere = tool.scope({"name": "x", "folder": ""})
    narrowed = tool.scope({"name": "x", "folder": str(root / "bills")})

    assert everywhere.action == "search" and everywhere.risk is Risk.READ
    assert everywhere.other_targets == (str(root.resolve()),)  # noqa: ASYNC240
    assert narrowed.target == str((root / "bills").resolve())
    assert tool.private_content


async def test_a_search_needs_something_to_look_for(root: Path) -> None:
    answer = await call(spec(specs(root), "file.search"))

    assert not answer["ok"]


async def test_a_wrong_date_is_told(root: Path) -> None:
    answer = await call(spec(specs(root), "file.search"), name="x", since="in spring")

    assert not answer["ok"] and "YYYY-MM-DD" in answer["error"]


async def test_a_search_that_runs_out_of_time_says_that_it_is_incomplete(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(search_module, "TIME_BUDGET_S", -1.0)

    answer = await call(spec(specs(root), "file.search"), name="invoice")

    assert answer["ok"] and answer["incomplete"]


async def test_a_cancelled_search_stops_reading(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started, release, seen = threading.Event(), threading.Event(), []
    real = search_module.holds_text

    def slow(*args: Any, **kwargs: Any) -> Any:
        seen.append(args[0])
        started.set()
        release.wait(5)
        return real(*args, **kwargs)

    monkeypatch.setattr(search_module, "holds_text", slow)
    run = asyncio.create_task(call(spec(specs(root), "file.search"), text="hedge"))
    assert await asyncio.to_thread(started.wait, 5)

    run.cancel()
    with pytest.raises(asyncio.CancelledError):
        await run
    release.set()
    await asyncio.sleep(0.3)

    assert len(seen) == 1


async def test_ten_thousand_files_are_searched_quickly(tmp_path: Path) -> None:
    root = tmp_path / "many"
    for folder in range(100):
        (root / f"d{folder}").mkdir(parents=True)
        for number in range(100):
            (root / f"d{folder}" / f"f{number}.dat").touch()
    (root / "d7" / "needle.txt").touch()

    started = time.perf_counter()
    answer = await call(spec(specs(root), "file.search"), name="needle")

    assert names(answer) == ["needle.txt"] and not answer["incomplete"]
    assert time.perf_counter() - started < 2.0


# ---- opening ----------------------------------------------------------------------------------


async def test_a_document_and_a_folder_are_opened(root: Path) -> None:
    opened: list[str] = []
    tool = spec(specs(root, opened), "file.open")

    first = await call(tool, path=str(root / "bills" / "Invoice_Garden.txt"))
    second = await call(tool, path=str(root / "bills"))

    assert first["ok"] and second["ok"]
    assert opened[0] == str((root / "bills" / "Invoice_Garden.txt").resolve())
    # With the separator Windows cannot take a folder for a program of the same name beside it.
    assert opened[1] == str((root / "bills").resolve()) + os.sep
    assert tool.risk is Risk.MEDIUM and tool.private_content


@pytest.mark.parametrize(
    "name",
    [
        "tool.exe",
        "run.bat",
        "run.cmd",
        "run.ps1",
        "link.lnk",
        "site.url",
        "page.html",
        "pic.svg",
        "macro.docm",
        "old.xls",
        "noending",
        "script.py",
        "list.m3u",
    ],
)
async def test_nothing_that_could_run_is_opened(root: Path, name: str) -> None:
    opened: list[str] = []
    target = put(root / "bin" / name)

    answer = await call(spec(specs(root, opened), "file.open"), path=str(target))

    assert not answer["ok"] and opened == []


@pytest.mark.parametrize("path", ["outside/invoice_outside.txt", "files/.ssh/invoice_key.txt"])
async def test_nothing_outside_the_boundary_is_opened(root: Path, path: str) -> None:
    opened: list[str] = []

    answer = await call(spec(specs(root, opened), "file.open"), path=str(root.parent / path))

    assert not answer["ok"] and opened == []


def test_without_a_way_to_show_there_is_no_open_tool(root: Path) -> None:
    registry = specs(root, show=False)

    assert registry.get("file.open") is None
    assert registry.get("file.search") is not None
