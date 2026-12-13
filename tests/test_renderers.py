"""Verify reusable presentation adapters independently of a connector or filesystem."""

import csv
from collections.abc import Mapping
from datetime import UTC, datetime
from decimal import Decimal
from io import BytesIO, StringIO
from pathlib import Path
from typing import NamedTuple, cast
from xml.etree import ElementTree
from zipfile import ZipFile

import pytest
from openpyxl import load_workbook

from tksbrokerapi.presentation.renderers import Renderers


class Sample(NamedTuple):
    """Expose the same read-only surface as a projection."""

    name: str
    data: Mapping[str, object]


_SAMPLE = Sample("holdings", {
    "account": "9007199254740993",
    "rows": ({"amount": Decimal("100000000.000000001"), "pending": None, "zero": Decimal("0.00")},),
    "observed_at": datetime(2026, 12, 12, tzinfo=UTC),
})


def _Codec(name: str, data: Mapping[str, object], *, format: str) -> str:
    """Identify the delegated format and check that the original values reach the codec."""

    assert name == _SAMPLE.name and data is _SAMPLE.data, "a renderer rebuilt or modified the input"

    return format


def test_DiscoverAndExtendAdapters(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Register one extra format for a single caller and render without implicit writes."""

    monkeypatch.chdir(tmp_path)
    registry = Renderers(_Codec)
    formats = ("console", "csv", "html", "json", "markdown", "xlsx", "xml", "yaml")
    assert registry.Formats() == formats, "format discovery is incomplete or unstable"

    for name in ("json", "yaml", "xml"):
        assert registry.Render(_SAMPLE, name) == name, "the wrong projection codec was selected"

    registry.Register("custom", lambda view: view.name)
    assert registry.Render(_SAMPLE, "custom") == "holdings", "the custom renderer did not receive the projection"
    assert Renderers(_Codec).Formats() == formats, "a plugin leaked into other registries"

    with pytest.raises(ValueError, match="unique"):
        registry.Register("html", lambda view: view.name)

    with pytest.raises(ValueError, match="unknown"):
        registry.Render(_SAMPLE, "missing")

    assert not list(tmp_path.iterdir()), "a renderer created a file without an explicit request"


@pytest.mark.parametrize("name", ["console", "markdown", "html", "csv"])
def test_SharedTableRetainsExactValues(name: str) -> None:
    """Keep long identifiers, nested fields, unknown amounts and precise zeroes visible."""

    registry = Renderers(_Codec)
    rendered = registry.Render(_SAMPLE, name)
    assert isinstance(rendered, str), "a table renderer returned binary data"
    assert rendered == registry.Render(_SAMPLE, name), "rendering changed on the second call"

    for value in ("9007199254740993", "100000000.000000001", "0.00", "null", "2026-12-12"):
        assert value in rendered, f"{name} lost an exact projected value {value}"


def test_AdversarialMarkupAndConsoleControls() -> None:
    """Render text without letting data become markup, extra rows or terminal commands."""

    sample = Sample("history", {"row": "<script>alert(1)</script>|[link](https://bad.invalid)\n\x1b[2J"})
    registry = Renderers(_Codec)
    html = cast(str, registry.Render(sample, "html"))
    markdown = cast(str, registry.Render(sample, "markdown"))
    console = cast(str, registry.Render(sample, "console"))
    assert "<script>" not in html and "&lt;script&gt;" in html, "HTML markup survived escaping"
    assert "<script>" not in markdown and "[link](" not in markdown, "Markdown embedded active markup"
    assert markdown.splitlines()[-1].count("|") == 3, "a data cell inserted a Markdown column"
    assert len(console.splitlines()) == 3 and "\x1b" not in console, "a value injected a terminal command or row"


@pytest.mark.parametrize("prefix", ["=", "+", "-", "@", "  =", "\t=", "＝"])
def test_SpreadsheetFormulaPrefixes(prefix: str) -> None:
    """Guard CSV strings and force spreadsheet cells to literal text."""

    sample = Sample("report", {"message": prefix + "1+1", "debit": Decimal(-100)})
    registry = Renderers(_Codec)
    output = cast(str, registry.Render(sample, "csv"))
    rows = list(csv.reader(StringIO(output)))
    assert rows[1][1].startswith("'"), "a spreadsheet could interpret CSV text as a formula"
    assert rows[2] == ["debit", "-100"], "the exporter prefixed an actual numeric debit"
    binary = cast(bytes, registry.Render(sample, "xlsx"))
    sheet = load_workbook(BytesIO(binary)).active
    assert sheet is not None, "a workbook was exported without a sheet"
    assert sheet["B2"].data_type == "s", "a text value became a spreadsheet instruction"
    assert sheet["B2"].value == rows[1][1][1:], "the workbook changed the escaped table value"


def test_XlsxTextRoundTripAndDeterminism() -> None:
    """Verify exported cells with an independent file read and reject silent truncation."""

    registry = Renderers(_Codec)
    binary = cast(bytes, registry.Render(_SAMPLE, "xlsx"))
    assert binary == registry.Render(_SAMPLE, "xlsx"), "the workbook includes nondeterministic metadata"
    sheet = load_workbook(BytesIO(binary)).active
    assert sheet is not None, "the workbook has no report"
    values = {str(row[0]): row[1] for row in sheet.values}
    assert values["account"] == "9007199254740993", "the account ID lost digits"
    assert values["rows[0].amount"] == "100000000.000000001", "spreadsheet rounding changed an amount"
    assert values["rows[0].pending"] == "null" and values["rows[0].zero"] == "0.00", "pending and zero collapsed"

    with ZipFile(BytesIO(binary)) as package:
        assert all(item.date_time == (1980, 1, 1, 0, 0, 0) for item in package.infolist()), "ZIP dates leaked"

    with pytest.raises(ValueError, match="XLSX text limit"):
        registry.Render(Sample("test", {"long": "x" * 32768}), "xlsx")


def test_ExplicitSave(tmp_path: Path) -> None:
    """Keep output selection in the caller and preserve existing content on render errors."""

    registry = Renderers(_Codec)
    path = tmp_path / "report.md"
    registry.Save(_SAMPLE, "markdown", path)
    expected = registry.Render(_SAMPLE, "markdown")
    assert path.read_text(encoding="utf-8") == expected, "the saved Markdown differs from the in-memory result"

    with pytest.raises(ValueError, match="unknown"):
        registry.Save(_SAMPLE, "unsupported", path)

    assert path.read_text(encoding="utf-8") == expected, "a failed render truncated the existing report"


def test_XlsxEscapesEveryForbiddenXMLCharacter() -> None:
    """Read back all XML 1.0 exclusions, including controls embedded in nested cell values."""

    registry = Renderers(_Codec)
    forbidden = (*range(9), 11, 12, *range(14, 32), *range(0xD800, 0xE000), 0xFFFE, 0xFFFF)
    raw = "".join(chr(point) for point in forbidden)
    visible = "".join(f"\\x{point:02x}" if point < 32 else f"\\u{point:04x}" for point in forbidden)
    sample = Sample("holdings", {
        "nested": ({"message": f"begin{raw}end"},),
        "boundary": "\ud7ff\ue000\ufffd\U00010000\U0001f4c8",
        "key\uffff": "kept",
    })
    binary = cast(bytes, registry.Render(sample, "xlsx"))

    with ZipFile(BytesIO(binary)) as package:
        for name in package.namelist():
            if name.endswith((".xml", ".rels")):
                ElementTree.fromstring(package.read(name))

    sheet = load_workbook(BytesIO(binary)).active
    assert sheet is not None, "A workbook with escaped characters lost its sheet."
    table = {row[0]: row[1] for row in sheet.values}
    assert table["nested[0].message"] == f"begin{visible}end", "The spreadsheet omitted or corrupted an invalid code point."
    assert table["boundary"] == sample.data["boundary"], "Valid Unicode next to the forbidden ranges was changed."
    assert table["['key\\uffff']"] == "kept", "A forbidden code point in a field name corrupted its value."
    csv_table = dict(csv.reader(StringIO(cast(str, registry.Render(sample, "csv")))))
    assert csv_table == table, "Spreadsheet and CSV views escaped the same projection differently."


def test_XlsxLimitAppliesAfterEscaping(tmp_path: Path) -> None:
    """Enforce the final UTF-16 size before a report can overwrite an existing workbook."""

    registry = Renderers(_Codec)
    path = tmp_path / "report.xlsx"
    limit = "\U0001f4c8" * 16383 + "x"
    registry.Save(Sample("holdings", {"text": limit}), "xlsx", path)
    original = path.read_bytes()
    sheet = load_workbook(BytesIO(original)).active
    assert sheet is not None and sheet["B2"].value == limit, "Text at the UTF-16 limit did not round-trip."

    for oversized in (limit + "x", "\ufffe" * 5462):
        with pytest.raises(ValueError, match="XLSX text limit"):
            registry.Save(Sample("holdings", {"text": oversized}), "xlsx", path)

        assert path.read_bytes() == original, "An oversized cell damaged the previous workbook."
