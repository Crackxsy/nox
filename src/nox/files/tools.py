"""The `file.*` tools, and the risk level each one carries.

Risk is not a label here, it is what the permission engine decides on, so the levels are the design:

* `file.list` and `file.read` are READ. Nothing changes; the boundary already decided which folders
  exist at all, so looking inside them needs no dialog.
* `file.write`, `file.append` and `file.move` are MEDIUM, which the engine turns into a confirmation
  in any profile that has not explicitly allowed them. Reversible in principle, invisible in
  practice: nobody notices a changed file until they open it.
* A move that may replace a file (`overwrite`) is HIGH, and so is reading a file that looks
  sensitive: both ask every time.
* `file.delete` is HIGH, and it deletes to the Recycle Bin or not at all.
* `file.search` is READ and answers with paths only (`nox.files.search`).
* `file.open` is MEDIUM: it shows a folder, or a file of a type that only shows or plays.

Every tool reports its resolved path as the permission `target`, which is what lets a profile rule
narrow by folder - "writing is fine under Downloads, ask me anywhere else" is then a rule, not a
code change. The rule and the dialog see where a path really leads, and the handler refuses a call
whose path leads somewhere else by the time it runs.
"""

from __future__ import annotations

import asyncio
import os
import threading
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from datetime import date
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from nox.core.config.files import FilesConfig
from nox.core.logging import get_logger
from nox.files import ops
from nox.files import search as finder
from nox.files.documents import DocumentError, document_text, is_document
from nox.files.roots import (
    OutsideRootsError,
    Protection,
    default_protection,
    holds_env_file,
    resolve_inside,
    resolved_roots,
)
from nox.files.sensitive import looks_sensitive
from nox.security.model import Risk
from nox.tools.registry import CallScope, ToolRegistry, ToolSpec

log = get_logger(__name__)

__all__ = ["register_file_tools"]

Settings = Callable[[], FilesConfig]
Protect = Callable[[], Protection]
Show = Callable[[str], object]

#: What `file.open` hands to the default program: types that show or play. An allowlist, so that
#: a program, script, shortcut, page or macro document is never started.
OPENABLE_SUFFIXES = frozenset(
    ".txt .md .log .csv .pdf .png .jpg .jpeg .gif .webp .bmp .tif .tiff .mp3 .wav .flac .ogg "
    ".m4a .mp4 .mkv .avi .mov .webm .docx .xlsx .pptx .odt .ods .odp .epub".split()
)

#: How many calls between permission check and handler are remembered.
MAX_PENDING = 256
#: The longest `prepare` of a read looks into the file before it asks without knowing.
SCAN_TIMEOUT_S = 10.0

PATH_FIELD = Field(min_length=1, max_length=400)


class PathInput(BaseModel):
    path: str = PATH_FIELD


class WriteInput(BaseModel):
    path: str = PATH_FIELD
    text: str = Field(max_length=1_000_000)
    #: Both default to false so the safe thing is what happens when the model says nothing.
    append: bool = False
    overwrite: bool = False


class MoveInput(BaseModel):
    path: str = PATH_FIELD
    to: str = PATH_FIELD
    overwrite: bool = False
    #: Create a missing destination folder (inside the same root). Off unless asked for.
    create_folders: bool = False


class SearchInput(BaseModel):
    #: Words of the file name, or a pattern such as `*.pdf`.
    name: str = Field(default="", max_length=200)
    #: Words inside the file.
    text: str = Field(default="", max_length=200)
    #: Changed between these days, YYYY-MM-DD.
    since: str = Field(default="", max_length=10)
    until: str = Field(default="", max_length=10)
    folder: str = Field(default="", max_length=400)


class RootsInput(BaseModel):
    """`file.roots` takes no arguments."""


def _refusal(exc: OutsideRootsError) -> dict[str, Any]:
    """A boundary refusal, as an answer the model can pass on to the user."""
    log.info("files.refused", reason=str(exc))
    return {"ok": False, "error": str(exc)}


