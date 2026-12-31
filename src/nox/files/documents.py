"""The text of an office document (Word, Excel, PowerPoint, OpenDocument), read with the standard
library only.

A document is a zip package of XML, and either can be built to use far more memory than the file
is large. So the file, what its parts unpack to and the text taken out are all bounded, and a part
with a document type declaration (the way to define entities) is refused.
"""

from __future__ import annotations

import re
import zipfile
import zlib
from collections.abc import Iterator
from pathlib import Path
from xml.etree import ElementTree

__all__ = ["DOCUMENT_SUFFIXES", "DocumentError", "document_text", "is_document"]

DOCUMENT_SUFFIXES = frozenset({".docx", ".xlsx", ".pptx", ".odt", ".ods", ".odp"})

#: The largest package opened, and the most its parts may unpack to together.
MAX_FILE_BYTES = 32 * 1024 * 1024
MAX_UNPACKED_BYTES = 16 * 1024 * 1024
#: Entries in the package's table of contents.
MAX_PARTS = 2_000


class DocumentError(Exception):
    """Why a document gives no text."""


def is_document(path: Path) -> bool:
    return path.suffix.lower() in DOCUMENT_SUFFIXES


def _local(element: ElementTree.Element) -> str:
    return element.tag.rsplit("}", 1)[-1]


class _Package:
    def __init__(self, archive: zipfile.ZipFile) -> None:
        self._archive = archive
        self._left = MAX_UNPACKED_BYTES
        infos = archive.infolist()
        if len(infos) > MAX_PARTS:
            raise DocumentError("it has too many parts; it is too large to read")
        self.names = {info.filename for info in infos}

    def numbered(self, pattern: str) -> list[str]:
        """The parts matching `pattern`, whose one group is their number, in that order."""
        found = [(int(m.group(1)), name) for name in self.names if (m := re.match(pattern, name))]
        return [name for _, name in sorted(found)]

    def xml(self, name: str) -> ElementTree.Element:
        if name not in self.names:
            raise DocumentError("it lacks the part that holds its text")
        with self._archive.open(name) as part:
            data = part.read(self._left + 1)  # never more, whatever the package claims
        if len(data) > self._left:
            raise DocumentError("its text is too large to read")
        self._left -= len(data)
        # UTF-8 without a zero byte, so that the declaration check below cannot be spelled around.
        if b"\x00" in data or b"<!DOCTYPE" in data or b"<!ENTITY" in data:
            raise DocumentError("it holds a declaration or encoding Nox does not read")
        return ElementTree.fromstring(data)  # noqa: S314 - no DTD gets here, checked above


def _joined(element: ElementTree.Element, tag: str) -> str:
    return "".join(child.text or "" for child in element.iter() if _local(child) == tag)


def _word(package: _Package) -> Iterator[str]:
    for paragraph in package.xml("word/document.xml").iter():
        if _local(paragraph) != "p":
            continue
        pieces = {"t": None, "tab": "\t", "br": "\n"}
        yield "".join(
            pieces[_local(child)] or child.text or ""
            for child in paragraph.iter()
            if _local(child) in pieces
        )


def _sheets(package: _Package) -> Iterator[str]:
    shared: list[str] = []
    if "xl/sharedStrings.xml" in package.names:
        table = package.xml("xl/sharedStrings.xml")
        shared = [_joined(item, "t") for item in table if _local(item) == "si"]
    sheets = package.numbered(r"xl/worksheets/sheet(\d+)\.xml$")
    for number, name in enumerate(sheets, 1):
        yield f"# Sheet {number}"
        for row in package.xml(name).iter():
            if _local(row) != "row":
                continue
            cells = []
            for cell in row:
                kind = cell.get("t")
                value = _joined(cell, "t" if kind == "inlineStr" else "v")
                if kind == "s" and value.isdigit() and int(value) < len(shared):
                    value = shared[int(value)]
                cells.append(value)
            yield "\t".join(cells)


def _slides(package: _Package) -> Iterator[str]:
    for name in package.numbered(r"ppt/slides/slide(\d+)\.xml$"):
        for paragraph in package.xml(name).iter():
            if _local(paragraph) == "p":
                yield _joined(paragraph, "t")


def _open_document(package: _Package) -> Iterator[str]:
    pending = [package.xml("content.xml")]
    while pending:  # depth first without recursion, however deep the file nests
        element = pending.pop()
        kind = _local(element)
        if kind == "table-row":
            yield "\t".join(" ".join("".join(c.itertext()).split()) for c in element)
        elif kind in ("p", "h"):
            yield "".join(element.itertext())
        else:
            pending.extend(reversed(element))


_READERS = {
    ".docx": _word,
    ".xlsx": _sheets,
    ".pptx": _slides,
    ".odt": _open_document,
    ".ods": _open_document,
    ".odp": _open_document,
}


def document_text(path: Path, max_chars: int) -> tuple[str, bool]:
    """The text of the document at `path`, at most `max_chars`, and whether it was cut."""
    try:
        if path.stat().st_size > MAX_FILE_BYTES:
            raise DocumentError("it is too large to read")
        lines: list[str] = []
        length = 0
        with zipfile.ZipFile(path) as archive:
            for line in _READERS[path.suffix.lower()](_Package(archive)):
                lines.append(line)
                length += len(line) + 1
                if length > max_chars + 1:
                    break
    except (
        OSError,
        zipfile.BadZipFile,
        zlib.error,
        ElementTree.ParseError,
        NotImplementedError,  # a compression method Python does not know
        RuntimeError,  # an encrypted part
        ValueError,
    ) as exc:
        raise DocumentError("it could not be read as a document") from exc
    text = "\n".join(lines).strip("\n")
    return text[:max_chars], len(text) > max_chars
