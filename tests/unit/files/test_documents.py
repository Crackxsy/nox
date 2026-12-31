"""Reading the text of office documents. The documents are built here, with made-up content."""

from __future__ import annotations

import asyncio
import lzma
import threading
import time
import tracemalloc
import zipfile
from pathlib import Path
from typing import Any

import pytest

from nox.core.config.files import FilesConfig
from nox.files import documents
from nox.files import tools as file_tools
from nox.files.sensitive import looks_sensitive
from nox.files.tools import register_file_tools
from nox.security.model import Risk
from nox.tools.registry import ToolRegistry, ToolSpec

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
S = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
ODF = (
    'xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
    'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0" '
    'xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0"'
)


def package(path: Path, **parts: str) -> Path:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in parts.items():
            archive.writestr(name.replace("__", "/") + ".xml", content)
    return path


def word(path: Path, *paragraphs: str) -> Path:
    body = "".join(f"<w:p><w:r><w:t>{p}</w:t></w:r></w:p>" for p in paragraphs)
    xml = f'<w:document xmlns:w="{W}"><w:body>{body}</w:body></w:document>'
    return package(path, word__document=xml)


def reader(root: Path) -> ToolSpec:
    registry = ToolRegistry()
    register_file_tools(registry, lambda: FilesConfig(roots=[str(root)]))
    found = registry.get("file.read")
    assert found is not None
    return found


async def read(root: Path, path: Path) -> tuple[Risk, dict[str, Any]]:
    tool = reader(root)
    payload = {"path": str(path)}
    assert tool.prepare is not None and tool.scope is not None
    await tool.prepare(payload)
    risk = tool.scope(payload).risk
    return risk, await tool.handler(payload)


async def test_a_word_document_is_read_as_text(tmp_path: Path) -> None:
    path = word(tmp_path / "letter.docx", "Dear garden club,", "the hedge is cut.")

    risk, answer = await read(tmp_path, path)

    assert risk is Risk.READ
    assert answer["ok"], answer
    assert answer["text"] == "Dear garden club,\nthe hedge is cut."


async def test_a_spreadsheet_is_read_row_by_row(tmp_path: Path) -> None:
    shared = f'<sst xmlns="{S}"><si><t>Item</t></si><si><t>Cost</t></si><si><t>Rake</t></si></sst>'
    sheet = (
        f'<worksheet xmlns="{S}"><sheetData>'
        '<row><c t="s"><v>0</v></c><c t="s"><v>1</v></c></row>'
        '<row><c t="s"><v>2</v></c><c><v>12.5</v></c></row>'
        "</sheetData></worksheet>"
    )
    path = package(tmp_path / "list.xlsx", xl__sharedStrings=shared, xl__worksheets__sheet1=sheet)

    _, answer = await read(tmp_path, path)

    assert answer["ok"], answer
    assert "Item\tCost\nRake\t12.5" in answer["text"]


async def test_open_document_text_and_tables_are_read(tmp_path: Path) -> None:
    text = (
        f"<office:document-content {ODF}><office:body><office:text>"
        "<text:h>Plan</text:h><text:p>Water the <text:span>roses</text:span>.</text:p>"
        "</office:text></office:body></office:document-content>"
    )
    table = (
        f"<office:document-content {ODF}><office:body><office:spreadsheet><table:table>"
        "<table:table-row><table:table-cell><text:p>Seed</text:p></table:table-cell>"
        "<table:table-cell><text:p>3</text:p></table:table-cell></table:table-row>"
        "</table:table></office:spreadsheet></office:body></office:document-content>"
    )

    _, first = await read(tmp_path, package(tmp_path / "plan.odt", content=text))
    _, second = await read(tmp_path, package(tmp_path / "seeds.ods", content=table))

    assert first["text"] == "Plan\nWater the roses."
    assert second["text"] == "Seed\t3"


async def test_a_secret_inside_a_document_is_asked_about(tmp_path: Path) -> None:
    """The bytes of a package are compressed: what counts is the text it would return."""
    path = word(tmp_path / "letter.docx", "password: not-a-real-one-1234")

    tool = reader(tmp_path)
    assert tool.scope is not None

    assert tool.scope({"path": str(path)}).risk is Risk.HIGH
    # A call nobody was asked about gets nothing back.
    unconfirmed = await reader(tmp_path).handler({"path": str(path)})
    assert not unconfirmed["ok"] and "not-a-real-one" not in str(unconfirmed)


async def test_a_long_document_is_cut_at_the_read_limit(tmp_path: Path) -> None:
    path = word(tmp_path / "long.docx", *(["garden " * 100] * 500))

    _, answer = await read(tmp_path, path)

    assert answer["truncated"] and len(answer["text"]) == FilesConfig().max_read_bytes


