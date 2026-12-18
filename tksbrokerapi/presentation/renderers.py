"""Render one structured projection in memory or export it to an explicit path."""

import csv
import re
import unicodedata
from collections.abc import Callable, Iterator, Mapping
from datetime import datetime
from html import escape
from io import BytesIO, StringIO
from pathlib import Path
from typing import Protocol
from xml.etree import ElementTree
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo


class Projected(Protocol):
    """The read-only query result consumed by every output adapter."""

    @property
    def name(self) -> str:
        """Return the query's stable name."""

        ...

    @property
    def data(self) -> Mapping[str, object]:
        """Return structured fields without invoking the broker again."""

        ...


class Serializer(Protocol):
    """The projection interchange codec supplied by the application."""

    def __call__(self, name: str, data: Mapping[str, object], *, format: str) -> str:
        """Encode a machine-readable projection with its schema version."""

        ...


type Renderer = Callable[[Projected], str | bytes]
type _Table = tuple[tuple[str, str], ...]


def _Text(value: object) -> str:
    """Make control codes and characters forbidden in worksheet XML visible as escapes."""

    if value is None:
        return "null"

    if isinstance(value, datetime):
        return value.isoformat()

    return "".join(
        ascii(char)[1:-1]
        if char in "\ufffe\uffff" or unicodedata.category(char) in {"Cc", "Cf", "Cs", "Zl", "Zp"}
        else char
        for char in str(value)
    )


def _Fields(value: object, path: str = "") -> Iterator[tuple[str, object]]:
    """Preserve nested field names, sequence indexes and empty collections."""

    if isinstance(value, Mapping):
        if not value:
            yield path, "{}"

        for key, item in value.items():
            field = f"{path}.{key}" if path else key

            if not key.isidentifier():
                field = f"{path}[{key!r}]"

            yield from _Fields(item, field)

    elif isinstance(value, (tuple, list)):
        if not value:
            yield path, "[]"

        for index, item in enumerate(value):
            yield from _Fields(item, f"{path}[{index}]")

    else:
        yield path, value


def _Rows(projection: Projected) -> _Table:
    """Build the same two-column table for all human-readable outputs."""

    return (("Field", "Value"), *((_Text(key), _Text(value)) for key, value in _Fields(projection.data)))


def _Console(projection: Projected) -> str:
    """Return aligned plain text without writing to the process streams."""

    rows = _Rows(projection)
    width = max(len(field) for field, _ in rows)

    return "\n".join([_Text(projection.name), *(f"{field:<{width}}  {value}" for field, value in rows)]) + "\n"


_MARKDOWN_ESCAPES = str.maketrans({char: f"&#{ord(char)};" for char in "\\|`[]!*_~:"})


def _Markdown(projection: Projected) -> str:
    """Escape table delimiters, link syntax and inline HTML in untrusted fields."""

    def Cell(value: str) -> str:
        """Emit one literal cell in a GitHub-flavored Markdown table."""

        return escape(value).translate(_MARKDOWN_ESCAPES)

    rows = _Rows(projection)
    lines = [f"# {Cell(_Text(projection.name))}", "", "| Field | Value |", "| --- | --- |"]
    lines.extend(f"| {Cell(field)} | {Cell(value)} |" for field, value in rows[1:])

    return "\n".join(lines) + "\n"


def _Html(projection: Projected) -> str:
    """Return a self-contained HTML document whose cells contain only text."""

    title = escape(_Text(projection.name))
    body = "".join(
        f'<tr><th scope="row">{escape(field)}</th><td>{escape(value)}</td></tr>'
        for field, value in _Rows(projection)[1:]
    )

    return (
        '<!doctype html><html lang="en"><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f'<title>{title}</title><style>body{{font:1rem system-ui;margin:2rem;color-scheme:light dark}}'
        'table{border-collapse:collapse}th,td{padding:.5rem 1rem;text-align:left;overflow-wrap:anywhere;'
        'border-bottom:1px solid #8888}thead{background:#8882}</style>'
        f'<h1>{title}</h1><table><thead><tr><th>Field</th><th>Value</th></tr></thead>'
        f'<tbody>{body}</tbody></table></html>\n'
    )