Handler = Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]


class _Checked:
    """What the permission check saw, held until the handler runs.

    Keyed by the path as the handler receives it: a routed call hands the handler a copy of the
    arguments, so nothing written into the checked arguments is certain to arrive.
    """

    def __init__(self, settings: Settings, protect: Protect) -> None:
        self.settings = settings
        self.protect = protect
        self._leads: dict[str, str] = {}
        # Per call, not per path: (where it leads, whether it looks sensitive) from `prepare`
        # for `scope`, and from `scope` - what the user is asked about - for the handler.
        self._scanned: ContextVar[tuple[str, bool] | None] = ContextVar("scanned", default=None)
        # A list so that using it up is seen even by a handler that runs in a task of its own.
        self._asked: ContextVar[list[tuple[str, bool]] | None] = ContextVar("asked", default=None)
        #: Per call, from `scope` for the handler: (path, to) of a move and the file or folder it
        #: was checked to end up as.
        self._ends: ContextVar[list[tuple[tuple[str, str], str]] | None] = ContextVar(
            "ends", default=None
        )

    def resolve(self, raw: str) -> str | None:
        """Where `raw` leads, or None when the boundary refuses it (the handler then says why)."""
        try:
            path = resolve_inside(raw, self.settings().roots, protect=self.protect())
        except OutsideRootsError:
            return None
        return str(path)

    def target(self, payload: dict[str, Any], key: str = "path") -> str:
        raw = str(payload.get(key) or "")
        resolved = self.resolve(raw)
        if resolved is None:
            return raw
        self._remember(self._leads, raw, resolved)
        return resolved

    def unchanged(self, payload: dict[str, Any], *keys: str) -> None:
        for key in keys:
            raw = str(payload.get(key) or "")
            seen = self._leads.get(raw)
            if seen is not None and self.resolve(raw) != seen:
                raise OutsideRootsError(
                    f"{raw} changed since it was checked and now leads somewhere else"
                )

    def scan(self, resolved: str) -> bool:
        """Whether the file at `resolved` looks sensitive in what a read would return."""
        path = Path(resolved)
        limit = self.settings().max_read_bytes
        try:
            if is_document(path):
                # The package is compressed: what counts is the text a read would return.
                head = document_text(path, limit)[0].encode("utf-8", errors="replace")
            else:
                with path.open("rb") as handle:
                    head = handle.read(limit)
        except (OSError, DocumentError):
            head = b""
        return looks_sensitive(path, head)

    def note_scanned(self, resolved: str, sensitive: bool) -> None:
        self._scanned.set((resolved, sensitive))

    def ask(self, resolved: str) -> bool:
        """Whether this call reads a sensitive file, remembered for this call's handler."""
        noted = self._scanned.get()
        self._scanned.set(None)
        sensitive = noted[1] if noted and noted[0] == resolved else self.scan(resolved)
        self._asked.set([(resolved, sensitive)])
        return sensitive

    def confirmed_sensitive(self, raw: str) -> bool:
        """Whether this very call was asked about as a sensitive read; False when in doubt."""
        asked = self._asked.get()
        if not asked:
            return False
        return asked.pop() == (self.resolve(raw), True)

    def destination(self, payload: dict[str, Any]) -> str:
        """Where a move puts its source: a folder as `to` takes it under its own name."""
        to = self.target(payload, "to")
        raw = str(payload.get("path") or "")
        folder = Path(to)
        # Named after where the source leads, as `ops.move` composes it.
        end = str(folder / Path(self.resolve(raw) or raw).name) if folder.is_dir() else to
        self._ends.set([((raw, str(payload.get("to") or "")), end)])
        return end

    def checked_end(self, payload: dict[str, Any]) -> str | None:
        """The destination this very call was checked with, once; None when it was not checked."""
        ends = self._ends.get()
        if not ends:
            return None
        key, end = ends.pop()
        asked = (str(payload.get("path") or ""), str(payload.get("to") or ""))
        return end if key == asked else None

    @staticmethod
    def _remember(store: dict[Any, Any], key: Any, value: Any) -> None:
        store.pop(key, None)
        store[key] = value
        while len(store) > MAX_PENDING:
            del store[next(iter(store))]