async def test_a_package_that_unpacks_to_too_much_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(documents, "MAX_UNPACKED_BYTES", 10_000)
    path = word(tmp_path / "bomb.docx", "a" * 50_000)

    _, answer = await read(tmp_path, path)

    assert not answer["ok"] and "too large" in answer["error"]


@pytest.mark.parametrize(
    "xml",
    [
        '<!DOCTYPE x [<!ENTITY a "aaaa">]><x>&a;</x>',
        "<x>\x00</x>",
        "<x><unclosed></x>",
    ],
)
async def test_declarations_and_broken_parts_are_refused(tmp_path: Path, xml: str) -> None:
    path = package(tmp_path / "odd.docx", word__document=xml)

    _, answer = await read(tmp_path, path)

    assert not answer["ok"]


async def test_a_file_that_is_no_package_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "fake.docx"
    path.write_bytes(b"\x00\x01 not a zip")

    _, answer = await read(tmp_path, path)

    assert not answer["ok"]


async def test_words_inside_a_document_are_found(tmp_path: Path) -> None:
    word(tmp_path / "letter.docx", "the hedge is cut")
    registry = ToolRegistry()
    register_file_tools(registry, lambda: FilesConfig(roots=[str(tmp_path)]))
    tool = registry.get("file.search")
    assert tool is not None

    answer = await tool.handler({"text": "hedge", "name": "", "folder": ""})

    assert [Path(row["path"]).name for row in answer["files"]] == ["letter.docx"]


# ---- hostile documents ---------------------------------------------------------------------------


def test_an_often_referenced_long_string_is_not_multiplied(tmp_path: Path) -> None:
    """A spreadsheet stores a text once and refers to it: 300 references are 30 MB of text."""
    shared = f'<sst xmlns="{S}"><si><t>{"a" * 100_000}</t></si></sst>'
    cells = '<c t="s"><v>0</v></c>' * 300
    sheet = f'<worksheet xmlns="{S}"><sheetData><row>{cells}</row></sheetData></worksheet>'
    path = package(tmp_path / "big.xlsx", xl__sharedStrings=shared, xl__worksheets__sheet1=sheet)

    tracemalloc.start()
    try:
        text, truncated = documents.document_text(path, 1_000)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()

    assert len(text) == 1_000 and truncated
    assert peak < 5_000_000, peak


@pytest.mark.parametrize("method", [zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA])
def test_only_compressions_with_a_bounded_read_are_unpacked(tmp_path: Path, method: int) -> None:
    """For bzip2 and LZMA `read(n)` unpacks a whole block however small `n` is."""
    path = tmp_path / "packed.docx"
    with zipfile.ZipFile(path, "w", method) as archive:
        xml = f'<w:document xmlns:w="{W}"><w:body><w:p><w:t>x</w:t></w:p></w:body></w:document>'
        archive.writestr("word/document.xml", xml)

    with pytest.raises(documents.DocumentError, match="compress"):
        documents.document_text(path, 1_000)


def test_a_stored_part_is_read(tmp_path: Path) -> None:
    path = tmp_path / "stored.docx"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_STORED) as archive:
        xml = f'<w:document xmlns:w="{W}"><w:body><w:p><w:t>x</w:t></w:p></w:body></w:document>'
        archive.writestr("word/document.xml", xml)

    assert documents.document_text(path, 1_000) == ("x", False)


def _nested(depth: int) -> str:
    inner = "<w:p><w:r><w:t>leaf </w:t></w:r>" * depth + "</w:p>" * depth
    return f'<w:document xmlns:w="{W}"><w:body>{inner}</w:body></w:document>'


def test_nested_paragraphs_give_each_text_once(tmp_path: Path) -> None:
    path = package(tmp_path / "nest.docx", word__document=_nested(50))

    text, _ = documents.document_text(path, 100_000)

    assert text.count("leaf") == 50


@pytest.mark.parametrize(
    ("name", "part"),
    [
        ("deep.docx", "word__document"),
        ("deep.odt", "content"),
        ("deep.pptx", "ppt__slides__slide1"),
    ],
)
def test_too_deep_a_document_is_refused(tmp_path: Path, name: str, part: str) -> None:
    path = package(tmp_path / name, **{part: _nested(5_000)})

    with pytest.raises(documents.DocumentError, match="nested"):
        documents.document_text(path, 1_000)


def test_too_many_elements_are_refused_before_parsing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(documents, "MAX_ELEMENTS", 100)
    path = word(tmp_path / "many.docx", *(["x"] * 100))

    with pytest.raises(documents.DocumentError, match="too large"):
        documents.document_text(path, 1_000)


