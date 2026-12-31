"""`app.open` and `web.open`: start an installed program, show a web page.

A program is named, never given: the only things `app.open` can start are the entries of the
Windows Start menu, without arguments, and the person is asked with the entry's own name.
Uninstallers, links and documents listed there are left out. Both go through Explorer or the
shell, so what is opened is not ended together with a call.
"""

from __future__ import annotations

import asyncio
import difflib
import json
import os
import re
import subprocess
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from pydantic import BaseModel, Field

from nox.core.logging import get_logger
from nox.security.model import Risk
from nox.tools.registry import ToolRegistry, ToolSpec
from nox.util.proc import creation_flags, end_process

log = get_logger(__name__)

__all__ = [
    "AppCatalogue",
    "StartApp",
    "register_open_tools",
    "web_address",
    "windows_start",
    "windows_start_apps",
]

#: How long one listing of the Start menu is used; a name it lacks lists again.
_CACHE_S = 300.0
_LIST_TIMEOUT_S = 20.0
_CLOSE_ENOUGH = 0.8
_MAX_CANDIDATES = 5
_MAX_URL = 2048
#: Not part of an address as written (RFC 3986 wants them percent-encoded), and a `"` would end
#: the quoted argument a browser is started with.
_NOT_IN_URL = frozenset("\\\"'<>`")

_NOT_WORD = re.compile(r"[^\w+#]+")
#: Start menu entries that remove or repair a program.
_REMOVES = re.compile(r"(?i)uninstall|deinstall|entfernen|\bremove\b")
_NOT_A_PROGRAM = (".txt", ".htm", ".html", ".chm", ".pdf", ".url", ".rtf", ".md")

_LIST_SCRIPT = (
    "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; "
    "Get-StartApps | Select-Object Name,AppID | ConvertTo-Json -Compress"
)


@dataclass(frozen=True, slots=True)
class StartApp:
    name: str
    app_id: str


ListApps = Callable[[], Awaitable[Sequence[StartApp]]]


def _fold(text: str) -> str:
    return " ".join(_NOT_WORD.sub(" ", text.casefold()).split())


def _is_program(app: StartApp) -> bool:
    target = app.app_id.casefold()
    return not (
        target.startswith(("http:", "https:"))
        or target.endswith(_NOT_A_PROGRAM)
        or _REMOVES.search(app.name)
        or _REMOVES.search(app.app_id)
    )


def _matching(query: str, apps: Sequence[StartApp]) -> list[StartApp]:
    """The programs `query` names: the one of exactly that name, else those holding all its
    words, else those spelled almost like it."""
    wanted = _fold(query)
    if not wanted:
        return []
    named: dict[str, StartApp] = {}
    for app in apps:
        named.setdefault(_fold(app.name), app)
    if wanted in named:
        return [named[wanted]]
    words = set(wanted.split())
    holding = [app for name, app in named.items() if words <= set(name.split())]
    if holding:
        return holding
    close = difflib.get_close_matches(wanted, list(named), n=1, cutoff=_CLOSE_ENOUGH)
    return [named[name] for name in close]