def _guarded(handler: Handler, checked: _Checked, *paths: str) -> Handler:
    """Refuse a call whose path moved since the check, and turn the one exception the boundary
    raises into the answer shape every tool returns."""

    async def run(payload: dict[str, Any]) -> dict[str, Any]:
        try:
            checked.unchanged(payload, *paths)
            return await handler(payload)
        except OutsideRootsError as exc:
            return _refusal(exc)

    return run


def _canonical(checked: _Checked, *keys: str) -> Callable[[dict[str, Any]], Awaitable[None]]:
    """`prepare`: replace each path by where it leads, so the dialog shows what will run."""

    async def prepare(payload: dict[str, Any]) -> None:
        for key in keys:
            resolved = await asyncio.to_thread(checked.resolve, str(payload.get(key) or ""))
            if resolved is not None:
                payload[key] = resolved

    return prepare


def _build_roots(settings: Settings) -> ToolSpec:
    async def handler(_payload: dict[str, Any]) -> dict[str, Any]:
        config = settings()
        present = [str(root) for root in resolved_roots(config.roots)]
        missing = [entry for entry in config.roots if str(entry) not in present]
        return {
            "ok": True,
            "folders": present,
            # A configured root that is not there (an unplugged drive) is not the same as one that
            # was never configured, and the difference is the user's to act on.
            "configured_but_missing": missing,
        }

    return ToolSpec(
        name="file.roots",
        description=(
            "The folders you may look at and change. Everything else is refused. Ask this before "
            "guessing a path."
        ),
        input_model=RootsInput,
        risk=Risk.READ,
        side_effects=False,
        local=True,
        handler=handler,
    )


def _build_list(checked: _Checked) -> ToolSpec:
    settings = checked.settings

    async def handler(payload: dict[str, Any]) -> dict[str, Any]:
        config = settings()
        return await ops.list_dir(
            str(payload["path"]),
            config.roots,
            limit=config.max_list_entries,
            protect=checked.protect(),
        )

    return ToolSpec(
        name="file.list",
        description="What is in one folder: names, sizes and when each was last changed.",
        input_model=PathInput,
        risk=Risk.READ,
        side_effects=False,
        local=True,
        private_content=True,
        handler=_guarded(handler, checked, "path"),
        targets=checked.target,
        prepare=_canonical(checked, "path"),
    )


def _build_read(checked: _Checked) -> ToolSpec:
    async def handler(payload: dict[str, Any]) -> dict[str, Any]:
        config = checked.settings()
        raw = str(payload["path"])
        return await ops.read_text(
            raw,
            config.roots,
            max_bytes=config.max_read_bytes,
            protect=checked.protect(),
            sensitive_allowed=checked.confirmed_sensitive(raw),
        )

    canonical = _canonical(checked, "path")

    async def prepare(payload: dict[str, Any]) -> None:
        await canonical(payload)
        resolved = checked.resolve(str(payload.get("path") or ""))
        if resolved is not None:
            # Read off the event loop here; `scope` cannot await. (`to_thread` works on a copy
            # of the context, so the note is set here.)
            try:
                sensitive = await asyncio.wait_for(
                    asyncio.to_thread(checked.scan, resolved), SCAN_TIMEOUT_S
                )
            except TimeoutError:
                sensitive = True  # not looked into: in doubt the person is asked
            checked.note_scanned(resolved, sensitive)

    def scope(payload: dict[str, Any]) -> CallScope:
        target = checked.target(payload)
        resolved = checked.resolve(str(payload.get("path") or ""))
        # A routed call skips `prepare`; the file is then scanned here.
        sensitive = resolved is not None and checked.ask(resolved)
        return CallScope(
            action="read",
            risk=Risk.HIGH if sensitive else Risk.READ,
            target=target,
            rememberable=not sensitive,
        )

    return ToolSpec(
        name="file.read",
        description="The text of one file. Text and office documents only, capped in size.",
        input_model=PathInput,
        risk=Risk.READ,
        side_effects=False,
        local=True,
        private_content=True,
        handler=_guarded(handler, checked, "path"),
        targets=checked.target,
        prepare=prepare,
        scope=scope,
    )