async def test_looking_into_a_slow_file_ends_and_then_asks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    release = threading.Event()

    def slow(path: Path, max_chars: int) -> tuple[str, bool]:
        release.wait(30)
        return "", False

    monkeypatch.setattr(file_tools, "document_text", slow)
    monkeypatch.setattr(file_tools, "SCAN_TIMEOUT_S", 0.1, raising=False)
    path = word(tmp_path / "slow.docx", "x")
    tool = reader(tmp_path)
    assert tool.prepare is not None and tool.scope is not None
    payload = {"path": str(path)}

    try:
        await asyncio.wait_for(tool.prepare(payload), timeout=5)
        # Not looked into is not the same as harmless.
        assert tool.scope(payload).risk is Risk.HIGH
    finally:
        release.set()


@pytest.mark.parametrize(
    "xml",
    [
        '<?xml version="1.0" encoding="no-such-encoding"?><x/>',
        '<?xml version="1.0" encoding="shift_jis"?><x/>',
    ],
)
async def test_an_unknown_encoding_is_an_unreadable_document(tmp_path: Path, xml: str) -> None:
    path = package(tmp_path / "enc.docx", word__document=xml)

    _, answer = await read(tmp_path, path)

    assert not answer["ok"] and "could not be read" in answer["error"]


@pytest.mark.parametrize("error", [lzma.LZMAError, LookupError, KeyError, MemoryError])
def test_whatever_reading_a_part_raises_is_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: type[Exception]
) -> None:
    def broken(_self: object, _name: str) -> None:
        raise error("broken")

    monkeypatch.setattr(documents._Package, "xml", broken)

    with pytest.raises(documents.DocumentError):
        documents.document_text(word(tmp_path / "a.docx", "x"), 100)


async def test_one_broken_file_does_not_end_the_search(tmp_path: Path) -> None:
    broken = '<?xml version="1.0" encoding="no-such-encoding"?><x/>'
    package(tmp_path / "broken.docx", word__document=broken)
    word(tmp_path / "letter.docx", "the hedge is cut")
    registry = ToolRegistry()
    register_file_tools(registry, lambda: FilesConfig(roots=[str(tmp_path)]))
    tool = registry.get("file.search")
    assert tool is not None

    answer = await tool.handler({"text": "hedge", "name": "", "folder": ""})

    assert [Path(row["path"]).name for row in answer["files"]] == ["letter.docx"]


# ---- secrets in tables ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "Passwort\tnicht-echt-123",
        "Mail\tKennwort:\tnicht-echt-123",
        "Mein Passwort \t nicht-echt-123",
        "API-Key\t\tnicht-echt-123",
        "Dienst\tPasswort\r\nMail\tx7",
        "Passwort\tNotiz\nx7\t-",
    ],
)
def test_a_secret_in_a_table_is_sensitive(text: str) -> None:
    assert looks_sensitive(Path("list.csv"), text.encode())


@pytest.mark.parametrize(
    "text",
    [
        "Obst\tMenge\nApfel\t3000",
        "Reset your password on the page.\tSee below",
        "Passwortregeln\nmindestens zwoelf Zeichen",
    ],
)
def test_an_ordinary_table_is_not(text: str) -> None:
    assert not looks_sensitive(Path("list.csv"), text.encode())


async def test_a_password_column_in_a_spreadsheet_is_asked_about(tmp_path: Path) -> None:
    row = (
        '<row><c t="inlineStr"><is><t>Passwort</t></is></c>'
        '<c t="inlineStr"><is><t>nicht-echt-123</t></is></c></row>'
    )
    sheet = f'<worksheet xmlns="{S}"><sheetData>{row}</sheetData></worksheet>'
    path = package(tmp_path / "list.xlsx", xl__worksheets__sheet1=sheet)

    risk, answer = await read(tmp_path, path)

    assert risk is Risk.HIGH and answer["ok"]


# ---- what a check costs --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "password" + " " * 64_000,
        "password'" + " " * 64_000,
        "password:" + " " * 64_000,
        "password" + " \t" * 32_000,
        "\ttoken" + " " * 64_000 + "x",
        "\t" + " " * 64_000,
        "x\t" * 32_000,
        "-----BEGIN " + "A " * 32_000,
        "DE12" + " 1234" * 12_000 + "x",
    ],
    ids=[
        "word-spaces",
        "quote-spaces",
        "colon-spaces",
        "word-blanks",
        "column-spaces",
        "tab-spaces",
        "cells",
        "key-header",
        "iban",
    ],
)
def test_looking_for_secrets_costs_time_in_proportion(text: str) -> None:
    """A file is anybody's: a pattern that tries every split of a run of blanks would hold the
    interpreter for minutes on 256 KB."""
    started = time.perf_counter()

    looks_sensitive(Path("list.csv"), text.encode())

    assert time.perf_counter() - started < 1.0


def _declaring(path: Path, declaration: str, names: int, *, encoding: str = "utf-8") -> Path:
    body = "".join(f"<p:n{i}/>" for i in range(names))
    xml = f"<p:root {declaration}>{body}</p:root>"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("word/document.xml", xml.encode(encoding))
    return path


