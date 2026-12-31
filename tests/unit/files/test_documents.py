"""Reading the text of office documents. The documents are built here, with made-up content."""

from __future__ import annotations

import zipfile
from pathlib import Path
from typing import Any

import pytest

from nox.core.config.files import FilesConfig
from nox.files import documents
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