def _build_write(checked: _Checked) -> ToolSpec:
    settings = checked.settings

    async def handler(payload: dict[str, Any]) -> dict[str, Any]:
        config = settings()
        return await ops.write_text(
            str(payload["path"]),
            str(payload["text"]),
            config.roots,
            max_bytes=config.max_write_bytes,
            append=bool(payload.get("append", False)),
            overwrite=bool(payload.get("overwrite", False)),
            protect=checked.protect(),
        )

    return ToolSpec(
        name="file.write",
        description=(
            "Write text to a file. Refuses to replace an existing file unless you pass "
            "overwrite, and never creates missing folders."
        ),
        input_model=WriteInput,
        risk=Risk.MEDIUM,
        side_effects=True,
        local=True,
        handler=_guarded(handler, checked, "path"),
        targets=checked.target,
        prepare=_canonical(checked, "path"),
    )


def _build_move(checked: _Checked) -> ToolSpec:
    settings = checked.settings

    async def handler(payload: dict[str, Any]) -> dict[str, Any]:
        config = settings()
        end = checked.checked_end(payload)
        if end is None:
            return {"ok": False, "error": "the destination was not checked; nothing was moved"}
        return await ops.move(
            str(payload["path"]),
            str(payload["to"]),
            config.roots,
            overwrite=bool(payload.get("overwrite", False)),
            create_folders=bool(payload.get("create_folders", False)),
            protect=checked.protect(),
            checked_target=end,
        )

    def scope(payload: dict[str, Any]) -> CallScope:
        source = checked.target(payload)
        # A folder with an environment file in it may move, but never without asking.
        asks = bool(payload.get("overwrite")) or holds_env_file(Path(source))
        return CallScope(
            action="move",
            risk=Risk.HIGH if asks else Risk.MEDIUM,
            target=source,
            other_targets=(checked.destination(payload),),
            # A remembered answer is bound to the source alone; the destination is new each time.
            rememberable=False,
        )

    return ToolSpec(
        name="file.move",
        description=(
            "Move or rename a file. Both ends have to be in a folder you configured; pass "
            "create_folders to create a missing destination folder, e.g. when sorting files."
        ),
        input_model=MoveInput,
        risk=Risk.MEDIUM,
        side_effects=True,
        local=True,
        handler=_guarded(handler, checked, "path", "to"),
        targets=checked.target,
        prepare=_canonical(checked, "path", "to"),
        scope=scope,
    )


def _build_delete(checked: _Checked) -> ToolSpec:
    async def handler(payload: dict[str, Any]) -> dict[str, Any]:
        return await ops.delete(
            str(payload["path"]), checked.settings().roots, protect=checked.protect()
        )

    return ToolSpec(
        name="file.delete",
        description=(
            "Move a file to the Recycle Bin, where it can be got back. There is no delete that "
            "cannot be undone."
        ),
        input_model=PathInput,
        risk=Risk.HIGH,
        side_effects=True,
        local=True,
        handler=_guarded(handler, checked, "path"),
        targets=checked.target,
        prepare=_canonical(checked, "path"),
    )