def _refused_cheaply(path: Path, reason: str) -> None:
    tracemalloc.start()
    started = time.perf_counter()
    try:
        with pytest.raises(documents.DocumentError, match=reason):
            documents.document_text(path, 1_000)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert time.perf_counter() - started < 5.0
    assert peak < 8_000_000, peak


@pytest.mark.parametrize(
    "declaration",
    [
        'xmlns:p="{uri}"',
        'xmlns:p = "{uri}"',
        "xmlns:p\n=\n'{uri}'",
        'xmlns:p="urn:x" xmlns="{uri}"',
        'xmlns:p="{refs}"',
    ],
    ids=["prefixed", "spaced", "lines", "default", "character-references"],
)
def test_a_long_namespace_is_refused_before_the_tree_is_built(
    tmp_path: Path, declaration: str
) -> None:
    """The tree writes the namespace into every different name: 100 KB of it and 300 names are
    30 MB."""
    written = declaration.format(uri="u" * 100_000, refs="&#117;" * 100_000)

    _refused_cheaply(_declaring(tmp_path / "ns.docx", written, 300), "namespace")


def test_a_long_namespace_in_utf16_is_refused(tmp_path: Path) -> None:
    path = _declaring(tmp_path / "ns.docx", f'xmlns:p="{"u" * 100_000}"', 300, encoding="utf-16")

    _refused_cheaply(path, "declaration or encoding")


def test_a_namespace_of_ordinary_length_is_read(tmp_path: Path) -> None:
    path = _declaring(tmp_path / "ns.docx", f'xmlns:p="{"u" * 256}"', 3)

    assert documents.document_text(path, 1_000) == ("", False)


@pytest.mark.parametrize(
    ("body", "reason"),
    [
        ("".join(f'<a p:n{i}=""/>' for i in range(20_000)), "names"),
        ("".join(f'<a xmlns:q="urn:{i}"/>' for i in range(500)), "namespace"),
    ],
    ids=["many-names", "many-namespaces"],
)
def test_what_multiplies_an_allowed_namespace_is_bounded_too(
    tmp_path: Path, body: str, reason: str
) -> None:
    xml = f'<root xmlns:p="{"u" * 256}">{body}</root>'
    path = package(tmp_path / "many.docx", word__document=xml)

    with pytest.raises(documents.DocumentError, match=reason):
        documents.document_text(path, 1_000)


# ---- the table of contents, before it is read ----------------------------------------------------


def listed(path: Path, extra: int, *, name_length: int = 8) -> Path:
    """A Word document with `extra` further, empty parts."""
    xml = f'<w:document xmlns:w="{W}"><w:body><w:p><w:t>x</w:t></w:p></w:body></w:document>'
    with zipfile.ZipFile(path, "w", zipfile.ZIP_STORED) as archive:
        archive.writestr("word/document.xml", xml)
        for number in range(extra):
            archive.writestr(f"{number:0{name_length}d}", "")
    return path


def refused_unopened(path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[object] = []

    class Watched(zipfile.ZipFile):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            opened.append(args)
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(documents.zipfile, "ZipFile", Watched)
    with pytest.raises(documents.DocumentError, match="too large"):
        documents.document_text(path, 1_000)
    assert not opened, "the table of contents was read"


def _claim_one_entry(path: Path) -> None:
    """The end record says one entry, whatever the table holds."""
    data = bytearray(path.read_bytes())
    end = data.rindex(b"PK\x05\x06")
    data[end + 8 : end + 12] = (1).to_bytes(2, "little") * 2
    path.write_bytes(data)


def test_too_many_entries_are_refused_unopened(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = listed(tmp_path / "many.docx", documents.MAX_PARTS)

    refused_unopened(path, monkeypatch)


def test_a_large_table_is_refused_whatever_count_it_claims(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = listed(tmp_path / "long.docx", 1_500, name_length=600)
    _claim_one_entry(path)

    refused_unopened(path, monkeypatch)


@pytest.mark.parametrize("extra", [3, 3_000])
def test_a_zip64_table_is_judged_the_same(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, extra: int
) -> None:
    with monkeypatch.context() as patch:
        patch.setattr(zipfile, "ZIP_FILECOUNT_LIMIT", 2)  # so that zip64 end records are written
        path = listed(tmp_path / "wide.docx", extra)
    assert b"PK\x06\x06" in path.read_bytes()

    if extra > documents.MAX_PARTS:
        refused_unopened(path, monkeypatch)
    else:
        assert documents.document_text(path, 1_000) == ("x", False)


def test_a_package_with_many_slides_and_pictures_is_read(tmp_path: Path) -> None:
    path = listed(tmp_path / "large.docx", documents.MAX_PARTS - 1, name_length=60)

    assert documents.document_text(path, 1_000) == ("x", False)
