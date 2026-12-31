"""`app.open` and `web.open`: starting an installed program and showing a web page. No program is
started and no page opened here: the list of programs and both launchers are stand-ins."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from nox.apps.tools import AppCatalogue, StartApp, register_open_tools, web_address
from nox.security.model import Risk
from nox.tools.registry import ToolRegistry, ToolSpec

APPS = [
    StartApp("Spotify", "Spotify.exe_abc!Spotify"),
    StartApp("Visual Studio Code", "Microsoft.VisualStudioCode"),
    StartApp("Code Writer", "Example.CodeWriter!App"),
    StartApp("Word", "Microsoft.Office.WINWORD"),
    StartApp("Uninstall Example Game", "example.uninstall"),
    StartApp("Beispiel deinstallieren", "example.remove"),
    StartApp("Example Website", "https://example.com/start"),
    StartApp("Example Manual", r"C:\Program Files\Example\manual.chm"),
]


class World:
    def __init__(self, apps: list[StartApp] | None = None) -> None:
        self.apps = list(APPS if apps is None else apps)
        self.listed = 0
        self.started: list[str] = []
        self.pages: list[str] = []
        self.hold: asyncio.Event | None = None

    async def list_apps(self) -> list[StartApp]:
        self.listed += 1
        if self.hold is not None:
            await self.hold.wait()
        return list(self.apps)

    def registry(self) -> ToolRegistry:
        registry = ToolRegistry()
        register_open_tools(
            registry,
            AppCatalogue(self.list_apps),
            start=self.started.append,
            show=self.pages.append,
        )
        return registry


def spec(world: World, name: str) -> ToolSpec:
    found = world.registry().get(name)
    assert found is not None
    return found


async def call(tool: ToolSpec, **arguments: Any) -> tuple[dict[str, Any], str]:
    """As the executor does it: prepare, then the target the person is asked about, then run."""
    payload = tool.input_model.model_validate(arguments).model_dump()
    if tool.prepare is not None:
        await tool.prepare(payload)
    target = tool.targets(payload) if tool.targets is not None else ""
    return await tool.handler(payload), target


@pytest.mark.parametrize(
    ("said", "started"),
    [
        ("Spotify", "Spotify.exe_abc!Spotify"),
        ("spotify", "Spotify.exe_abc!Spotify"),
        ("Spotifiy", "Spotify.exe_abc!Spotify"),
        ("studio code", "Microsoft.VisualStudioCode"),
        ("word", "Microsoft.Office.WINWORD"),
    ],
)
async def test_an_installed_program_starts_by_its_name(said: str, started: str) -> None:
    world = World()

    answer, target = await call(spec(world, "app.open"), name=said)

    assert answer["ok"], answer
    assert world.started == [started]
    assert target == answer["name"]


async def test_the_question_names_the_program_that_will_start() -> None:
    world = World()

    _, target = await call(spec(world, "app.open"), name="studio code")

    assert target == "Visual Studio Code"


async def test_a_name_that_fits_several_programs_starts_none() -> None:
    world = World()

    answer, _ = await call(spec(world, "app.open"), name="code")

    assert not answer["ok"]
    assert answer["candidates"] == ["Code Writer", "Visual Studio Code"]
    assert world.started == []


@pytest.mark.parametrize(
    "said", ["Example Game", "Beispiel deinstallieren", "Example Website", "Example Manual", "xyz"]
)
async def test_uninstallers_links_and_documents_are_not_programs(said: str) -> None:
    world = World()

    answer, _ = await call(spec(world, "app.open"), name=said)

    assert not answer["ok"]
    assert world.started == []


async def test_the_handler_starts_only_the_exact_name() -> None:
    """Without `prepare` nobody has been shown what a near name would start."""
    world = World()

    answer = await spec(world, "app.open").handler({"name": "studio"})

    assert not answer["ok"]
    assert world.started == []


async def test_two_requests_at_once_list_the_programs_once() -> None:
    world = World()
    world.hold = asyncio.Event()
    tool = spec(world, "app.open")
    calls = [asyncio.create_task(call(tool, name=name)) for name in ("Spotify", "Word")]
    await asyncio.sleep(0.05)
    world.hold.set()

    await asyncio.wait_for(asyncio.gather(*calls), timeout=5)

    assert world.listed == 1
    assert len(world.started) == 2


async def test_a_program_installed_since_the_last_listing_is_found() -> None:
    world = World()
    tool = spec(world, "app.open")
    await call(tool, name="Spotify")
    world.apps.append(StartApp("Example Paint", "example.paint"))

    answer, _ = await call(tool, name="Example Paint")

    assert answer["ok"], answer
    assert world.listed == 2


async def test_a_listing_that_fails_is_told_and_nothing_starts() -> None:
    async def broken() -> list[StartApp]:
        raise OSError("no list today")

    registry = ToolRegistry()
    started: list[str] = []
    register_open_tools(registry, AppCatalogue(broken), start=started.append, show=started.append)
    tool = registry.get("app.open")
    assert tool is not None

    answer, _ = await call(tool, name="Spotify")

    assert not answer["ok"]
    assert answer["error"] == "app.list_failed"
    assert started == []


def test_starting_a_program_asks_and_stays_on_this_computer() -> None:
    tool = spec(World(), "app.open")

    assert tool.risk is Risk.MEDIUM
    assert tool.side_effects


async def test_a_web_page_opens_in_the_browser() -> None:
    world = World()
    tool = spec(world, "web.open")

    answer, target = await call(tool, url="https://example.com/a?b=1")

    assert answer["ok"]
    assert world.pages == ["https://example.com/a?b=1"]
    assert target == "https://example.com/a?b=1"
    assert tool.risk is Risk.MEDIUM
    assert tool.network is True


@pytest.mark.parametrize(
    "url",
    [
        "file:///C:/Windows/System32/calc.exe",
        "C:/Windows/System32/calc.exe",
        r"\\host\share\tool.exe",
        "javascript:alert(1)",
        "ms-settings:privacy",
        "https://user:secret@example.com/",
        "https://",
        "https://example.com/a b",
        "https://example.com/\r\nx",
        "https://exa\\mple.com/",
    ],
)
async def test_only_a_plain_web_address_is_opened(url: str) -> None:
    world = World()

    answer, _ = await call(spec(world, "web.open"), url=url)

    assert not answer["ok"]
    assert world.pages == []


@pytest.mark.parametrize(
    "url",
    [
        'https://example.com/a"--flag',
        "https://example.com/a'b",
        "https://example.com/?q=<x>",
        "https://example.com/`x`",
        "https://example.com/a b",
        "https://example.com/a\tb",
        "https://example.com/a\r\nb",
        "https://example.com/a\x00b",
        "https://example.com/a\u200bb",
    ],
)
def test_an_address_that_could_end_a_quoted_argument_is_refused(url: str) -> None:
    assert web_address(url) is None


def test_an_encoded_quote_stays_an_address() -> None:
    url = "https://example.com/a%22b?c=1&d=%20"
    assert web_address(url) == url