def _build_search(checked: _Checked) -> ToolSpec:
    async def handler(payload: dict[str, Any]) -> dict[str, Any]:
        config = checked.settings()
        name, text = (str(payload.get(key) or "").strip() for key in ("name", "text"))
        try:
            days = [
                date.fromisoformat(value) if (value := str(payload.get(key) or "")) else None
                for key in ("since", "until")
            ]
        except ValueError:
            return {"ok": False, "error": "since and until are days written YYYY-MM-DD"}
        if not (name or text or any(days)):
            return {"ok": False, "error": "say a name, words inside the file, or a time span"}
        protection = checked.protect()
        folder = str(payload.get("folder") or "")
        if folder:
            start = resolve_inside(folder, config.roots, must_exist=True, protect=protection)
            folders = [start]
        else:
            folders = resolved_roots(config.roots)
            if not folders:
                return {"ok": False, "error": "no folder is configured for file access"}
        cancelled = threading.Event()
        try:
            return await asyncio.to_thread(
                finder.search,
                folders,
                finder.Query(name, text, *days),
                protection=protection,
                max_read_bytes=config.max_read_bytes,
                cancelled=cancelled,
            )
        finally:
            cancelled.set()  # a cancelled call: the thread cannot be, so it is told

    def scope(payload: dict[str, Any]) -> CallScope:
        if payload.get("folder"):
            return CallScope(
                action="search", risk=Risk.READ, target=checked.target(payload, "folder")
            )
        roots = tuple(str(root) for root in resolved_roots(checked.settings().roots))
        return CallScope(action="search", risk=Risk.READ, other_targets=roots)

    async def prepare(payload: dict[str, Any]) -> None:
        if payload.get("folder"):
            await _canonical(checked, "folder")(payload)

    return ToolSpec(
        name="file.search",
        description="Find files",
        input_model=SearchInput,
        risk=Risk.READ,
        side_effects=False,
        local=True,
        private_content=True,
        handler=_guarded(handler, checked, "folder"),
        prepare=prepare,
        scope=scope,
    )


def _build_open(checked: _Checked, show: Show) -> ToolSpec:
    async def handler(payload: dict[str, Any]) -> dict[str, Any]:
        path = resolve_inside(
            str(payload["path"]),
            checked.settings().roots,
            must_exist=True,
            protect=checked.protect(),
        )
        if path.is_dir():
            # With the separator, so that Windows cannot take it for a program beside it.
            target = str(path) + os.sep
        elif path.suffix.lower() in OPENABLE_SUFFIXES:
            target = str(path)
        else:
            return {"ok": False, "error": f"{path.name} is not a type Nox opens"}
        try:
            await asyncio.to_thread(show, target)
        except OSError as exc:
            return {"ok": False, "error": f"cannot open {path}: {exc.strerror or exc}"}
        return {"ok": True, "path": str(path)}

    return ToolSpec(
        name="file.open",
        description="Open a file or folder",
        input_model=PathInput,
        risk=Risk.MEDIUM,
        side_effects=True,
        local=True,
        private_content=True,  # it puts the content on the screen
        handler=_guarded(handler, checked, "path"),
        targets=checked.target,
        prepare=_canonical(checked, "path"),
    )


def register_file_tools(
    registry: ToolRegistry,
    settings: Settings,
    protect: Protect = default_protection,
    *,
    show: Show | None = None,
) -> None:
    """Register the `file.*` tools. `file.delete` only when the Recycle Bin is the way out,
    `file.open` only with a way to show a file."""
    checked = _Checked(settings, protect)
    specs = [
        _build_roots(settings),
        _build_list(checked),
        _build_read(checked),
        _build_write(checked),
        _build_move(checked),
        _build_search(checked),
    ]
    if show is not None:
        specs.append(_build_open(checked, show))
    if settings().delete_to_recycle_bin:
        specs.append(_build_delete(checked))
    for spec in specs:
        registry.register(spec)
    log.info("files.tools_registered", count=len(specs))
