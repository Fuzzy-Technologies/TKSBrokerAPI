"""Opt-in plain-text shell views for already computed projection snapshots.

Use RenderShell directly or register it on one session's Renderers instance.
No terminal probing, stream writes, query handlers or implicit exports.
"""

from collections.abc import Iterator, Mapping
from typing import Protocol
from unicodedata import category, east_asian_width

from tksbrokerapi.presentation.renderers import Projected, _Fields, _Text


class ShellOutcome(Protocol):
    """The presentation subset of a command outcome, excluding its invocation."""

    @property
    def status(self) -> str:
        """Return the registry's outcome code."""
        ...

    @property
    def result(self) -> Projected | None:
        """Return the immutable projection for a successful read."""
        ...

    @property
    def error(self) -> str | None:
        """Return the sanitized explanation supplied for an unsuccessful read."""
        ...


def _Width(char: str) -> int:
    """Count ordinary and wide cells without charging for combining marks."""

    if category(char) in {"Mn", "Me"}:
        return 0
    return 2 if east_asian_width(char) in {"W", "F"} else 1


def _Cells(text: str) -> int:
    """Estimate columns for escaped text using the standard library."""

    return sum(map(_Width, text))


def _Wrap(text: str, width: int) -> Iterator[str]:
    """Keep every character, including digits and units on continuation lines."""

    start = used = 0
    for index, char in enumerate(text):
        cells = _Width(char)
        if used + cells > width:
            yield text[start:index]
            start, used = index, 0
        used += cells
    yield text[start:]


def _Value(value: object) -> str:
    """Distinguish unavailable data, empty text and exact numeric zero."""

    if value is None:
        return "<unknown>"
    return _Text(value) or '""'


def _Pair(key: str, value: str, width: int) -> Iterator[str]:
    """Stack long values below their field name without truncating either one."""

    if _Cells(key) + 2 + _Cells(value) <= width:
        yield f"{key}  {value}"
        return
    yield from _Wrap(key, width)
    for line in _Wrap(value, width - 2):
        yield "  " + line


def _Records(rows: tuple[object, ...], width: int) -> Iterator[str]:
    """Align homogeneous rows when they fit. Keep row boundaries in compact mode."""

    records = [
        tuple((_Text(key), _Value(value)) for key, value in _Fields(row))
        for row in rows
    ]
    header = tuple(key for key, _ in records[0])
    if all(tuple(key for key, _ in record) == header for record in records):
        table = [header, *(tuple(value for _, value in record) for record in records)]
        sizes = [max(map(_Cells, cells)) for cells in zip(*table, strict=True)]
        if sum(sizes) + 2 * (len(sizes) - 1) <= width:
            for values in table:
                yield "  ".join(
                    value + " " * (size - _Cells(value)) if index < len(sizes) - 1 else value
                    for index, (value, size) in enumerate(zip(values, sizes, strict=True))
                )
            return

    for index, record in enumerate(records):
        yield from _Wrap(f"[{index}]", width)
        for key, value in record:
            yield from _Pair(key, value, width)


def _CheckWidth(columns: int) -> None:
    """Reserve two spaces for indentation and room for one wide character."""

    if type(columns) is not int or columns < 4:
        raise ValueError("shell output needs at least four columns")


def RenderShell(projection: Projected, *, columns: int = 80) -> str:
    """Format one snapshot at an explicit width without changing classic outputs.

    Homogeneous record sequences use headers when they fit. Other layouts keep
    their original keys, order, empty blocks and indexes. Width is an estimate
    for terminals with different emoji and ambiguous-width character policies.
    """

    _CheckWidth(columns)
    lines = list(_Wrap(_Text(projection.name), columns))
    for key, block in projection.data.items():
        if isinstance(block, (tuple, list)) and block and all(isinstance(row, Mapping) and row for row in block):
            lines.extend(_Wrap(f"[{_Text(key)}]", columns))
            lines.extend(_Records(tuple(block), columns))
        else:
            for path, value in _Fields({key: block}):
                lines.extend(_Pair(_Text(path), _Value(value), columns))

    return "\n".join(lines) + "\n"


def RenderOutcome(outcome: ShellOutcome, *, columns: int = 80) -> str:
    """Display a result or sanitized error. Never inspect invocation arguments."""

    _CheckWidth(columns)
    if outcome.status == "ok" and outcome.result is not None and outcome.error is None:
        return RenderShell(outcome.result, columns=columns)
    if outcome.status == "ok" or outcome.result is not None or not outcome.error:
        raise ValueError("inconsistent shell outcome")
    return "\n".join(_Pair(_Text(outcome.status), _Text(outcome.error), columns)) + "\n"