def _Csv(projection: Projected) -> str:
    """Export a display table and guard spreadsheet formula prefixes on text cells."""

    output = StringIO(newline="")
    writer = csv.writer(output, lineterminator="\r\n")
    writer.writerow(("Field", "Value"))

    for field, value in _Fields(projection.data):
        text = _Text(value)

        if isinstance(value, str) and unicodedata.normalize("NFKC", value).lstrip().startswith(("=", "+", "-", "@")):
            text = "'" + text

        writer.writerow((_Text(field), text))

    return output.getvalue()


def _StablePackage(workbook: bytes) -> bytes:
    """Remove writer timestamps so identical reports can be compared byte for byte."""

    output = BytesIO()

    with ZipFile(BytesIO(workbook)) as source, ZipFile(output, "w") as target:
        for name in sorted(source.namelist()):
            data = source.read(name)

            if name == "docProps/core.xml":
                root = ElementTree.fromstring(data)

                for field in list(root):
                    if field.tag.endswith(("}created", "}modified")):
                        root.remove(field)

                data = ElementTree.tostring(root, encoding="utf-8")

            target.writestr(ZipInfo(name), data, compress_type=ZIP_DEFLATED)

    return output.getvalue()


def _Xlsx(projection: Projected) -> bytes:
    """Write all cells as literal text to preserve identifiers and exact amounts."""

    from openpyxl import Workbook

    workbook = Workbook()
    sheet = workbook.worksheets[0]
    sheet.title = "Report"
    sheet.freeze_panes = "B2"
    sheet.column_dimensions["A"].width = 45
    sheet.column_dimensions["B"].width = 38

    for index, row in enumerate(_Rows(projection), start=1):
        for column, value in enumerate(row, start=1):
            if len(value.encode("utf-16-le")) > 2 * 32767:
                raise ValueError("report value exceeds the XLSX text limit")

            cell = sheet.cell(index, column, value)
            cell.data_type = "s"
            cell.number_format = "@"

    stream = BytesIO()
    workbook.save(stream)

    return _StablePackage(stream.getvalue())


def _Structured(serialize: Serializer, format: str) -> Renderer:
    """Bind the projection codec to one format."""

    return lambda view: serialize(view.name, view.data, format=format)


class Renderers:
    """A per-application registry of built-in and caller-supplied output adapters."""

    def __init__(self, serialize: Serializer) -> None:
        """Use the shared codec for versioned formats and local table adapters elsewhere."""

        self._adapters: dict[str, Renderer] = {
            "console": _Console,
            "markdown": _Markdown,
            "html": _Html,
            "csv": _Csv,
            "xlsx": _Xlsx,
        }

        for name in ("json", "yaml", "xml"):
            self.Register(name, _Structured(serialize, name))

    def Register(self, name: str, adapter: Renderer) -> None:
        """Add a distinct renderer without silently replacing a registered format."""

        if not re.fullmatch(r"[a-z][a-z0-9._-]*", name) or name in self._adapters or not callable(adapter):
            raise ValueError("register a callable with a unique lowercase format name")

        self._adapters[name] = adapter

    def Formats(self) -> tuple[str, ...]:
        """List available format names in stable order without invoking any adapter."""

        return tuple(sorted(self._adapters))

    def Render(self, projection: Projected, format: str) -> str | bytes:
        """Return the requested output in memory."""

        if format not in self._adapters:
            raise ValueError(f"unknown output format: {format}")

        if projection.name in ("scoped_bonds", "bond_report"):
            from tksbrokerapi.presentation._bond_fields import PublicBondRows

            PublicBondRows(projection.name, projection.data)

        result = self._adapters[format](projection)

        if not isinstance(result, (str, bytes)):
            raise TypeError("an output adapter must return text or bytes")

        return result

    def Save(self, projection: Projected, format: str, path: Path) -> None:
        """Render first, then write UTF-8 text or binary output at the requested path."""

        result = self.Render(projection, format)
        path.write_bytes(result.encode("utf-8") if isinstance(result, str) else result)
