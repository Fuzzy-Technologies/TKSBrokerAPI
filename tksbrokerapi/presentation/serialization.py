"""Versioned projection interchange. See docs/projection-serialization.md for the wire contract."""

import csv
import json
import re
from collections.abc import Iterable, Iterator, Mapping
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from enum import Enum
from io import StringIO
from typing import Final
from xml.etree import ElementTree

PROJECTION_VERSION: Final = 1
_SAFE_INTEGER = 2**53 - 1
_NAME = re.compile(r"[a-z][a-z0-9._-]*")
_FIELD = re.compile(r"[A-Za-z_][A-Za-z_0-9.-]*")
_COLUMNS = ("section", "key", "json")
_SECTIONS = ("data", "extensions")
# Preserve non-BMP characters directly. Some YAML readers treat JSON surrogate
# pairs as separate characters. Escape controls and YAML line separators only.
_ESCAPES = {code: f"\\u{code:04x}" for code in (*range(0x7F, 0xA0), 0x2028, 0x2029, 0xFFFE, 0xFFFF)}


def _Validate(document: dict) -> None:
    """Reserve the common fields and keep all provider data in separate namespaces."""

    if not isinstance(document, dict) or set(document) != {"version", "name", *_SECTIONS}:
        raise ValueError("Invalid projection envelope")

    version = document["version"]

    if type(version) is not int or version != PROJECTION_VERSION:
        raise ValueError("Unsupported projection version")

    if type(document["name"]) is not str or not _NAME.fullmatch(document["name"]):
        raise ValueError("Invalid projection name")

    for section, pattern in zip(_SECTIONS, (_FIELD, _NAME), strict=True):
        fields = document[section]

        if not isinstance(fields, Mapping) or any(type(key) is not str or not pattern.fullmatch(key) for key in fields):
            raise ValueError(f"Invalid {section} fields")

    if any(not isinstance(value, Mapping) for value in document["extensions"].values()):
        raise ValueError("Each provider extension must be a mapping")


def _Encode(value: object, depth: int = 0) -> object:
    """Encode exact scalars before any JSON, YAML, XML or spreadsheet conversion."""

    if depth > 64:
        raise ValueError("Projection nesting exceeds 64 levels")

    if isinstance(value, Enum):
        if type(value.value) is not str:
            raise TypeError("Use stable text values for projection enums")

        return value.value

    if value is None or type(value) in (str, bool):
        return value

    if type(value) is int:
        return value if abs(value) <= _SAFE_INTEGER else {"$integer": str(value)}

    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError("Decimal must be finite")

        return {"$decimal": str(value).replace("e", "E")}

    if isinstance(value, datetime):
        if value.utcoffset() is None:
            raise ValueError("Projection timestamps require an explicit timezone")

        try:
            timestamp = value.astimezone(UTC)

        except OverflowError as error:
            raise ValueError("Projection timestamp is outside the UTC range") from error

        return {"$utc": timestamp.isoformat(timespec="microseconds").replace("+00:00", "Z")}

    if isinstance(value, (list, tuple)):
        return [_Encode(item, depth + 1) for item in value]

    if isinstance(value, Mapping):
        if any(type(key) is not str or not key or key.startswith("$") for key in value):
            raise ValueError("Projection keys must be nonempty strings without a leading '$'")

        return {key: _Encode(item, depth + 1) for key, item in value.items()}

    raise TypeError(f"Unsupported projection value {type(value).__name__}. Use Decimal for financial values")


def _Decode(value: object, depth: int = 0) -> object:
    """Decode only reserved, canonical tags. Ordinary strings are never interpreted."""

    if depth > 64:
        raise ValueError("Projection nesting exceeds 64 levels")

    if isinstance(value, list):
        return [_Decode(item, depth + 1) for item in value]

    if not isinstance(value, dict):
        if isinstance(value, float) or (type(value) is int and abs(value) > _SAFE_INTEGER):
            raise ValueError("Use a tagged decimal or integer to preserve precision")

        if isinstance(value, str):
            # JSON accepts escaped unpaired surrogates that no UTF-8 exporter can write.
            value.encode("utf-8")

        return value

    if not any(key.startswith("$") for key in value):
        if "" in value:
            raise ValueError("Projection keys must be nonempty")

        for key in value:
            key.encode("utf-8")

        return {key: _Decode(item, depth + 1) for key, item in value.items()}

    if len(value) != 1:
        raise ValueError("Mixed projection tags and fields")

    tag, text = next(iter(value.items()))

    if type(text) is not str:
        raise ValueError("A projection tag requires a string")

    decoded: Decimal | int | datetime

    try:
        if tag == "$decimal":
            decoded = Decimal(text)

        elif tag == "$integer":
            decoded = int(text)

        elif tag == "$utc":
            decoded = datetime.fromisoformat(text)

        else:
            raise ValueError("Unknown projection tag")

    except (InvalidOperation, OverflowError, ValueError) as error:
        raise ValueError(f"Invalid projection tag {tag}") from error

    if _Encode(decoded) != value:
        raise ValueError(f"Noncanonical projection tag {tag}")

    return decoded