class AppCatalogue:
    """The installed programs, listed once for all callers and kept for a while."""

    def __init__(self, list_apps: ListApps, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._list = list_apps
        self._clock = clock
        self._lock = asyncio.Lock()
        self._apps: list[StartApp] = []
        self._listed_at: float | None = None
        self._listing = 0

    async def _refresh(self, seen: int) -> None:
        async with self._lock:
            if self._listing != seen:
                return  # somebody else listed while this call waited
            found = await asyncio.wait_for(self._list(), _LIST_TIMEOUT_S)
            self._apps = [app for app in found if _is_program(app)]
            self._listed_at = self._clock()
            self._listing += 1

    async def find(self, query: str) -> list[StartApp]:
        seen = self._listing
        stale = self._listed_at is None or self._clock() - self._listed_at >= _CACHE_S
        if stale:
            await self._refresh(seen)
        found = _matching(query, self._apps)
        if not found and not stale:
            await self._refresh(seen)
            found = _matching(query, self._apps)
        return found


async def windows_start_apps() -> list[StartApp]:
    """What the Start menu lists, Store apps included."""
    root = Path(os.environ.get("SYSTEMROOT", r"C:\Windows"))
    process = await asyncio.create_subprocess_exec(
        str(root / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"),
        "-NoProfile",
        "-NonInteractive",
        "-Command",
        _LIST_SCRIPT,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        creationflags=creation_flags(),
    )
    try:
        output, _ = await process.communicate()
    finally:
        await end_process(process)  # the time limit or a cancelled call
    found = json.loads(output.decode("utf-8-sig"))
    rows = found if isinstance(found, list) else [found]
    return [
        StartApp(str(row["Name"]), str(row["AppID"]))
        for row in rows
        if isinstance(row, dict) and row.get("Name") and row.get("AppID")
    ]


def windows_start(app_id: str) -> None:
    """Hand the entry to the running Explorer, which starts it outside Nox's process tree."""
    explorer = Path(os.environ.get("SYSTEMROOT", r"C:\Windows")) / "explorer.exe"
    subprocess.run(  # noqa: S603 - a list, no shell; Explorer's exit code says nothing
        [str(explorer), rf"shell:AppsFolder\{app_id}"], check=False, timeout=10
    )


def web_address(url: str) -> str | None:
    """`url` when it is a plain http(s) address a browser may be given, else None."""
    if len(url) > _MAX_URL or any(
        c in _NOT_IN_URL or c.isspace() or not c.isprintable() for c in url
    ):
        return None
    try:
        parts = urlsplit(url)
        if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
            return None
        if parts.username is not None or parts.password is not None:
            return None
        _ = parts.port  # raises for a port that is not a number
    except ValueError:
        return None
    return url


class AppInput(BaseModel):
    name: str = Field(min_length=1, max_length=200)


class PageInput(BaseModel):
    url: str = Field(min_length=1, max_length=_MAX_URL)


def _failure(code: str, detail: str, **extra: Any) -> dict[str, Any]:
    return {"ok": False, "error": code, "detail": detail, **extra}


def register_open_tools(
    registry: ToolRegistry,
    catalogue: AppCatalogue,
    *,
    start: Callable[[str], object],
    show: Callable[[str], object] | None,
) -> None:
    """Register `app.open`, and `web.open` when `show` is given."""

    async def find(query: str) -> list[StartApp] | None:
        try:
            return await catalogue.find(query)
        except (OSError, ValueError) as exc:  # a timeout is an `OSError`
            log.warning("apps.list_failed", error=type(exc).__name__)
            return None

    async def prepare(payload: dict[str, Any]) -> None:
        """Replace what was said by the entry's own name, which is what the person is shown."""
        found = await find(str(payload.get("name") or ""))
        if found is not None and len(found) == 1:
            payload["name"] = found[0].name

    async def open_app(payload: dict[str, Any]) -> dict[str, Any]:
        wanted = str(payload.get("name") or "")
        found = await find(wanted)
        if found is None:
            return _failure("app.list_failed", "the installed programs could not be listed")
        exact = [app for app in found if _fold(app.name) == _fold(wanted)]
        if not exact:
            names = sorted(app.name for app in found)[:_MAX_CANDIDATES]
            if names:
                return _failure("app.ambiguous", "say which one", candidates=names)
            return _failure("app.not_found", f"no installed program is called {wanted!r}")
        try:
            await asyncio.to_thread(start, exact[0].app_id)
        except (OSError, subprocess.SubprocessError) as exc:
            return _failure("app.start_failed", type(exc).__name__)
        log.info("apps.started")
        return {"ok": True, "name": exact[0].name}

    registry.register(
        ToolSpec(
            name="app.open",
            description="Start an installed program",
            input_model=AppInput,
            risk=Risk.MEDIUM,
            side_effects=True,
            local=True,
            handler=open_app,
            targets=lambda payload: str(payload.get("name") or ""),
            prepare=prepare,
            call_timeout_s=lambda _payload: 2 * _LIST_TIMEOUT_S + 15.0,
        )
    )
    if show is None:
        return

    async def open_page(payload: dict[str, Any]) -> dict[str, Any]:
        url = web_address(str(payload.get("url") or ""))
        if url is None:
            return _failure("web.address", "only a plain http or https address can be opened")
        try:
            await asyncio.to_thread(show, url)
        except OSError as exc:
            return _failure("web.open_failed", type(exc).__name__)
        return {"ok": True, "url": url}

    registry.register(
        ToolSpec(
            name="web.open",
            description="Open a page in the browser",
            input_model=PageInput,
            risk=Risk.MEDIUM,
            side_effects=True,
            local=False,
            network=True,
            handler=open_page,
            targets=lambda payload: str(payload.get("url") or ""),
        )
    )
