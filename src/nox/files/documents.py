"""The text of an office document (Word, Excel, PowerPoint, OpenDocument), read with the standard
library only.

A document is a zip package of XML, and either can be built to use far more memory or time than
the file is large. So the file, its table of contents (before it is read), what its parts unpack
to, how many elements they hold, how deep they nest and the text while it is collected are all
bounded; only compressions whose reading can be bounded are unpacked, and a part with a document
type declaration (the way to define entities) is refused. Each part is walked once.
"""

from __future__ import annotations

import re
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import IO
from xml.etree import ElementTree
from xml.parsers import expat

__all__ = ["DOCUMENT_SUFFIXES", "DocumentError", "document_text", "is_document"]

DOCUMENT_SUFFIXES = frozenset({".docx", ".xlsx", ".pptx", ".odt", ".ods", ".odp"})

#: The largest package opened, and the most its parts may unpack to together.
MAX_FILE_BYTES = 32 * 1024 * 1024
MAX_UNPACKED_BYTES = 16 * 1024 * 1024
#: Entries in the package's table of contents, and the most bytes that table may take.
MAX_PARTS = 2_000
MAX_DIRECTORY_BYTES = 512 * 1024
#: Tags in all parts read together (an element has one or two), and how deep they may nest.
MAX_ELEMENTS = 600_000
MAX_DEPTH = 200
#: The tree writes the address of its namespace into every different element and attribute name,
#: so the length of an address, the number of addresses and the number of names are bounded.
MAX_NAMESPACE = 256
MAX_NAMESPACES = 100
MAX_NAMES = 5_000
#: Only for these does `read(n)` unpack no more than it returns.
_COMPRESSIONS = frozenset({zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED})


class DocumentError(Exception):
    """Why a document gives no text."""


def is_document(path: Path) -> bool:
    return path.suffix.lower() in DOCUMENT_SUFFIXES


def _local(element: ElementTree.Element) -> str:
    return element.tag.rsplit("}", 1)[-1]


def _check_directory(handle: IO[bytes]) -> None:
    """Refuse a large table of contents before `zipfile` builds an object per entry.

    The end record is read with `zipfile`'s own reader (zip64 included), so what is judged here
    is what it would read. It goes by the size of the table, not by the number of entries the
    record claims, so both are bounded."""
    end = zipfile._EndRecData(handle)  # type: ignore[attr-defined]  # noqa: SLF001
    if end is None:
        return  # no package: opening it says so
    size = end[zipfile._ECD_SIZE]  # type: ignore[attr-defined]  # noqa: SLF001
    entries = end[zipfile._ECD_ENTRIES_TOTAL]  # type: ignore[attr-defined]  # noqa: SLF001
    if size > MAX_DIRECTORY_BYTES or entries > MAX_PARTS:
        raise DocumentError("it has too many parts; it is too large to read")


class _Package:
    def __init__(self, archive: zipfile.ZipFile) -> None:
        self._archive = archive
        self._left = MAX_UNPACKED_BYTES
        self._tags = 2 * MAX_ELEMENTS
        self._namespaces: set[str] = set()
        self._tag_names: set[str] = set()
        infos = archive.infolist()
        if len(infos) > MAX_PARTS:
            raise DocumentError("it has too many parts; it is too large to read")
        self._parts = {info.filename: info for info in infos}
        self.names = set(self._parts)

    def numbered(self, pattern: str) -> list[str]:
        """The parts matching `pattern`, whose one group is their number, in that order."""
        found = [(int(m.group(1)), name) for name in self.names if (m := re.match(pattern, name))]
        return [name for _, name in sorted(found)]

    def _check_names(self, data: bytes) -> None:
        """Refuse, before the tree is built, namespaces and names that would make it far larger
        than the part. Read with the parser that builds it, so nothing is spelled around this,
        but without namespaces: here a name stays as short as it is written."""

        def element(name: str, attributes: dict[str, str]) -> None:
            self._tag_names.add(name)
            for key, value in attributes.items():
                self._tag_names.add(key)
                if key == "xmlns" or key.startswith("xmlns:"):
                    if len(value) > MAX_NAMESPACE:
                        raise DocumentError("it declares a namespace too long to read")
                    self._namespaces.add(value)
            if len(self._namespaces) > MAX_NAMESPACES:
                raise DocumentError("it declares more namespaces than Nox reads")
            if len(self._tag_names) > MAX_NAMES:
                raise DocumentError("it holds more different names than Nox reads")

        parser = expat.ParserCreate()
        parser.StartElementHandler = element
        parser.Parse(data, True)

    def xml(self, name: str) -> ElementTree.Element:
        info = self._parts.get(name)
        if info is None:
            raise DocumentError("it lacks the part that holds its text")
        if info.compress_type not in _COMPRESSIONS:
            raise DocumentError("it is compressed in a way Nox does not unpack")
        with self._archive.open(info) as part:
            data = part.read(self._left + 1)  # never more, whatever the package claims
        if len(data) > self._left:
            raise DocumentError("its text is too large to read")
        self._left -= len(data)
        # Counted before parsing: the tree is what takes the memory.
        self._tags -= data.count(b"<")
        if self._tags < 0:
            raise DocumentError("it holds too much markup; it is too large to read")
        # UTF-8 without a zero byte, so that the declaration check below cannot be spelled around.
        if b"\x00" in data or b"<!DOCTYPE" in data or b"<!ENTITY" in data:
            raise DocumentError("it holds a declaration or encoding Nox does not read")
        self._check_names(data)
        return ElementTree.fromstring(data)  # noqa: S314 - no DTD gets here, checked above