def _Object(pairs: list[tuple[str, object]]) -> dict:
    """Reject duplicate keys at every level before a later field can overwrite one."""

    result = dict(pairs)

    if len(result) != len(pairs):
        raise ValueError("Duplicate projection key")

    return result


def _Json(value: object) -> str:
    """Use one deterministic JSON spelling in documents and table cells."""

    text = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False, ensure_ascii=False)
    text.encode("utf-8")

    return text.translate(_ESCAPES)


def _Cells(document: dict) -> Iterator[tuple[str, str, str]]:
    """Emit one field per row, retaining nested values as lossless JSON."""

    for section in _SECTIONS:
        for key, value in sorted(document[section].items()):
            yield section, key, _Json(value)


def SerializeProjection(name: str, data: Mapping, *, extensions: Mapping | None = None, format: str = "json") -> str:
    """Serialize a structured view without invoking a renderer, provider or file operation."""

    document = {"version": PROJECTION_VERSION, "name": name, "data": data,
                "extensions": {} if extensions is None else extensions}
    _Validate(document)
    wire = {key: _Encode(value, 1) for key, value in document.items()}

    if format == "json":
        return _Json(wire)

    if format == "yaml":
        return "---\n" + _Json(wire) + "\n...\n"

    if format == "xml":
        root = ElementTree.Element("projection", version=str(PROJECTION_VERSION), name=name)

        for section, key, text in _Cells(wire):
            ElementTree.SubElement(root, section, key=key).text = text

        return ElementTree.tostring(root, encoding="unicode")

    if format == "csv":
        if len(_Json(name)) > csv.field_size_limit():
            raise ValueError("Projection name exceeds the CSV field size limit")

        stream = StringIO(newline="")
        writer = csv.writer(stream, lineterminator="\n")
        writer.writerow(_COLUMNS)
        writer.writerow(("projection", "version", PROJECTION_VERSION))
        writer.writerow(("projection", "name", _Json(name)))

        for row in _Cells(wire):
            if max(map(len, row)) > csv.field_size_limit():
                raise ValueError("Projection exceeds the CSV field size limit. Use JSON instead")

            writer.writerow(row)

        return stream.getvalue()

    raise ValueError(f"Unsupported projection format {format}")


def _FromCells(name: str, version: int, cells: Iterable[Iterable[str]]) -> dict:
    """Reassemble XML and CSV fields with the same duplicate-key protection as JSON."""

    document: dict = {"name": name, "version": version, "data": {}, "extensions": {}}

    for section, key, text in cells:
        if section not in _SECTIONS or key in document[section]:
            raise ValueError("Unexpected or duplicate projection field")

        document[section][key] = json.loads(text, object_pairs_hook=_Object)

    return document


def _ReadXml(text: str) -> dict:
    """Accept only flat projection elements, without DTDs, entities or processing instructions."""

    if "<!" in text or "<?" in text or "\x00" in text:
        raise ValueError("Unsupported XML declaration")

    try:
        root = ElementTree.fromstring(text)

    except ElementTree.ParseError as error:
        raise ValueError("Malformed projection XML") from error

    if (root.tag != "projection" or set(root.attrib) != {"version", "name"}
            or root.get("version") != str(PROJECTION_VERSION) or (root.text or "").strip()):
        raise ValueError("Invalid projection XML envelope")

    for child in root:
        if len(child) or set(child.attrib) != {"key"} or not child.text or (child.tail or "").strip():
            raise ValueError("Invalid projection XML field")

    cells = ((child.tag, child.attrib["key"], child.text) for child in root)

    return _FromCells(root.attrib["name"], PROJECTION_VERSION, cells)


def _ReadCsv(text: str) -> dict:
    """Require the table header and both metadata rows before reading field values."""

    reader = csv.reader(StringIO(text, newline=""), strict=True)

    try:
        columns, version, name = next(reader), next(reader), next(reader)

        if (tuple(columns) != _COLUMNS or version != ["projection", "version", str(PROJECTION_VERSION)]
                or len(name) != 3 or name[:2] != ["projection", "name"]):
            raise ValueError("Invalid projection CSV envelope")

        return _FromCells(json.loads(name[2]), PROJECTION_VERSION, reader)

    except (StopIteration, csv.Error) as error:
        raise ValueError("Malformed projection CSV") from error


def DeserializeProjection(text: str, *, format: str = "json") -> dict:
    """Validate schema version, typed values and provider namespaces before returning a projection."""

    if type(text) is not str:
        raise TypeError("Expected a text projection")

    if format == "yaml":
        # The YAML 1.2 profile uses only its JSON subset. Never evaluate YAML tags or aliases.
        if not text.startswith("---\n") or not text.endswith("\n...\n"):
            raise ValueError("Invalid YAML projection framing")

        text = text[4:-5]

    if format in ("json", "yaml"):
        wire = json.loads(text, object_pairs_hook=_Object)

    elif format == "xml":
        wire = _ReadXml(text)

    elif format == "csv":
        wire = _ReadCsv(text)

    else:
        raise ValueError(f"Unsupported projection format {format}")

    _Validate(wire)
    document = {key: _Decode(value, 1) for key, value in wire.items()}
    _Validate(document)

    return document