def _walk(root: ElementTree.Element) -> Iterator[tuple[ElementTree.Element, bool, int]]:
    """Every element once on the way in and once on the way out, with its depth."""
    stack = [(root, iter(root))]
    yield root, False, 0
    while stack:  # no recursion, and no element is visited from two of its ancestors
        element, children = stack[-1]
        child = next(children, None)
        if child is None:
            stack.pop()
            yield element, True, len(stack)
            continue
        if len(stack) >= MAX_DEPTH:
            raise DocumentError("it is nested too deeply to read")
        yield child, False, len(stack)
        stack.append((child, iter(child)))


# The readers below yield the text in pieces, lines ended by a piece "\n", and build no string
# of their own that a document could make large: `_collect` stops asking when it has enough.


def _word(package: _Package) -> Iterator[str]:
    for element, leaving, _ in _walk(package.xml("word/document.xml")):
        kind = _local(element)
        if leaving:
            if kind == "p":
                yield "\n"
        elif kind == "t":
            yield element.text or ""
        elif kind in ("tab", "br"):
            yield "\t" if kind == "tab" else "\n"


def _sheets(package: _Package) -> Iterator[str]:
    shared: list[str] = []
    if "xl/sharedStrings.xml" in package.names:
        texts: list[str] = []
        for element, leaving, _ in _walk(package.xml("xl/sharedStrings.xml")):
            kind = _local(element)
            if kind == "t" and not leaving:
                texts.append(element.text or "")
            elif kind == "si":
                if leaving:
                    shared.append("".join(texts))
                texts = []
    sheets = package.numbered(r"xl/worksheets/sheet(\d+)\.xml$")
    for number, name in enumerate(sheets, 1):
        yield f"# Sheet {number}"
        yield "\n"
        yield from _sheet(package.xml(name), shared)


def _sheet(root: ElementTree.Element, shared: list[str]) -> Iterator[str]:
    cells = 0
    kind = ""  # of the open cell
    parts: list[str] | None = None
    for element, leaving, _ in _walk(root):
        name = _local(element)
        if name == "row":
            cells = 0
            if leaving:
                yield "\n"
        elif name == "c":
            if not leaving:
                kind, parts = element.get("t") or "", []
            elif parts is not None:
                value, parts = "".join(parts), None
                if kind == "s" and value.isdecimal() and len(value) < 10:
                    value = shared[int(value)] if int(value) < len(shared) else value
                if cells:
                    yield "\t"
                cells += 1
                yield value
        elif parts is not None and not leaving and name == ("t" if kind == "inlineStr" else "v"):
            parts.append(element.text or "")


def _slides(package: _Package) -> Iterator[str]:
    for name in package.numbered(r"ppt/slides/slide(\d+)\.xml$"):
        for element, leaving, _ in _walk(package.xml(name)):
            kind = _local(element)
            if leaving and kind == "p":
                yield "\n"
            elif not leaving and kind == "t":
                yield element.text or ""


def _open_document(package: _Package) -> Iterator[str]:
    """A line per paragraph, and per table row one with its cells."""
    row: int | None = None  # the depth of the open table row
    block: int | None = None  # the depth of the open paragraph or heading
    cells = paragraphs = 0

    def plain(text: str | None) -> str:
        text = text or ""
        return text if row is None else text.replace("\n", " ")  # a row stays one line

    for element, leaving, depth in _walk(package.xml("content.xml")):
        name = _local(element)
        if not leaving:
            if block is None and name in ("p", "h"):
                block = depth
                if row is not None and paragraphs:
                    yield " "
                paragraphs += 1
            if block is not None:
                yield plain(element.text)
            elif name == "table-row" and row is None:
                row, cells = depth, 0
            elif row is not None and depth == row + 1:
                if cells:
                    yield "\t"
                cells, paragraphs = cells + 1, 0
        elif block is not None:
            if depth != block:
                yield plain(element.tail)
                continue
            block = None
            if row is None:
                yield "\n"
        elif depth == row:
            row = None
            yield "\n"


_READERS = {
    ".docx": _word,
    ".xlsx": _sheets,
    ".pptx": _slides,
    ".odt": _open_document,
    ".ods": _open_document,
    ".odp": _open_document,
}


def _collect(pieces: Iterator[str], max_chars: int) -> tuple[str, bool]:
    """The pieces as one text of at most `max_chars`, and whether there was more."""
    kept: list[str] = []
    length = newlines = 0
    for piece in pieces:
        if piece == "\n":
            newlines += 1  # held back: line ends with no text after them are not "more"
            continue
        if not piece:
            continue
        room = max_chars + 1 - length
        if kept and newlines:
            kept.append("\n" * min(newlines, room))
            length += len(kept[-1])
            room -= len(kept[-1])
        newlines = 0
        kept.append(piece[:room])
        length += len(kept[-1])
        if length > max_chars:
            break
    return "".join(kept)[:max_chars], length > max_chars


def document_text(path: Path, max_chars: int) -> tuple[str, bool]:
    """The text of the document at `path`, at most `max_chars`, and whether it was cut."""
    try:
        if path.stat().st_size > MAX_FILE_BYTES:
            raise DocumentError("it is too large to read")
        with path.open("rb") as handle:
            _check_directory(handle)
            with zipfile.ZipFile(handle) as archive:
                return _collect(_READERS[path.suffix.lower()](_Package(archive)), max_chars)
    except DocumentError:
        raise
    # The parsers of a file anyone may have built raise more kinds than can be listed, and one
    # bad file must not end more than the reading of that file.
    except Exception as exc:  # noqa: BLE001
        raise DocumentError("it could not be read as a document") from exc
